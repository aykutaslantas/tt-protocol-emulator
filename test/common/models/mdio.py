# SPDX-License-Identifier: Apache-2.0
"""
mdio.py - MDIO clause 22: host-side command words for swd.haay and a PHY model.

Source: IEEE 802.3, clause 22.2.4.5 (management frame structure) and 22.3.4 (MDC and MDIO
timing). A frame is 32 ones (preamble), start 01, opcode (10 read, 01 write), 5-bit PHY
address, 5-bit register address, 2-bit turnaround, 16 data bits; MSB first. Every bit is
sampled on the rising edge of MDC. Write: the station drives everything, turnaround 10.
Read: the station releases the line for the turnaround, the PHY drives 0 in its second bit
and then the data. MDC high and low at least 160 ns, period at least 400 ns; the station keeps
MDIO stable 10 ns before and after the rising edge; the PHY's output is valid at most 300 ns
after it. The line has a pull-up.

Program: swd.haay unchanged. One command word drives MDIO (up to 26 bits) or releases it (up
to 32 cycles) and returns the samples of its cycles.

Host side:
    words = mdio.write(phy, reg, value)   # 4 command words, 4 RX words
    words = mdio.read(phy, reg)           # 3 command words, 3 RX words
    value = mdio.read_value(rx[-1])       # None if no PHY answered

PHY model:
    phy = mdio.MdioPhy(phyad, {reg: value})
    drive = phy.step(t_ns, mdc, host)     # host: 0 / 1 / None (released); drive likewise
    phy.log -> [("write", reg, value), ("read", reg, value)];  phy.errors -> violations
"""

CLKDIV = 3                               # 40 MHz: MDC 1.67 MHz, high 225 ns, low 375 ns
READ, WRITE = 0b10, 0b01


# ---------------------------------------------------------------- host side

def drive(bits):
    """Command word: drive the bits (list, first one first, at most 26)."""
    assert 1 <= len(bits) <= 26
    return 1 | ((len(bits) - 1) << 1) | (sum(b << k for k, b in enumerate(bits)) << 6)


def release(cycles):
    """Command word: release the line for this many MDC cycles (1..32)."""
    assert 1 <= cycles <= 32
    return (cycles - 1) << 1


def _msb(value, n):
    return [(value >> i) & 1 for i in range(n - 1, -1, -1)]


def _header(opcode, phy, reg):
    """Preamble, start, opcode and addresses: 46 bits in two commands."""
    bits = [1] * 32 + [0, 1] + _msb(opcode, 2) + _msb(phy, 5) + _msb(reg, 5)
    return [drive(bits[:26]), drive(bits[26:])]


def write(phy, reg, value):
    """The last command releases the line (one idle cycle)."""
    return _header(WRITE, phy, reg) + [drive([1, 0] + _msb(value, 16)), release(1)]


def read(phy, reg):
    return _header(READ, phy, reg) + [release(18)]


def read_value(rx):
    """The RX word of release(18): bit 14 is the first cycle. The second turnaround bit is 0
    if a PHY drives the line."""
    samples = [(rx >> (14 + k)) & 1 for k in range(18)]
    if samples[1]:
        return None
    return sum(b << (15 - k) for k, b in enumerate(samples[2:]))


# ---------------------------------------------------------------- PHY model

class MdioPhy:
    def __init__(self, phyad, regs=None, t_v=300, t_setup=10, t_hold=10, t_high=160,
                 t_low=160, t_period=400):
        self.phyad, self.regs = phyad, dict(regs or {})
        self.t_v, self.t_setup, self.t_hold = t_v, t_setup, t_hold
        self.t_high, self.t_low, self.t_period = t_high, t_low, t_period
        self.log, self.errors = [], []
        self._mdc, self._host = 0, None
        self._t_host = self._t_rise = self._t_fall = float("-inf")
        self._out, self._next = None, None        # driven value; (time, value) to come
        self._ones, self._n, self._bits = 0, None, []

    def _error(self, t, text):
        self.errors.append(f"{t:g} ns: {text}")

    def step(self, t, mdc, host):
        """The state of the wires from time t on; returns what the PHY drives (0, 1, None)."""
        if self._next and t >= self._next[0]:
            self._out, self._next = self._next[1], None
        if host != self._host:
            if t - self._t_rise < self.t_hold:
                self._error(t, "MDIO changed inside the hold time")
            self._t_host, self._host = t, host
        if host is not None and self._out is not None:
            self._error(t, "contention: station and PHY both drive MDIO")
            self._out = None
        if mdc != self._mdc:
            self._mdc = mdc
            if mdc:
                if t - self._t_fall < self.t_low:
                    self._error(t, f"MDC low for {t - self._t_fall:g} ns")
                if t - self._t_rise < self.t_period:
                    self._error(t, f"MDC period {t - self._t_rise:g} ns")
                if t - self._t_host < self.t_setup:
                    self._error(t, "MDIO changed inside the setup time")
                self._t_rise = t
                self._sample(t)
            else:
                if t - self._t_rise < self.t_high:
                    self._error(t, f"MDC high for {t - self._t_rise:g} ns")
                self._t_fall = t
        return self._out

    def _sample(self, t):
        driven = self._host is not None
        bit = self._host if driven else (1 if self._out is None else self._out)
        if self._n is None:                       # preamble, or idle
            if bit:
                self._ones += 1
            else:
                if self._ones < 32:
                    self._error(t, f"preamble of {self._ones} ones")
                self._ones, self._n, self._bits = 0, 1, [0]
            return
        n, self._n = self._n, self._n + 1         # n: index of this bit in the 32-bit frame
        self._bits.append(bit)
        if n < 14 and not driven:
            self._error(t, f"header bit {n} is not driven")
        if n == 13:
            field = [int("".join(map(str, self._bits[a:b])), 2)
                     for a, b in ((0, 2), (2, 4), (4, 9), (9, 14))]
            start, self._op, phy, self._reg = field
            if start != 0b01 or self._op not in (READ, WRITE):
                self._error(t, f"start {start:02b}, opcode {self._op:02b}")
            self._selected = phy == self.phyad
            self._value = self.regs.get(self._reg, 0)
        elif n >= 14 and self._op == READ:
            if driven:
                self._error(t, f"station drives bit {n} of a read")
            if self._selected:                    # the bit after this edge
                out = None if n == 31 else 0 if n == 14 else (self._value >> (30 - n)) & 1
                self._next = (t + self.t_v, out)
        elif n >= 14:
            if not driven:
                self._error(t, f"bit {n} of a write is not driven")
            if n < 16 and bit != (n == 14):
                self._error(t, "turnaround of a write is not 10")
        if n == 31:
            if self._selected and self._op == READ:
                self.log.append(("read", self._reg, self._value))
            elif self._selected and self._op == WRITE:
                value = int("".join(map(str, self._bits[16:])), 2)
                self.regs[self._reg] = value
                self.log.append(("write", self._reg, value))
            self._n = None
