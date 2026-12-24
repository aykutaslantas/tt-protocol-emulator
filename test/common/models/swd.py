# SPDX-License-Identifier: Apache-2.0
"""
swd.py - SWD target model (Arm Debug Interface, SW-DP) and host-side helpers.

The model advances in time: at each sample it takes SWCLK and the value the host drives on
SWDIO (None if it does not drive), and returns the value the target drives (or None).

    target = SwdTarget(dpidr=0x2BA01477)
    drive = target.step(t_ns, swclk, host)
    target.errors                      # timing and protocol violations

Protocol (bits LSB first, both sides relative to the rising edge):
  - Line reset: at least 50 cycles of SWDIO = 1, then at least 1 cycle of 0. After reset the
    first operation must be a DPIDR read. If require_switch=True the target starts in JTAG
    mode: it does not respond until it sees line reset, 16 bits 0xE79E, line reset.
  - Request: start(1), APnDP, RnW, A[2], A[3], parity, stop(0), park(1).
  - Turnaround 1 cycle, ACK 3 bits (OK = 001, WAIT = 010, FAULT = 100).
  - Read: 32 bits data + parity (target), turnaround. Write: turnaround, 32 bits data +
    parity (host). No data phase on WAIT / FAULT.
  - AP reads are posted: the returned value is that of the previous AP read, the last one
    is read from DP RDBUFF.

Timing (ns): when the host drives, SWDIO must be stable t_setup before and t_hold after the
rising edge; SWCLK high and low times at least t_high / t_low. The target changes SWDIO
t_v after the rising edge.
"""

ACK_OK, ACK_WAIT, ACK_FAULT = 0b001, 0b010, 0b100
SWITCH = 0xE79E                 # JTAG -> SWD select sequence (LSB first)
DP_IDCODE, DP_ABORT, DP_CTRL_STAT, DP_SELECT, DP_RDBUFF = 0x0, 0x0, 0x4, 0x8, 0xC


def parity(v):
    return bin(v).count("1") & 1


