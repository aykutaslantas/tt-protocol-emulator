# SPDX-License-Identifier: Apache-2.0
"""
lin.py - LIN 2.x master: host-side words for can_tx.haay + uart_rx_wrap.haay and a bus model
with one slave.

Source: LIN Specification Package 2.2A (frame structure, protected identifier, checksum, bit
rate tolerance). A frame is a header from the master (break of at least 13 dominant bits,
delimiter of at least 1 recessive bit, sync byte 0x55, protected ID) and a response (1..8 data
bytes, checksum); bytes are 8N1, LSB first. The enhanced checksum covers the protected ID and
the data; IDs 60 and 61 use the classic one (data only). The master's bit rate is within 0.5 %
of nominal, a slave that synchronized on 0x55 within 2 % of the master.

Programs, both unchanged, on two SMs: can_tx.haay sends the header as a bit sequence (8 ticks
per bit), uart_rx_wrap.haay reads the bus (16 ticks per bit). The receiver also hears the
header: the break is dropped as a framing error, sync and protected ID arrive as an echo.

Host side:
    words = lin.header(lin.pid(ident))    # 2 TX words
    data = lin.decode(ident, rx, n)       # None if no slave answered; LinError if corrupt

Bus model:
    bus = lin.LinBus({ident: data}, bit_ns)
    level = bus.step(t_ns, txd)           # wired-AND of the master and the slave
    bus.log -> [ident, ...];  bus.errors -> violations;  bus.edges -> [(t_ns, level), ...]
"""

from .can import words

BIT_NS = 1e9 / 19200
CLKDIV_TX, CLKDIV_RX = (260, 107), (130, 53)      # 40 MHz, 19200 bit/s
FAST_BIT_NS = 8000                                # 6.5 times faster, for the slow simulations
FAST_TX, FAST_RX = (40, 0), (20, 0)


class LinError(ValueError):
    pass


# ---------------------------------------------------------------- host side

def pid(ident):
    """Protected ID: the 6-bit ID with parity P0 in bit 6 and P1 in bit 7."""
    b = [(ident >> i) & 1 for i in range(6)]
    p0 = b[0] ^ b[1] ^ b[2] ^ b[4]
    p1 = 1 ^ b[1] ^ b[3] ^ b[4] ^ b[5]
    return ident | (p0 << 6) | (p1 << 7)


def checksum(pid_value, data):
    """Inverted sum with carry: enhanced, or classic for the diagnostic IDs 60 and 61."""
    total = 0 if pid_value & 0x3F in (60, 61) else pid_value
    for byte in data:
        total += byte
        if total > 0xFF:
            total -= 0xFF
    return total ^ 0xFF


def _byte(value):
    return [0] + [(value >> i) & 1 for i in range(8)] + [1]


def header(pid_value, break_bits=13, sync=0x55):
    """can_tx.haay words of a header (34 bits: 2 words)."""
    return words([0] * break_bits + [1] + _byte(sync) + _byte(pid_value))


def max_bits(n):
    """Longest allowed frame with n data bytes, in bit times (1.4 times nominal)."""
    return 1.4 * (34 + 10 * (n + 1))


def decode(ident, rx, n):
    """RX words of one frame -> the n data bytes; None if there was no response."""
    got = bytes(w >> 24 for w in rx)
    if got[:2] != bytes([0x55, pid(ident)]):
        raise LinError(f"wrong echo of the header: {got[:2].hex()}")
    if len(got) == 2:
        return None
    if len(got) != n + 3:
        raise LinError(f"{len(got) - 2} response bytes instead of {n + 1}")
    data = got[2:-1]
    if got[-1] != checksum(pid(ident), data):
        raise LinError(f"checksum {got[-1]:#04x} is wrong")
    return data


# ---------------------------------------------------------------- bus and slave model

class LinBus:
    """slave_rate: bit time of the slave relative to nominal; space: bits between the header
    and the response; checksum: the function the slave uses."""

    def __init__(self, responses, bit_ns=BIT_NS, slave_rate=1.0, space=2, checksum=checksum):
        self.responses, self.bit = dict(responses), bit_ns
        self.slave_bit, self.space, self.checksum = bit_ns * slave_rate, space, checksum
        self.log, self.errors, self.edges = [], [], []
        self._level = None                        # None until the master first drives 1
        self._state, self._t_edge = "idle", 0
        self._out, self._wave = 1, []             # slave output; [(time, level)] to come

    def _error(self, t, text):
        self.errors.append(f"{t:g} ns: {text}")

    def step(self, t, txd):
        """The master's level from time t on; returns the bus level."""
        if self._level is None:
            if txd:
                self._level = 1
                self.edges.append((t, 1))
            return txd
        while self._state == "pid" and t >= self._sample_at:
            self._sample(t)
        while self._wave and t >= self._wave[0][0]:
            self._out = self._wave.pop(0)[1]
        if self._state == "response":
            if not txd:
                self._error(t, "contention: master dominant during the response")
            if not self._wave:
                self._state = "idle"
        level = txd & self._out
        if level != self._level:
            self._level = level
            self.edges.append((t, level))
            self._edge(t, level)
            self._t_edge = t
        return level

    def _edge(self, t, level):
        width = (t - self._t_edge) / self.bit     # of the level that just ended
        if self._state == "idle" and level:
            if width < 12.93:                     # 13 bits, master 0.5 % fast
                self._error(t, f"break of {width:.1f} bits")
            else:
                self._state = "delimiter"
        elif self._state == "delimiter" and not level:
            if width < 0.99:
                self._error(t, f"delimiter of {width:.2f} bits")
            self._state, self._falls = "sync", [t]
        elif self._state == "sync" and not level:
            self._falls.append(t)
            if abs((t - self._falls[-2]) / self.bit - 2) > 0.1:
                self._error(t, "sync byte is not 0x55")
                self._state = "idle"
            elif len(self._falls) == 5:           # 8 bit times: the slave takes the rate
                self._tbit = (t - self._falls[0]) / 8
                if abs(self._tbit / self.bit - 1) > 0.005:
                    self._error(t, f"master bit rate off by {self._tbit / self.bit - 1:+.1%}")
                self._state = "sync end"
        elif self._state == "sync end" and not level:
            if width < 0.99:
                self._error(t, f"stop bit of {width:.2f} bits")
            self._state, self._bits, self._t0 = "pid", [], t
            self._sample_at = t + 1.5 * self._tbit

    def _sample(self, t):
        self._bits.append(self._level)
        self._sample_at += self._tbit
        if len(self._bits) < 9:
            return
        self._state = "idle"
        value = sum(b << k for k, b in enumerate(self._bits[:8]))
        ident = value & 0x3F
        if not self._bits[8]:
            self._error(t, "stop bit of the protected ID is 0")
        elif value != pid(ident):
            self._error(t, f"parity of protected ID {value:#04x}")
        else:
            self.log.append(ident)
            if ident in self.responses:
                self._respond(value, self.responses[ident])

    def _respond(self, value, data):
        t = self._t0 + (10 + self.space) * self._tbit
        for byte in bytes(data) + bytes([self.checksum(value, data)]):
            for bit in _byte(byte):
                self._wave.append((t, bit))
                t += self.slave_bit
        self._wave.append((t, 1))                 # end of the last stop bit
        self._state = "response"
