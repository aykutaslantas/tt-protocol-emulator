# SPDX-License-Identifier: Apache-2.0
"""
Ornek programlarin ISS uzerinde testi (pytest): python -m pytest tools/tests

tools/programs/*.haay assembler ile derlenir ve ISS'te (cip seviyesi: input_latency=2,
output_latency=1) calistirilir. Karsi taraf (UART alicisi/vericisi, SPI slave, I2C target)
burada, her programin basindaki aciklamaya gore yazildi; RTL ya da protoemu.py kullanilmaz.

Pin modeli (isa.md 8.1):
  0-3, 7  : giris pad'i disaridan surulur (ext); 0-6 cikis pad'i SM'den.
  8-15    : cift yonlu; SM surmuyorsa harici pull-up hatti 1 yapar, bir cihaz
            open-drain olarak 0'a cekebilir.
"""

import pathlib
import sys

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools"))

import asm                       # noqa: E402
from i2c_timing import I2cTiming  # noqa: E402
from iss import Sm               # noqa: E402

PROGRAMS = ROOT / "tools" / "programs"
UIO = 0xFF00


def pinctrl(out_base=0, out_count=0, set_base=0, set_count=0, out_shiftdir=0,
            start_addr=0, in_base=0, jmp_pin=0, in_shiftdir=0):
    return (out_base | (out_count << 4) | (set_base << 9) | (set_count << 13)
            | (out_shiftdir << 16) | (start_addr << 17) | (in_base << 23)
            | (jmp_pin << 27) | (in_shiftdir << 31))


def clkdiv(integer, frac=0):
    return (integer << 16) | (frac << 8)


class Board:
    """Bir SM + pad'ler + karsi taraftaki cihazlar, clock clock."""

    def __init__(self, program, clk, pinctrl_fields, start_label=None, ext=0, side_base=0,
                 release_on_disable=False):
        prog = asm.assemble_file(PROGRAMS / program)
        self.labels = prog.labels
        if start_label:
            pinctrl_fields["start_addr"] = prog.labels[start_label]
        self.sm = Sm(input_latency=2, output_latency=1)
        self.sm.imem_write(0, prog.words)
        self.sm.set_clkdiv(clk)
        self.sm.set_pinctrl(pinctrl(**pinctrl_fields))
        # .wrap_target / .wrap / .side_set (yoksa 0); side_base pin yerlesimi
        self.sm.set_execctrl(prog.execctrl_for(side_base, release_on_disable))
        self.ext = ext            # giris pad'lerine disaridan surulen degerler (0-3, 7)
        self.pull_low = 0         # uio hatlarini 0'a ceken cihazlar
        self.devices = []
        self.cycle = 0
        # Gercek cipte SM, host konfigurasyonu yazdiktan cok sonra acilir: o sirada
        # giris senkronizer'i hattin gercek degerini almis olur (isa.md 3.7).
        for _ in range(4):
            self.sm.step(self.inputs())
        self.sm.enable()

    def line(self, pin):
        """Bir pinin disaridan gorulen degeri."""
        st = self.sm
        if pin >= 8:
            driven = (st.pad_oe >> pin) & 1
            value = (st.pad_out >> pin) & 1 if driven else 1     # pull-up
            return value & (0 if (self.pull_low >> pin) & 1 else 1)
        return (st.pad_out >> pin) & 1

    def inputs(self):
        uio = sum(self.line(p) << p for p in range(8, 16))
        return (self.ext & 0x8F) | uio

    def step(self):
        self.sm.step(self.inputs())
        self.cycle += 1
        for dev in self.devices:
            dev.clock(self)

    def run_until(self, done, limit=200_000):
        for _ in range(limit):
            self.step()
            if done():
                return
        raise AssertionError("zaman asimi")


# ======================================================================
# UART TX (uart_tx.haay): 8N1, LSB once, bit basina 8 tick
# ======================================================================
class LineRecorder:
    def __init__(self, pin):
        self.pin, self.samples = pin, []

    def clock(self, board):
        self.samples.append(board.line(self.pin))


class TxFeeder:
    """Host: kelimeleri TX FIFO'ya, FIFO dolu degilken birer birer."""

    def __init__(self, words):
        self.words = list(words)

    def clock(self, board):
        if self.words and board.sm.state.tx_level < 4:
            board.sm.tx_push(self.words.pop(0))


def uart_decode(samples, bit):
    """Ideal ornekleme: dusen kenardan sonra (k + 1.5) bit'te; stop biti 1 olmali."""
    out, t = [], 0
    while True:
        try:
            t = next(i for i in range(t, len(samples) - 1)
                     if samples[i] == 1 and samples[i + 1] == 0) + 1
        except StopIteration:
            return out
        if t + 10 * bit > len(samples):
            return out
        val = sum(samples[int(t + (k + 1.5) * bit)] << k for k in range(8))
        assert samples[int(t + 9.5 * bit)] == 1, "stop biti 0"
        out.append(val)
        t = int(t + 9.5 * bit)


UART_TX_PROGRAMS = ["uart_tx.haay", "uart_tx_wrap.haay"]
UART_RX_PROGRAMS = ["uart_rx.haay", "uart_rx_wrap.haay"]


