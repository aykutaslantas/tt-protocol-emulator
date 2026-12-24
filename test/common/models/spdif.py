# SPDX-License-Identifier: Apache-2.0
"""
spdif.py - S/PDIF transmitter: host words for spdif_tx.haay and a line model.

Source: IEC 60958-1/-3 (digital audio interface): a subframe has 32 time slots: 0-3
preamble, 4-27 audio sample word (20-bit field, here 16 bits in slots 12-27, LSB first),
28 validity, 29 user data, 30 channel status, 31 parity (even over slots 4-31). Slots 4-31
are biphase-mark coded (a transition at the start of every cell, and in the middle of a
cell for a 1). Preambles B (first subframe of a block), M (first of a frame), W (second)
break the code; the patterns below are for a previous level of 0 and are inverted for 1.
Two subframes make a frame; 192 frames make a block. 32 kHz: 4.096 MHz half-cells.

Host side:  words = spdif.build([(left, right), ...])        # 2 words per subframe
Line model: line = spdif.SpdifLine(); line.step(t_ns, level); line.decode()
    -> [("B"|"M"|"W", audio, v, u, c)]; line.errors lists violations (edges off the half-cell
    grid, no transition at a cell start, parity, preamble order).
"""

CLK_NS = 25.0
CLKDIV = (4, 226)                        # 4 + 226/256 per tick; a half-cell is 2 ticks
HALF_NS = 2 * CLK_NS * (CLKDIV[0] + CLKDIV[1] / 256)
PRE = {"B": [1, 1, 1, 0, 1, 0, 0, 0], "M": [1, 1, 1, 0, 0, 0, 1, 0],
       "W": [1, 1, 1, 0, 0, 1, 0, 0]}
GRID_TOL = 0.3                           # edge position tolerance, in half-cells


def subframe_bits(audio, c, v=0, u=0):
    """Slots 4-31 as data bits (28 values)."""
    bits = [0] * 4 + [0] * 4 + [(audio >> i) & 1 for i in range(16)] + [v, u, c]
    return bits + [sum(bits) & 1]


def build(samples, channel_status=None, start_frame=0):
    """Words for stereo samples, the first one being frame start_frame of a block: the first
    subframe of frame 0 has preamble B, of any other frame M, the second subframe W.
    channel_status: list of C bits per subframe (default 0)."""
    levels, last = [], 0
    for i, s in enumerate((x for pair in samples for x in pair)):
        block_start = (start_frame + i // 2) % 192 == 0
        pre = PRE["W" if i % 2 else "B" if block_start else "M"]
        if last:
            pre = [1 - p for p in pre]
        levels += pre
        last = pre[-1]
        c = channel_status[i] if channel_status else 0
        for b in subframe_bits(s, c):
            h0 = 1 - last
            h1 = h0 if b == 0 else 1 - h0
            levels += [h0, h1]
            last = h1
    assert len(levels) % 32 == 0
    return [sum(levels[w + k] << k for k in range(32)) for w in range(0, len(levels), 32)]


class SpdifLine:
    def __init__(self, half_ns=HALF_NS):
        self.half_ns = half_ns
        self.edges = [(0.0, 0)]
        self.errors = []

    def step(self, t, level):
        if level != self.edges[-1][1]:
            self.edges.append((t, level))

    def decode(self):
        e = self.edges[1:]
        if not e:
            return []
        t0, h = e[0][0], self.half_ns
        for t, _ in e:
            k = (t - t0) / h
            if abs(k - round(k)) > GRID_TOL:
                self.errors.append(f"edge at {t:g} ns is off the half-cell grid")
        n = int(round((e[-1][0] - t0) / h))
        def level(k):                                     # level at the middle of half-cell k
            v = 0
            for t, lv in e:
                if t <= t0 + (k + 0.5) * h:
                    v = lv
            return v
        cells = [level(k) for k in range(n + 2)]
        out, last, i, prev_pre = [], 0, 0, None
        while i + 64 <= len(cells):
            pre = cells[i:i + 8]
            inv = 1 if last else 0
            kind = next((k for k, p in PRE.items() if [x ^ inv for x in p] == pre), None)
            if kind is None:
                self.errors.append(f"unknown preamble {pre} at half-cell {i}")
                return out
            last, i, bits = pre[-1], i + 8, []
            for _ in range(28):
                h0, h1 = cells[i], cells[i + 1]
                if h0 == last:
                    self.errors.append(f"no transition at the start of a cell (half-cell {i})")
                bits.append(0 if h0 == h1 else 1)
                last, i = h1, i + 2
            if sum(bits) & 1:
                self.errors.append(f"parity wrong at half-cell {i}")
            if (kind == "W") != (prev_pre in ("B", "M")):
                self.errors.append(f"preamble order {prev_pre} -> {kind}")
            prev_pre = kind
            out.append((kind, sum(b << k for k, b in enumerate(bits[8:24])), bits[24],
                        bits[25], bits[26]))
        return out
