# SPDX-License-Identifier: Apache-2.0
"""
TDM audio at core level: tdm_tx.haay with the words and the receiver model of
test/common/models/tdm.py, 8 slots of 16 bits at 8 kHz. CLK, SYNC, DATA on uo_out[2:0].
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
from models import tdm                                        # noqa: E402
from protoemu import pack_clkdiv, pack_pinctrl_v1             # noqa: E402
from test_core import NSM, configure, feeder, load_program, setup  # noqa: E402

PROG = asm.assemble_file(os.path.join(HERE, "..", "..", "tools", "programs", "tdm_tx.haay"))
CLK, SYNC, DATA = 0, 1, 2
SLOT = 625                                                    # clocks per word


async def pads(dut, line):
    while True:
        await FallingEdge(dut.clk)
        level = int(dut.pins_out.value) & int(dut.pins_driven.value)
        line.step(get_sim_time(unit="ns"), *((level >> p) & 1 for p in (CLK, SYNC, DATA)))


@cocotb.test(timeout_time=20, timeout_unit="ms")
async def test_tdm_frames(dut):
    """Four frames without a gap; the model sees no error."""
    frames = [(0x8001, 0x7FFE, 0x1234, 0xABCD, 0xFFFF, 0x0000, 0xDEAD, 0x0F0F),
              (0x0000, 0xFFFF, 0x5555, 0xAAAA, 0x0001, 0x8000, 0xBEEF, 0xF0F0),
              tuple(0x3000 + 0x111 * s for s in range(8)),
              tuple(0x4000 + 0x111 * s for s in range(8))]
    line = tdm.TdmLine()
    await setup(dut, 25000, "ps")
    await load_program(dut, PROG.words)
    dut.cfg_execctrl.value = PROG.execctrl_for(side_base=CLK)
    pc = pack_pinctrl_v1(out_base=SYNC, out_count=2, set_base=CLK, set_count=3, shiftdir=0)
    await configure(dut, [pack_clkdiv(*tdm.CLKDIV)] * NSM, [pc] + [0] * (NSM - 1))
    cocotb.start_soon(pads(dut, line))
    await ClockCycles(dut.clk, 4)
    await FallingEdge(dut.clk)
    dut.sm_en.value = 1
    await feeder(dut, {0: tdm.build(frames)})
    await ClockCycles(dut.clk, 6 * SLOT)                      # FIFO and the running word
    assert line.decode() == frames
    assert line.errors == [], line.errors
