# SPDX-License-Identifier: Apache-2.0
"""
pulse_capture tests (core level): edge timestamps with the shared cycle counter.

Program: tools/programs/pulse_capture.haay (compiled with the assembler). Source and decoder:
test/common/models/pulse.py (the same file is also used in the ISS tests).
Clock 40 MHz. The core's inputs arrive synchronized (the synchronizer is in project.v), so
an edge is read with IN 1 clock after it is driven.
"""

import os
import random
import sys

import cocotb
from cocotb.triggers import FallingEdge

HERE = os.path.dirname(__file__)
sys.path.insert(0, os.path.join(HERE, "..", "common"))
sys.path.insert(0, os.path.join(HERE, "..", "..", "tools"))

import asm                                                    # noqa: E402
from models.pulse import CNT_MASK, PulseSource, decode, widths  # noqa: E402
from protoemu import pack_clkdiv, pack_pinctrl_v1             # noqa: E402
from test_core import NSM, configure, load_program, rx_word, setup  # noqa: E402

PROG = asm.assemble_file(os.path.join(HERE, "..", "..", "tools", "programs",
                                      "pulse_capture.haay"))
CLK_PS = 25000                                                # 40 MHz


def pulse_pinctrl(pin):
    """in_base = input pin, in_shiftdir = 1 (header of pulse_capture.haay)."""
    return pack_pinctrl_v1(out_count=0, set_count=0, in_base=pin, in_shiftdir=1)


async def start(dut, pins, clkdiv=1, cnt0=None):
    """cnt0: set the counter to this value (to test wrapping and the top bit)."""
    await setup(dut, CLK_PS, "ps")
    if cnt0 is not None:
        dut.cycle_cnt.value = cnt0           # on the falling edge: valid on the next rising edge
    await load_program(dut, PROG.words)
    pinctrls = [pulse_pinctrl(pins[i]) if i < len(pins) else 0 for i in range(NSM)]
    dut.cfg_execctrl.value = sum(PROG.execctrl << (32 * i) for i in range(len(pins)))
    await configure(dut, [pack_clkdiv(clkdiv)] * NSM, pinctrls)
    dut.sm_en.value = (1 << len(pins)) - 1


async def drive(dut, sources, clocks):
    """On every falling edge writes the source levels to pins_in. For every edge of every source
    records the core's counter at that moment: {pin: [(clock, level, counter), ...]}."""
    seen = {pin: [] for pin in sources}
    prev = {pin: 0 for pin in sources}
    for clock in range(clocks):
        word = 0
        for pin, src in sources.items():
            lvl = src.level(clock)
            word |= lvl << pin
            if lvl != prev[pin]:
                seen[pin].append((clock, lvl, int(dut.cycle_cnt.value)))
                prev[pin] = lvl
        dut.pins_in.value = word
        await FallingEdge(dut.clk)
    return seen


async def collect(dut, sms, out):
    """Host: every clock reads one word from one of the non-empty RX FIFOs (the core has a single
    pop bus, one bit per SM)."""
    while True:
        empty = int(dut.rx_empty.value)
        pop = 0
        for sm in sms:
            if not (empty >> sm) & 1:
                out[sm].append(rx_word(dut, sm))
                pop |= 1 << sm
        dut.rx_pop.value = pop
        await FallingEdge(dut.clk)
        dut.rx_pop.value = 0


def true_widths(src):
    return [(lvl, t1 - t0) for (t0, lvl), (t1, _) in zip(src.edges, src.edges[1:])]


@cocotb.test(timeout_time=5, timeout_unit="ms")
async def test_pulse_widths(dut):
    """Random pulses (high >= 4, low >= 3 clocks), including the shortest: every width is measured
    exactly, the time of each edge is the counter value 1 clock after it is driven. The counter
    starts near wrapping: it wraps at 2^24 during the measurement."""
    rng = random.Random(7)
    pulses = [(rng.randint(4, 400), rng.randint(3, 400)) for _ in range(25)] + [(4, 3)] * 3
    src = PulseSource(pulses, start=50)
    await start(dut, [2], cnt0=CNT_MASK - 4000)
    words = {0: []}
    cocotb.start_soon(collect(dut, [0], words))
    seen = await drive(dut, {2: src}, src.end + 100)

    edges = decode(words[0])
    assert widths(edges) == true_widths(src)
    assert [(lvl, (cnt + 1) & CNT_MASK) for _, lvl, cnt in seen[2]] == edges
    assert not (int(dut.rx_overflow.value) & 1)
    times = [t for _, t in edges]
    assert max(times) > 1 << 23 and any(b < a for a, b in zip(times, times[1:]))  # wrapped


@cocotb.test(timeout_time=5, timeout_unit="ms")
async def test_two_sms_one_time_axis(dut):
    """Two SMs run the same program on different pins; the second pin follows the first 37 clocks
    behind. Thanks to the shared counter every pair of edges gives exactly a 37 clock difference."""
    delay = 37
    pulses = [(40, 60), (5, 3), (123, 77), (9, 400)]
    a, b = PulseSource(pulses, start=30), PulseSource(pulses, start=30 + delay)
    await start(dut, [1, 9])
    words = {0: [], 1: []}
    cocotb.start_soon(collect(dut, [0, 1], words))
    await drive(dut, {1: a, 9: b}, b.end + 100)

    ea, eb = decode(words[0]), decode(words[1])
    assert len(ea) == len(eb) == 2 * len(pulses)
    assert [(lb, (tb - ta) & CNT_MASK) for (_, ta), (lb, tb) in zip(ea, eb)] == \
        [(lvl, delay) for _, lvl in a.edges]


@cocotb.test(timeout_time=5, timeout_unit="ms")
async def test_clkdiv_resolution(dut):
    """CLKDIV 5: the measured widths are multiples of 5 and really differ by less than 5 clocks."""
    div = 5
    rng = random.Random(11)
    pulses = [(rng.randint(4 * div, 60 * div), rng.randint(3 * div, 60 * div)) for _ in range(10)]
    src = PulseSource(pulses, start=40)
    await start(dut, [4], clkdiv=div)
    words = {0: []}
    cocotb.start_soon(collect(dut, [0], words))
    await drive(dut, {4: src}, src.end + 50 * div)

    got = widths(decode(words[0]))
    assert len(got) == len(true_widths(src))
    for (lvl, m), (tlvl, t) in zip(got, true_widths(src)):
        assert lvl == tlvl and m % div == 0 and abs(m - t) < div, (m, t)
