# SPDX-License-Identifier: Apache-2.0
"""
ws2812.py - WS2812 LED chain model: decodes the single data line and checks the timing.

Protocol (single wire, 800 kHz):
  - Each bit is a high pulse followed by a low time; the value is told by the width of
    the high pulse.
  - Each LED takes 24 bits (G, R, B; MSB first) and passes the rest on down the chain.
  - When the line stays low longer than RESET_NS, the LEDs show the colors they got (latch).

Nominal timing and tolerance (ns):
  0 bit: high 400 +- 150, low 850 +- 150
  1 bit: high 800 +- 150, low 450 +- 150
  reset: low >= 50 000

Usage (framework-independent):
    chain = Ws2812Chain(n_leds=3)
    chain.edge(t_ns, level)      # on every line change
    chain.finish(t_ns)           # capture is over
    chain.frames                 # pixel list for each latch: [0xGGRRBB, ...]
    chain.leds                   # color of the first n_leds LEDs at the last latch
    chain.errors                 # timing violations (time and description)
    chain.pulses                 # for each bit (rising edge time, high width)

With cocotb:
    cocotb.start_soon(monitor(dut.uo_out, 0, chain))
"""

from dataclasses import dataclass

BITS_PER_LED = 24


@dataclass(frozen=True)
class Window:
    lo: float
    hi: float

    def __contains__(self, t):
        return self.lo <= t <= self.hi

    def __str__(self):
        return f"{self.lo:g}..{self.hi:g} ns"


T0H = Window(250, 550)
T1H = Window(650, 950)
T0L = Window(700, 1000)
T1L = Window(300, 600)
RESET_NS = 50_000


class Ws2812Chain:
    """An LED chain attached to one data line. The line is assumed low at the start."""

    def __init__(self, n_leds=None, reset_ns=RESET_NS):
        self.n_leds = n_leds
        self.reset_ns = reset_ns
        self.frames = []          # at each latch: the pixels received so far
        self.errors = []          # (t_ns, description)
        self.pulses = []          # (rising edge, high width), ns
        self._bits = []           # bits received since the last latch
        self._level = 0
        self._rise = None         # time of the last rising edge
        self._fall = None         # time of the last falling edge
        self._last_bit = None     # last bit whose low time has not been checked yet

    # ------------------------------------------------------------------
    @property
    def leds(self):
        """Color of the first n_leds LEDs of the chain at the last latch (all if no n_leds)."""
        if not self.frames:
            return []
        frame = self.frames[-1]
        return frame[:self.n_leds] if self.n_leds is not None else list(frame)

    def edge(self, t_ns, level):
        level = 1 if level else 0
        if level == self._level:
            return
        self._level = level
        if level:
            self._rising(t_ns)
        else:
            self._falling(t_ns)

    def finish(self, t_ns):
        """End of capture: if the line stayed low long enough, pending bits are latched."""
        if self._level == 0 and self._fall is not None and t_ns - self._fall >= self.reset_ns:
            self._latch(t_ns)

    # ------------------------------------------------------------------
    def _rising(self, t):
        if self._fall is not None:
            low = t - self._fall
            if low >= self.reset_ns:
                self._latch(t)
            elif self._last_bit is not None:
                window = T1L if self._last_bit else T0L
                if low not in window:
                    self._error(t, f"bit {self._last_bit}: low time {low:g} ns, "
                                   f"expected {window}")
        self._last_bit = None
        self._rise = t

    def _falling(self, t):
        self._fall = t
        if self._rise is None:            # the line started high: the first pulse is half
            return
        high = t - self._rise
        self.pulses.append((self._rise, high))
        if high in T0H:
            bit = 0
        elif high in T1H:
            bit = 1
        else:
            self._error(t, f"high time {high:g} ns is neither a 0 ({T0H}) nor a 1 ({T1H})")
            bit = 1 if high > (T0H.hi + T1H.lo) / 2 else 0
        self._bits.append(bit)
        self._last_bit = bit

    def _latch(self, t):
        bits, self._bits = self._bits, []
        self._last_bit = None
        if not bits:
            return
        if len(bits) % BITS_PER_LED:
            self._error(t, f"{len(bits)} bits before reset, not a multiple of {BITS_PER_LED}")
        pixels = []
        for i in range(0, len(bits) - BITS_PER_LED + 1, BITS_PER_LED):
            value = 0
            for b in bits[i:i + BITS_PER_LED]:
                value = (value << 1) | b
            pixels.append(value)
        self.frames.append(pixels)

    def _error(self, t, text):
        self.errors.append((t, text))


# ======================================================================
# cocotb wrapper
# ======================================================================
async def monitor(signal, bit, chain):
    """Watches bit number `bit` of the signal, gives every change to chain.edge (time: ns).
    Started with cocotb.start_soon(monitor(dut.uo_out, 0, chain))."""
    from cocotb.triggers import ValueChange
    from cocotb.utils import get_sim_time

    def level():
        # Another bit of the bus may be X/Z: look only at the character of the watched bit
        text = str(signal.value)                  # MSB first
        return 1 if text[len(text) - 1 - bit] == "1" else 0

    chain.edge(get_sim_time(unit="ns"), level())
    while True:
        await ValueChange(signal)
        chain.edge(get_sim_time(unit="ns"), level())
