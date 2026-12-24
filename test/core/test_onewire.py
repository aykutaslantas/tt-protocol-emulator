# SPDX-License-Identifier: Apache-2.0
"""
1-Wire tests (core level, ISA v1).

Program: tools/programs/onewire.haay (compiled with the assembler). The other side: the 1-Wire
target model test/common/models/onewire.py (the same model is also used in the ISS tests).
The line is open-drain: the master (SM) pulls it to 0 with pindirs, the target model with its own
pull; when both release, the pull-up makes it 1. Clock 40 MHz, CLKDIV 40 -> 1 tick = 1 us.
The worst-case tests delay pins_in by 2 clocks (the synchronizer in project.v,
isa.md 3.7): the sampling margin is measured as on the chip.
"""

import os
import sys
from collections import deque

import cocotb
from cocotb.triggers import ClockCycles, FallingEdge
from cocotb.utils import get_sim_time

HERE = os.path.dirname(__file__)
sys.path.insert(0, os.path.join(HERE, "..", "common"))
sys.path.insert(0, os.path.join(HERE, "..", "..", "tools"))

import asm                                                    # noqa: E402
from models.onewire import READ0_LOW_MIN, OneWireTarget, crc8  # noqa: E402
from protoemu import pack_clkdiv, pack_pinctrl_v1             # noqa: E402
from test_core import NSM, configure, feeder, load_program, rx_read, setup  # noqa: E402

PROG = asm.assemble_file(os.path.join(HERE, "..", "..", "tools", "programs", "onewire.haay"))
CLK_PS = 25000                       # 40 MHz (same as the system tests)
DQ = 10                                   # uio[2]
ROM = OneWireTarget.make_rom(0x2D, 0x0123456789AB)
CMD_TIMEOUT = 40 * 1500                   # longest command (reset) ~1 ms


async def bus(dut, dev, sync=0):
    """Every clock: does the SM or the target pull the line; the line level goes to the SM's input
    (with a sync clock delay)."""
    pull = False
    delay = deque([1 << DQ] * sync)
    while True:
        await FallingEdge(dut.clk)
        driven = (int(dut.pins_driven.value) >> DQ) & 1
        value = (int(dut.pins_out.value) >> DQ) & 1
        line = 0 if (driven and not value) or pull else 1
        delay.append(line << DQ)
        dut.pins_in.value = delay.popleft()
        if dev is not None:
            pull = dev.step(get_sim_time(unit="ns"), line)


async def start(dut, dev, sync=0):
    await setup(dut, CLK_PS, "ps")      # the chip's real clock: 1-Wire timing is absolute (us)
    await load_program(dut, PROG.words)
    pinctrl = pack_pinctrl_v1(out_base=DQ, out_count=1, set_base=DQ, set_count=1, in_base=DQ)
    await configure(dut, [pack_clkdiv(40)] * NSM, [pinctrl] + [0] * (NSM - 1))
    cocotb.start_soon(bus(dut, dev, sync))
    await ClockCycles(dut.clk, 4)          # let the SM's input line fill
    await FallingEdge(dut.clk)             # test_core helpers drive inputs on the falling edge
    dut.sm_en.value = 1


async def command(dut, word):
    await feeder(dut, {0: [word]})
    (reply,) = await rx_read(dut, 0, 1, timeout=CMD_TIMEOUT)
    return reply


async def reset(dut):
    return (await command(dut, 1)) >> 31 == 0                # 0 = presence


async def touch(dut, byte):
    return (await command(dut, (~byte & 0xFF) << 1)) >> 24


async def write(dut, data):
    for b in data:
        await touch(dut, b)


async def read(dut, n):
    return bytes([await touch(dut, 0xFF) for _ in range(n)])


@cocotb.test(timeout_time=50, timeout_unit="ms")
async def test_onewire_read_rom(dut):
    """Reset + presence, READ ROM: 8 bytes, CRC8 correct; the target saw no timing error."""
    dev = OneWireTarget(ROM)
    await start(dut, dev)
    assert await reset(dut)
    await write(dut, [0x33])
    rom = await read(dut, 8)
    assert rom == ROM and crc8(rom) == 0
    assert dev.errors == [], dev.errors


@cocotb.test(timeout_time=50, timeout_unit="ms")
async def test_onewire_scratchpad(dut):
    """SKIP ROM + WRITE SCRATCHPAD, then READ SCRATCHPAD: data and CRC8 correct."""
    dev = OneWireTarget(ROM)
    await start(dut, dev)
    assert await reset(dut)
    await write(dut, [0xCC, 0x4E, 0xDE, 0xAD, 0xBE, 0xEF])
    assert await reset(dut)
    await write(dut, [0xCC, 0xBE])
    data = await read(dut, 9)
    assert data[:4] == b"\xDE\xAD\xBE\xEF" and crc8(data) == 0
    assert dev.errors == [], dev.errors


@cocotb.test(timeout_time=50, timeout_unit="ms")
async def test_onewire_no_device(dut):
    """No device on the line: no presence."""
    await start(dut, None)
    assert not await reset(dut)


@cocotb.test(timeout_time=50, timeout_unit="ms")
async def test_onewire_worst_case_device(dut):
    """A device that holds 0 bits only 15 us, with the chip-level input delay: READ ROM correct."""
    dev = OneWireTarget(ROM, read0_low=READ0_LOW_MIN)
    await start(dut, dev, sync=2)
    assert await reset(dut)
    await write(dut, [0x33])
    assert await read(dut, 8) == ROM
    assert dev.errors == [], dev.errors


async def read_with_hold(dut, hold_ns):
    dev = OneWireTarget(ROM)
    dev.read0_low = hold_ns              # below 15 us: only to measure the margin
    await start(dut, dev, sync=2)
    await reset(dut)
    await write(dut, [0x33])
    return await read(dut, 1)


@cocotb.test(timeout_time=50, timeout_unit="ms")
async def test_onewire_margin_12925ns(dut):
    """Sampling at 13 us: a device that holds 12.925 us is read (same as the measurement in the
    ISS)."""
    assert await read_with_hold(dut, 12_925) == ROM[:1]


@cocotb.test(timeout_time=50, timeout_unit="ms")
async def test_onewire_margin_12850ns(dut):
    """The 0 bits of a device that holds 12.850 us are read as 1: the sampling point is really 13
    us. (On this bench the line is sampled on the falling edge; the limit can differ by at most half
    a clock from the ISS one, so 2 clocks below is tried.)"""
    assert await read_with_hold(dut, 12_850) != ROM[:1]
