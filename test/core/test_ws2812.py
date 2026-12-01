# SPDX-License-Identifier: Apache-2.0
"""
WS2812 testleri (core seviyesinde, ISA v1).

Program: tools/programs/ws2812.haay (assembler ile derlenir). Karsi taraf: LED zinciri
modeli test/common/models/ws2812.py (ayni model ISS testlerinde de kullaniliyor).
Clock cipin gercek frekansi, 60 MHz; CLKDIV 5 -> 15 tick = 75 clock = 1.25 us / bit.
Iki SM ayni programi (ayni imem adresleri) farkli pinlerle kosturur: sadece PINCTRL farkli.
"""

import os
import sys

import cocotb
from cocotb.clock import Clock
from cocotb.triggers import ClockCycles, FallingEdge
from cocotb.utils import get_sim_time

HERE = os.path.dirname(__file__)
sys.path.insert(0, os.path.join(HERE, "..", "common"))
sys.path.insert(0, os.path.join(HERE, "..", "..", "tools"))

import asm                                                    # noqa: E402
from models.ws2812 import Ws2812Chain, monitor               # noqa: E402
from protoemu import pack_clkdiv, pack_pinctrl_v1             # noqa: E402
from test_core import NSM, configure, feeder, load_program, reset  # noqa: E402

PROG = asm.assemble_file(os.path.join(HERE, "..", "..", "tools", "programs", "ws2812.haay"))
CLK_PS = 16666                       # 60 MHz (system testleriyle ayni; cocotb cift periyot ister)
LED_CLOCKS = 24 * 75                 # bir LED: 30 us


def ws2812_pinctrl(pin):
    """OUT grubu = SET grubu = veri pini, MSB once (ws2812.haay basligi)."""
    return pack_pinctrl_v1(out_base=pin, out_count=1, set_base=pin, set_count=1, shiftdir=1)


async def setup_60mhz(dut):
    """test_core.setup ile ayni, ama cipin gercek clock'u: WS2812 zamanlamasi mutlak (ns)."""
    cocotb.start_soon(Clock(dut.clk, CLK_PS, unit="ps").start())
    for name in ("imem_we", "imem_waddr", "imem_wdata", "tx_push", "tx_push_data",
                 "tx_clear_ovf", "rx_pop", "rx_clear_ovf", "pins_in", "cfg_clkdiv",
                 "cfg_pinctrl"):
        getattr(dut, name).value = 0
    await reset(dut)


async def start(dut, pins):
    """Programi yukle, verilen SM'leri verilen pinlerle baslat; her SM icin bir zincir modeli."""
    await setup_60mhz(dut)
    await load_program(dut, PROG.words)
    pinctrls = [ws2812_pinctrl(pins[i]) if i < len(pins) else 0 for i in range(NSM)]
    await configure(dut, [pack_clkdiv(5)] * NSM, pinctrls)
    chains = []
    for pin in pins:
        chain = Ws2812Chain()
        cocotb.start_soon(monitor(dut.pins_out, pin, chain))
        chains.append(chain)
    dut.sm_en.value = (1 << len(pins)) - 1
    return chains


def finish(chains):
    t = get_sim_time(unit="ns")
    for chain in chains:
        chain.finish(t)


def words(pixels):
    """Host: TX_WORDS, LED basina bir kelime, GRB [31:8]."""
    return [p << 8 for p in pixels]


@cocotb.test()
async def test_ws2812_chain(dut):
    """8 LED: renkler dogru, zamanlama hatasi yok, her bit tam 75 clock (1.25 us), yuksek 25/50 clock."""
    pixels = [0xFF0000, 0x00FF00, 0x0000FF, 0xA5F00F, 0x123456, 0x000000, 0xFFFFFF, 0x010080]
    (chain,) = await start(dut, [5])
    await feeder(dut, {0: words(pixels)})
    await ClockCycles(dut.clk, len(pixels) * LED_CLOCKS + 6000)
    finish([chain])

    assert chain.errors == [], chain.errors
    assert chain.frames == [pixels]
    # ns -> clock: her bit tam 75 clock, yuksek sure 25 (0) ya da 50 (1) clock
    clocks = lambda ns: round(ns * 1000 / CLK_PS)                         # noqa: E731
    rises = [r for r, _ in chain.pulses]
    assert {clocks(b - a) for a, b in zip(rises, rises[1:])} == {75}
    assert {clocks(h) for _, h in chain.pulses} == {25, 50}


@cocotb.test()
async def test_ws2812_two_chains_concurrent(dut):
    """Iki SM, ayni program, iki zincir (uo_out[5] ve uio[4]): birbirini etkilemez."""
    a = [0x112233, 0x445566, 0x778899, 0xAABBCC, 0xDDEEFF]
    b = [0xFEDCBA, 0x987654, 0x3210FF]
    chains = await start(dut, [5, 12])
    await feeder(dut, {0: words(a), 1: words(b)})
    await ClockCycles(dut.clk, len(a) * LED_CLOCKS + 6000)
    finish(chains)

    assert [c.errors for c in chains] == [[], []]
    assert chains[0].frames == [a]
    assert chains[1].frames == [b]


@cocotb.test()
async def test_ws2812_two_updates(dut):
    """Host iki guncelleme arasinda bekler: hat > 50 us dusuk kalir, iki ayri latch."""
    first, second = [0x0F0F0F, 0xF0F0F0], [0x00FF00, 0xFF0000, 0x0000FF]
    (chain,) = await start(dut, [5])
    await feeder(dut, {0: words(first)})
    await ClockCycles(dut.clk, len(first) * LED_CLOCKS + 6000)       # 100 us bosluk
    await FallingEdge(dut.clk)
    await feeder(dut, {0: words(second)})
    await ClockCycles(dut.clk, len(second) * LED_CLOCKS + 6000)
    finish([chain])

    assert chain.errors == []
    assert chain.frames == [first, second]
