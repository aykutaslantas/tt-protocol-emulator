# SPDX-License-Identifier: Apache-2.0
"""
1-Wire testleri (core seviyesinde, ISA v1).

Program: tools/programs/onewire.haay (assembler ile derlenir). Karsi taraf: 1-Wire target
modeli test/common/models/onewire.py (ayni model ISS testlerinde de kullaniliyor).
Hat open-drain: master (SM) pindirs ile, target modeli kendi cekmesiyle hatti 0'a ceker;
ikisi de birakinca pull-up 1 yapar. Clock 40 MHz, CLKDIV 40 -> 1 tick = 1 us.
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
from models.onewire import OneWireTarget, crc8                # noqa: E402
from protoemu import pack_clkdiv, pack_pinctrl_v1             # noqa: E402
from test_core import NSM, configure, feeder, load_program, rx_read, setup  # noqa: E402

PROG = asm.assemble_file(os.path.join(HERE, "..", "..", "tools", "programs", "onewire.haay"))
CLK_PS = 25000                       # 40 MHz (system testleriyle ayni)
DQ = 10                                   # uio[2]
ROM = OneWireTarget.make_rom(0x2D, 0x0123456789AB)
CMD_TIMEOUT = 40 * 1500                   # en uzun komut (reset) ~1 ms


async def bus(dut, dev):
    """Her clock: hat = SM ya da target ceker mi; SM'in girisine hattin seviyesi gider."""
    pull = False
    while True:
        await FallingEdge(dut.clk)
        driven = (int(dut.pins_driven.value) >> DQ) & 1
        value = (int(dut.pins_out.value) >> DQ) & 1
        line = 0 if (driven and not value) or pull else 1
        dut.pins_in.value = line << DQ
        if dev is not None:
            pull = dev.step(get_sim_time(unit="ns"), line)


async def start(dut, dev):
    await setup(dut, CLK_PS, "ps")      # cipin gercek clock'u: 1-Wire zamanlamasi mutlak (us)
    await load_program(dut, PROG.words)
    pinctrl = pack_pinctrl_v1(out_base=DQ, out_count=1, set_base=DQ, set_count=1, in_base=DQ)
    await configure(dut, [pack_clkdiv(40)] * NSM, [pinctrl] + [0] * (NSM - 1))
    cocotb.start_soon(bus(dut, dev))
    await ClockCycles(dut.clk, 4)          # SM'in giris hatti dolsun
    await FallingEdge(dut.clk)             # test_core yardimcilari girisleri falling edge'de surer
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
    """Reset + presence, READ ROM: 8 byte, CRC8 dogru; target zamanlama hatasi gormedi."""
    dev = OneWireTarget(ROM)
    await start(dut, dev)
    assert await reset(dut)
    await write(dut, [0x33])
    rom = await read(dut, 8)
    assert rom == ROM and crc8(rom) == 0
    assert dev.errors == [], dev.errors


@cocotb.test(timeout_time=50, timeout_unit="ms")
async def test_onewire_scratchpad(dut):
    """SKIP ROM + WRITE SCRATCHPAD, sonra READ SCRATCHPAD: veri ve CRC8 dogru."""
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
    """Hatta cihaz yok: presence yok."""
    await start(dut, None)
    assert not await reset(dut)
