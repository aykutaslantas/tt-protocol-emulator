# SPDX-License-Identifier: Apache-2.0
"""I2S TX (core): i2s_tx.haay, 40 MHz, CLKDIV 4 + 87/256 (48 kHz). BCLK uo_out[0], LRCLK [1], SD [2]."""

import os
import sys

import cocotb
from cocotb.triggers import ClockCycles, FallingEdge
from cocotb.utils import get_sim_time

HERE = os.path.dirname(__file__)
sys.path.insert(0, os.path.join(HERE, "..", "common"))
sys.path.insert(0, os.path.join(HERE, "..", "..", "tools"))

import asm                                                    # noqa: E402
from models import i2s                                        # noqa: E402
from protoemu import pack_clkdiv, pack_pinctrl_v1             # noqa: E402
from test_core import NSM, configure, feeder, load_program, setup  # noqa: E402

PROG = asm.assemble_file(os.path.join(HERE, "..", "..", "tools", "programs", "i2s_tx.haay"))
BCLK, WS, SD = 0, 1, 2


async def pad(dut, line):
    while True:
        await FallingEdge(dut.clk)
        d, v = int(dut.pins_driven.value), int(dut.pins_out.value)
        bit = lambda p, idle: (v >> p) & 1 if (d >> p) & 1 else idle   # noqa: E731
        line.step(get_sim_time(unit="ns"), bit(BCLK, 1), bit(WS, 0), bit(SD, 0))


@cocotb.test(timeout_time=20, timeout_unit="ms")
async def test_i2s_frames(dut):
    """Eight stereo frames without a gap; the model decodes them and checks the clock."""
    frames = [(0x8001, 0x7FFE), (0x0000, 0xFFFF), (0x1234, 0xABCD), (0xFFFF, 0x0000),
              (0x5555, 0xAAAA), (0x0001, 0x8000), (0xDEAD, 0xBEEF), (0x0F0F, 0xF0F0)]
    line = i2s.I2sLine()
    await setup(dut, 25000, "ps")
    await load_program(dut, PROG.words)
    dut.cfg_execctrl.value = PROG.execctrl
    pc = pack_pinctrl_v1(out_base=SD, out_count=1, set_base=BCLK, set_count=2, shiftdir=1)
    await configure(dut, [pack_clkdiv(*i2s.CLKDIV)] * NSM, [pc] + [0] * (NSM - 1))
    cocotb.start_soon(pad(dut, line))
    await ClockCycles(dut.clk, 4)
    await FallingEdge(dut.clk)
    dut.sm_en.value = 1
    await feeder(dut, {0: i2s.build(frames)})
    await ClockCycles(dut.clk, 900 * 7)
    assert line.decode() == frames
    assert line.errors == [], line.errors
    assert line.gaps() == [], line.gaps()
