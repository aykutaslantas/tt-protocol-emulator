# SPDX-License-Identifier: Apache-2.0
"""
em4100.py - EM4100 RFID tag: host-side words for spdif_tx.haay and a reader model.

Source: EM Microelectronic, EM4100 data sheet (memory array and Manchester code). The tag sends
64 bits over and over, without a gap: a header of nine 1s, ten rows of four data bits (8
version/customer bits, then 32 data bits, MSB first) each with an even row parity bit, four
even column parity bits and a stop bit 0. The bit rate is the 125 kHz reader field divided by
64: 512 us per bit, Manchester coded.

This is the digital side only: the pin carries the level that switches the load on a tag's
coil. Which level loads the coil depends on that circuit; here a 1 is a low half, then a high
half.

Program: spdif_tx.haay unchanged, a stream of levels at a fixed rate, 32 per word. One level is
half a bit, so a tag code is four words.

Host side:
    words = em4100.build(0x3A5C0F1E27, repeat=3)

Reader model (bit_ns: the bit time, so that the same words can run at another CLKDIV):
    line = em4100.TagLine(bit_ns)
    line.step(t_ns, level)
    line.decode()  -> [tag, ...], one per complete 64-bit code
    line.errors    -> timing, coding and parity violations
"""

CLKDIV = (5120, 0)                       # 40 MHz: a tick of 128 us, 2 ticks per half bit
BIT_NS = 64e9 / 125_000
FAST, FAST_BIT_NS = (20, 0), 2000.0      # 256 times faster, for the slow simulations
HEADER = 9
TOL = 0.05                               # pulse width tolerance, in bits


# ---------------------------------------------------------------- host side

def code(tag):
    """The 64 bits of a 40-bit tag number."""
    rows = [[(tag >> (4 * r + i)) & 1 for i in (3, 2, 1, 0)] for r in range(9, -1, -1)]
    bits = [1] * HEADER
    for row in rows:
        bits += row + [sum(row) & 1]
    return bits + [sum(col) & 1 for col in zip(*rows)] + [0]


def words(bits):
    """Bits (a multiple of 16) -> spdif_tx.haay words, first level in bit 0."""
    levels = [lv for b in bits for lv in (1 - b, b)]
    assert len(levels) % 32 == 0
    return [sum(levels[i + k] << k for k in range(32)) for i in range(0, len(levels), 32)]


def build(tag, repeat=1):
    return words(code(tag) * repeat)


# ---------------------------------------------------------------- reader model

class TagLine:
    def __init__(self, bit_ns=BIT_NS):
        self.bit_ns = bit_ns
        self.edges = [(0.0, 0)]          # (time, new level); the pin idles low
        self.errors = []

    def step(self, t, level):
        if level != self.edges[-1][1]:
            self.edges.append((t, level))

    def bits(self):
        """Manchester decoding from the pulse widths: the first edge is the middle of the
        first bit (a 1); from there on every bit must have an edge in its middle."""
        out, prev, middle = [], None, True
        for t, level in self.edges[1:]:
            if prev is not None:
                width = (t - prev) / self.bit_ns
                if abs(width - 0.5) <= TOL:
                    middle = not middle
                elif abs(width - 1) > TOL:
                    self.errors.append(f"pulse of {width:.2f} bits before {t:g} ns")
                    return out
                elif not middle:
                    self.errors.append(f"no edge in the middle of bit {len(out)}")
                    return out
            if middle:
                out.append(level)
            prev = t
        return out

    def decode(self):
        bits, tags = self.bits(), []
        for start in range(0, len(bits), 64):
            tag = self._code(start, bits[start:start + 64])
            if tag is not None:
                tags.append(tag)
        return tags

    def _code(self, start, bits):
        found = []
        if len(bits) < 64:
            self.errors.append(f"only {len(bits)} bits from bit {start} on")
            return None
        if bits[:HEADER] != [1] * HEADER:
            found.append("header")
        rows = [bits[i:i + 5] for i in range(HEADER, 59, 5)]
        found += [f"parity of row {n}" for n, row in enumerate(rows) if sum(row) % 2]
        found += [f"parity of column {n}" for n in range(4)
                  if (sum(row[n] for row in rows) + bits[59 + n]) % 2]
        if bits[63]:
            found.append("stop bit")
        self.errors += [f"{what} wrong in the code at bit {start}" for what in found]
        if found:
            return None
        return int("".join(str(b) for row in rows for b in row[:4]), 2)
