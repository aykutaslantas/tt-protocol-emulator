# SPDX-License-Identifier: Apache-2.0
"""
pulse_capture.haay tests (pytest): python -m pytest tools/tests

The program runs on the ISS, at chip level (2 clock input synchronizer); the shared cycle counter is
given to step() every clock (clocks since reset, optionally with a starting value).
Source and decoder: test/common/models/pulse.py (the RTL test uses the same file).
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
PIN = 3                                   # physical input pin (in_base)
LATENCY = 2                               # input synchronizer (isa.md 3.7)
CNT0 = 0x55_5555                          # counter value at enable (a random point)


def clkdiv(integer, frac=0):
    return (integer << 16) | (frac << 8)


def run(pulses, clk=clkdiv(1), start=100, cnt0=CNT0, read=True, tail=200):
    """Gives the source to the SM, the host reads the RX FIFO every clock (read=False: never reads).
    Returns: (RX words, source, last state, SM)."""
    src = PulseSource(pulses, start=start)
    sm = Sm(input_latency=LATENCY)
    sm.imem_write(0, PROG.words)
    sm.set_clkdiv(clk)
    sm.set_pinctrl((PIN << 23) | (1 << 31))          # in_base = PIN, in_shiftdir = 1
    sm.set_execctrl(PROG.execctrl)
    for clock in range(-5, 0):                       # disabled: the synchronizer sees the line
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
    """CLKDIV 1: random pulses (high >= 4, low >= 3 clocks) are measured exactly."""
    rng = random.Random(seed)
    pulses = [(rng.randint(4, 300), rng.randint(3, 300)) for _ in range(20)] + [(4, 3), (5, 3)]
    words, src, st, _ = run(pulses)
    assert not st.rx_overflow
    edges = decode(words)
    assert [lvl for lvl, _ in edges] == [lvl for _, lvl in src.edges]
    assert widths(edges) == true_widths(src)


def test_time_stamp_offset_is_constant():
    """The time of each edge is the same amount after the real edge: 2 clocks synchronizer + the
    tick of the IN after WAIT = 3 clocks (CLKDIV 1). Same for rising and falling edges."""
    words, src, _, _ = run([(10, 20), (7, 3), (100, 50)])
    offsets = {(t - CNT0 - e) & CNT_MASK for (_, t), (e, _) in zip(decode(words), src.edges)}
    assert offsets == {LATENCY + 1}


@pytest.mark.parametrize("pulse, measured", [((3, 20), (4, 19, 50)), ((20, 2), (20, 3, 49)),
                                            ((1, 20), (4, 17, 50))])
def test_shorter_than_limit_is_measured_long(pulse, measured):
    """Below the limits (high < 4, low < 3 clocks) an edge is seen late: the limits in the program
    header are real. An edge seen late shortens the next interval by the same amount
    (the period is kept), then the measurement is exact again."""
    words, _, _, _ = run([pulse, (50, 50)])
    got = [w for _, w in widths(decode(words))]
    assert got[:3] == list(measured)
    assert sum(got[:3]) == sum(pulse) + 50                     # the drift does not accumulate


@pytest.mark.parametrize("div", [2, 4, 10])
def test_clkdiv_sets_resolution(div):
    """CLKDIV n: edges are seen on ticks; the measured width is a multiple of n and differs
    from the real width by less than n."""
    rng = random.Random(div)
    pulses = [(rng.randint(4 * div, 40 * div), rng.randint(3 * div, 40 * div)) for _ in range(15)]
    words, src, _, _ = run(pulses, clk=clkdiv(div), tail=50 * div)
    got = widths(decode(words))
    assert len(got) == len(true_widths(src))
    for (lvl, m), (tlvl, t) in zip(got, true_widths(src)):
        assert lvl == tlvl and m % div == 0 and abs(m - t) < div, (m, t)


def test_counter_wrap():
    """The counter wraps at 2^24: the raw times of the edges before and after wrapping, the
    difference is still correct."""
    words, src, _, _ = run([(80, 40), (60, 30)], cnt0=CNT_MASK - 150)
    edges = decode(words)
    assert edges[1][1] < edges[0][1] or edges[2][1] < edges[1][1]   # wrapping happened
    assert widths(edges) == true_widths(src)


def test_overflow_without_reads_is_visible():
    """If the host does not read the FIFO holds 4 edges, the later ones are dropped and RX overflow
    becomes 1. The first 4 words held are in order and correct."""
    _, _, st, sm = run([(30, 30)] * 4, read=False)
    assert st.rx_overflow and st.rx_level == 4
    kept = []
    for _ in range(4):
        kept.append(sm.rx_pop())
        sm.step()                                    # one read per clock
    assert widths(decode(kept)) == [(1, 30), (0, 30), (1, 30)]


def test_starts_on_low_level():
    """If the line starts high the first pulse is skipped: the first word is always a rising
    edge."""
    words, src, _, _ = run([(200, 20), (30, 30)], start=-3)     # high before enable
    edges = decode(words)
    assert edges[0][0] == 1
    assert widths(edges) == [(1, 30)]


def test_decoder_reports_lost_word():
    with pytest.raises(ValueError):
        widths([(1, 10), (1, 20)])
    with pytest.raises(ValueError):
        decode([0x0200_0000])
