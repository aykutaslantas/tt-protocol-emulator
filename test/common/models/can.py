# SPDX-License-Identifier: Apache-2.0
"""
can.py - CAN 2.0A (11 bit ID) frame generator and decoder model; framework-independent.

Host side: build_frame(id, data) produces the bit sequence (SOF..IFS, including stuffing and
CRC-15), words(bits) splits it into the host words of can_tx.haay.
Model side: CanBus.step(t_ns, level) follows the line level; decode() decodes the frame and
checks stuffing, CRC, fixed-form bits, bit time (edges on bit boundaries) and EOF.
"""

POLY = 0x4599


def crc15(bits):
    crc = 0
    for b in bits:
        top = ((crc >> 14) & 1) ^ b
        crc = (crc << 1) & 0x7FFF
        if top:
            crc ^= POLY
    return crc


def stuff(bits):
    out, run, last = [], 0, None
    for b in bits:
        out.append(b)
        run = run + 1 if b == last else 1
        last = b
        if run == 5:
            out.append(1 - b)
            last, run = 1 - b, 1
    return out


def frame_bits(ident, data):
    """Before stuffing and CRC: SOF, ID, RTR, IDE, r0, DLC, data."""
    assert 0 <= ident < 0x800 and len(data) <= 8
    bits = [0] + [(ident >> i) & 1 for i in range(10, -1, -1)] + [0, 0, 0]
    bits += [(len(data) >> i) & 1 for i in range(3, -1, -1)]
    for byte in data:
        bits += [(byte >> i) & 1 for i in range(7, -1, -1)]
    return bits


def build_frame(ident, data, ack=1):
    """The full bit sequence on the line: stuffed(SOF..CRC), CRC delimiter, ACK slot, ACK
    delimiter, EOF (7), intermission (3)."""
    raw = frame_bits(ident, data)
    raw += [(crc15(raw) >> i) & 1 for i in range(14, -1, -1)]
    return stuff(raw) + [1, ack, 1] + [1] * 7 + [1] * 3


def words(bits):
    """Splits the bit sequence into can_tx.haay words (each word 2..27 bits)."""
    out, i = [], 0
    while i < len(bits):
        n = min(27, len(bits) - i)
        if len(bits) - i - n == 1:                 # do not leave the last word with 1 bit
            n -= 1
        chunk = bits[i:i + n]
        out.append((n - 2) | (sum(b << k for k, b in enumerate(chunk)) << 5))
        i += n
    return out


class CanBus:
    def __init__(self, bit_ns=2000.0, tol_ns=26.0):
        self.bit_ns, self.tol = bit_ns, tol_ns
        self.edges = [(0.0, 1)]                    # (time, new level); idle line is 1
        self.errors = []

    def step(self, t, level):
        if level != self.edges[-1][1]:
            self.edges.append((t, level))

    def _level(self, t):
        v = 1
        for et, lv in self.edges:
            if et <= t:
                v = lv
        return v

    def decode(self):
        """(ident, data) or None; violations go to errors."""
        falls = [t for t, lv in self.edges[1:] if lv == 0]
        if not falls:
            return None
        t0 = falls[0]
        for t, _ in self.edges[1:]:
            k = (t - t0) / self.bit_ns
            if abs(k - round(k)) * self.bit_ns > self.tol:
                self.errors.append(f"edge at {t:g} ns is not on a bit boundary")
        raw, run, last, i = [], 0, None, 0
        level = lambda n: self._level(t0 + (n + 0.5) * self.bit_ns)   # noqa: E731
        while True:                                # remove stuffing, up to 15 CRC bits
            b = level(i)
            i += 1
            if run == 5:
                if b == last:
                    self.errors.append("stuff error")
                    return None
                last, run = b, 1
                continue
            run = run + 1 if b == last else 1
            last = b
            raw.append(b)
            if len(raw) >= 19:
                n = sum(raw[15:19][k] << (3 - k) for k in range(4))
                if len(raw) == 19 + 8 * min(n, 8) + 15:
                    break
        if run == 5:                               # stuff bit after the last CRC bit
            if level(i) == last:
                self.errors.append("stuff error")
                return None
            i += 1
        body, crc = raw[:-15], sum(b << (14 - k) for k, b in enumerate(raw[-15:]))
        if crc != crc15(body):
            self.errors.append(f"CRC mismatch {crc:#06x} != {crc15(body):#06x}")
        if body[0] != 0 or body[12:15] != [0, 0, 0]:
            self.errors.append("SOF / RTR / IDE / r0 wrong")
        tail = [level(i + k) for k in range(3 + 7 + 3)]
        if tail[0] != 1 or tail[2] != 1 or any(b != 1 for b in tail[3:]):
            self.errors.append(f"delimiter / EOF / intermission wrong: {tail}")
        ident = sum(b << (10 - k) for k, b in enumerate(body[1:12]))
        n = sum(body[15:19][k] << (3 - k) for k in range(4))
        data = bytes(sum(body[19 + 8 * j + k] << (7 - k) for k in range(8))
                     for j in range(min(n, 8)))
        return ident, data
