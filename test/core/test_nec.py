# SPDX-License-Identifier: Apache-2.0
"""
NEC IR tests at core level: nec_tx.haay with the words of test/common/models/nec.py.
CLKDIV 10 (35 times faster than the real 38 kHz carrier; the model scales its times by the
same factor). The real carrier runs in the ISS test and in the whole-chip test.
IR pin: uo_out[0].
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
from models import nec                                        # noqa: E402
from protoemu import pack_clkdiv, pack_pinctrl_v1             # noqa: E402
from test_core import NSM, configure, feeder, load_program, setup  # noqa: E402

PROG = asm.assemble_file(os.path.join(HERE, "..", "..", "tools", "programs", "nec_tx.haay"))
DIV = 10


async def pad(dut, line):
    while True:
        await FallingEdge(dut.clk)
        driven, value = int(dut.pins_driven.value), int(dut.pins_out.value)
        line.step(get_sim_time(unit="ns"), (value & 1) if driven & 1 else 0)


@cocotb.test(timeout_time=20, timeout_unit="ms")
async def test_nec_frame_and_repeat(dut):
    """A frame and a repeat code, 108 ms apart (scaled); the model sees no error."""
    items = [("frame", 0x5A, 0x3C), ("repeat",)]
    words = nec.build(items)
    line = nec.NecLine(nec.tick_ns(DIV))
    await setup(dut, 25000, "ps")
    await load_program(dut, PROG.words)
    dut.cfg_execctrl.value = PROG.execctrl
    pc = pack_pinctrl_v1(out_base=0, out_count=1, set_base=0, set_count=1, shiftdir=0)
    await configure(dut, [pack_clkdiv(DIV)] * NSM, [pc] + [0] * (NSM - 1))
    cocotb.start_soon(pad(dut, line))
    await ClockCycles(dut.clk, 4)
    await FallingEdge(dut.clk)
    dut.sm_en.value = 1
    await feeder(dut, {0: words})
    await ClockCycles(dut.clk, DIV * (nec.duration_ticks(words) + 16))
    assert line.decode() == items
    assert line.errors == [], line.errors
