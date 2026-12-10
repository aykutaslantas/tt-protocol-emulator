# SPDX-License-Identifier: Apache-2.0
"""
pulse.py - darbe kaynagi ve pulse_capture.haay ciktisinin cozucusu.

Kaynak: verilen yuksek/dusuk surelerden (clock) bir giris dalgasi uretir; her clock'ta
hattin seviyesini verir. Cozucu: programin RX word'lerini kenarlara ve surelere cevirir.

Word bicimi (tools/programs/pulse_capture.haay):
  [31:24] 0x00 yukselen, 0x01 dusen kenar; [23:0] ortak cycle sayaci (clock)

Kullanim (framework'ten bagimsiz):
    src = PulseSource([(high, low), ...], start=100)
    src.level(clock)             # o clock'taki giris seviyesi
    src.edges                    # (clock, 1|0) listesi: gercek kenarlar
    edges = decode(words)        # (1|0, time) listesi, word sirasiyla
    widths(edges)                # ardisik kenar farklari: [(level, sure), ...], mod 2^24
"""

CNT_BITS = 24
CNT_MASK = (1 << CNT_BITS) - 1
RISE, FALL = 0x00, 0x01


class PulseSource:
    """start'a kadar dusuk; sonra her (high, low) cifti icin high clock yuksek, low clock
    dusuk. Son ciftten sonra dusuk kalir."""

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
    """RX word'leri -> (seviye, zaman). Bilinmeyen isaret ValueError verir."""
    out = []
    for w in words:
        mark, t = w >> CNT_BITS, w & CNT_MASK
        if mark not in (RISE, FALL):
            raise ValueError(f"gecersiz kenar isareti: {w:#010x}")
        out.append((1 if mark == RISE else 0, t))
    return out


def widths(edges):
    """Ardisik kenarlar arasi sureler. (1, h): yukselenden dusene yuksek sure; (0, l): dusenden
    yukselene dusuk sure. Sayac 2^24'te sardigi icin fark mod 2^24 alinir. Kenarlar
    sirayla gelmiyorsa (kayip word) ValueError."""
    out = []
    for (lvl, t0), (nxt, t1) in zip(edges, edges[1:]):
        if nxt == lvl:
            raise ValueError(f"ardisik ayni kenar ({lvl}): bir word kaybolmus")
        out.append((lvl, (t1 - t0) & CNT_MASK))
    return out
