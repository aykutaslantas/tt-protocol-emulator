# SPDX-License-Identifier: Apache-2.0
"""SPI slave modeli (mode 0): kucuk bir "SPI flash".

  0x02 adr data...  yaz
  0x03 adr ...      oku (adres her byte'ta artar)

step(cs, sck, mosi) her clock cycle'inda hattin o anki degeriyle cagrilir; MISO biti
self.miso'dadir. Her CS penceresinde gelen MOSI byte'lari transactions'a kaydedilir.
Core testi (test/core/test_spi.py) ve sistem testi (test/test.py) ayni modeli kullanir.
"""


class SPISlave:
    def __init__(self):
        self.mem = bytearray(256)
        self.transactions = []          # her CS penceresinde gelen MOSI byte'lari
        self.miso = 0
        self.prev_cs, self.prev_sck = 1, 0
        self.cur = []
        self.nbit, self.shift, self.tx = 0, 0, 0
        self.state, self.cmd, self.ptr = "cmd", 0, 0

    def _handle(self, b):
        """Bir byte geldi: bir sonraki gonderilecek byte'i (tx) hazirla."""
        if self.state == "cmd":
            self.cmd, self.state, self.tx = b, "addr", 0
        elif self.state == "addr":
            self.ptr, self.state = b, "data"
            self.tx = self.mem[self.ptr] if self.cmd == 0x03 else 0
        else:
            if self.cmd == 0x02:
                self.mem[self.ptr] = b
                self.tx = 0
            self.ptr = (self.ptr + 1) & 0xFF
            if self.cmd == 0x03:
                self.tx = self.mem[self.ptr]

    def step(self, cs, sck, mosi):
        if self.prev_cs and not cs:                      # CS dustu: yeni islem
            self.cur, self.nbit, self.shift = [], 0, 0
            self.state, self.tx = "cmd", 0
            self.miso = 0
        elif not self.prev_cs and cs:                    # CS kalkti: islem bitti
            self.transactions.append(self.cur)
        elif not cs:
            if sck and not self.prev_sck:                # yukselen kenar: MOSI'yi oku
                self.shift = ((self.shift << 1) | mosi) & 0xFF
                self.nbit += 1
                if self.nbit == 8:
                    self.cur.append(self.shift)
                    self._handle(self.shift)
                    self.nbit, self.shift = 0, 0
            elif not sck and self.prev_sck:              # dusen kenar: sonraki MISO biti
                self.miso = (self.tx >> (7 - self.nbit)) & 1
        self.prev_cs, self.prev_sck = cs, sck
