# SPDX-License-Identifier: Apache-2.0
"""
RC-6 mode 0 at core level: nec_tx.haay (unchanged) with the words of
test/common/models/rc6.py. CLKDIV 10, 37 times faster than the 36 kHz carrier; the real
carrier runs in the ISS test and in the whole-chip test. IR pin: uo_out[0].
"""

import os
import sys

import cocotb
from cocotb.triggers import ClockCycles, FallingEdge

HERE = os.path.dirname(__file__)
sys.path.insert(0, os.path.join(HERE, "..", "common"))
sys.path.insert(0, os.path.join(HERE, "..", "..", "tools"))

from models import rc6                                        # noqa: E402
from protoemu import pack_clkdiv, pack_pinctrl_v1             # noqa: E402
from test_core import NSM, configure, feeder, load_program, setup  # noqa: E402
from test_nec import PROG, pad                                # noqa: E402


@cocotb.test(timeout_time=20, timeout_unit="ms")
async def test_rc6_two_frames(dut):
    """Two key presses (the toggle bit changes); the model sees no error."""
    frames = [(0, 0x5A, 0x3C), (1, 0xC3, 0x0F)]
    words = rc6.build(frames)
    line = rc6.Rc6Line(rc6.FAST_PERIOD_NS)
    await setup(dut, 25000, "ps")
    await load_program(dut, PROG.words)
    dut.cfg_execctrl.value = PROG.execctrl
    pc = pack_pinctrl_v1(out_base=0, out_count=1, set_base=0, set_count=1, shiftdir=0)
    await configure(dut, [pack_clkdiv(*rc6.FAST)] * NSM, [pc] + [0] * (NSM - 1))
    cocotb.start_soon(pad(dut, line))
    await ClockCycles(dut.clk, 4)
    await FallingEdge(dut.clk)
    dut.sm_en.value = 1
    await feeder(dut, {0: words})
    await ClockCycles(dut.clk, rc6.FAST[0] * (rc6.duration_ticks(words[-5:]) + 16))
    assert line.decode() == frames
    assert line.errors == [], line.errors
