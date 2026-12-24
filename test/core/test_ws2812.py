# SPDX-License-Identifier: Apache-2.0
"""
WS2812 tests (core level, ISA v1).

Program: tools/programs/ws2812.haay (compiled with the assembler). The other side: the LED chain
model test/common/models/ws2812.py (the same model is also used in the ISS tests).
The clock is the chip's real frequency, 40 MHz; CLKDIV 3 -> 15 ticks = 45 clocks = 1.125 us / bit.
Two SMs run the same program (same imem addresses) with different pins: only PINCTRL differs.
"""

import os
import sys

import cocotb
from cocotb.triggers import ClockCycles, FallingEdge
from cocotb.utils import get_sim_time

HERE = os.path.dirname(__file__)
sys.path.insert(0, os.path.join(HERE, "..", "common"))
sys.path.insert(0, os.path.join(HERE, "..", "..", "tools"))

import asm                                                    # noqa: E402
from models.ws2812 import Ws2812Chain, monitor               # noqa: E402
from protoemu import pack_clkdiv, pack_pinctrl_v1             # noqa: E402
from test_core import NSM, configure, feeder, load_program, setup  # noqa: E402

PROG = asm.assemble_file(os.path.join(HERE, "..", "..", "tools", "programs", "ws2812.haay"))
CLK_PS = 25000                       # 40 MHz (as in the system tests; cocotb needs an even period)
LED_CLOCKS = 24 * 45                 # one LED: 27 us


def ws2812_pinctrl(pin):
    """OUT group = SET group = data pin, MSB first (header of ws2812.haay)."""
    return pack_pinctrl_v1(out_base=pin, out_count=1, set_base=pin, set_count=1, shiftdir=1)


async def start(dut, pins):
    """Load the program, start the given SMs with the given pins; one chain model per SM."""
    await setup(dut, CLK_PS, "ps")      # the chip's real clock: WS2812 timing is absolute (ns)
    await load_program(dut, PROG.words)
    pinctrls = [ws2812_pinctrl(pins[i]) if i < len(pins) else 0 for i in range(NSM)]
    await configure(dut, [pack_clkdiv(3)] * NSM, pinctrls)
    chains = []
    for pin in pins:
        chain = Ws2812Chain()
        cocotb.start_soon(monitor(dut.pins_out, pin, chain))
        chains.append(chain)
    dut.sm_en.value = (1 << len(pins)) - 1
    return chains


def finish(chains):
    t = get_sim_time(unit="ns")
    for chain in chains:
        chain.finish(t)


def words(pixels):
    """Host: TX_WORDS, one word per LED, GRB [31:8]."""
    return [p << 8 for p in pixels]


@cocotb.test(timeout_time=5, timeout_unit="ms")
async def test_ws2812_chain(dut):
    """8 LEDs: colors correct, no timing error, every bit exactly 45 clocks (1.125 us), high 15/30
    clocks."""
    pixels = [0xFF0000, 0x00FF00, 0x0000FF, 0xA5F00F, 0x123456, 0x000000, 0xFFFFFF, 0x010080]
    (chain,) = await start(dut, [5])
    await feeder(dut, {0: words(pixels)})
    await ClockCycles(dut.clk, len(pixels) * LED_CLOCKS + 6000)
    finish([chain])

    assert chain.errors == [], chain.errors
    assert chain.frames == [pixels]
    # ns -> clock: every bit exactly 45 clocks, high time 15 (0) or 30 (1) clocks
    clocks = lambda ns: round(ns * 1000 / CLK_PS)                         # noqa: E731
    rises = [r for r, _ in chain.pulses]
    assert {clocks(b - a) for a, b in zip(rises, rises[1:])} == {45}
    assert {clocks(h) for _, h in chain.pulses} == {15, 30}


@cocotb.test(timeout_time=5, timeout_unit="ms")
async def test_ws2812_two_chains_concurrent(dut):
    """Two SMs, same program, two chains (uo_out[5] and uio[4]): they do not affect each other."""
    a = [0x112233, 0x445566, 0x778899, 0xAABBCC, 0xDDEEFF]
    b = [0xFEDCBA, 0x987654, 0x3210FF]
    chains = await start(dut, [5, 12])
    await feeder(dut, {0: words(a), 1: words(b)})
    await ClockCycles(dut.clk, len(a) * LED_CLOCKS + 6000)
    finish(chains)

    assert [c.errors for c in chains] == [[], []]
    assert chains[0].frames == [a]
    assert chains[1].frames == [b]


@cocotb.test(timeout_time=5, timeout_unit="ms")
async def test_ws2812_two_updates(dut):
    """The host waits between two updates: the line stays low > 50 us, two separate latches."""
    first, second = [0x0F0F0F, 0xF0F0F0], [0x00FF00, 0xFF0000, 0x0000FF]
    (chain,) = await start(dut, [5])
    await feeder(dut, {0: words(first)})
    await ClockCycles(dut.clk, len(first) * LED_CLOCKS + 6000)       # 150 us gap
    await FallingEdge(dut.clk)
    await feeder(dut, {0: words(second)})
    await ClockCycles(dut.clk, len(second) * LED_CLOCKS + 6000)
    finish([chain])

    assert chain.errors == []
    assert chain.frames == [first, second]
