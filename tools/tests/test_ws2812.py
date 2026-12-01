# SPDX-License-Identifier: Apache-2.0
"""
WS2812 testleri (pytest): python -m pytest tools/tests

  1. Model (test/common/models/ws2812.py): dogru dalgayi cozer, her zamanlama
     ihlalini yakalar. Model RTL testlerinde de kullanilacagi icin once kendisi test edilir.
  2. Program (tools/programs/ws2812.haay) ISS'te, cip seviyesinde (60 MHz, CLKDIV 5):
     renkler, bit zamanlamasi, LED sinirlari, FIFO bosalinca latch.
"""

import pathlib
import sys

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools"))
sys.path.insert(0, str(ROOT / "test" / "common"))

import asm                                   # noqa: E402
from iss import Sm                           # noqa: E402
from models.ws2812 import Ws2812Chain        # noqa: E402

CLK_NS = 1000 / 60                           # 60 MHz


# ======================================================================
# 1. Model
# ======================================================================
def wave(chain, bits, t=1000.0, high=(400, 800), low=(850, 450), reset=60_000):
    """bits'i ideal zamanlamayla hatta surer; sonra reset kadar dusuk. Bitis zamani doner."""
    for b in bits:
        chain.edge(t, 1)
        t += high[b]
        chain.edge(t, 0)
        t += low[b]
    t += reset
    chain.finish(t)
    return t


def bits_of(*pixels):
    return [(p >> (23 - i)) & 1 for p in pixels for i in range(24)]


def test_model_decodes_pixels():
    chain = Ws2812Chain()
    wave(chain, bits_of(0xA5F00F, 0x123456))
    assert chain.frames == [[0xA5F00F, 0x123456]] and chain.errors == []


def test_model_chain_keeps_first_n_leds():
    """Zincirde ilk LED ilk 24 biti alir; n_leds disindaki pikseller zincirden cikar."""
    chain = Ws2812Chain(n_leds=1)
    wave(chain, bits_of(0x0000FF, 0xFF0000))
    assert chain.leds == [0x0000FF]


def test_model_two_updates():
    chain = Ws2812Chain()
    t = wave(chain, bits_of(0x111111))
    wave(chain, bits_of(0x222222), t=t)
    assert chain.frames == [[0x111111], [0x222222]]


def test_model_no_latch_before_reset_time():
    chain = Ws2812Chain()
    wave(chain, bits_of(0x111111), reset=40_000)
    assert chain.frames == []


@pytest.mark.parametrize("high,low,text", [
    ((600, 800), (850, 450), "neither a 0"),          # 0 biti 600 ns yuksek: iki pencerenin arasi
    ((400, 1000), (850, 450), "neither a 0"),         # 1 biti cok uzun
    ((400, 800), (650, 450), "bit 0: low time"),      # 0 biti dusugu cok kisa
    ((400, 800), (850, 250), "bit 1: low time"),      # 1 biti dusugu cok kisa
    ((400, 800), (850, 650), "bit 1: low time"),      # 1 biti dusugu cok uzun
])
def test_model_reports_timing_errors(high, low, text):
    chain = Ws2812Chain()
    wave(chain, [0, 1] * 12, high=high, low=low)
    assert chain.errors and all(text in e for _, e in chain.errors)


def test_model_tolerance_edges_accepted():
    """Pencerelerin kenarlari (nominal +- 150 ns) hala gecerli."""
    chain = Ws2812Chain()
    wave(chain, [0, 1] * 12, high=(550, 650), low=(700, 600))
    assert chain.errors == []


def test_model_incomplete_pixel():
    chain = Ws2812Chain()
    wave(chain, [1] * 30)
    assert any("30 bits" in e for _, e in chain.errors)
    assert chain.frames == [[0xFFFFFF]]


# ======================================================================
# 2. Program, ISS uzerinde
# ======================================================================
PROG = asm.assemble_file(ROOT / "tools" / "programs" / "ws2812.haay")
DATA_PIN = 5


