# SPDX-License-Identifier: Apache-2.0
"""
CAN TX tests (core level): can_tx.haay, 40 MHz, CLKDIV 10 (500 kbit/s).
Line model: test/common/models/can.py (same as the ISS and system tests). CAN TX pin is uo_out[0].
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
from models import can                                        # noqa: E402
from protoemu import pack_clkdiv, pack_pinctrl_v1             # noqa: E402
from test_core import NSM, configure, feeder, load_program, setup  # noqa: E402

PROG = asm.assemble_file(os.path.join(HERE, "..", "..", "tools", "programs", "can_tx.haay"))


async def pad(dut, bus):
    while True:
        await FallingEdge(dut.clk)
        driven, value = int(dut.pins_driven.value), int(dut.pins_out.value)
        bus.step(get_sim_time(unit="ns"), (value & 1) if driven & 1 else 1)


async def send(dut, ident, data, bus):
    bits = can.build_frame(ident, data)
    await setup(dut, 25000, "ps")
    await load_program(dut, PROG.words)
    dut.cfg_execctrl.value = PROG.execctrl
    pc = pack_pinctrl_v1(out_base=0, out_count=1, set_base=0, set_count=1, shiftdir=0)
    await configure(dut, [pack_clkdiv(10)] * NSM, [pc] + [0] * (NSM - 1))
    cocotb.start_soon(pad(dut, bus))
    await ClockCycles(dut.clk, 4)
    await FallingEdge(dut.clk)
    dut.sm_en.value = 1
    await feeder(dut, {0: can.words(bits)})
    await ClockCycles(dut.clk, 80 * (len(bits) + 5))


@cocotb.test(timeout_time=20, timeout_unit="ms")
async def test_can_frames(dut):
    """Three frames in the same run: one with many stuff bits, empty data, normal; the model sees no
    error."""
    for ident, data in ((0x000, b"\x00" * 8), (0x7FF, b""), (0x123, b"\x55\xAA")):
        bus = can.CanBus()
        await send(dut, ident, data, bus)
        assert bus.decode() == (ident, data)
        assert bus.errors == [], bus.errors