def run_uart_tx(data, clk, program="uart_tx.haay"):
    b = Board(program, clk, dict(out_base=2, out_count=1, set_base=2, set_count=1),
              start_label="entry")
    rec = LineRecorder(2)
    b.devices += [TxFeeder(data), rec]
    b.run_until(lambda: not b.devices[0].words and b.sm.state.tx_level == 0)
    for _ in range(int(12 * 8 * ((clk >> 16) + 1))):
        b.step()
    return rec.samples


@pytest.mark.parametrize("program", UART_TX_PROGRAMS)
def test_uart_tx_bytes(program):
    data = [0x48, 0x69, 0x00, 0xFF, 0x55, 0xA3]
    samples = run_uart_tx(data, clkdiv(1), program)
    assert uart_decode(samples, 8) == data


@pytest.mark.parametrize("program", UART_TX_PROGRAMS)
def test_uart_tx_exact_waveform(program):
    """uart_tx.haay: start 8 tick, her data biti 8 tick, stop en az 9 tick; bosta hat 1."""
    samples = run_uart_tx([0x4B], clkdiv(1), program)
    idle = samples.index(1)                              # program hatti surmeye basladi
    assert not any(samples[:idle])                       # oncesi: surulmeyen uo_out pini 0 (isa.md 8.1)
    t = samples.index(0, idle)
    assert all(samples[idle:t])                          # bosta 1
    bits = [0] + [(0x4B >> k) & 1 for k in range(8)]
    expected = [b for b in bits for _ in range(8)]
    assert samples[t:t + 72] == expected
    assert all(samples[t + 72:])                         # stop ve sonrasi 1


def frame_starts(samples, bit):
    """Start bitlerinin basladigi ornekler (uart_decode ile ayni tarama)."""
    out, t = [], 0
    while True:
        try:
            t = next(i for i in range(t, len(samples) - 1)
                     if samples[i] == 1 and samples[i + 1] == 0) + 1
        except StopIteration:
            return out
        out.append(t)
        t = int(t + 9.5 * bit)


def test_uart_tx_wrap_saves_one_tick_per_byte():
    """uart_tx_wrap.haay: kapanistaki 'jmp loop' yok (isa.md 3.8). Arka arkaya byte'larda
    iki frame arasi yuksek seviye stop + jmp + pull = 10 tick yerine stop + pull = 9 tick:
    frame periyodu 82 yerine 81 tick, veri ayni."""
    data = [0x48, 0x69, 0x00]
    v1 = run_uart_tx(data, clkdiv(1), "uart_tx.haay")
    v2 = run_uart_tx(data, clkdiv(1), "uart_tx_wrap.haay")
    period = lambda s: {b - a for a, b in zip(frame_starts(s, 8), frame_starts(s, 8)[1:])}  # noqa: E731
    assert period(v1) == {82}
    assert period(v2) == {81}
    assert uart_decode(v2, 8) == data


def test_uart_tx_115200_fractional():
    """uart_tx.haay: 115200 baud @ 40 MHz -> CLKDIV 43 + 103/256 (8 tick/bit)."""
    data = [0x55, 0xC3]
    samples = run_uart_tx(data, clkdiv(43, 103))
    assert uart_decode(samples, 40e6 / 115200) == data


# ======================================================================
# UART RX (uart_rx.haay): 8N1, 16 tick/bit, byte = word >> 24
# ======================================================================
class UartSource:
    """Hatta byte'lari bit periyodu `bit` clock ile arka arkaya surer; once `idle` clock bosta."""

    def __init__(self, pin, frames, bit, idle=50, gap_bits=0):
        self.pin, self.wave = pin, []
        t = 0.0
        levels = [(1, idle)]
        for f in frames:
            bits = [0] + [(f["byte"] >> k) & 1 for k in range(8)] + [f.get("stop", 1)]
            levels += [(v, bit) for v in bits] + [(1, gap_bits * bit)]
        for v, dur in levels:
            n = round(t + dur) - round(t)
            self.wave += [v] * n
            t += dur
        self.wave += [1] * 400

    def clock(self, board):
        c = min(board.cycle, len(self.wave) - 1)
        board.ext = (board.ext & ~(1 << self.pin)) | (self.wave[c] << self.pin)


class RxDrain:
    def __init__(self):
        self.words = []

    def clock(self, board):
        w = board.sm.rx_pop()
        if w is not None:
            self.words.append(w)


def run_uart_rx(frames, bit, program="uart_rx.haay"):
    b = Board(program, clkdiv(1), dict(in_base=3, jmp_pin=3), ext=1 << 3)
    src, drain = UartSource(3, frames, bit), RxDrain()
    b.devices += [src, drain]
    for _ in range(len(src.wave)):
        b.step()
    return [w >> 24 for w in drain.words]


DATA = [0x00, 0xFF, 0x55, 0xAA, 0x4B, 0x80, 0x01, 0xC3]


@pytest.mark.parametrize("program", UART_RX_PROGRAMS)
@pytest.mark.parametrize("bit", [16, 16 * 0.955, 16 * 1.035])
def test_uart_rx_back_to_back(bit, program):
    """uart_rx.haay / isa.md 10: bosluksuz arka arkaya frame'ler, nominal ve -4.5% / +3.5%.
    uart_rx_wrap.haay ayni toleransla (isa.md 10.5: zamanlama degismez)."""
    assert run_uart_rx([{"byte": d} for d in DATA], bit, program) == DATA


