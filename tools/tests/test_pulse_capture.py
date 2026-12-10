# SPDX-License-Identifier: Apache-2.0
"""
pulse_capture.haay testleri (pytest): python -m pytest tools/tests

Program ISS'te, cip seviyesinde (2 clock giris senkronizeri) calisir; ortak cycle sayaci
step()'e her clock verilir (reset'ten beri clock, istenirse bir baslangic degeriyle).
Kaynak ve cozucu: test/common/models/pulse.py (RTL testi de ayni dosyayi kullanir).
"""

import pathlib
import random
import sys

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools"))
sys.path.insert(0, str(ROOT / "test" / "common"))

import asm                                                    # noqa: E402
from iss import Sm                                            # noqa: E402
from models.pulse import CNT_MASK, PulseSource, decode, widths  # noqa: E402

PROG = asm.assemble_file(ROOT / "tools" / "programs" / "pulse_capture.haay")
PIN = 3                                   # fiziksel giris pini (in_base)
LATENCY = 2                               # giris senkronizeri (isa.md 3.7)
CNT0 = 0x55_5555                          # sayacin enable anindaki degeri (rastgele bir nokta)


def clkdiv(integer, frac=0):
    return (integer << 16) | (frac << 8)


def run(pulses, clk=clkdiv(1), start=100, cnt0=CNT0, read=True, tail=200):
    """Kaynagi SM'e verir, host her clock RX FIFO'yu okur (read=False: hic okumaz).
    Donus: (RX word'leri, kaynak, son state, SM)."""
    src = PulseSource(pulses, start=start)
    sm = Sm(input_latency=LATENCY)
    sm.imem_write(0, PROG.words)
    sm.set_clkdiv(clk)
    sm.set_pinctrl((PIN << 23) | (1 << 31))          # in_base = PIN, in_shiftdir = 1
    sm.set_execctrl(PROG.execctrl)
    for clock in range(-5, 0):                       # kapali: senkronizer hatti gorur
        sm.step(pins=src.level(clock) << PIN, cycle_cnt=(cnt0 + clock) & CNT_MASK)
    sm.enable()
    words, st = [], None
    for clock in range(0, src.end + tail):
        if read:
            w = sm.rx_pop()
            if w is not None:
                words.append(w)
        st = sm.step(pins=src.level(clock) << PIN, cycle_cnt=(cnt0 + clock) & CNT_MASK)
    while read and (w := sm.rx_pop()) is not None:
        words.append(w)
    return words, src, st, sm


def true_widths(src):
    return [(lvl, t1 - t0) for (t0, lvl), (t1, _) in zip(src.edges, src.edges[1:])]


def test_program_size_and_wrap():
    assert len(PROG.words) == 9
    assert PROG.execctrl & (1 << 12)                 # wrap_en


@pytest.mark.parametrize("seed", range(5))
def test_widths_exact_at_clkdiv_1(seed):
    """CLKDIV 1: rastgele darbeler (yuksek >= 4, dusuk >= 3 clock) tam olculur."""
    rng = random.Random(seed)
    pulses = [(rng.randint(4, 300), rng.randint(3, 300)) for _ in range(20)] + [(4, 3), (5, 3)]
    words, src, st, _ = run(pulses)
    assert not st.rx_overflow
    edges = decode(words)
    assert [lvl for lvl, _ in edges] == [lvl for _, lvl in src.edges]
    assert widths(edges) == true_widths(src)


def test_time_stamp_offset_is_constant():
    """Her kenarin zamani gercek kenardan ayni sure sonra: 2 clock senkronizer + WAIT'ten
    sonraki IN'in tick'i = 3 clock (CLKDIV 1). Yukselen ve dusen kenar icin ayni."""
    words, src, _, _ = run([(10, 20), (7, 3), (100, 50)])
    offsets = {(t - CNT0 - e) & CNT_MASK for (_, t), (e, _) in zip(decode(words), src.edges)}
    assert offsets == {LATENCY + 1}


@pytest.mark.parametrize("pulse, measured", [((3, 20), (4, 19, 50)), ((20, 2), (20, 3, 49)),
                                            ((1, 20), (4, 17, 50))])
def test_shorter_than_limit_is_measured_long(pulse, measured):
    """Sinirlarin altinda (yuksek < 4, dusuk < 3 clock) kenar gec gorulur: program
    basligindaki sinirlar gercek. Gec gorulen kenar sonraki araligi ayni kadar kisaltir
    (periyot korunur), sonra olcum yeniden tam."""
    words, _, _, _ = run([pulse, (50, 50)])
    got = [w for _, w in widths(decode(words))]
    assert got[:3] == list(measured)
    assert sum(got[:3]) == sum(pulse) + 50                     # kayma birikmez


@pytest.mark.parametrize("div", [2, 4, 10])
def test_clkdiv_sets_resolution(div):
    """CLKDIV n: kenarlar tick'lerde gorulur; olculen sure n'in kati ve gercek sureden
    n'den az farkli."""
    rng = random.Random(div)
    pulses = [(rng.randint(4 * div, 40 * div), rng.randint(3 * div, 40 * div)) for _ in range(15)]
    words, src, _, _ = run(pulses, clk=clkdiv(div), tail=50 * div)
    got = widths(decode(words))
    assert len(got) == len(true_widths(src))
    for (lvl, m), (tlvl, t) in zip(got, true_widths(src)):
        assert lvl == tlvl and m % div == 0 and abs(m - t) < div, (m, t)


def test_counter_wrap():
    """Sayac 2^24'te sarar: kenarlarin ham zamanlari sarmadan once ve sonra, fark yine dogru."""
    words, src, _, _ = run([(80, 40), (60, 30)], cnt0=CNT_MASK - 150)
    edges = decode(words)
    assert edges[1][1] < edges[0][1] or edges[2][1] < edges[1][1]   # sarma oldu
    assert widths(edges) == true_widths(src)


def test_overflow_without_reads_is_visible():
    """Host okumazsa FIFO 4 kenari tutar, sonrakiler duser ve RX overflow 1 olur.
    Tutulan ilk 4 word sirali ve dogru."""
    _, _, st, sm = run([(30, 30)] * 4, read=False)
    assert st.rx_overflow and st.rx_level == 4
    kept = []
    for _ in range(4):
        kept.append(sm.rx_pop())
        sm.step()                                    # clock basina bir okuma
    assert widths(decode(kept)) == [(1, 30), (0, 30), (1, 30)]


def test_starts_on_low_level():
    """Hat baslangicta yuksekse ilk darbe atlanir: ilk word her zaman yukselen kenar."""
    words, src, _, _ = run([(200, 20), (30, 30)], start=-3)     # enable'dan once yuksek
    edges = decode(words)
    assert edges[0][0] == 1
    assert widths(edges) == [(1, 30)]


def test_decoder_reports_lost_word():
    with pytest.raises(ValueError):
        widths([(1, 10), (1, 20)])
    with pytest.raises(ValueError):
        decode([0x0200_0000])
