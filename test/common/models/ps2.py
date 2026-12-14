# SPDX-License-Identifier: Apache-2.0
"""
ps2.py - PS/2 cihaz modeli (klavye/fare tarafi) ve frame yardimcilari.

ISS testleri (tools/tests/test_ps2.py), RTL core testleri (test/core/test_ps2.py) ve
system testleri (test/test_ps2.py) ayni modeli kullanir. Model zamanla ilerler: her
ornekte iki hattin seviyesini alir, hangisini 0'a cektigini dondurur.

    dev = Ps2Device(send=[0x1C], half=40 * US)
    pull_clk, pull_data = dev.step(t_ns, clk, data)   # clk, data: hattin seviyesi
    dev.errors                                         # kural ihlalleri
    dev.sent, dev.received                             # gonderilen / alinan byte'lar

Hatlar open drain ve pull-up'li: cip de cihaz da sadece 0'a cekebilir. step'e verilen
seviye cihazin kendi cekmesini de icerir (onceki adimin donusu).

Zamanlama (IBM PS/2 Technical Reference; Chapweske, "The PS/2 Mouse/Keyboard Protocol"):
  - CLK'yi her iki yonde cihaz uretir: 10..16.7 kHz, yari periyot 30..50 us
  - frame 11 bit: start (0), 8 veri LSB once, tek parity, stop (1)
  - cihaz -> host: DATA, CLK yuksekken degisir (kenarlardan en az 5 us uzakta); host CLK
    dusukken okur
  - host -> cihaz: host CLK'yi en az 100 us dusuk tutar (inhibit), DATA'yi dusurur, CLK'yi
    birakir (request to send). Cihaz 10 clock uretir ve DATA'yi yukselen kenarda okur
    (8 veri, parity, stop); host DATA'yi sadece CLK dusukken degistirir. Sonra cihaz bir
    clock boyunca DATA'yi dusuk tutar (ACK).
  - cihaz gonderirken host CLK'yi dusururse cihaz frame'i birakir ve sonra bastan gonderir
Model kurallara uymayan her seyi errors'a yazar; testler errors == [] ister.
"""

US = 1000.0                     # ns

ACK, NACK = 0x7FFFFFFF, 0xFFFFFFFF      # ps2_host.haay'in 'tx' sonrasi push ettigi word
INHIBIT_MIN = 100 * US
HOST_DATA_GRACE = 0.1 * US              # yukselen kenardan hemen sonra hat yerlesiyor


def odd_parity(byte):
    return 1 ^ (bin(byte).count("1") & 1)


def frame_bits(byte):
    """11 bit: start, veri LSB once, tek parity, stop."""
    return [0] + [(byte >> i) & 1 for i in range(8)] + [odd_parity(byte), 1]


def decode_frame(word):
    """ps2_host.haay RX word'u -> (byte, hatalar). [21] start, [29:22] veri, [30] parity,
    [31] stop."""
    start, byte = (word >> 21) & 1, (word >> 22) & 0xFF
    par, stop = (word >> 30) & 1, word >> 31
    errors = []
    if start != 0:
        errors.append("start")
    if stop != 1:
        errors.append("stop")
    if par != odd_parity(byte):
        errors.append("parity")
    return byte, errors


def is_ack_word(word):
    """ACK/NACK word'unde bit 0 hep 1; frame word'lerinde [20:0] = 0."""
    return word & 1 == 1


def tx_word(byte):
    """Host -> cihaz TX word'u: start'tan sonraki 10 bit (veri, parity, stop), her biri ters
    (1 = DATA'yi cek), gonderim sirasiyla [31:22]'de (OUT MSB once)."""
    w = 0
    for i, b in enumerate(frame_bits(byte)[1:]):
        w |= (1 - b) << (31 - i)
    return w