@pytest.mark.parametrize("program", UART_RX_PROGRAMS)
def test_uart_rx_framing_error_dropped(program):
    """uart_rx.haay: stop biti 0 ise byte atilir, program hat bosa donunce devam eder."""
    frames = [{"byte": 0x12}, {"byte": 0x00, "stop": 0}, {"byte": 0x34}]
    b = Board(program, clkdiv(1), dict(in_base=3, jmp_pin=3), ext=1 << 3)
    src = UartSource(3, frames[:2], 16)
    src2 = UartSource(3, frames[2:], 16, idle=0)
    src.wave = src.wave[:-400] + [1] * 40 + src2.wave
    drain = RxDrain()
    b.devices += [src, drain]
    for _ in range(len(src.wave)):
        b.step()
    assert [w >> 24 for w in drain.words] == [0x12, 0x34]


# ======================================================================
# SPI master (spi_master.haay): mode 0, MSB once, 6 tick/bit
# ======================================================================
MOSI, MISO, SCK, CS = 0, 3, 8, 9


class SpiTarget:
    """Mode 0 slave: CS dusunce ilk biti surer, SCK yukselince MOSI'yi okur,
    SCK dusunce sonraki biti surer. Her byte'ta replies'tan bir byte gonderir.
    tco: MISO, kenari gordukten kac clock sonra degisir (cikis gecikmesi)."""

    def __init__(self, replies, tco=0):
        self.replies = list(replies)
        self.tco = tco
        self.pending = []           # (kalan clock, MISO biti)
        self.received, self.frames = [], []
        self.prev_sck = self.prev_cs = 1
        self.shift_in = self.nbits = 0
        self.out = 0
        self.preloaded = False    # son byte'tan sonra yuklenen cevap, sonraki pencereye kalir
        self.sck_high_runs, self.sck_low_runs = [], []
        self._run = 0

    def _load(self, board):
        if not self.preloaded:
            self.out = self.replies.pop(0) if self.replies else 0
        self.preloaded = False
        self._drive(board)

    def _drive(self, board):
        self.pending.append([self.tco, (self.out >> 7) & 1])

    def _settle(self, board):
        while self.pending and self.pending[0][0] <= 0:
            bit = self.pending.pop(0)[1]
            board.ext = (board.ext & ~(1 << MISO)) | (bit << MISO)
        for p in self.pending:
            p[0] -= 1

    def clock(self, board):
        self._step(board)
        self._settle(board)

    def _step(self, board):
        sck, cs = board.line(SCK), board.line(CS)
        if self.prev_cs and not cs:                 # CS dustu: yeni pencere
            self.frames.append([])
            self.nbits = 0
            self._load(board)
        elif not cs and self.preloaded and sck and not self.prev_sck:
            self.preloaded = False                  # ayni pencerede kullanildi
        if not cs:
            if sck != self.prev_sck:
                (self.sck_high_runs if self.prev_sck else self.sck_low_runs).append(self._run)
                self._run = 0
            self._run += 1
            if sck and not self.prev_sck:           # yukselen: ornekle
                self.shift_in = ((self.shift_in << 1) | board.line(MOSI)) & 0xFF
                self.nbits += 1
                if self.nbits == 8:
                    self.received.append(self.shift_in)
                    self.frames[-1].append(self.shift_in)
            if not sck and self.prev_sck:           # dusen: sonraki bit
                if self.nbits == 8:
                    self.nbits = 0
                    self._load(board)
                    self.preloaded = True
                else:
                    self.out = (self.out << 1) & 0xFF
                    self._drive(board)
        self.prev_sck, self.prev_cs = sck, cs


def spi_word(byte, last):
    return (byte << 24) | (int(last) << 23)


SPI_PROGRAMS = ["spi_master.haay", "spi_master_v2.haay"]


def run_spi(xfers, replies, program="spi_master.haay", clk=1, tco=0):
    b = Board(program, clkdiv(clk),
              dict(out_base=MOSI, out_count=1, set_base=SCK, set_count=2, out_shiftdir=1,
                   in_base=MISO, in_shiftdir=1), side_base=SCK)
    words = [1 << 31]                                # init: MOSI cikis
    for xf in xfers:
        words += [spi_word(d, i == len(xf) - 1) for i, d in enumerate(xf)]
    target, drain = SpiTarget(replies, tco), RxDrain()
    b.devices += [TxFeeder(words), target, drain]
    n = sum(len(x) for x in xfers)
    b.run_until(lambda: len(drain.words) == n and b.line(CS) == 1)
    for _ in range(50):
        b.step()
    return target, [w & 0xFF for w in drain.words], b


@pytest.mark.parametrize("clk", [1, 8, 60])
@pytest.mark.parametrize("program", SPI_PROGRAMS)
def test_spi_transfer(program, clk):
    """MOSI byte'lari slave'e, slave cevaplari RX FIFO'ya ([7:0])."""
    xfers = [[0x9F, 0x00, 0x00], [0xA5]]
    replies = [0x11, 0xEF, 0x40, 0x5A]
    target, rx, b = run_spi(xfers, replies, program, clk)
    assert target.frames == xfers                    # last biti CS pencerelerini ayirdi
    assert rx == [0x11, 0xEF, 0x40, 0x5A]
    assert b.line(CS) == 1 and b.line(SCK) == 0      # bosta: CS pasif, SCK dusuk (mode 0)


