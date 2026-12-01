# SPDX-License-Identifier: Apache-2.0
"""
cec.py - HDMI-CEC follower modeli: hatti cozer, kendine gelen bloklara ACK verir,
initiator zamanlamasini denetler.

Hat open-drain ve pull-up'li. Model zamanla ilerler: her ornekte hattin seviyesini alir,
hatti cekip cekmedigini dondurur.

    dev = CecFollower(address=0)
    pull = dev.step(t_ns, line)
    dev.frames      # tamamlanan mesajlar: CecFrame(initiator, destination, data, acks)
    dev.errors      # zamanlama ihlalleri (zaman, aciklama)

Bir mesaj: start biti, sonra bloklar. Her blok 10 bit, MSB once: 8 bit veri, EOM
(1 = son blok), ACK. Ilk blok header: [7:4] initiator, [3:0] destination.
ACK: initiator 1 gonderir. Dogrudan adreslenen follower hatti 1.5 ms'ye kadar dusuk
tutar (ACK = 0). Broadcast'te (destination 15) follower hatti cekmez; 0, reddetmek demektir.

Zamanlama (ms), denetlenen sinirlar:
  start biti : dusuk 3.5..3.9, periyot 4.3..4.7
  veri biti  : dusuk 0.4..0.8 (1) ya da 1.3..1.7 (0), periyot 2.05..2.75
  follower biti dusen kenardan 1.05 ms sonra ornekler; ACK icin 1.5 ms dusuk tutar.
"""

from dataclasses import dataclass, field

MS = 1_000_000.0                 # ns

START_LOW = (3.5 * MS, 3.9 * MS)
START_PERIOD = (4.3 * MS, 4.7 * MS)
BIT1_LOW = (0.4 * MS, 0.8 * MS)
BIT0_LOW = (1.3 * MS, 1.7 * MS)
BIT_PERIOD = (2.05 * MS, 2.75 * MS)
SAMPLE_AT = 1.05 * MS
ACK_LOW = 1.5 * MS
BROADCAST = 0xF


def _inside(t, window):
    return window[0] <= t <= window[1]


@dataclass
class CecFrame:
    initiator: int
    destination: int
    data: list = field(default_factory=list)     # header'dan sonraki byte'lar
    acks: list = field(default_factory=list)     # her blogun ACK biti (hatta orneklenen)


class CecFollower:
    def __init__(self, address, ack=True):
        self.address = address
        self.ack = ack                   # False: hic ACK vermez (cihaz mesgul/yok gibi)
        self.frames = []
        self.errors = []
        self._line = 1
        self._fall = None                # son dusen kenar
        self._after_start = False        # siradaki dusen kenar start bitinden sonraki ilk bit
        self._sample_at = None
        self._pull_until = None
        self._bits = None                # None: start biti beklenir
        self._blocks = []
        self._acks = []

    # ------------------------------------------------------------------
    def step(self, t, line):
        line = 1 if line else 0
        pulling = self._pull_until is not None and t < self._pull_until
        if not pulling:
            self._pull_until = None
        if line != self._line:
            if line == 0 and not pulling:
                self._falling(t)
            elif line == 1 and not pulling:
                self._rising(t)
            self._line = line
        if self._sample_at is not None and t >= self._sample_at:
            self._sample_at = None
            self._got_bit(t, line)
        return self._pull_until is not None and t < self._pull_until

    # ------------------------------------------------------------------
    def _falling(self, t):
        if self._fall is not None and self._bits is not None:
            period = t - self._fall
            window = START_PERIOD if self._after_start else BIT_PERIOD
            if not _inside(period, window):
                self._error(t, f"bit period {period / MS:g} ms outside "
                               f"{window[0] / MS:g}..{window[1] / MS:g} ms")
        self._after_start = False
        self._fall = t
        if self._bits is None:
            return
        self._sample_at = t + SAMPLE_AT
        if len(self._bits) == 9 and self._acks_this_block():
            self._pull_until = t + ACK_LOW       # ACK: hatti 1.5 ms'ye kadar tut

    def _rising(self, t):
        if self._fall is None:
            return
        low = t - self._fall
        if _inside(low, START_LOW):
            self._bits, self._blocks, self._acks = [], [], []
            self._sample_at = None
            self._after_start = True
            return
        if self._bits is None:
            return
        if not (_inside(low, BIT1_LOW) or _inside(low, BIT0_LOW)):
            self._error(t, f"low time {low / MS:g} ms is neither a 1 (0.4..0.8 ms), "
                           f"a 0 (1.3..1.7 ms) nor a start bit (3.5..3.9 ms)")

    def _acks_this_block(self):
        if not self.ack:
            return False
        dest = (self._blocks[0] & 0xF) if self._blocks else (self._byte(self._bits[:8]) & 0xF)
        return dest == self.address and dest != BROADCAST

    @staticmethod
    def _byte(bits):
        value = 0
        for b in bits:
            value = (value << 1) | b
        return value

    def _got_bit(self, t, bit):
        if self._bits is None:
            return
        self._bits.append(bit)
        if len(self._bits) < 10:
            return
        byte, eom, ack = self._byte(self._bits[:8]), self._bits[8], self._bits[9]
        self._bits = []
        self._blocks.append(byte)
        self._acks.append(ack)
        if eom:
            header = self._blocks[0]
            self.frames.append(CecFrame(header >> 4, header & 0xF,
                                        self._blocks[1:], list(self._acks)))
            self._bits = None                    # yeni start biti beklenir

    def _error(self, t, text):
        self.errors.append((t, text))
