# SPDX-License-Identifier: Apache-2.0
"""
ps2_host.haay, ISS uzerinde (cip seviyesi gecikmelerle), PS/2 cihaz modeline karsi.

Cihaz modeli (Ps2Device) PS/2'nin elektriksel arayuzunu taklit eder: CLK'yi cihaz uretir,
iki hat da open drain. Zamanlama kurallari (IBM PS/2 Technical Reference; Chapweske,
"The PS/2 Mouse/Keyboard Protocol"):
  - CLK 10..16.7 kHz: yari periyot 30..50 us
  - cihaz -> host: DATA, CLK yuksekken degisir; kenarlardan en az 5 us uzakta
  - host -> cihaz: host CLK'yi en az 100 us dusuk tutar (inhibit), DATA'yi dusurur, CLK'yi
    birakir (request to send). Cihaz 10 clock uretir, DATA'yi yukselen kenarda okur
    (8 veri, parity, stop); host DATA'yi sadece CLK dusukken degistirir. Sonra cihaz bir
    clock boyunca DATA'yi dusuk tutar (ACK).
  - host CLK'yi cihaz gonderirken dusurirse (inhibit), cihaz frame'i birakir ve hat
    serbest kalinca bastan gonderir.
Model kurallara uymayan her seyi errors'a yazar; testler errors == [] ister.
"""

import pathlib
import sys

import pytest

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from test_iss_programs import Board, RxDrain, TxFeeder, clkdiv, pinctrl   # noqa: E402

DATA, CLK = 8, 9                # uio[0], uio[1]
US = 40                         # 40 MHz: 1 us = 40 clock
PINS = dict(in_base=DATA, set_base=DATA, set_count=2, out_base=DATA, out_count=1,
            out_shiftdir=1, in_shiftdir=0)
ACK, NACK = 0x7FFFFFFF, 0xFFFFFFFF


def odd_parity(byte):
    return 1 ^ (bin(byte).count("1") & 1)


def frame_bits(byte):
    """11 bit: start, veri LSB once, tek parity, stop."""
    return [0] + [(byte >> i) & 1 for i in range(8)] + [odd_parity(byte), 1]


def decode_frame(word):
    """RX word -> (byte, hatalar). [21] start, [29:22] veri, [30] parity, [31] stop."""
    start, byte, par, stop = (word >> 21) & 1, (word >> 22) & 0xFF, (word >> 30) & 1, word >> 31
    errors = []
    if start != 0:
        errors.append("start")
    if stop != 1:
        errors.append("stop")
    if par != odd_parity(byte):
        errors.append("parity")
    return byte, errors


def tx_word(byte):
    """Host -> cihaz: start'tan sonraki 10 bit (veri, parity, stop), ters, [31:22]."""
    bits = frame_bits(byte)[1:]
    w = 0
    for i, b in enumerate(bits):
        w |= (1 - b) << (31 - i)
    return w


