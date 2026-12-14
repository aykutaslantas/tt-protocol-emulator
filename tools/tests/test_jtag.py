# SPDX-License-Identifier: Apache-2.0
"""
jtag.haay, ISS uzerinde (cip seviyesi gecikmelerle), JTAG TAP modeline karsi.

TAP modeli ve host yardimcilari: test/common/models/jtag.py (16 durumlu TAP, IDCODE,
BYPASS, USER register; TMS/TDI setup ve hold, TCK yuksek/dusuk sureleri denetlenir).
Model kurallara uymayan her seyi errors'a yazar; testler errors == [] ister.
"""

import pathlib
import sys

import pytest

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(ROOT / "test" / "common"))

from models.jtag import (IDCODE, USER, JtagChain, JtagSeq, JtagTap,   # noqa: E402
                         bits_value, pack_words, tdo_bits)
from test_iss_programs import Board, RxDrain, TxFeeder, clkdiv      # noqa: E402

TDI, TMS, TCK = 0, 1, 2          # uo_out[0..2]
TDO = 8                          # uio[0] (ui_in'i system testinde SPI host modeli surer)
NS_PER_CLOCK = 25
PINS = dict(out_base=TDI, out_count=2, set_base=TCK, set_count=1, in_base=TDO)
INIT = 0b11                      # TDI ve TMS cikis
ID0, ID1 = 0x1BEEF0DD, 0x0A5C3001


class JtagPads:
    """Board'a bagli hedef (tek TAP ya da zincir): cip pinlerini ns zamanla verir, TDO'yu
    uio hattina yazar (0 ise cek, 1 ise pull-up). TCK kenarlarini (clock) kaydeder."""

    def __init__(self, target):
        self.target = target
        self.edges = []
        self._tck = 0

    @staticmethod
    def out(board, pin):
        """uo_out pini: SM surmuyorsa (pindir 0) cipin cikisi 0 (project.v)."""
        st = board.sm
        return (st.pad_out >> pin) & 1 if (st.pad_oe >> pin) & 1 else 0

    def clock(self, board):
        tck = self.out(board, TCK)
        if tck != self._tck:
            self.edges.append((board.cycle, tck))
            self._tck = tck
        tdo = self.target.step(board.cycle * NS_PER_CLOCK, tck, self.out(board, TMS),
                               self.out(board, TDI))
        board.pull_low = (board.pull_low & ~(1 << TDO)) | ((1 - tdo) << TDO)


def run(target, seq, div=1, pad_tms=0):
    """seq'i host word'lerine paketle, init word'u ile gonder; her word icin bir RX word
    al. Doner: (cycle basina TDO bitleri, pad'ler)."""
    words = pack_words(seq.cycles, pad_tms)
    b = Board("jtag.haay", clkdiv(div), dict(PINS))
    pads, drain = JtagPads(target), RxDrain()
    b.devices += [TxFeeder([INIT] + words), pads, drain]
    b.run_until(lambda: len(drain.words) == len(words), limit=200_000 * div)
    return tdo_bits(drain.words), pads


# ----------------------------------------------------------------------
@pytest.mark.parametrize("div", [1, 2, 8])
def test_idcode_after_reset(div):
    """Reset sonrasi instruction IDCODE: 32 bit DR okunur."""
    tap = JtagTap(ID0)
    seq = JtagSeq().reset()
    idx = seq.shift_dr(0, 32)
    tdo, _ = run(tap, seq, div)
    assert bits_value(tdo, idx) == ID0
    assert tap.errors == []
    assert tap.state == "RTI"


def test_ir_capture_and_instructions():
    """Shift-IR, Capture-IR degerini (..01) disari verir; IDCODE yeniden secilip okunur,
    BYPASS secilince DR 1 bit ve Capture-DR'da 0."""
    tap = JtagTap(ID0, ir_len=4)
    seq = JtagSeq().reset()
    cap = seq.shift_ir(IDCODE, 4)
    idc = seq.shift_dr(0, 32)
    seq.shift_ir(tap.bypass(), 4)
    byp = seq.shift_dr(0b1011, 4)                  # BYPASS: 1 bit gecikme, ilk bit 0
    tdo, _ = run(tap, seq)
    assert bits_value(tdo, cap) & 0b11 == 0b01
    assert bits_value(tdo, idc) == ID0
    assert bits_value(tdo, byp) == (0b1011 << 1) & 0xF
    assert tap.ir == tap.bypass()
    assert tap.errors == []


@pytest.mark.parametrize("div", [1, 8])
def test_user_register_write_read(div):
    """USER register'ina yaz (Update-DR), sonra oku: yazilan deger geri gelir; okuma
    sirasinda yazilan yeni deger de Update-DR ile alinir."""
    tap = JtagTap(ID0, user_len=8)
    seq = JtagSeq().reset()
    seq.shift_ir(USER, 4)
    seq.shift_dr(0xA5, 8)
    rd = seq.shift_dr(0x3C, 8)
    seq.idle(3)
    tdo, _ = run(tap, seq, div)
    assert bits_value(tdo, rd) == 0xA5
    assert tap.user == 0x3C
    assert [v for ir, v in tap.updates if ir == USER] == [0xA5, 0x3C]
    assert tap.errors == []