class Ps2Device:
    """PS/2 cihazi. send: gonderilecek byte'lar. half: CLK yari periyodu (ns).
    answer: alinan her komuta gonderilecek cevap (0xFA) ya da None. ack: host -> cihaz
    frame'inde ACK verilsin mi. bad_parity: bu byte'lar yanlis parity ile gonderilir.
    data_delay: cihaz -> host yonunde DATA, yukselen kenardan bu kadar sonra degisir
    (varsayilan yari periyodun ortasi; spec'in en kotu durumu 5 us). start: ilk frame'in
    en erken zamani."""

    def __init__(self, send=(), half=40 * US, answer=0xFA, ack=True, start=50 * US,
                 bad_parity=(), data_delay=None):
        self.queue = list(send)
        self.half = half
        self.data_delay = half / 2 if data_delay is None else data_delay
        self.bad_parity = set(bad_parity)
        self.answer, self.ack = answer, ack
        self.sent, self.received, self.errors = [], [], []
        self.pull_clk = self.pull_data = False
        self.state = "idle"             # idle, tx (cihaz gonderiyor), inhibit, rx, ack
        self.next_t = start             # bir sonraki olayin zamani
        self.inhibit_from = None
        self.aborted = 0
        self.k = 0
        self.cur = None
        self.rx_bits = []
        self.rise_t = 0.0
        self.last_data = 1

    def step(self, t, clk, data):
        host_clk = clk == 0 and not self.pull_clk          # CLK'yi host cekiyor
        host_data = data == 0 and not self.pull_data
        if self.state in ("idle", "tx") and host_clk:
            if self.state == "tx":                         # gonderim kesildi: sonra tekrar
                self.queue.insert(0, self.cur)
                self.aborted += 1
            self.state, self.inhibit_from = "inhibit", t
            self.pull_clk = self.pull_data = False
        if self.state == "inhibit":
            if clk == 1:                                   # host CLK'yi birakti
                held = t - self.inhibit_from
                if host_data:                              # request to send
                    if held < INHIBIT_MIN:
                        self.errors.append(f"inhibit {held / US:.1f} us < 100 us")
                    self.state, self.k, self.next_t = "rx", 0, t + self.half
                    self.rx_bits = []
                else:
                    self.state, self.next_t = "idle", t + 50 * US
        elif self.state == "idle" and self.queue and t >= self.next_t:
            self.cur = self.queue.pop(0)
            self.bits, self.k = frame_bits(self.cur), 0
            if self.cur in self.bad_parity:
                self.bits[9] ^= 1
            self.state, self.phase, self.next_t = "tx", "data", t
        elif self.state == "tx" and t >= self.next_t:
            self._tx_step(t)
        elif self.state in ("rx", "ack") and t >= self.next_t:
            self._rx_step(t, data)
        elif self.state == "rx" and not self.pull_clk and self.k > 0:
            # CLK yuksekken host DATA'yi degistirmemeli (sadece CLK dusukken)
            if data != self.last_data and t > self.rise_t + HOST_DATA_GRACE:
                self.errors.append(f"host changed DATA while CLK was high (bit {self.k})")
                self.last_data = data
        return self.pull_clk, self.pull_data

    def _tx_step(self, t):
        h = self.half
        if self.phase == "data":                           # CLK yuksek: DATA degisir
            self.pull_data = self.bits[self.k] == 0
            self.phase, self.next_t = "fall", t + h - self.data_delay
        elif self.phase == "fall":
            self.pull_clk = True
            self.phase, self.next_t = "rise", t + h
        else:                                              # rise
            self.pull_clk = False
            self.k += 1
            if self.k == 11:
                self.pull_data = False
                self.sent.append(self.cur)
                self.state, self.next_t = "idle", t + 2 * h
            else:
                self.phase, self.next_t = "data", t + self.data_delay

    def _rx_step(self, t, data):
        h = self.half
        if self.state == "ack":
            if self.pull_clk:                              # ACK clock'unun sonu
                self.pull_clk = self.pull_data = False
                self.state, self.next_t = "idle", t + 2 * h
                if self.answer is not None and self.received:
                    self.queue.append(self.answer)
            else:
                self.pull_clk = True
                self.next_t = t + h
            return
        if not self.pull_clk:                              # dusen kenar
            self.pull_clk = True
            self.next_t = t + h
        else:                                              # yukselen kenar: oku
            self.pull_clk = False
            self.rise_t = t
            self.last_data = data
            self.rx_bits.append(data)
            self.k += 1
            self.next_t = t + h
            if self.k == 10:                               # 8 veri, parity, stop
                bits = self.rx_bits
                byte = sum(b << i for i, b in enumerate(bits[:8]))
                if bits[8] != odd_parity(byte):
                    self.errors.append(f"parity {byte:#04x}")
                if bits[9] != 1:
                    self.errors.append("stop bit 0")
                self.received.append(byte)
                self.state = "ack"
                self.pull_data = self.ack
                self.next_t = t + h / 2