class Ps2Device:
    """PS/2 cihazi (klavye gibi). send: gonderilecek byte'lar; received: host'tan gelenler.
    half: CLK yari periyodu (clock). answer: alinan her komuta gonderilecek cevap (0xFA)
    ya da None. ack: host -> cihaz frame'inde ACK verilsin mi."""

    def __init__(self, send=(), half=40 * US, answer=0xFA, ack=True, start=50 * US,
                 bad_parity=(), data_delay=None):
        self.queue = list(send)
        # cihaz -> host: DATA, yukselen kenardan data_delay clock sonra degisir. Spec'in
        # en kotu durumu 5 us (kenardan en az 5 us uzak); varsayilan yari periyodun ortasi.
        self.data_delay = half // 2 if data_delay is None else data_delay
        self.bad_parity = set(bad_parity)     # bu byte'lar yanlis parity ile gonderilir
        self.half = half
        self.answer, self.ack = answer, ack
        self.sent, self.received, self.errors = [], [], []
        self.pull_clk = self.pull_data = False
        self.t = 0
        self.state = "idle"
        self.next_t = start             # bir sonraki olay zamani
        self.inhibit_from = None
        self.aborted = 0

    # --- hat ---
    def _apply(self, board):
        pl = board.pull_low & ~((1 << DATA) | (1 << CLK))
        if self.pull_data:
            pl |= 1 << DATA
        if self.pull_clk:
            pl |= 1 << CLK
        board.pull_low = pl

    def _host_pulls_clk(self, board):
        return board.line(CLK) == 0 and not self.pull_clk

    def _host_pulls_data(self, board):
        return board.line(DATA) == 0 and not self.pull_data

    # --- durum makinesi, her clock ---
    def clock(self, board):
        self.t += 1
        t = self.t
        if self.state in ("idle", "tx") and self._host_pulls_clk(board):
            if self.state == "tx":                      # gonderim kesildi: sonra tekrar
                self.queue.insert(0, self.cur)
                self.aborted += 1
            self.state, self.inhibit_from = "inhibit", t
            self.pull_clk = self.pull_data = False
        if self.state == "inhibit":
            if board.line(CLK) == 1:                    # host CLK'yi birakti
                held = (t - self.inhibit_from) / US
                if self._host_pulls_data(board):        # request to send
                    if held < 100:
                        self.errors.append(f"inhibit {held:.1f} us < 100 us")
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
            self._rx_step(board, t)
        elif self.state == "rx" and not self.pull_clk and self.k > 0:
            # CLK yuksekken host DATA'yi degistirmemeli (sadece CLK dusukken)
            if board.line(DATA) != self.last_data and t > self.rise_t + 2:
                self.errors.append(f"host DATA'yi CLK yuksekken degistirdi (bit {self.k})")
        self._apply(board)

    def _tx_step(self, t):
        h = self.half
        if self.phase == "data":                        # CLK yuksek: DATA degisir
            self.pull_data = self.bits[self.k] == 0
            self.phase, self.next_t = "fall", t + h - self.data_delay
        elif self.phase == "fall":
            self.pull_clk = True
            self.phase, self.next_t = "rise", t + h
        else:                                           # rise
            self.pull_clk = False
            self.k += 1
            if self.k == 11:
                self.pull_data = False
                self.sent.append(self.cur)
                self.state, self.next_t = "idle", t + 2 * h
            else:
                self.phase, self.next_t = "data", t + self.data_delay

    def _rx_step(self, board, t):
        h = self.half
        if self.state == "ack":
            if self.pull_clk:                           # ACK clock'unun sonu
                self.pull_clk = self.pull_data = False
                self.state, self.next_t = "idle", t + 2 * h
                if self.answer is not None and self.received:
                    self.queue.append(self.answer)
            else:
                self.pull_clk = True
                self.next_t = t + h
            return
        if not self.pull_clk:                           # dusen kenar
            self.pull_clk = True
            self.next_t = t + h
        else:                                           # yukselen kenar: oku
            self.pull_clk = False
            self.rise_t = t
            bit = board.line(DATA)
            self.last_data = bit
            self.rx_bits.append(bit)
            self.k += 1
            self.next_t = t + h
            if self.k == 10:                            # 8 veri, parity, stop
                bits = self.rx_bits
                byte = sum(b << i for i, b in enumerate(bits[:8]))
                if bits[8] != odd_parity(byte):
                    self.errors.append(f"parity {byte:#04x}")
                if bits[9] != 1:
                    self.errors.append("stop biti 0")
                self.received.append(byte)
                self.state = "ack"
                self.pull_data = self.ack
                self.next_t = t + h // 2


def run(device, words=(), clk=clkdiv(40), start_label=None, until=None, limit=2_000_000):
    b = Board("ps2_host.haay", clk, dict(PINS), start_label=start_label)
    drain = RxDrain()
    b.devices += [TxFeeder(list(words)), device, drain]
    b.run_until(until(b, device, drain), limit=limit)
    return b, drain.words


# ----------------------------------------------------------------------
# cihaz -> host
# ----------------------------------------------------------------------
KEYS = [0x1C, 0xF0, 0x1C, 0x5A, 0x00, 0xFF, 0x80, 0x7F]


@pytest.mark.parametrize("div", [40, 400])                    # tick 1 us, 10 us
@pytest.mark.parametrize("data_delay_us", [None, 5])          # yari periyot ortasi, en kotu
@pytest.mark.parametrize("half_us", [30, 40, 50])            # 16.7, 12.5, 10 kHz
def test_receive_frames(half_us, data_delay_us, div):
    """Spec'in uclarinda: en hizli ve en yavas clock, DATA kenardan sadece 5 us sonra
    degisiyor. Tick 10 us'de program DATA'yi dusen kenardan en gec 10 us sonra okur, yine
    CLK dusukken (en az 30 us)."""
    dd = None if data_delay_us is None else data_delay_us * US
    dev = Ps2Device(send=KEYS, half=half_us * US, data_delay=dd)
    _, words = run(dev, clk=clkdiv(div),
                   until=lambda b, d, r: lambda: len(r.words) == len(KEYS))
    frames = [decode_frame(w) for w in words]
    assert [e for _, e in frames] == [[]] * len(KEYS)
    assert [byte for byte, _ in frames] == KEYS
    assert dev.errors == []


