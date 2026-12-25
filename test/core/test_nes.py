# SPDX-License-Identifier: Apache-2.0
"""
NES controller at core level: nes_pad.haay with the pad model of test/common/models/nes.py.
LATCH on uo_out[0], CLK on uo_out[1], DATA on uio[0], CLKDIV 40 (1 tick = 1 us). The pad
code models the chip's 2-clock input synchronizer.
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
from models import nes                                        # noqa: E402
from protoemu import pack_clkdiv, pack_pinctrl_v1             # noqa: E402
from test_core import NSM, configure, feeder, load_program, rx_read, setup  # noqa: E402

PROG = asm.assemble_file(os.path.join(HERE, "..", "..", "tools", "programs", "nes_pad.haay"))
DATA = 8
STATES = [{"A"}, {"B", "Start"}, {"Right"}, {"Up", "Left", "Select"}, set()]


async def pads(dut, pad):
    sync = [0, 0]
    while True:
        await FallingEdge(dut.clk)
        level = int(dut.pins_out.value) & int(dut.pins_driven.value)
        data = pad.step(get_sim_time(unit="ns"), level & 1, (level >> 1) & 1)
        sync = [data, sync[0]]
        dut.pins_in.value = sync[1] << DATA


@cocotb.test(timeout_time=5, timeout_unit="ms")
async def test_nes_reads(dut):
    """Five reads with different button states."""
    pad = nes.NesPad(STATES)
    await setup(dut, 25000, "ps")
    await load_program(dut, PROG.words)
    dut.cfg_execctrl.value = PROG.execctrl
    pc = pack_pinctrl_v1(out_base=0, out_count=0, set_base=0, set_count=2, shiftdir=0,
                         in_base=DATA, in_shiftdir=0)
    await configure(dut, [pack_clkdiv(nes.CLKDIV)] * NSM, [pc] + [0] * (NSM - 1))
    cocotb.start_soon(pads(dut, pad))
    await ClockCycles(dut.clk, 4)
    await FallingEdge(dut.clk)
    dut.sm_en.value = 1
    cocotb.start_soon(feeder(dut, {0: [0] * len(STATES)}))
    words = await rx_read(dut, 0, len(STATES), timeout=60000)
    assert [nes.buttons(w) for w in words] == STATES
    assert pad.check() == [], pad.check()
