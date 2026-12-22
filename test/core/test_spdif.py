# SPDX-License-Identifier: Apache-2.0
"""S/PDIF TX (core): spdif_tx.haay, 40 MHz, CLKDIV 4 + 226/256 (32 kHz). Pin uo_out[0]."""

import os
import sys

import cocotb
from cocotb.triggers import ClockCycles, FallingEdge
from cocotb.utils import get_sim_time

HERE = os.path.dirname(__file__)
sys.path.insert(0, os.path.join(HERE, "..", "common"))
sys.path.insert(0, os.path.join(HERE, "..", "..", "tools"))

import asm                                                    # noqa: E402
from models import spdif                                      # noqa: E402
from protoemu import pack_clkdiv, pack_pinctrl_v1             # noqa: E402
from test_core import NSM, configure, feeder, load_program, setup  # noqa: E402

PROG = asm.assemble_file(os.path.join(HERE, "..", "..", "tools", "programs", "spdif_tx.haay"))
SAMPLES = [(0x8001, 0x7FFE), (0x0000, 0xFFFF), (0x1234, 0xABCD), (0xFFFF, 0x0000),
           (0x5555, 0xAAAA), (0x0001, 0x8000), (0xDEAD, 0xBEEF), (0x0F0F, 0xF0F0)]


async def pad(dut, line):
    while True:
        await FallingEdge(dut.clk)
        driven, value = int(dut.pins_driven.value), int(dut.pins_out.value)
        line.step(get_sim_time(unit="ns"), (value & 1) if driven & 1 else 0)


@cocotb.test(timeout_time=20, timeout_unit="ms")
async def test_spdif_subframes(dut):
    """Sixteen subframes without a gap; the model decodes preambles, audio and parity and
    checks every edge against the half-cell grid."""
    line = spdif.SpdifLine()
    await setup(dut, 25000, "ps")
    await load_program(dut, PROG.words)
    dut.cfg_execctrl.value = PROG.execctrl
    pc = pack_pinctrl_v1(out_base=0, out_count=1, set_base=0, set_count=1, shiftdir=0)
    await configure(dut, [pack_clkdiv(*spdif.CLKDIV)] * NSM, [pc] + [0] * (NSM - 1))
    cocotb.start_soon(pad(dut, line))
    await ClockCycles(dut.clk, 4)
    await FallingEdge(dut.clk)
    dut.sm_en.value = 1
    await feeder(dut, {0: spdif.build(SAMPLES)})
    await ClockCycles(dut.clk, 700 * 12)
    got = line.decode()
    assert [g[1] for g in got] == [x for pair in SAMPLES for x in pair]
    assert [g[0] for g in got] == ["B", "W"] + ["M", "W"] * 7
    assert line.errors == [], line.errors
