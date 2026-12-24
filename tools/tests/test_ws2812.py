# SPDX-License-Identifier: Apache-2.0
"""
WS2812 tests (pytest): python -m pytest tools/tests

  1. Model (test/common/models/ws2812.py): decodes the correct waveform, catches every timing
     violation. Since the model will also be used in the RTL tests, it is tested itself first.
  2. Program (tools/programs/ws2812.haay) on the ISS, at chip level (40 MHz, CLKDIV 3):
     colors, bit timing, LED boundaries, latch when the FIFO runs empty.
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

CLK_NS = 1000 / 40                           # 40 MHz


# ======================================================================
# 1. Model
# ======================================================================
def wave(chain, bits, t=1000.0, high=(400, 800), low=(850, 450), reset=60_000):
    """Drives bits onto the line with ideal timing; then low for a reset. Returns the end time."""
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
    """In the chain the first LED takes the first 24 bits; pixels beyond n_leds leave the chain."""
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
    ((600, 800), (850, 450), "neither a 0"),          # 0 bit 600 ns high: between the two windows
    ((400, 1000), (850, 450), "neither a 0"),         # 1 bit too long
    ((400, 800), (650, 450), "bit 0: low time"),      # 0 bit low too short
    ((400, 800), (850, 250), "bit 1: low time"),      # 1 bit low too short
    ((400, 800), (850, 650), "bit 1: low time"),      # 1 bit low too long
])
def test_model_reports_timing_errors(high, low, text):
    chain = Ws2812Chain()
    wave(chain, [0, 1] * 12, high=high, low=low)
    assert chain.errors and all(text in e for _, e in chain.errors)


def test_model_tolerance_edges_accepted():
    """The edges of the windows (nominal +- 150 ns) are still valid."""
    chain = Ws2812Chain()
    wave(chain, [0, 1] * 12, high=(550, 650), low=(700, 600))
    assert chain.errors == []


def test_model_incomplete_pixel():
    chain = Ws2812Chain()
    wave(chain, [1] * 30)
    assert any("30 bits" in e for _, e in chain.errors)
    assert chain.frames == [[0xFFFFFF]]


# ======================================================================
# 2. Program, on the ISS
# ======================================================================
PROG = asm.assemble_file(ROOT / "tools" / "programs" / "ws2812.haay")
DATA_PIN = 5


def run_program(pixels, gap_after=None, gap_clocks=8000, clkdiv=3, cycles=None):
    """Runs the program on the ISS, gives DATA_PIN to the model. gap_after: after this many pixels
    are written to the FIFO the host does not write for gap_clocks (the pixels in the FIFO
    are sent, then the line stays low), then continues."""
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
    """ws2812.haay: 0 bit 15 clocks (375 ns) high, 1 bit 30 (750 ns); every bit 45 clocks
    (1.125 us), at the LED boundaries too."""
    _, line = run_program([0xA5F00F, 0x5A0FF0, 0x00FF00])
    rises = [i for i in range(1, len(line)) if line[i] and not line[i - 1]]
    falls = [i for i in range(1, len(line)) if line[i - 1] and not line[i]]
    assert len(rises) == 72
    assert {f - r for r, f in zip(rises, falls)} == {15, 30}
    assert {b - a for a, b in zip(rises, rises[1:])} == {45}


def test_program_latch_when_fifo_runs_empty():
    """If the host waits 200 us: the 2 LEDs in the FIFO go (54 us), the line stays low > 50 us,
    the LEDs latch the first group, then the second group comes."""
    chain, _ = run_program([0x111111, 0x222222, 0x333333, 0x444444], gap_after=2)
    assert chain.errors == []
    assert chain.frames == [[0x111111, 0x222222], [0x333333, 0x444444]]


def test_host_underrun_is_detected():
    """If the host waits 90 us the line stays low only ~37 us: not a reset, not a bit.
    Garbled image on real LEDs; the model reports this as a timing error."""
    chain, _ = run_program([0x111111, 0x222222, 0x333333], gap_after=2, gap_clocks=3600)
    assert len(chain.errors) == 1 and "low time" in chain.errors[0][1]


def test_program_idle_line_low():
    """ws2812.haay: no bits are sent while there is no data; the line is low."""
    chain, line = run_program([], cycles=3000)
    assert not any(line) and chain.frames == [] and chain.errors == []


@pytest.mark.parametrize("clkdiv", [2, 4])
def test_wrong_clkdiv_is_detected(clkdiv):
    """The model reports a waveform produced with a wrong CLKDIV as a timing error."""
    chain, _ = run_program([0xA5F00F], clkdiv=clkdiv)
    assert chain.errors
