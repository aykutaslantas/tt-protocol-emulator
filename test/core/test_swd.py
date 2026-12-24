# SPDX-License-Identifier: Apache-2.0
"""
SWD host tests (core level).

Program: tools/programs/swd.haay (compiled with the assembler). The other side: the SWD target model
test/common/models/swd.py (the same model is also used in the ISS and system tests).
SWCLK on uo_out[0], SWDIO on uio[0] (pull-up). Clock 40 MHz. The chip's two-stage input
synchronizer (project.v) is not in the core; the pad model models SWDIO delayed by 2 clocks.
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
from models import swd                                        # noqa: E402
from protoemu import pack_clkdiv, pack_pinctrl_v1             # noqa: E402
from test_core import NSM, configure, feeder, load_program, rx_read, setup  # noqa: E402

PROG = asm.assemble_file(os.path.join(HERE, "..", "..", "tools", "programs", "swd.haay"))
CLK_PS = 25000                            # 40 MHz
SWCLK, SWDIO = 0, 8
DPIDR = 0x2BA01477


async def pads(dut, target, edges):
    """Every clock: SWCLK and the value the chip drives on SWDIO to the target; the line value
    to pins_in with a 2 clock delay. The SWCLK edges (clock count, level) to edges."""
    clock, prev, sync = 0, 0, [1, 1]
    while True:
        await FallingEdge(dut.clk)
        clock += 1
        driven, value = int(dut.pins_driven.value), int(dut.pins_out.value)
        clk = (value >> SWCLK) & 1 if (driven >> SWCLK) & 1 else 0
        if clk != prev:
            edges.append((clock, clk))
            prev = clk
        host = (value >> SWDIO) & 1 if (driven >> SWDIO) & 1 else None
        drive = target.step(get_sim_time(unit="ns"), clk, host)
        line = host if host is not None else (1 if drive is None else drive)
        sync.append(line)
        dut.pins_in.value = sync.pop(0) << SWDIO


class Host:
    """Reads one RX word for every command word; looks at the ACK to decide on the data phase."""

    def __init__(self, dut, div):
        self.dut, self.div = dut, div

    async def send(self, words):
        await FallingEdge(self.dut.clk)
        cocotb.start_soon(feeder(self.dut, {0: list(words)}))
        return await rx_read(self.dut, 0, len(words), timeout=600 * self.div * len(words))

    async def header(self, apndp, rnw, addr):
        return swd.sample((await self.send(swd.header(apndp, rnw, addr)))[2], 3)

    async def read(self, apndp, addr):
        ack = await self.header(apndp, 1, addr)
        if ack != swd.ACK_OK:
            await self.send([swd.release(1)])
            return ack, None
        rx = await self.send(swd.read_data())
        assert swd.sample(rx[1], 1) == swd.parity(rx[0]), "read parity"
        return ack, rx[0]

    async def write(self, apndp, addr, value):
        ack = await self.header(apndp, 0, addr)
        await self.send(swd.write_data(value) if ack == swd.ACK_OK else [swd.release(1)])
        return ack


async def start(dut, target, div=1):
    await setup(dut, CLK_PS, "ps")
    await load_program(dut, PROG.words)
    dut.cfg_execctrl.value = PROG.execctrl                    # wrap
    pinctrl = pack_pinctrl_v1(out_base=SWDIO, out_count=1, set_base=SWCLK, set_count=1,
                              shiftdir=0, in_base=SWDIO, in_shiftdir=0)
    await configure(dut, [pack_clkdiv(div)] * NSM, [pinctrl] + [0] * (NSM - 1))
    edges = []
    cocotb.start_soon(pads(dut, target, edges))
    await ClockCycles(dut.clk, 4)
    await FallingEdge(dut.clk)
    dut.sm_en.value = 1
    return Host(dut, div), edges


@cocotb.test(timeout_time=5, timeout_unit="ms")
async def test_swd_dpidr_timing(dut):
    """CLKDIV 1: line reset, DPIDR. SWCLK period 8 clocks (5 MHz) within a command, high 3; the
    target sees no setup/hold or width violation, the read is correct even if it drives SWDIO 75 ns
    later."""
    target = swd.SwdTarget(DPIDR, t_v=75, t_setup=75, t_hold=75, t_high=75, t_low=125)
    host, edges = await start(dut, target)
    await host.send(swd.line_reset())
    assert await host.read(0, swd.DP_IDCODE) == (swd.ACK_OK, DPIDR)
    assert target.errors == [], target.errors
    rises = [c for c, v in edges if v == 1]
    highs = {f - r for (r, v), (f, _) in zip(edges, edges[1:]) if v == 1}
    assert highs == {3}
    assert min(b - a for a, b in zip(rises, rises[1:])) == 8


@cocotb.test(timeout_time=20, timeout_unit="ms")
async def test_swd_access_clkdiv8(dut):
    """CLKDIV 8: switch from JTAG to SWD, DP write/read, write to the AP (one WAIT), posted AP
    read and RDBUFF."""
    target = swd.SwdTarget(DPIDR, require_switch=True, waits=1)
    host, _ = await start(dut, target, div=8)
    await host.send(swd.switch_to_swd())
    assert await host.read(0, swd.DP_IDCODE) == (swd.ACK_OK, DPIDR)
    assert await host.write(0, swd.DP_CTRL_STAT, 0x50000000) == swd.ACK_OK
    assert await host.read(0, swd.DP_CTRL_STAT) == (swd.ACK_OK, 0x50000000)
    assert await host.write(1, 0x4, 0xDEADBEEF) == swd.ACK_WAIT
    assert await host.write(1, 0x4, 0xDEADBEEF) == swd.ACK_OK
    assert (await host.read(1, 0x4))[0] == swd.ACK_OK
    assert await host.read(0, swd.DP_RDBUFF) == (swd.ACK_OK, 0xDEADBEEF)
    assert target.errors == [], target.errors