class SwdTarget:
    def __init__(self, dpidr=0x2BA01477, require_switch=False, t_v=10.0, t_setup=10.0,
                 t_hold=10.0, t_high=20.0, t_low=20.0, waits=0):
        self.dpidr = dpidr
        self.t_v, self.t_setup, self.t_hold = t_v, t_setup, t_hold
        self.t_high, self.t_low = t_high, t_low
        self.waits = waits              # WAIT for the first this-many AP accesses
        self.fault = False              # FAULT on AP accesses; writing ABORT clears it
        self.ap = {}                    # AP registers: address (0, 4, 8, 12) -> value
        self.ctrl_stat = self.select = self.rdbuff = 0
        self.log = []                   # ("R"/"W", "DP"/"AP", address, value or None, ack)
        self.errors = []
        self.switched = not require_switch
        self.drive = None
        self._drive_next = None         # (time, value)
        self._clk = 0
        self._host = None
        self._last_change = 0.0
        self._last_rise = self._last_fall = None
        self._ones = 0
        self._history = 0               # last 16 host bits
        self._state = "lockout"         # until line reset arrives
        self._bits = []
        self._queue = []                # one step on every rising edge
        self._need_dpidr = False

    # ------------------------------------------------------------------
    def step(self, t, swclk, host):
        if host is not None and self.drive is not None:
            self._error(t, "host and target drive SWDIO at the same time")
        if host != self._host:
            if self._host is not None and host is not None and self._last_rise is not None \
                    and t - self._last_rise < self.t_hold:
                self._error(t, f"SWDIO changed {t - self._last_rise:g} ns after the rising "
                               f"edge (hold {self.t_hold:g} ns)")
            self._host = host
            self._last_change = t
        if swclk != self._clk:
            if swclk:
                self._rise(t)
            else:
                if self._last_rise is not None and t - self._last_rise < self.t_high:
                    self._error(t, f"SWCLK high {t - self._last_rise:g} ns")
                self._last_fall = t
            self._clk = swclk
        if self._drive_next is not None and t >= self._drive_next[0]:
            self.drive = self._drive_next[1]
            self._drive_next = None
        return self.drive

    # ------------------------------------------------------------------
    def _set(self, t, value):
        self._drive_next = (t + self.t_v, value)

    def _rise(self, t):
        if self._last_fall is not None and t - self._last_fall < self.t_low:
            self._error(t, f"SWCLK low {t - self._last_fall:g} ns")
        self._last_rise = t
        if self._host is not None and t - self._last_change < self.t_setup:
            self._error(t, f"SWDIO changed {t - self._last_change:g} ns before the rising "
                           f"edge (setup {self.t_setup:g} ns)")
        bit = 1 if self._host is None else self._host
        if self._host is not None:
            self._history = (self._history >> 1) | (bit << 15)
        # line reset: from any state
        self._ones = self._ones + 1 if self._host == 1 else 0
        if self._ones >= 50:
            self._state, self._queue = "reset", []
            self._set(t, None)
            return
        if not self.switched:
            if self._history == SWITCH:
                self.switched, self._state = True, "lockout"
            return
        if self._queue:
            self._queue.pop(0)(t, bit)
            return
        if self._state == "reset":
            if bit == 0:
                self._state, self._need_dpidr = "idle", True
        elif self._state == "idle":
            if self._host == 1:                     # start bit
                self._state, self._bits = "request", [1]
        elif self._state == "request":
            self._bits.append(bit)
            if len(self._bits) == 8:
                self._request(t)

    def _request(self, t):
        _, apndp, rnw, a2, a3, par, stop, park = self._bits
        if stop != 0 or park != 1 or par != (apndp ^ rnw ^ a2 ^ a3):
            if 0 in self._bits:                     # if all are 1, line reset is starting
                self._error(t, f"bad request {self._bits}")
            self._state = "lockout"
            return
        addr = (a2 << 2) | (a3 << 3)
        if self._need_dpidr:
            if not (rnw and not apndp and addr == DP_IDCODE):
                self._error(t, "first transaction after line reset is not a DPIDR read")
            self._need_dpidr = False
        ack = ACK_OK
        if apndp and self.fault:
            ack = ACK_FAULT
        elif apndp and self.waits:
            self.waits -= 1
            ack = ACK_WAIT
        self._state = "data"
        port = "AP" if apndp else "DP"
        q = [lambda t, b, v=(ack >> i) & 1: self._set(t, v) for i in range(3)]
        if ack != ACK_OK:
            self.log.append(("R" if rnw else "W", port, addr, None, ack))
            q += [self._release, self._done]        # second: turnaround
        elif rnw:
            value = self._read(apndp, addr)
            self.log.append(("R", port, addr, value, ack))
            bits = [(value >> i) & 1 for i in range(32)] + [parity(value)]
            q += [lambda t, b, v=v: self._set(t, v) for v in bits]
            q += [self._release, self._done]        # second: turnaround
        else:
            data = []
            q += [self._release, self._skip]        # turnaround
            q += [lambda t, b: data.append(b)] * 32
            q.append(lambda t, b: self._write(t, apndp, addr, data, b))
        self._queue = q

    def _release(self, t, bit):
        self._set(t, None)

    def _skip(self, t, bit):
        pass

    def _done(self, t, bit):
        self._state = "idle"

    def _read(self, apndp, addr):
        if apndp:
            value, self.rdbuff = self.rdbuff, self.ap.get(addr, 0)
            return value
        return {DP_IDCODE: self.dpidr, DP_CTRL_STAT: self.ctrl_stat,
                DP_RDBUFF: self.rdbuff}.get(addr, 0)

    def _write(self, t, apndp, addr, data, par):
        value = sum(b << i for i, b in enumerate(data))
        self._state = "idle"
        if par != parity(value):
            self._error(t, f"write parity wrong for 0x{value:08X}")
            return
        if apndp:
            self.ap[addr] = value
        elif addr == DP_ABORT:
            self.fault = False
        elif addr == DP_CTRL_STAT:
            self.ctrl_stat = value
        elif addr == DP_SELECT:
            self.select = value
        self.log.append(("W", "AP" if apndp else "DP", addr, value, ACK_OK))

    def _error(self, t, text):
        self.errors.append((t, text))


# ======================================================================
# Host side: swd.haay command words and decoding of the responses
# ======================================================================
def drive(value, n):
    """Drive the bits of value for n cycles (n <= 26)."""
    assert 1 <= n <= 26 and value >> n == 0, (value, n)
    return 1 | ((n - 1) << 1) | (value << 6)


def release(n):
    """SWDIO is released and read for n cycles (n <= 32)."""
    assert 1 <= n <= 32, n
    return (n - 1) << 1


def sample(word, n):
    """RX word -> sample value of n cycles (first cycle in the lowest bit)."""
    return word >> (32 - n)


def request(apndp, rnw, addr):
    a2, a3 = (addr >> 2) & 1, (addr >> 3) & 1
    bits = [1, apndp, rnw, a2, a3, apndp ^ rnw ^ a2 ^ a3, 0, 1]
    return sum(b << i for i, b in enumerate(bits))


def header(apndp, rnw, addr):
    """Request, turnaround, ACK: 3 words; ACK is in the response of the third (sample(w, 3))."""
    return [drive(request(apndp, rnw, addr), 8), release(1), release(3)]


def read_data():
    """Read after OK: 32 bits data, parity, turnaround. 3 words."""
    return [release(32), release(1), release(1)]


def write_data(value):
    """Write after OK: turnaround, 32 bits data + parity, 8 idle cycles. 4 words."""
    return [release(1), drive(value & 0xFFFF, 16),
            drive((value >> 16) | (parity(value) << 16), 17), drive(0, 8)]


def line_reset():
    """56 cycles of 1, 8 cycles of 0. 4 words."""
    return [drive(0x3FFFFFF, 26), drive(0x3FFFFFF, 26), drive(0xF, 4), drive(0, 8)]


def switch_to_swd():
    """Line reset, JTAG -> SWD select sequence, line reset. 9 words."""
    return line_reset() + [drive(SWITCH, 16)] + line_reset()