def test_chain_of_two():
    """Iki TAP zincirde (IR 4 ve 5 bit): reset sonrasi 64 bit DR iki IDCODE'u verir
    (TDO'ya yakin olan once). Sonra ilk TAP BYPASS, ikincisi USER: ikincinin USER
    register'i yazilir ve okunur; DR yolu 1 + 8 bit."""
    t0, t1 = JtagTap(ID0, ir_len=4), JtagTap(ID1, ir_len=5, user_len=8)
    chain = JtagChain([t0, t1])                     # TDI -> t0 -> t1 -> TDO
    seq = JtagSeq().reset()
    ids = seq.shift_dr(0, 64)
    # Zincirde once giren bitler TDO'ya yakin TAP'e (t1) gider: [4:0] t1, [8:5] t0
    seq.shift_ir((t0.bypass() << 5) | USER, 9)
    seq.shift_dr(0x5A, 9)                            # [7:0] t1 USER, [8] t0 bypass
    rd = seq.shift_dr(0, 9)
    tdo, _ = run(chain, seq)
    v = bits_value(tdo, ids)
    assert (v & 0xFFFFFFFF, v >> 32) == (ID1, ID0)
    assert t0.ir == t0.bypass() and t1.ir == USER
    assert t1.user == 0
    assert (bits_value(tdo, rd) & 0xFF) == 0x5A      # t1 (TDO'ya yakin) once: 8 bit
    assert chain.errors == []


def test_long_sequence_reads_while_sending():
    """Birden fazla TX FIFO'luk dizi (20+ word): push blocking, host RX'i okumaya devam
    ettikce SM durmaz; IDCODE'lar dogru."""
    tap = JtagTap(ID0)
    seq = JtagSeq().reset()
    reads = [seq.shift_dr(0, 32) for _ in range(10)]
    tdo, _ = run(tap, seq)
    assert len(seq.cycles) > 16 * 8
    assert [bits_value(tdo, r) for r in reads] == [ID0] * 10
    assert tap.errors == []


def test_padding_in_test_logic_reset():
    """Son word TMS = 1 ile doldurulur: TAP Test-Logic-Reset'te kalir."""
    tap = JtagTap(ID0)
    seq = JtagSeq().reset()
    seq.shift_ir(USER, 4)
    for _ in range(5):
        seq._clock(1)
    tdo, _ = run(tap, seq, pad_tms=1)
    assert tap.state == "TLR" and tap.ir == IDCODE
    assert tap.errors == []


def test_tck_timing_at_clkdiv_1():
    """CLKDIV 1: bir word icinde TCK periyodu 6 clock (6.67 MHz), yuksek 2, dusuk 4 clock.
    Word'ler arasinda dusuk sure 3 clock uzar (push, pull, set x)."""
    tap = JtagTap(ID0)
    seq = JtagSeq().reset()
    seq.shift_dr(0, 32)
    _, pads = run(tap, seq)
    rises = [c for c, v in pads.edges if v == 1]
    highs = [f - r for (r, v), (f, _) in zip(pads.edges, pads.edges[1:]) if v == 1]
    periods = [b - a for a, b in zip(rises, rises[1:])]
    assert set(highs) == {2}
    assert set(periods) == {6, 9}
    assert periods.count(9) == len(rises) // 16 - (len(rises) % 16 == 0)


def test_setup_and_hold_at_clkdiv_1():
    """TMS/TDI, pad'deki yukselen kenardan 2 clock (50 ns) once degisir ve 4 clock (100 ns)
    sabit kalir: modelin setup/hold denetimi tam bu degerlerde temiz, bir clock fazlasinda
    hata verir (olcumun kendisi de test edilir)."""
    def errors(**kw):
        tap = JtagTap(ID0, **kw)
        seq = JtagSeq().reset()
        seq.shift_ir(USER, 4)
        seq.shift_dr(0xA5, 8)
        run(tap, seq)
        return tap.errors

    assert errors(t_setup=50, t_hold=100) == []
    assert any("setup" in e for _, e in errors(t_setup=75))
    assert any("hold" in e for _, e in errors(t_hold=125))


# TDO cikis gecikmesi toleransi: (CLKDIV, en buyuk calisan t_v ns, calismayan t_v ns)
TDO_DELAY = [(1, 25, 50), (2, 150, 175), (8, 900, 925)]


@pytest.mark.parametrize("div,ok,bad", TDO_DELAY)
def test_tdo_output_delay_tolerance(div, ok, bad):
    """Hedef TDO'yu (pad'deki) dusen kenardan t_v sonra degistirir. Cikis register'i ve
    giris senkronizeri bu sureden 3 clock yer. Sinirda IDCODE dogru okunur, bir clock
    (25 ns) fazlasinda okunmaz. docs/protocols.md'deki tablo bu degerler."""
    for t_v, good in ((ok, True), (bad, False)):
        tap = JtagTap(ID0, t_v=t_v)
        seq = JtagSeq().reset()
        idx = seq.shift_dr(0, 32)
        tdo, _ = run(tap, seq, div)
        assert (bits_value(tdo, idx) == ID0) == good, (div, t_v)


def test_program_size():
    import asm
    p = asm.assemble_file(HERE.parent / "programs" / "jtag.haay")
    assert len(p.words) == 12
