# SPDX-License-Identifier: Apache-2.0
"""
pulse.py - pulse source and decoder for the pulse_capture.haay output.

Source: generates an input waveform from the given high/low durations (clocks); gives the
line level on each clock. Decoder: turns the program's RX words into edges and widths.

Word format (tools/programs/pulse_capture.haay):
  [31:24] 0x00 rising, 0x01 falling edge; [23:0] shared cycle counter (clock)

Usage (framework-independent):
    src = PulseSource([(high, low), ...], start=100)
    src.level(clock)             # input level at that clock
    src.edges                    # list of (clock, 1|0): the actual edges
    edges = decode(words)        # list of (1|0, time), in word order
    widths(edges)                # differences of consecutive edges: [(level, width), ...], mod 2^24
"""

CNT_BITS = 24
CNT_MASK = (1 << CNT_BITS) - 1
RISE, FALL = 0x00, 0x01


class PulseSource:
    """Low until start; then for each (high, low) pair, high for `high` clocks and low for `low`
    clocks. Stays low after the last pair."""

    def __init__(self, pulses, start=0):
        self.edges = []
        t = start
        for high, low in pulses:
            self.edges.append((t, 1))
            t += high
            self.edges.append((t, 0))
            t += low
        self.end = t

    def level(self, clock):
        lvl = 0
        for t, v in self.edges:
            if t > clock:
                break
            lvl = v
        return lvl


def decode(words):
    """RX words -> (level, time). An unknown sign raises ValueError."""
    out = []
    for w in words:
        mark, t = w >> CNT_BITS, w & CNT_MASK
        if mark not in (RISE, FALL):
            raise ValueError(f"invalid edge sign: {w:#010x}")
        out.append((1 if mark == RISE else 0, t))
    return out


def widths(edges):
    """Widths between consecutive edges. (1, h): high width from rising to falling; (0, l): low
    width from falling to rising. The counter wraps at 2^24, so the difference is taken mod 2^24.
    ValueError if the edges are out of order (lost word)."""
    out = []
    for (lvl, t0), (nxt, t1) in zip(edges, edges[1:]):
        if nxt == lvl:
            raise ValueError(f"consecutive edges of the same level ({lvl}): a word was lost")
        out.append((lvl, (t1 - t0) & CNT_MASK))
    return out