def test_parity_error_is_visible():
    """Cihaz yanlis parity gonderirse host word'de gorur (program kontrol etmez, host eder)."""
    dev = Ps2Device(send=[0x3C, 0x3D], bad_parity={0x3C})
    _, words = run(dev, until=lambda b, d, r: lambda: len(r.words) == 2)
    assert [decode_frame(w) for w in words] == [(0x3C, ["parity"]), (0x3D, [])]


def test_rx_overflow_is_visible():
    """Host okumazsa 4 frame'den sonrakiler duser ve RX overflow biti kalkar."""
    dev = Ps2Device(send=KEYS[:6], half=30 * US)
    b = Board("ps2_host.haay", clkdiv(40), dict(PINS))
    b.devices += [dev]
    b.run_until(lambda: len(dev.sent) == 6, limit=2_000_000)
    assert b.sm.state.rx_overflow


# ----------------------------------------------------------------------
# host -> cihaz
# ----------------------------------------------------------------------
@pytest.mark.parametrize("byte", [0xFF, 0xED, 0x00, 0xF4])   # reset, LED, 0, enable
def test_send_command_and_get_answer(byte):
    """tx'ten basla: inhibit, request to send, 10 bit, ACK; sonra rx'e gec ve cihazin
    cevabini (0xFA) al."""
    dev = Ps2Device()
    b, words = run(dev, [tx_word(byte)], start_label="tx",
                   until=lambda b, d, r: lambda: len(r.words) == 2)
    assert dev.received == [byte]
    assert dev.errors == []
    assert words[0] == ACK
    assert decode_frame(words[1]) == (0xFA, [])
    assert b.line(CLK) == 1 and b.line(DATA) == 1                # hatlar serbest


def test_send_without_ack():
    dev = Ps2Device(ack=False, answer=None)
    _, words = run(dev, [tx_word(0xED)], start_label="tx",
                   until=lambda b, d, r: lambda: len(r.words) == 1)
    assert words == [NACK]


def test_inhibit_is_at_least_100us():
    """Model inhibit suresini olcer: 100 us'den kisaysa hata yazar (126 tick = 126 us)."""
    dev = Ps2Device()
    run(dev, [tx_word(0xF4)], start_label="tx",
        until=lambda b, d, r: lambda: len(r.words) == 1)
    assert dev.errors == []


def test_send_interrupts_device_and_device_resends():
    """Cihaz bir frame gonderirken host komut gonderir: cihaz frame'i birakir, komutu alir,
    cevabini ve kesilen byte'i sonra gonderir. Host, SM'i durdurup tx'ten baslatir."""
    dev = Ps2Device(send=[0x1C], half=40 * US)
    b = Board("ps2_host.haay", clkdiv(40), dict(PINS))
    drain = RxDrain()
    b.devices += [dev, drain]
    b.run_until(lambda: dev.state == "tx" and dev.k == 4, limit=500_000)   # frame ortasi
    # host: SM'i durdur, start_addr = tx, yeniden baslat, komutu yaz
    b.sm.enable(False)
    pins = dict(PINS, start_addr=b.labels["tx"])
    b.sm.set_pinctrl(pinctrl(**pins))
    for _ in range(10):                 # ayri SPI frame'leri: SM kapaliyken pc <- start_addr
        b.step()
    b.sm.enable()
    feeder = TxFeeder([tx_word(0xED)])
    b.devices.insert(0, feeder)
    b.run_until(lambda: len(drain.words) == 3, limit=2_000_000)
    assert dev.aborted == 1
    assert dev.received == [0xED]
    assert drain.words[0] == ACK
    assert [decode_frame(w) for w in drain.words[1:]] == [(0xFA, []), (0x1C, [])] or \
        [decode_frame(w) for w in drain.words[1:]] == [(0x1C, []), (0xFA, [])]
    assert dev.errors == []


def test_program_size():
    import asm
    p = asm.assemble_file(HERE.parent / "programs" / "ps2_host.haay")
    assert len(p.words) == 23
    assert p.labels["rx"] == 0
