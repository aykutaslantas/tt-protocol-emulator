# SPDX-License-Identifier: Apache-2.0
"""
jtag.py - JTAG target model (IEEE 1149.1 TAP) and host-side helpers.

ISS tests (tools/tests/test_jtag.py) use this file; the RTL core and system tests
will use the same model. The model advances in time: at each sample it takes the level of
TCK, TMS and TDI, and returns the level of TDO.

    tap = JtagTap(idcode=0x1BEEF0DD, ir_len=4)
    tdo = tap.step(t_ns, tck, tms, tdi)
    tap.errors                      # timing and protocol violations
    tap.state                       # TAP state ("RTI", "SHIFT_DR", ...)

    chain = JtagChain([tap0, tap1])  # TDI -> tap0 -> tap1 -> TDO

TAP (IEEE 1149.1-2013, section 6):
  - 16 states; TMS is read on every rising edge. 5 clocks with TMS = 1 lead to
    Test-Logic-Reset from any state.
  - In Shift-IR / Shift-DR, TDI is shifted in on the rising edge (LSB first), TDO changes on
    the falling edge: in a shift state the LSB of the register, otherwise TDO is not used
    (the model leaves 1, on a real chip high impedance).
  - Capture-IR loads 01 into the two LSBs of IR (a requirement of the standard); Update-IR
    makes the new instruction current. In Test-Logic-Reset the instruction is IDCODE.
Instructions (ir_len bits): IDCODE = 1, USER = 2 (a user_len-bit register that can be
written and read), BYPASS = all 1 (1 bit, 0 in Capture-DR). Unrecognized codes behave
like BYPASS (the standard requires this).

Timing check (ns): TMS and TDI must be stable at least t_setup before and at least t_hold
after the rising edge; TCK high and low times at least t_high / t_low. TDO changes t_v
after the falling edge (output delay; the tests increase it to measure the host's
tolerance).
"""

IDCODE, USER = 0b0001, 0b0010

# (state, TMS) -> next state
NEXT = {
    "TLR": ("RTI", "TLR"),
    "RTI": ("RTI", "SEL_DR"),
    "SEL_DR": ("CAP_DR", "SEL_IR"),
    "CAP_DR": ("SHIFT_DR", "EXIT1_DR"),
    "SHIFT_DR": ("SHIFT_DR", "EXIT1_DR"),
    "EXIT1_DR": ("PAUSE_DR", "UPD_DR"),
    "PAUSE_DR": ("PAUSE_DR", "EXIT2_DR"),
    "EXIT2_DR": ("SHIFT_DR", "UPD_DR"),
    "UPD_DR": ("RTI", "SEL_DR"),
    "SEL_IR": ("CAP_IR", "TLR"),
    "CAP_IR": ("SHIFT_IR", "EXIT1_IR"),
    "SHIFT_IR": ("SHIFT_IR", "EXIT1_IR"),
    "EXIT1_IR": ("PAUSE_IR", "UPD_IR"),
    "PAUSE_IR": ("PAUSE_IR", "EXIT2_IR"),
    "EXIT2_IR": ("SHIFT_IR", "UPD_IR"),
    "UPD_IR": ("RTI", "SEL_DR"),
}


