# SPDX-License-Identifier: Apache-2.0
"""
can.py - CAN 2.0A (11 bit ID) frame uretici ve cozucu model; framework'ten bagimsiz.

Host tarafi: build_frame(id, data) bit dizisini (SOF..IFS, stuffing ve CRC-15 dahil) uretir,
words(bits) can_tx.haay'nin host word'lerine boler.
Model tarafi: CanBus.step(t_ns, level) hat seviyesini izler; decode() frame'i cozer ve
stuffing, CRC, sabit formlu bitler, bit suresi (kenarlar bit sinirinda) ve EOF'u denetler.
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
    """Stuffing ve CRC oncesi: SOF, ID, RTR, IDE, r0, DLC, veri."""
    assert 0 <= ident < 0x800 and len(data) <= 8
    bits = [0] + [(ident >> i) & 1 for i in range(10, -1, -1)] + [0, 0, 0]
    bits += [(len(data) >> i) & 1 for i in range(3, -1, -1)]
    for byte in data:
        bits += [(byte >> i) & 1 for i in range(7, -1, -1)]
    return bits


def build_frame(ident, data, ack=1):
    """Hat uzerindeki tam bit dizisi: stuffed(SOF..CRC), CRC delimiter, ACK slot, ACK
    delimiter, EOF (7), intermission (3)."""
    raw = frame_bits(ident, data)
    raw += [(crc15(raw) >> i) & 1 for i in range(14, -1, -1)]
    return stuff(raw) + [1, ack, 1] + [1] * 7 + [1] * 3


def words(bits):
    """Bit dizisini can_tx.haay word'lerine boler (her word 2..27 bit)."""
    out, i = [], 0
    while i < len(bits):
        n = min(27, len(bits) - i)
        if len(bits) - i - n == 1:                 # son word 1 bit kalmasin
            n -= 1
        chunk = bits[i:i + n]
        out.append((n - 2) | (sum(b << k for k, b in enumerate(chunk)) << 5))
        i += n
    return out


class CanBus:
    def __init__(self, bit_ns=2000.0, tol_ns=26.0):
        self.bit_ns, self.tol = bit_ns, tol_ns
        self.edges = [(0.0, 1)]                    # (zaman, yeni seviye); bos hat 1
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
        """(ident, data) ya da None; ihlaller errors'a."""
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
        while True:                                # stuffing'i kaldir, 15 CRC bitine kadar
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
        if run == 5:                               # son CRC bitinden sonraki stuff biti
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
