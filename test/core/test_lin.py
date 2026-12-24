# SPDX-License-Identifier: Apache-2.0
"""
LIN 2.x master at core level: SM0 can_tx.haay (header) and SM1 uart_rx_wrap.haay (bus), both
unchanged, with the words and the bus model of test/common/models/lin.py. TXD on uo_out[0],
RXD on uio[0]. 6.5 times faster than 19200 bit/s; the real rate runs in the ISS test and in
the whole-chip test.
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
from models import lin                                        # noqa: E402
from protoemu import pack_clkdiv, pack_pinctrl_v1             # noqa: E402
from test_core import NSM, configure, feeder, load_program, rx_read, setup  # noqa: E402

PROGRAMS = os.path.join(HERE, "..", "..", "tools", "programs")
TX = asm.assemble_file(os.path.join(PROGRAMS, "can_tx.haay"))
RX = asm.assemble_file(os.path.join(PROGRAMS, "uart_rx_wrap.haay"), base=len(TX))
TXD, RXD = 0, 8
BIT = 320                                                     # clocks


async def pads(dut, bus):
    while True:
        await FallingEdge(dut.clk)
        txd = (int(dut.pins_out.value) & int(dut.pins_driven.value)) >> TXD & 1
        dut.pins_in.value = bus.step(get_sim_time(unit="ns"), txd) << RXD


@cocotb.test(timeout_time=20, timeout_unit="ms")
async def test_lin_two_frames(dut):
    """Two headers, each answered by the slave; the model sees no error."""
    frames = {0x10: b"\x12\x34", 0x2A: b"\x00\xFF\x55\xA5"}
    bus = lin.LinBus(frames, lin.FAST_BIT_NS)
    await setup(dut, 25000, "ps")
    await load_program(dut, TX.words + RX.words)
    dut.cfg_execctrl.value = TX.execctrl | (RX.execctrl << 32)
    tx_pins = pack_pinctrl_v1(out_base=TXD, out_count=1, set_base=TXD, set_count=1, shiftdir=0)
    rx_pins = pack_pinctrl_v1(out_count=0, set_count=0, start_addr=len(TX), in_base=RXD,
                              jmp_pin=RXD, in_shiftdir=0)
    await configure(dut, [pack_clkdiv(*lin.FAST_TX), pack_clkdiv(*lin.FAST_RX)] + [0] * (NSM - 2),
                    [tx_pins, rx_pins] + [0] * (NSM - 2))
    cocotb.start_soon(pads(dut, bus))
    dut.sm_en.value = 0b01                    # TX first: its pin is 0 (dominant) until then
    await ClockCycles(dut.clk, 2 * BIT)
    await FallingEdge(dut.clk)
    dut.sm_en.value = 0b11
    await ClockCycles(dut.clk, 2 * BIT)
    await FallingEdge(dut.clk)
    for ident, data in frames.items():
        await feeder(dut, {0: lin.header(lin.pid(ident))})
        n = len(data)
        rx = await rx_read(dut, 1, n + 3, timeout=int(lin.max_bits(n) * BIT))
        assert lin.decode(ident, rx, n) == data
        await ClockCycles(dut.clk, 3 * BIT)
        await FallingEdge(dut.clk)
    assert bus.log == list(frames)
    assert bus.errors == [], bus.errors
