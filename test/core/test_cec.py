# SPDX-License-Identifier: Apache-2.0
"""
HDMI-CEC tests (core level, ISA v1).

Program: tools/programs/cec.haay (compiled with the assembler). The other side: the CEC follower
model test/common/models/cec.py (the same model is also used in the ISS tests).
The line is open-drain: the SM with pindirs, the followers with their own pulls pull it to 0.
The program depends only on the tick (1 tick = 50 us; on the chip 40 MHz and CLKDIV 2000). Since a
CEC message takes tens of ms, the simulation uses a 1 MHz clock and CLKDIV 50: the same tick, 40
times fewer clocks. The shortest scenario (polling) also runs once with the chip's real setting: 40
MHz and CLKDIV 2000 (about 1.2 million clocks).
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
from models.cec import CecFollower                            # noqa: E402
from protoemu import pack_clkdiv, pack_pinctrl_v1             # noqa: E402
from test_core import NSM, configure, feeder, load_program, rx_read, setup  # noqa: E402

PROG = asm.assemble_file(os.path.join(HERE, "..", "..", "tools", "programs", "cec.haay"))
CEC = 10                                  # uio[2]
CLK_NS = 1000                             # 1 MHz
BLOCK_MS = 24                             # 10 bits x 2.4 ms


async def bus(dut, devices):
    pulls = [False] * len(devices)
    while True:
        await FallingEdge(dut.clk)
        driven = (int(dut.pins_driven.value) >> CEC) & 1
        value = (int(dut.pins_out.value) >> CEC) & 1
        line = 0 if (driven and not value) or any(pulls) else 1
        dut.pins_in.value = line << CEC
        t = get_sim_time(unit="ns")       # model time: ns (independent of the clock)
        pulls = [d.step(t, line) for d in devices]


async def start(dut, devices, period_ps=CLK_NS * 1000, clkdiv=50):
    """period_ps / clkdiv: 1 tick = 50 us must hold (1 MHz / 50 or 40 MHz / 2000)."""
    assert period_ps * clkdiv == 50_000_000
    await setup(dut, period_ps, "ps")
    dut.pins_in.value = 1 << CEC          # idle line is high (pull-up); the SMs are still disabled
    await load_program(dut, PROG.words)
    pinctrl = pack_pinctrl_v1(out_base=CEC, out_count=1, set_base=CEC, set_count=1, shiftdir=1,
                              in_base=CEC, in_shiftdir=1)
    await configure(dut, [pack_clkdiv(clkdiv)] * NSM, [pinctrl] + [0] * (NSM - 1))
    cocotb.start_soon(bus(dut, devices))
    await ClockCycles(dut.clk, 4)
    await FallingEdge(dut.clk)
    dut.sm_en.value = 1


def block_word(byte, eom):
    bits = (byte << 2) | (int(eom) << 1) | 1                  # ACK: the initiator sends 1
    return (~bits & 0x3FF) << 21


async def send(dut, blocks, clocks_per_ms=1000):
    """START + blocks back to back; the RX word of each block (10 sampled bits)."""
    words = [1 << 31] + [block_word(b, i == len(blocks) - 1) for i, b in enumerate(blocks)]
    cocotb.start_soon(feeder(dut, {0: words}))
    rx = await rx_read(dut, 0, len(blocks),
                       timeout=clocks_per_ms * (5 + len(blocks) * BLOCK_MS))
    await ClockCycles(dut.clk, 5 * clocks_per_ms)
    return rx


@cocotb.test(timeout_time=250, timeout_unit="ms")
async def test_cec_directed_frame(dut):
    """4 -> 0 Image View On: the TV ACKs both blocks; no timing error."""
    tv = CecFollower(address=0)
    await start(dut, [tv])
    rx = await send(dut, [0x40, 0x04])
    assert [w & 1 for w in rx] == [0, 0]
    assert [(w >> 2) & 0xFF for w in rx] == [0x40, 0x04]
    f = tv.frames[0]
    assert (f.initiator, f.destination, f.data) == (4, 0, [0x04])
    assert tv.errors == [], tv.errors


@cocotb.test(timeout_time=250, timeout_unit="ms")
async def test_cec_polling_absent_device(dut):
    """Polling an empty address: no ACK."""
    tv = CecFollower(address=0)
    await start(dut, [tv])
    rx = await send(dut, [0x45])
    assert [w & 1 for w in rx] == [1]
    assert tv.errors == []


@cocotb.test(timeout_time=250, timeout_unit="ms")
async def test_cec_broadcast_two_followers(dut):
    """Broadcast Standby: both followers receive the message, nobody pulls the line."""
    tv, amp = CecFollower(address=0), CecFollower(address=5)
    await start(dut, [tv, amp])
    rx = await send(dut, [0x4F, 0x36])
    assert [w & 1 for w in rx] == [1, 1]
    assert tv.frames[0].data == amp.frames[0].data == [0x36]
    assert tv.errors == amp.errors == []


@cocotb.test(timeout_time=100, timeout_unit="ms")
async def test_cec_polling_40mhz(dut):
    """The chip's real setting: 40 MHz, CLKDIV 2000. Polling an existing device (4 -> 0,
    single block, EOM): the TV ACKs, the follower model finds no timing error."""
    tv = CecFollower(address=0)
    await start(dut, [tv], period_ps=25000, clkdiv=2000)
    rx = await send(dut, [0x40], clocks_per_ms=40_000)
    assert rx == [(0x40 << 2) | 0b10], [hex(w) for w in rx]     # data, EOM 1, ACK 0
    f = tv.frames[0]
    assert (f.initiator, f.destination, f.data) == (4, 0, [])
    assert tv.errors == [], tv.errors