def test_spi_sck_timing():
    """spi_master.haay: bit basina 6 tick, SCK 3 tick yuksek 3 tick dusuk (byte icinde)."""
    target, _, _ = run_spi([[0x3C, 0xC3]], [0, 0])
    assert set(target.sck_high_runs) == {3}
    assert 3 in target.sck_low_runs


@pytest.mark.parametrize("clk", [1, 3])
def test_spi_v2_sck_timing(clk):
    """spi_master_v2.haay: bit basina 5 tick, SCK 2 tick yuksek, byte icinde 3 tick dusuk."""
    target, _, _ = run_spi([[0x3C, 0xC3]], [0, 0], "spi_master_v2.haay", clk)
    assert set(target.sck_high_runs) == {2 * clk}
    assert 3 * clk in target.sck_low_runs and min(target.sck_low_runs) == 3 * clk


def spi_max_tco(program, clk):
    """Programin dogru okudugu en buyuk slave cikis gecikmesi (clock)."""
    best = -1
    for tco in range(0, 6 * clk):
        _, rx, _ = run_spi([[0x00, 0x00, 0x00]], [0x5A, 0xA5, 0x3C], program, clk, tco)
        if rx != [0x5A, 0xA5, 0x3C]:
            break
        best = tco
    return best


@pytest.mark.parametrize("clk, margin", [(1, 1), (2, 6), (8, 36)])
def test_spi_miso_margin(clk, margin):
    """MISO payi (cip seviyesi, 2 clock giris gecikmesi): slave, SCK'nin dustugunu pinde
    gordukten tco clock sonra MISO'yu degistirir. v2'de SCK'yi dusuren 'in', MISO'yu
    2 clock onceki haliyle okur (spi_master_v2.haay basligi): pay v1 ile ayni,
    CLKDIV 1'de tco <= 1 clock (pindeki SCK dususunden sonra 2 clock icinde)."""
    assert spi_max_tco("spi_master.haay", clk) == margin
    assert spi_max_tco("spi_master_v2.haay", clk) == margin


# ======================================================================
# I2C master (i2c_master.haay): open-drain, 10 tick/bit
# ======================================================================
SDA, SCL = 8, 9


def i2c_start():
    return (0b10 << 30) | (0b01 << 28)


def i2c_stop():
    return (0b11 << 30) | (0b10 << 28)


def i2c_write(byte):
    return ((~byte & 0xFF) << 1) << 21             # 1 = SDA'yi cek; ACK biti birakilir


def i2c_read(ack):
    return int(ack) << 21


def i2c_write_v2(byte):
    return ((~byte & 0xFF) << 1) << 22             # i2c_master_v2.haay: BYTE verisi [30:22]


def i2c_read_v2(ack):
    return int(ack) << 22


I2C_FORMATS = {"i2c_master.haay": (i2c_write, i2c_read),
               "i2c_master_v2.haay": (i2c_write_v2, i2c_read_v2)}


class I2cTarget:
    """7 bit adresli basit I2C target: yazilan byte'lari toplar, okumada mem'den verir.
    stretch > 0: her ACK'ten sonra SCL'yi o kadar clock dusuk tutar (clock stretching)."""

    def __init__(self, addr, mem, stretch=0):
        self.addr, self.mem, self.stretch = addr, list(mem), stretch
        self.events, self.written = [], []
        self.state, self.prev = "idle", (1, 1)
        self.bit = self.shift = 0
        self.sda_low = False
        self.acking = False
        self.hold = 0
        self.out = 0
        self.k = 0
        self.master_ack = False

    def _apply(self, board):
        pl = board.pull_low & ~((1 << SDA) | (1 << SCL))
        if self.sda_low:
            pl |= 1 << SDA
        if self.hold > 0:
            pl |= 1 << SCL
        board.pull_low = pl

    def clock(self, board):
        if self.hold > 0:
            self.hold -= 1
        scl, sda = board.line(SCL), board.line(SDA)
        pscl, psda = self.prev
        if pscl and scl and psda and not sda:                       # START
            self.events.append("S")
            self.state, self.bit, self.shift, self.sda_low, self.acking = "addr", 0, 0, False, False
        elif pscl and scl and not psda and sda:                     # STOP
            self.events.append("P")
            self.state, self.sda_low = "idle", False
        elif not pscl and scl:                                      # yukselen
            if self.state in ("addr", "write") and not self.acking:
                self.shift = ((self.shift << 1) | sda) & 0xFF
                self.bit += 1
            elif self.state == "read" and self.k == 9:
                self.master_ack = not sda
        elif pscl and not scl:                                      # dusen
            self._falling()
        self.prev = (board.line(SCL), board.line(SDA))
        self._apply(board)

    def _falling(self):
        if self.state in ("addr", "write"):
            if self.acking:                                         # ACK saati bitti
                self.acking, self.sda_low = False, False
                self.bit = self.shift = 0
                self.hold = self.stretch
                if self.state == "addr":
                    self.state = "read" if self.rw else "write"
                    if self.rw:
                        self._load_read()
                return
            if self.bit == 8:
                if self.state == "addr":
                    if self.shift >> 1 != self.addr:
                        self.state = "ignore"
                        return
                    self.rw = self.shift & 1
                else:
                    self.written.append(self.shift)
                self.acking, self.sda_low = True, True
        elif self.state == "read":
            if self.k < 8:
                self.sda_low = not (self.out >> (7 - self.k)) & 1
                self.k += 1
            elif self.k == 8:
                self.sda_low, self.k = False, 9                    # master ACK'i icin birak
            else:
                if self.master_ack:
                    self._load_read()
                else:
                    self.state, self.sda_low = "ignore", False

    def _load_read(self):
        self.out = self.mem.pop(0) if self.mem else 0xFF
        self.sda_low = not (self.out >> 7) & 1
        self.k = 1