class JtagTap:
    def __init__(self, idcode, ir_len=4, user_len=8, t_v=10.0, t_setup=10.0, t_hold=10.0,
                 t_high=20.0, t_low=20.0):
        if idcode & 1 != 1:
            raise ValueError("IDCODE bit 0 must be 1 (IEEE 1149.1, 12.1.1)")
        self.idcode, self.ir_len, self.user_len = idcode, ir_len, user_len
        self.t_v, self.t_setup, self.t_hold = t_v, t_setup, t_hold
        self.t_high, self.t_low = t_high, t_low
        self.state = "TLR"
        self.ir = IDCODE                    # current instruction
        self.user = 0                       # current value of the USER register
        self.updates = []                   # (instruction, value) at every Update-DR
        self.errors = []
        self.tdo = 1
        self._shift = 0                     # shift register (IR or DR)
        self._shift_len = 0
        self._tck = 0
        self._tms = self._tdi = None
        self._last_change = 0.0             # time TMS/TDI last changed
        self._last_rise = self._last_fall = None
        self._tdo_next = None               # (time, value): t_v after the falling edge

    # ------------------------------------------------------------------
    def bypass(self):
        return (1 << self.ir_len) - 1

    def dr_len(self, ir=None):
        ir = self.ir if ir is None else ir
        return {IDCODE: 32, USER: self.user_len}.get(ir, 1)

    def step(self, t, tck, tms, tdi):
        if (tms, tdi) != (self._tms, self._tdi):
            if self._tms is not None and self._last_rise is not None \
                    and t - self._last_rise < self.t_hold:
                self._error(t, f"TMS/TDI changed {t - self._last_rise:g} ns after the "
                               f"rising edge (hold {self.t_hold:g} ns)")
            self._tms, self._tdi = tms, tdi
            self._last_change = t
        if tck != self._tck:
            if tck == 1:
                self._rise(t)
            else:
                self._fall(t)
            self._tck = tck
        if self._tdo_next is not None and t >= self._tdo_next[0]:
            self.tdo = self._tdo_next[1]
            self._tdo_next = None
        return self.tdo

    # ------------------------------------------------------------------
    def _rise(self, t):
        if self._last_fall is not None and t - self._last_fall < self.t_low:
            self._error(t, f"TCK low {t - self._last_fall:g} ns < {self.t_low:g} ns")
        if t - self._last_change < self.t_setup:
            self._error(t, f"TMS/TDI changed {t - self._last_change:g} ns before the "
                           f"rising edge (setup {self.t_setup:g} ns)")
        self._last_rise = t
        tms, tdi = self._tms or 0, self._tdi or 0
        st = self.state
        if st in ("SHIFT_IR", "SHIFT_DR"):
            self._shift = (self._shift >> 1) | (tdi << (self._shift_len - 1))
        elif st == "CAP_IR":
            self._shift, self._shift_len = 0b01, self.ir_len
        elif st == "CAP_DR":
            self._shift_len = self.dr_len()
            self._shift = {IDCODE: self.idcode, USER: self.user}.get(self.ir, 0)
        nxt = NEXT[st][tms]
        self.state = nxt
        # The effect of Update is on the edge the state is entered (in the standard, the falling
        # edge in the Update state; no observable difference on TDO)
        if nxt == "UPD_IR":
            self.ir = self._shift & self.bypass()
        elif nxt == "UPD_DR":
            if self.ir == USER:
                self.user = self._shift & ((1 << self.user_len) - 1)
            self.updates.append((self.ir, self._shift))
        elif nxt == "TLR":
            self.ir = IDCODE

    def _fall(self, t):
        if self._last_rise is not None and t - self._last_rise < self.t_high:
            self._error(t, f"TCK high {t - self._last_rise:g} ns < {self.t_high:g} ns")
        self._last_fall = t
        out = self._shift & 1 if self.state in ("SHIFT_IR", "SHIFT_DR") else 1
        self._tdo_next = (t + self.t_v, out)

    def _error(self, t, text):
        self.errors.append((t, text))


class JtagChain:
    """TAPs in series: TDI -> taps[0] -> taps[1] -> ... -> TDO. Each TAP sees the TDO of the
    previous TAP (its value before this sample) as TDI."""

    def __init__(self, taps):
        self.taps = list(taps)

    @property
    def errors(self):
        return [e for tap in self.taps for e in tap.errors]

    def step(self, t, tck, tms, tdi):
        prev = [tap.tdo for tap in self.taps]
        d = tdi
        for i, tap in enumerate(self.taps):
            tap.step(t, tck, tms, d)
            d = prev[i]
        return self.taps[-1].tdo


# ======================================================================
# Host side: building the TMS/TDI sequence, packing into host words, decoding TDO
# ======================================================================
class JtagSeq:
    """List of TCK cycles: (tms, tdi). It knows where the TAP is for state tracking
    (starts from Test-Logic-Reset). shift_ir / shift_dr return the cycle indexes of the TDO
    bits to be read."""

    def __init__(self):
        self.cycles = []
        self.state = "TLR"

    def _clock(self, tms, tdi=0):
        self.cycles.append((tms, tdi))
        self.state = NEXT[self.state][tms]

    def reset(self):
        """5 x TMS = 1: Test-Logic-Reset from any state; then Run-Test/Idle."""
        for _ in range(5):
            self._clock(1)
        self._clock(0)
        return self

    def idle(self, n=1):
        assert self.state == "RTI"
        for _ in range(n):
            self._clock(0)
        return self

    def _shift(self, path, value, n):
        assert self.state == "RTI", self.state
        for tms in path:
            self._clock(tms)
        first = len(self.cycles)
        for i in range(n):
            self._clock(1 if i == n - 1 else 0, (value >> i) & 1)  # last bit: Exit1
        self._clock(1)                                             # Update
        self._clock(0)                                             # Run-Test/Idle
        return list(range(first, first + n))

    def shift_ir(self, value, n):
        return self._shift((1, 1, 0, 0), value, n)                 # Sel-DR, Sel-IR, Cap, Shift

    def shift_dr(self, value, n):
        return self._shift((1, 0, 0), value, n)                    # Sel-DR, Cap, Shift


def pack_words(cycles, pad_tms=0):
    """Host words of 16 cycles; the incomplete last word is filled with pad_tms."""
    cycles = list(cycles)
    while len(cycles) % 16:
        cycles.append((pad_tms, 0))
    words = []
    for k in range(0, len(cycles), 16):
        w = 0
        for i, (tms, tdi) in enumerate(cycles[k:k + 16]):
            w |= (tdi | (tms << 1)) << (2 * i)
        words.append(w)
    return words


def tdo_bits(rx_words):
    """RX words -> TDO bit of each cycle (cycle i: word i // 16, bit 16 + i % 16)."""
    return [(w >> (16 + i)) & 1 for w in rx_words for i in range(16)]


def bits_value(tdo, idx):
    """Value from the TDO bits at the cycle indexes (LSB first)."""
    return sum(tdo[c] << i for i, c in enumerate(idx))
