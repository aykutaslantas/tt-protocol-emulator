# SPDX-License-Identifier: Apache-2.0
"""
EM4100 tag at core level: spdif_tx.haay (unchanged) with the words of
test/common/models/em4100.py, 256 times faster than the 512 us bit; the real rate runs in the
ISS test and in the whole-chip test. Data pin: uo_out[0].
"""

import os
import sys

import cocotb
from cocotb.triggers import ClockCycles, FallingEdge

HERE = os.path.dirname(__file__)
sys.path.insert(0, os.path.join(HERE, "..", "common"))
sys.path.insert(0, os.path.join(HERE, "..", "..", "tools"))

from models import em4100                                     # noqa: E402
from protoemu import pack_clkdiv, pack_pinctrl_v1             # noqa: E402
from test_core import NSM, configure, feeder, load_program, setup  # noqa: E402
from test_spdif import PROG, pad                              # noqa: E402


@cocotb.test(timeout_time=20, timeout_unit="ms")
async def test_em4100_three_repetitions(dut):
    """A tag code three times without a gap; the model sees no error."""
    tag = 0x3A5C0F1E27
    line = em4100.TagLine(em4100.FAST_BIT_NS)
    await setup(dut, 25000, "ps")
    await load_program(dut, PROG.words)
    dut.cfg_execctrl.value = PROG.execctrl
    pc = pack_pinctrl_v1(out_base=0, out_count=1, set_base=0, set_count=1, shiftdir=0)
    await configure(dut, [pack_clkdiv(*em4100.FAST)] * NSM, [pc] + [0] * (NSM - 1))
    cocotb.start_soon(pad(dut, line))
    await ClockCycles(dut.clk, 4)
    await FallingEdge(dut.clk)
    dut.sm_en.value = 1
    await feeder(dut, {0: em4100.build(tag, repeat=3)})
    await ClockCycles(dut.clk, em4100.FAST[0] * (64 * 5 + 16))     # FIFO and the running word
    assert line.decode() == [tag] * 3
    assert line.errors == [], line.errors