class SclRuns:
    """SCL'nin yuksek/dusuk sureleri (clock) ve master'in SDA'yi SCL'nin degistigi
    clock'ta birakmasi ya da cekmesi (yanlis START/STOP riski)."""

    def __init__(self):
        self.high, self.low = [], []
        self.prev = None
        self.run = 0
        self.same_edge = 0

    def clock(self, board):
        scl, sda_oe = board.line(SCL), (board.sm.state.pad_oe >> SDA) & 1
        if self.prev is not None:
            pscl, psda_oe = self.prev
            if scl != pscl:
                (self.high if pscl else self.low).append(self.run)
                self.run = 0
                if sda_oe != psda_oe:
                    self.same_edge += 1
        self.run += 1
        self.prev = (scl, sda_oe)


class I2cProbe:
    """Hattin I2C zamanlamasini olcer (tools/i2c_timing.py). 1 clock = 25 ns (40 MHz)."""

    def __init__(self):
        self.timing = I2cTiming(clock_ns=25)

    def clock(self, board):
        self.timing.step(board.line(SCL), board.line(SDA))


I2C_PROGRAMS = list(I2C_FORMATS)


def run_i2c(cmds, target, program="i2c_master.haay", clk=clkdiv(1), runs=None):
    """clk: SMn_CLKDIV kelimesi. v2 SCL'yi side-set ile surer, digerleri SET ile."""
    fields = dict(out_base=SDA, out_count=1, out_shiftdir=1, in_base=SDA, in_shiftdir=1)
    if program != "i2c_master_v2.haay":
        fields.update(set_base=SCL, set_count=1)
    b = Board(program, clk, fields, side_base=SCL, release_on_disable=True)
    drain = RxDrain()
    feeder = TxFeeder(cmds)
    b.probe = I2cProbe()
    b.devices += [feeder, target, drain, b.probe] + ([runs] if runs else [])
    nbytes = sum(1 for c in cmds if c >> 31 == 0)
    top = b.labels["top"]
    b.run_until(lambda: len(drain.words) == nbytes and not feeder.words
                and b.sm.state.tx_level == 0 and b.sm.state.pc == top and b.sm.state.stalled)
    for _ in range(100 * max(1, clk >> 16)):
        b.step()
    return [((w >> 1) & 0xFF, w & 1) for w in drain.words], b


@pytest.mark.parametrize("clk", [1, 8, 60])
@pytest.mark.parametrize("program", I2C_PROGRAMS)
def test_i2c_write_then_read(program, clk):
    """Yazma (adres + 2 byte, hepsi ACK), repeated START ile okuma (ACK, NACK)."""
    wr, rd = I2C_FORMATS[program]
    t = I2cTarget(0x50, mem=[0xDE, 0xAD])
    cmds = [i2c_start(), wr(0x50 << 1), wr(0x12), wr(0x34),
            i2c_start(), wr((0x50 << 1) | 1), rd(True), rd(False),
            i2c_stop()]
    res, b = run_i2c(cmds, t, program, clkdiv(clk))
    assert t.events == ["S", "S", "P"]
    assert t.written == [0x12, 0x34]
    assert res[:3] == [(0xA0, 0), (0x12, 0), (0x34, 0)]               # yazma: hepsi ACK
    assert res[3] == (0xA1, 0)
    assert res[4] == (0xDE, 0)                                       # okuma: master ACK (0)
    assert res[5] == (0xAD, 1)                                       # son byte: NACK (1)
    assert b.line(SDA) == 1 and b.line(SCL) == 1                     # bus bos


@pytest.mark.parametrize("program", I2C_PROGRAMS)
def test_i2c_wrong_address_nack(program):
    wr, _ = I2C_FORMATS[program]
    t = I2cTarget(0x50, mem=[])
    res, _ = run_i2c([i2c_start(), wr(0x51 << 1), i2c_stop()], t, program)
    assert res == [(0xA2, 1)]
    assert t.events == ["S", "P"]