def run_program(pixels, gap_after=None, gap_clocks=12_000, clkdiv=5, cycles=None):
    """Programi ISS'te kosturur, DATA_PIN'i modele verir. gap_after: bu kadar piksel
    FIFO'ya yazildiktan sonra host gap_clocks boyunca yazmaz (FIFO'daki pikseller
    gonderilir, sonra hat dusuk kalir), sonra devam eder."""
    sm = Sm()
    sm.imem_write(0, PROG.words)
    sm.set_clkdiv(clkdiv << 16)
    sm.set_pinctrl(DATA_PIN | (1 << 4) | (DATA_PIN << 9) | (1 << 13) | (1 << 16))
    sm.step()
    sm.step()
    sm.enable()
    chain = Ws2812Chain()
    words = [p << 8 for p in pixels]
    sent = 0
    hold = 0
    cycles = cycles or (len(pixels) * 2000 + (gap_clocks if gap_after else 0) + 4000)
    line = []
    for _ in range(cycles):
        if hold:
            hold -= 1
        elif words and sm.state.tx_level < 4:
            sm.tx_push(words.pop(0))
            sent += 1
            if gap_after and sent == gap_after:
                hold = gap_clocks
        st = sm.step()
        level = (st.pad_out >> DATA_PIN) & 1
        chain.edge(st.cycle * CLK_NS, level)
        line.append(level)
    chain.finish(cycles * CLK_NS)
    return chain, line


def test_program_colours():
    pixels = [0xA5F00F, 0x123456, 0xFF00FF, 0x000000, 0xFFFFFF, 0x010080]
    chain, _ = run_program(pixels)
    assert chain.errors == []
    assert chain.frames == [pixels]


def test_program_exact_bit_timing():
    """ws2812.haay: 0 biti 25 clock (417 ns) yuksek, 1 biti 50 (833 ns); her bit 75 clock
    (1.25 us), LED sinirlarinda da."""
    _, line = run_program([0xA5F00F, 0x5A0FF0, 0x00FF00])
    rises = [i for i in range(1, len(line)) if line[i] and not line[i - 1]]
    falls = [i for i in range(1, len(line)) if line[i - 1] and not line[i]]
    assert len(rises) == 72
    assert {f - r for r, f in zip(rises, falls)} == {25, 50}
    assert {b - a for a, b in zip(rises, rises[1:])} == {75}


def test_program_latch_when_fifo_runs_empty():
    """Host 200 us beklerse: FIFO'daki 2 LED gider (60 us), hat > 50 us dusuk kalir,
    LED'ler ilk grubu latch eder, sonra ikinci grup gelir."""
    chain, _ = run_program([0x111111, 0x222222, 0x333333, 0x444444], gap_after=2)
    assert chain.errors == []
    assert chain.frames == [[0x111111, 0x222222], [0x333333, 0x444444]]


def test_host_underrun_is_detected():
    """Host 100 us beklerse hat sadece ~40 us dusuk kalir: reset degil, bit de degil.
    Gercek LED'lerde bozuk goruntu; model bunu zamanlama hatasi olarak raporlar."""
    chain, _ = run_program([0x111111, 0x222222, 0x333333], gap_after=2, gap_clocks=6000)
    assert len(chain.errors) == 1 and "low time" in chain.errors[0][1]


def test_program_idle_line_low():
    """ws2812.haay: veri yokken hat dusuk; hic bit gonderilmez."""
    chain, line = run_program([], cycles=3000)
    assert not any(line) and chain.frames == [] and chain.errors == []


@pytest.mark.parametrize("clkdiv", [4, 6])
def test_wrong_clkdiv_is_detected(clkdiv):
    """Model, yanlis CLKDIV ile uretilen dalgayi zamanlama hatasi olarak raporlar."""
    chain, _ = run_program([0xA5F00F], clkdiv=clkdiv)
    assert chain.errors
