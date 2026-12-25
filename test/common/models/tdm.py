# SPDX-License-Identifier: Apache-2.0
"""
tdm.py - TDM audio transmitter: host words for tdm_tx.haay and a receiver model.

There is no single standard for TDM; this is the common "DSP mode A" framing of audio codecs:
the frame sync is high for one bit clock, the MSB of slot 0 follows one clock later, and the
slots follow each other without a gap. Here 8 slots of 16 bits, MSB first, at 8 kHz: 128 bit
clocks per frame, 1.024 MHz. Sync and data change on the falling edge of the bit clock and are
sampled on the rising edge.

The sync pulse of a frame is in the clock before it, so in the last bit of the previous slot;
the first frame needs a lead-in word that carries only its sync pulse.

Host side:
    words = tdm.build([(s0, ..., s7), ...])       # one word per slot, after the lead-in

Receiver model:
    line = tdm.TdmLine()
    line.step(t_ns, clk, sync, data)
    line.decode()  -> [(s0, ..., s7), ...]
    line.errors    -> clock, setup, sync and frame length violations
"""

SLOTS, BITS = 8, 16
FRAME = SLOTS * BITS
CLK_NS = 25.0
CLKDIV = (9, 196)                        # 40 MHz: 9 + 196/256, 4 ticks per bit
BIT_NS = 1e9 / (8000 * FRAME)
TOL = 0.05                               # the divider makes a tick 9 or 10 clocks


# ---------------------------------------------------------------- host side

def word(sample, sync_next=False):
    """One slot; sync_next: a frame starts after this slot."""
    pairs = [((sample >> (BITS - 1 - k)) & 1) << 1 for k in range(BITS)]
    if sync_next:
        pairs[-1] |= 1
    return sum(p << (2 * k) for k, p in enumerate(pairs))


def build(frames):
    words = [word(0, sync_next=True)]
    for n, frame in enumerate(frames):
        assert len(frame) == SLOTS
        more = n + 1 < len(frames)
        words += [word(s, more and k == SLOTS - 1) for k, s in enumerate(frame)]
    return words


# ---------------------------------------------------------------- receiver model

class TdmLine:
    def __init__(self, bit_ns=BIT_NS):
        self.bit_ns = bit_ns
        self.rises = []                  # (sync, data) at the rising clock edges
        self.edges = {"clk": [], "sync": [], "data": []}
        self.errors = []
        self._now, self._t_rise = None, 0.0
        self._synced = False             # the clock is checked from the first sync pulse on

    def step(self, t, clk, sync, data):
        now = (clk, sync, data)
        if now == self._now:
            return
        old, self._now = self._now or (None,) * 3, now
        for name, a, b in zip(self.edges, old, now):
            if a != b:
                self.edges[name].append((t, b))
        if old[0] is None:
            return
        if clk and old[1:] != now[1:]:
            where = "is high" if old[0] else "rises"
            self.errors.append(f"sync or data changed while the clock {where} at {t:g} ns")
        if clk and not old[0]:
            if self._synced:
                self._near("period", t - self._t_rise, 1, t)
            self.rises.append(now[1:])
            self._synced |= bool(sync)
            self._t_rise = t
        elif old[0] and not clk and self._synced:
            self._near("high", t - self._t_rise, 0.5, t)

    def _near(self, what, ns, want, t):
        if abs(ns / self.bit_ns - want) > TOL:
            self.errors.append(f"clock {what} of {ns / self.bit_ns:.2f} bits at {t:g} ns")

    def decode(self):
        sync = [i for i, r in enumerate(self.rises) if r[0]]
        starts = [i for i in sync if i - 1 not in sync]
        if not starts:
            self.errors.append("no frame sync")
        if len(starts) != len(sync):
            self.errors.append("sync high for more than one clock")
        frames = []
        for start, end in zip(starts, starts[1:] + [len(self.rises) - 1]):
            if end - start != FRAME:
                self.errors.append(f"frame of {end - start} clocks")
                continue
            bits = [d for _, d in self.rises[start + 1:end + 1]]
            frames.append(tuple(int("".join(map(str, bits[i:i + BITS])), 2)
                                for i in range(0, FRAME, BITS)))
        return frames