@pytest.mark.parametrize("program", I2C_PROGRAMS)
def test_i2c_clock_stretching(program):
    """Target her ACK'ten sonra SCL'yi dusuk tutar (clock stretching).
    Master 'wait 1 pin SCL' ile bekler (v2: 'side 0' SCL'yi birakir, sonra bekler):
    stretch 40'tan 80'e cikinca transfer tam 2 x 40 clock uzar (2 ACK), sonuclar degismez."""
    wr, _ = I2C_FORMATS[program]
    cmds = [i2c_start(), wr(0x50 << 1), wr(0x77), i2c_stop()]
    runs = {}
    for stretch in (40, 80):
        t = I2cTarget(0x50, mem=[], stretch=stretch)
        res, b = run_i2c(list(cmds), t, program)
        assert res == [(0xA0, 0), (0x77, 0)]
        assert t.written == [0x77] and t.events == ["S", "P"]
        runs[stretch] = b.cycle
    assert runs[80] - runs[40] == 2 * 40


@pytest.mark.parametrize("clk, high", [(1, 7), (2, 10), (3, 15), (4, 16), (8, 32), (60, 240)])
def test_i2c_v2_bit_timing(clk, high):
    """i2c_master_v2.haay: byte icinde SCL 5 tick dusuk; yuksek 4 tick, CLKDIV 1-3'te
    WAIT'in SCL'yi 3 clock gec gormesi yuzunden daha uzun (program basligi).
    SDA hicbir zaman SCL'nin degistigi clock'ta degismez (yanlis START/STOP olmaz)."""
    tm = SclRuns()
    wr, rd = I2C_FORMATS["i2c_master_v2.haay"]
    cmds = [i2c_start(), wr(0x50 << 1), wr(0x5A), i2c_stop()]
    res, _ = run_i2c(cmds, I2cTarget(0x50, mem=[]), "i2c_master_v2.haay", clkdiv(clk), tm)
    assert res == [(0xA0, 0), (0x5A, 0)]
    assert tm.same_edge == 0
    bit_high = tm.high[1:-2]                       # START ve STOP disinda
    assert set(bit_high) == {high}, tm.high
    assert 5 * clk in tm.low and min(tm.low) == 5 * clk


