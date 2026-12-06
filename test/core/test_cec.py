# SPDX-License-Identifier: Apache-2.0
"""
HDMI-CEC testleri (core seviyesinde, ISA v1).

Program: tools/programs/cec.haay (assembler ile derlenir). Karsi taraf: CEC follower
modeli test/common/models/cec.py (ayni model ISS testlerinde de kullaniliyor).
Hat open-drain: SM pindirs ile, follower'lar kendi cekmeleriyle hatti 0'a ceker.
Program sadece tick'e baglidir (1 tick = 50 us; cipte 40 MHz ve CLKDIV 2000). Bir CEC
mesaji onlarca ms surdugu icin simulasyon 1 MHz clock ve CLKDIV 50 kullanir: ayni tick,
40 kat daha az clock.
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
BLOCK_CLOCKS = 10 * 2400                  # 10 bit x 2.4 ms


async def bus(dut, devices):
    pulls = [False] * len(devices)
    while True:
        await FallingEdge(dut.clk)
        driven = (int(dut.pins_driven.value) >> CEC) & 1
        value = (int(dut.pins_out.value) >> CEC) & 1
        line = 0 if (driven and not value) or any(pulls) else 1
        dut.pins_in.value = line << CEC
        t = get_sim_time(unit="ns")
        pulls = [d.step(t, line) for d in devices]


async def start(dut, devices):
    await setup(dut, CLK_NS, "ns")
    dut.pins_in.value = 1 << CEC          # bos hat yuksek (pull-up); SM'ler hala kapali
    await load_program(dut, PROG.words)
    pinctrl = pack_pinctrl_v1(out_base=CEC, out_count=1, set_base=CEC, set_count=1, shiftdir=1,
                              in_base=CEC, in_shiftdir=1)
    await configure(dut, [pack_clkdiv(50)] * NSM, [pinctrl] + [0] * (NSM - 1))
    cocotb.start_soon(bus(dut, devices))
    await ClockCycles(dut.clk, 4)
    await FallingEdge(dut.clk)
    dut.sm_en.value = 1


def block_word(byte, eom):
    bits = (byte << 2) | (int(eom) << 1) | 1                  # ACK: initiator 1 gonderir
    return (~bits & 0x3FF) << 21


async def send(dut, blocks):
    """START + bloklar arka arkaya; her blogun RX kelimesi (10 orneklenmis bit)."""
    words = [1 << 31] + [block_word(b, i == len(blocks) - 1) for i, b in enumerate(blocks)]
    cocotb.start_soon(feeder(dut, {0: words}))
    rx = await rx_read(dut, 0, len(blocks), timeout=5000 + len(blocks) * BLOCK_CLOCKS)
    await ClockCycles(dut.clk, 5000)
    return rx


@cocotb.test(timeout_time=250, timeout_unit="ms")
async def test_cec_directed_frame(dut):
    """4 -> 0 Image View On: TV iki blogu da ACK'ler; zamanlama hatasi yok."""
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
    """Bos bir adrese polling: ACK yok."""
    tv = CecFollower(address=0)
    await start(dut, [tv])
    rx = await send(dut, [0x45])
    assert [w & 1 for w in rx] == [1]
    assert tv.errors == []


@cocotb.test(timeout_time=250, timeout_unit="ms")
async def test_cec_broadcast_two_followers(dut):
    """Broadcast Standby: iki follower da mesaji alir, kimse hatti cekmez."""
    tv, amp = CecFollower(address=0), CecFollower(address=5)
    await start(dut, [tv, amp])
    rx = await send(dut, [0x4F, 0x36])
    assert [w & 1 for w in rx] == [1, 1]
    assert tv.frames[0].data == amp.frames[0].data == [0x36]
    assert tv.errors == amp.errors == []
