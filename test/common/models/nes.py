# SPDX-License-Identifier: Apache-2.0
"""
nes.py - NES standard controller model and the host-side decoding for nes_pad.haay.

Source: the controller is a CD4021B 8-stage parallel-in, serial-out static shift register
(TI CD4021B-Q1 data sheet, section "Description": parallel entry is asynchronous while
PARALLEL/SERIAL CONTROL is high; with it low, data shifts on the positive CLOCK
transition). Button wiring and read order as commonly published for the standard
controller. P/S is the console's LATCH. Each button pulls its input low when pressed
(pull-ups otherwise), wired in the order A, B, Select, Start, Up, Down, Left, Right, A
nearest the output. The serial input is grounded, so after eight shifts DATA stays low.
Console timing used here (commonly published values; games differ): LATCH high 12 us,
clock low 6 us and high at least 6 us, eight clocks per read.

Host side:
    buttons = nes.buttons(rx_word)        # e.g. {"A", "Start"}

Pad model:
    pad = nes.NesPad([{"A"}, set()])      # one set of pressed buttons per read
    data = pad.step(t_ns, latch, clk)     # DATA level, valid DELAY_NS after an edge
    pad.reads -> the sets that were latched;  pad.check() -> violations
"""

CLKDIV = 40                               # 40 MHz: 1 tick = 1 us
BUTTONS = ("A", "B", "Select", "Start", "Up", "Down", "Left", "Right")
DELAY_NS = 400                            # DATA follows an edge this much later
LATCH_NS, HALF_NS, TOL = 12_000, 6_000, 0.05


def word(pressed):
    """The RX word of nes_pad.haay for this set of pressed buttons."""
    return sum((name not in pressed) << k for k, name in enumerate(BUTTONS)) << 24


def buttons(rx_word):
    return {name for k, name in enumerate(BUTTONS) if not (rx_word >> (24 + k)) & 1}


class NesPad:
    def __init__(self, states):
        self.states = [set(s) for s in states]
        self.reads, self.errors = [], []
        self._stages = [0] * 8            # [0] is the output
        self._latch = self._clk = 0
        self._t_latch = self._t_clk = None
        self._clocks = None               # None before the first latch
        self._data, self._pending = 0, []

    def step(self, t, latch, clk):
        if latch and not self._latch:
            self._end_read()
            self._t_latch = t
            pressed = self.states[len(self.reads)] if len(self.reads) < len(self.states) else set()
            self.reads.append(set(pressed))
            self._stages = [int(name not in pressed) for name in BUTTONS]
            self._drive(t)
        elif self._latch and not latch:
            if t - self._t_latch < LATCH_NS * (1 - TOL):
                self.errors.append(f"LATCH high for {t - self._t_latch:.0f} ns")
            self._t_clk, self._clocks = t, 0
        if self._clocks is not None and clk != self._clk:
            if latch:
                self.errors.append("CLK edge while LATCH is high")
            else:
                if t - self._t_clk < HALF_NS * (1 - TOL):
                    level = "high" if self._clk else "low"
                    self.errors.append(f"CLK {level} for {t - self._t_clk:.0f} ns")
                if clk:
                    self._stages = self._stages[1:] + [0]
                    self._clocks += 1
                    self._drive(t)
            self._t_clk = t
        self._latch, self._clk = latch, clk
        while self._pending and t >= self._pending[0][0]:
            self._data = self._pending.pop(0)[1]
        return self._data

    def _drive(self, t):
        self._pending.append((t + DELAY_NS, self._stages[0]))

    def _end_read(self):
        if self._clocks not in (None, 8):
            self.errors.append(f"{self._clocks} clocks in a read")

    def check(self):
        """All violations, including the clock count of the last read."""
        last = [] if self._clocks in (None, 8) else [f"{self._clocks} clocks in the last read"]
        return self.errors + last
