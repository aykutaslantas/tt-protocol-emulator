# SPDX-License-Identifier: Apache-2.0
"""
uart.py - UART hatti uretici (8N1, LSB once) ve uart_sniff.haay ciktisinin cozucusu.

Uretici: verilen baslangic zamanlarinda byte'lari gonderen bir hat; her clock'ta seviyeyi
verir. Boslukta hat 1'dir. Zamanlar clock cinsinden, bit suresi kesirli olabilir.

Word bicimi (tools/programs/uart_sniff.haay):
  [31:24] byte; [23:0] ortak cycle sayaci (clock), start bitinden bir tick sonra

Kullanim (framework'ten bagimsiz):
    line = UartLine(bit=64)
    line.send(100, 0x48)                 # 100. clock'ta start biti
    line.send_stream(2000, b"Hi")        # bitisik frame'ler
    line.level(clock)
    line.frames                          # (start zamani, byte) listesi
    decode_sniff(words)                  # (zaman, byte) listesi
"""

CNT_MASK = (1 << 24) - 1


class UartLine:
    def __init__(self, bit, stop_bits=1):
        self.bit = bit
        self.stop_bits = stop_bits
        self.frames = []                  # (start, byte, stop seviyesi)

    def send(self, start, byte, stop=1):
        """start zamaninda bir frame. stop=0: bozuk stop biti (framing error)."""
        self.frames.append((start, byte & 0xFF, stop))
        self.frames.sort()
        return start + (10 + self.stop_bits - 1) * self.bit

    def send_stream(self, start, data):
        """Bitisik frame'ler: her biri oncekinin stop bitinin hemen ardindan."""
        t = start
        for b in data:
            t = self.send(t, b)
        return t

    def level(self, clock):
        for start, byte, stop in self.frames:
            k = int((clock - start) // self.bit)        # frame icindeki bit no
            if 0 <= k < 10:
                if k == 0:
                    return 0
                if k <= 8:
                    return (byte >> (k - 1)) & 1
                return stop
        return 1

    @property
    def good(self):
        """Gecerli frame'ler: (start, byte)."""
        return [(s, b) for s, b, stop in self.frames if stop]


def decode_sniff(words):
    """RX word'leri -> (zaman, byte)."""
    return [(w & CNT_MASK, w >> 24) for w in words]