def test_i2c_v2_100khz_and_400khz():
    """i2c_master_v2.haay basligindaki CLKDIV degerleri, 40 MHz'de: bit periyodu ve
    I2C'nin minimum SCL sureleri (100 kHz: dusuk 4.7 us, yuksek 4.0 us; 400 kHz: 1.3 / 0.6 us)."""
    wr, _ = I2C_FORMATS["i2c_master_v2.haay"]
    for (integer, frac), (t_low, t_high), period in (((44, 114), (4.7, 4.0), 10.0),
                                                     ((11, 29), (1.3, 0.6), 2.5)):
        tm = SclRuns()
        b = Board("i2c_master_v2.haay", clkdiv(integer, frac),
                  dict(out_base=SDA, out_count=1, out_shiftdir=1, in_base=SDA, in_shiftdir=1),
                  side_base=SCL)
        drain = RxDrain()
        b.devices += [TxFeeder([i2c_start(), wr(0xA0), wr(0xFF)]), I2cTarget(0x50, []), drain, tm]
        b.run_until(lambda: len(drain.words) == 2)
        us = 0.025                                 # 40 MHz
        assert min(tm.low[1:]) * us >= t_low and min(tm.high[1:]) * us >= t_high
        periods = sorted((h + l) * us for h, l in zip(tm.high[1:], tm.low[1:]))
        assert abs(periods[len(periods) // 2] - period) <= 0.03, periods


def test_i2c_v2_release_on_disable():
    """release_on_disable = 1 ile durdurulan SM bus'i birakir: SM, BYTE ortasinda SCL'yi
    cekerken kapatilinca iki hat da pull-up ile 1 olur (isa.md 3.6)."""
    wr, _ = I2C_FORMATS["i2c_master_v2.haay"]
    t = I2cTarget(0x50, mem=[])
    b = Board("i2c_master_v2.haay", clkdiv(4),
              dict(out_base=SDA, out_count=1, out_shiftdir=1, in_base=SDA, in_shiftdir=1),
              side_base=SCL, release_on_disable=True)
    b.devices += [TxFeeder([i2c_start(), wr(0x00)]), t]
    b.run_until(lambda: b.sm.state.pc == b.labels["bitloop"] and b.line(SCL) == 0
                and b.line(SDA) == 0)
    b.sm.enable(False)
    for _ in range(3):
        b.step()
    assert b.line(SCL) == 1 and b.line(SDA) == 1


# ======================================================================
# I2C zamanlamasi (I2C spec UM10204, Table 10): Standard-mode ve Fast-mode
# ======================================================================
# Yazma, repeated START ile okuma, STOP, sonra yeni bir START (t_BUF icin) ve STOP:
# spec'teki butun araliklar en az bir kez olusur.
TIMING_CMDS = [i2c_start(), i2c_write(0x50 << 1), i2c_write(0x12), i2c_write(0x34),
               i2c_start(), i2c_write((0x50 << 1) | 1), i2c_read(True), i2c_read(False),
               i2c_stop(), i2c_start(), i2c_write(0x50 << 1), i2c_stop()]
TIMING_RESULT = [(0xA0, 0), (0x12, 0), (0x34, 0), (0xA1, 0), (0xDE, 0), (0xAD, 1), (0xA0, 0)]


def run_timing(program, clk, stretch=0):
    t = I2cTarget(0x50, mem=[0xDE, 0xAD], stretch=stretch)
    res, b = run_i2c(list(TIMING_CMDS), t, program=program, clk=clk)
    assert res == TIMING_RESULT, res
    assert t.written == [0x12, 0x34]
    timing = b.probe.timing
    assert all(timing.count[k] for k in timing.count), f"olusmayan aralik: {timing.count}"
    return timing


def test_i2c_standard_mode_timing():
    """i2c_master.haay, CLKDIV 40 (100 kHz): butun araliklar Standard-mode sinirlarinin
    ustunde (t_LOW 5.0 us >= 4.7, t_HIGH 5.0 us >= 4.0, ...)."""
    timing = run_timing("i2c_master.haay", clkdiv(40))
    print(timing.report("standard"))
    assert timing.violations("standard") == []
    assert timing.min["period"] == 10_000                        # tam 100 kHz


def test_i2c_master_too_short_low_at_400k():
    """i2c_master.haay CLKDIV 10'da (400 kHz) Fast-mode'a uymaz: SCL 5 tick dusuk =
    1.25 us < 1.3 us. i2c_master_fast.haay bu yuzden var."""
    timing = run_timing("i2c_master.haay", clkdiv(10))
    assert timing.violations("fast") == ["t_LOW: 1250 ns < 1300 ns"]


def test_i2c_fast_mode_timing():
    """i2c_master_fast.haay, CLKDIV 10 (400 kHz): SCL 6 tick dusuk, 4 tick yuksek;
    butun araliklar Fast-mode sinirlarinin ustunde."""
    timing = run_timing("i2c_master_fast.haay", clkdiv(10))
    print(timing.report("fast"))
    assert timing.violations("fast") == []
    assert timing.min["period"] == 2_500                         # tam 400 kHz
    assert timing.min["t_LOW"] == 1_500 and timing.min["t_HIGH"] == 1_000


def test_i2c_fast_mode_clock_stretching():
    """i2c_master_fast.haay, 400 kHz, target her ACK'ten sonra SCL'yi 100 clock tutar:
    sonuclar ayni, zamanlama yine Fast-mode'a uygun (stretching sadece t_LOW'u uzatir)."""
    timing = run_timing("i2c_master_fast.haay", clkdiv(10), stretch=100)
    assert timing.violations("fast") == []


# ======================================================================
# SPI master, mode 1-3 (spi_mode1/2/3.haay): spi_master.haay ile ayni host kelimeleri
# ======================================================================
class SpiModeTarget:
    """Mode 0-3 slave. CPOL: SCK'nin bos seviyesi. Leading edge = SCK'nin bos seviyeden
    ayrildigi kenar, trailing = geri dondugu kenar.
      CPHA 0: byte'in ilk biti CS dusunce (sonraki byte'larda trailing'de) surulur,
              leading'de ornekler, trailing'de sonraki biti surer.
      CPHA 1: leading'de biti surer, trailing'de ornekler.
    tv: MISO'nun surme kenarindan kac clock sonra degistigi (cihazin cikis gecikmesi t_V).
    Master'in kurallarini da denetler: CS kenarinda SCK bos seviyede; ornekleme kenarinda
    MOSI bir onceki clock'takiyle ayni (en az bir clock setup)."""

    def __init__(self, mode, replies, tv=0):
        self.cpol, self.cpha = mode >> 1, mode & 1
        self.replies = list(replies)
        self.tv = tv
        self.frames = []
        self.prev_sck, self.prev_cs, self.prev_mosi = self.cpol, 1, 0
        self.shift_in = self.nbits = self.nout = 0
        self.out = None                   # bu byte'ta gonderilen cevap
        self.pending = []                 # [kalan clock, bit]: gecikmeli MISO degisimleri
        self.violations = []
        self.sample_edges = 0

    def _drive(self):
        """Gonderilecek siradaki bit; byte basinda replies'tan yeni cevap alinir."""
        if self.nout == 0:
            self.out = self.replies.pop(0) if self.replies else 0
        self.pending.append([self.tv, (self.out >> (7 - self.nout)) & 1])
        self.nout = (self.nout + 1) % 8

    def clock(self, board):
        for p in self.pending:
            p[0] -= 1
        while self.pending and self.pending[0][0] < 0:
            bit = self.pending.pop(0)[1]
            board.ext = (board.ext & ~(1 << MISO)) | (bit << MISO)
        sck, cs, mosi = board.line(SCK), board.line(CS), board.line(MOSI)
        if cs != self.prev_cs and sck != self.cpol:
            self.violations.append(f"clock {board.cycle}: CS kenarinda SCK aktif")
        if self.prev_cs and not cs:                         # CS dustu: yeni pencere
            self.frames.append([])
            self.nbits = self.nout = 0
            if self.cpha == 0:
                self._drive()
        elif not self.prev_cs and cs:                       # CS kalkti
            if self.nout and self.out is not None:          # baslanmis ama gonderilmemis
                self.replies.insert(0, self.out)            # cevap sonraki pencereye
        elif not cs and sck != self.prev_sck:
            leading = self.prev_sck == self.cpol
            if leading != bool(self.cpha):                  # ornekleme kenari
                self.sample_edges += 1
                if mosi != self.prev_mosi:
                    self.violations.append(f"clock {board.cycle}: MOSI ornekleme kenarinda degisti")
                self.shift_in = ((self.shift_in << 1) | mosi) & 0xFF
                self.nbits += 1
                if self.nbits == 8:
                    self.frames[-1].append(self.shift_in)
                    self.nbits = 0
            else:                                           # surme kenari
                self._drive()
        self.prev_sck, self.prev_cs, self.prev_mosi = sck, cs, mosi


def run_spi_mode(mode, xfers, replies, clk=clkdiv(1), tv=0):
    """Mode 0 icin spi_master.haay, digerleri icin spi_modeN.haay. SCK ve CS uio pinlerinde:
    pull-up hatti bosta 1 yapar; CPOL 0'da SCK programin ilk komutundan once 1 gorunur, ama
    CS de 1 (pasif) oldugu icin slave bunu kenar saymaz."""
    program = "spi_master.haay" if mode == 0 else f"spi_mode{mode}.haay"
    b = Board(program, clk,
              dict(out_base=MOSI, out_count=1, set_base=SCK, set_count=2, out_shiftdir=1,
                   in_base=MISO, in_shiftdir=1))
    words = [1 << 31]                                # init: MOSI cikis
    for xf in xfers:
        words += [spi_word(d, i == len(xf) - 1) for i, d in enumerate(xf)]
    target, drain = SpiModeTarget(mode, replies, tv), RxDrain()
    b.devices += [TxFeeder(words), target, drain]
    n = sum(len(x) for x in xfers)
    b.run_until(lambda: len(drain.words) == n and b.line(CS) == 1)
    for _ in range(50):
        b.step()
    return target, [w & 0xFF for w in drain.words], b


SPI_XFERS = [[0x9F, 0x00, 0x00], [0xA5]]           # iki CS penceresi
SPI_REPLIES = [0x11, 0xEF, 0x40, 0x5A]


@pytest.mark.parametrize("clk", [clkdiv(1), clkdiv(2), clkdiv(8)])
@pytest.mark.parametrize("mode", [0, 1, 2, 3])
def test_spi_modes_transfer(mode, clk):
    """spi_master.haay (mode 0) ve spi_mode1/2/3.haay, mode'a gore yazilmis slave'e karsi:
    MOSI byte'lari slave'e, cevaplar RX FIFO'ya, master kurallara uyuyor (CS kenarinda SCK
    bosta, ornekleme kenarinda MOSI sabit), bosta SCK = CPOL."""
    target, rx, b = run_spi_mode(mode, SPI_XFERS, SPI_REPLIES, clk=clk)
    assert target.violations == []
    assert target.frames == SPI_XFERS
    assert rx == SPI_REPLIES
    assert target.sample_edges == 32
    assert b.line(CS) == 1 and b.line(SCK) == mode >> 1


@pytest.mark.parametrize("program_mode, device_mode", [(0, 1), (1, 0), (0, 2), (1, 3)])
def test_spi_wrong_mode_fails(program_mode, device_mode):
    """Yanlis mode'daki slave ile transfer bozulur: slave modeli mode'lari gercekten ayirt
    ediyor (yoksa yukaridaki testler bir sey kanitlamazdi)."""
    program = "spi_master.haay" if program_mode == 0 else f"spi_mode{program_mode}.haay"
    b = Board(program, clkdiv(2),
              dict(out_base=MOSI, out_count=1, set_base=SCK, set_count=2, out_shiftdir=1,
                   in_base=MISO, in_shiftdir=1))
    words = [1 << 31] + [spi_word(d, i == 3) for i, d in enumerate([0x9F, 0x00, 0x00, 0xA5])]
    target, drain = SpiModeTarget(device_mode, list(SPI_REPLIES)), RxDrain()
    b.devices += [TxFeeder(words), target, drain]
    b.run_until(lambda: len(drain.words) == 4 and b.line(CS) == 1)
    rx = [w & 0xFF for w in drain.words]
    assert target.violations or target.frames != [[0x9F, 0x00, 0x00, 0xA5]] or rx != SPI_REPLIES


# Cihazin cikis gecikmesi (t_V, SCK kenarindan MISO'nun degismesine): olculen tolerans.
# Bir clock = 25 ns. CLKDIV 1'de MISO, surme kenarini goren clock'un icinde (25 ns'den
# kisa surede) degismeli; tipik SPI flash t_V = 6..8 ns. Daha yavas cihazlar icin CLKDIV 2
# (125 ns'ye kadar) ya da daha buyugu.
@pytest.mark.parametrize("mode", [0, 1, 2, 3])
@pytest.mark.parametrize("clk_int, tv_ok", [(1, 0), (2, 5), (8, 35)])
def test_spi_output_delay_tolerance(mode, clk_int, tv_ok):
    """tv_ok clock gecikmeli slave ile dogru, bir clock fazlasiyla yanlis okunur."""
    t, rx, _ = run_spi_mode(mode, SPI_XFERS, SPI_REPLIES, clk=clkdiv(clk_int), tv=tv_ok)
    assert rx == SPI_REPLIES and t.violations == []
    _, rx, _ = run_spi_mode(mode, SPI_XFERS, SPI_REPLIES, clk=clkdiv(clk_int), tv=tv_ok + 1)
    assert rx != SPI_REPLIES
