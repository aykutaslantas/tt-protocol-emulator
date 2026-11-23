# SPDX-License-Identifier: Apache-2.0
"""core.v testleri. Python RP2350'yi oynar: program yukler, config verir, FIFO'lara yazar."""

import os
import sys
from collections import deque

import cocotb
from cocotb.clock import Clock
from cocotb.triggers import ClockCycles, FallingEdge

# test/common/ klasorunu Python'un arama yoluna ekle
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "common"))

from protoemu import (JMP, SET_PINS, UART_PROG, pack_clkdiv, pack_pinctrl,  # noqa: E402
                      uart_receive)

NSM = 4


# ======================================================================
# "RP2350" yardimcilari
# ======================================================================
async def setup(dut):
    cocotb.start_soon(Clock(dut.clk, 10, unit="ns").start())
    dut.imem_we.value = 0
    dut.imem_waddr.value = 0
    dut.imem_wdata.value = 0
    dut.tx_push.value = 0
    dut.tx_push_data.value = 0
    dut.tx_clear_ovf.value = 0
    dut.sm_en.value = 0
    dut.cfg_clkdiv.value = 0
    dut.cfg_pinctrl.value = 0
    dut.rst_n.value = 0
    await ClockCycles(dut.clk, 3)
    dut.rst_n.value = 1
    await FallingEdge(dut.clk)


async def load_program(dut, prog, base=0):
    """Programi imem'e yaz (ileride bunu spi_host yapacak)."""
    for i, word in enumerate(prog):
        dut.imem_we.value = 1
        dut.imem_waddr.value = base + i
        dut.imem_wdata.value = word
        await FallingEdge(dut.clk)
    dut.imem_we.value = 0


def set_config(dut, clkdivs, pinctrls):
    """SM basina birer register: listeyi 128 bitlik bus'a paketle (Concat)."""
    dut.cfg_clkdiv.value = sum(v << (32 * i) for i, v in enumerate(clkdivs))
    dut.cfg_pinctrl.value = sum(v << (32 * i) for i, v in enumerate(pinctrls))


async def feeder(dut, streams):
    """Birden fazla SM'in FIFO'suna veri yaz. Tek veri bus'i oldugu icin
    her cycle'da en fazla bir FIFO'ya yazilir; dolu FIFO'lar beklenir (flow control)."""
    streams = {sm: deque(data) for sm, data in streams.items()}
    while any(streams.values()):
        full = int(dut.tx_full.value)
        dut.tx_push.value = 0
        for sm, q in streams.items():
            if q and not (full >> sm) & 1:
                dut.tx_push.value = 1 << sm
                dut.tx_push_data.value = q.popleft()
                break
        await FallingEdge(dut.clk)
    dut.tx_push.value = 0


def pin(dut, n):
    return lambda: (int(dut.pins_out.value) >> n) & 1


# ======================================================================
# Testler
# ======================================================================
@cocotb.test()
async def test_single_sm_uart(dut):
    """SM0, pin 0'dan 'Hello': gercek imem + gercek FIFO ile."""
    await setup(dut)
    await load_program(dut, UART_PROG)
    set_config(dut,
               clkdivs=[pack_clkdiv(1)] * NSM,
               pinctrls=[pack_pinctrl(out_base=0, set_base=0)] + [0] * (NSM - 1))
    msg = b"Hello"
    cocotb.start_soon(feeder(dut, {0: msg}))
    dut.sm_en.value = 0b0001

    got = await uart_receive(dut.clk, pin(dut, 0), bit_cycles=8, n=len(msg))
    dut._log.info(f"pin0: {got!r}")
    assert got == msg
    assert int(dut.pins_driven.value) == 0x0001, "Sadece pin 0 suruluyor olmali"
    assert int(dut.pins_out.value) & 0xFFFE == 0, "Sahipsiz pinler 0 olmali"


@cocotb.test()
async def test_two_sm_concurrent(dut):
    """SM0 pin 0'dan 'Hello', SM1 pin 1'den 'World': ayni anda, ayni program."""
    await setup(dut)
    await load_program(dut, UART_PROG)
    set_config(dut,
               clkdivs=[pack_clkdiv(1)] * NSM,
               pinctrls=[pack_pinctrl(out_base=0, set_base=0),
                         pack_pinctrl(out_base=1, set_base=1),
                         0, 0])
    cocotb.start_soon(feeder(dut, {0: b"Hello", 1: b"World"}))
    dut.sm_en.value = 0b0011

    rx0 = cocotb.start_soon(uart_receive(dut.clk, pin(dut, 0), 8, 5))
    rx1 = cocotb.start_soon(uart_receive(dut.clk, pin(dut, 1), 8, 5))
    got0, got1 = await rx0, await rx1
    dut._log.info(f"pin0: {got0!r}  pin1: {got1!r}")
    assert got0 == b"Hello"
    assert got1 == b"World"
    assert int(dut.pins_driven.value) == 0x0003


@cocotb.test()
async def test_different_speeds(dut):
    """SM1 yari hizda (clkdiv=2): iki SM birbirinden bagimsiz."""
    await setup(dut)
    await load_program(dut, UART_PROG)
    set_config(dut,
               clkdivs=[pack_clkdiv(1), pack_clkdiv(2), 0, 0],
               pinctrls=[pack_pinctrl(out_base=0, set_base=0),
                         pack_pinctrl(out_base=1, set_base=1),
                         0, 0])
    cocotb.start_soon(feeder(dut, {0: b"Fast", 1: b"Slow"}))
    dut.sm_en.value = 0b0011

    rx0 = cocotb.start_soon(uart_receive(dut.clk, pin(dut, 0), 8, 4))
    rx1 = cocotb.start_soon(uart_receive(dut.clk, pin(dut, 1), 16, 4))
    got0, got1 = await rx0, await rx1
    dut._log.info(f"pin0 (8 clk/bit): {got0!r}  pin1 (16 clk/bit): {got1!r}")
    assert got0 == b"Fast"
    assert got1 == b"Slow"


@cocotb.test()
async def test_pin_priority(dut):
    """Iki SM ayni pini isterse buyuk numarali kazanmali."""
    await setup(dut)
    prog = [
        SET_PINS(1), JMP(1),     # 0-1: pine 1 yaz, bekle
        SET_PINS(0), JMP(3),     # 2-3: pine 0 yaz, bekle
    ]
    await load_program(dut, prog)

    # Sadece SET grubu (pin 2), OUT grubu yok
    def pc_(start):
        return pack_pinctrl(out_count=0, set_base=2, set_count=1, start_addr=start)

    # Senaryo 1: SM0 -> 1, SM1 -> 0. SM1 kazanmali -> pin 2 = 0
    set_config(dut, clkdivs=[pack_clkdiv(1)] * NSM,
               pinctrls=[pc_(0), pc_(2), 0, 0])
    await ClockCycles(dut.clk, 2)          # config, enable'dan once otursun (start_addr yuklensin)
    dut.sm_en.value = 0b0011
    await ClockCycles(dut.clk, 10)
    assert (int(dut.pins_out.value) >> 2) & 1 == 0, "SM1 kazanmaliydi (0)"
    assert int(dut.pins_driven.value) == 0x0004

    # Senaryo 2: degerleri ters cevir. SM1 yine kazanmali -> pin 2 = 1
    dut.sm_en.value = 0
    set_config(dut, clkdivs=[pack_clkdiv(1)] * NSM,
               pinctrls=[pc_(2), pc_(0), 0, 0])
    await ClockCycles(dut.clk, 2)
    dut.sm_en.value = 0b0011
    await ClockCycles(dut.clk, 10)
    assert (int(dut.pins_out.value) >> 2) & 1 == 1, "SM1 kazanmaliydi (1)"


@cocotb.test()
async def test_fifo_overflow_status(dut):
    """SM kapaliyken FIFO'ya 5 word yazilirsa overflow biti kalkmali."""
    await setup(dut)
    for w in range(5):
        dut.tx_push.value = 1 << 3            # SM3'un FIFO'su
        dut.tx_push_data.value = w
        await FallingEdge(dut.clk)
    dut.tx_push.value = 0
    await FallingEdge(dut.clk)

    assert (int(dut.tx_full.value) >> 3) & 1 == 1
    assert int(dut.tx_overflow.value) == 0b1000, "Sadece SM3'un overflow'u kalkmali"

    dut.tx_clear_ovf.value = 1 << 3
    await FallingEdge(dut.clk)
    dut.tx_clear_ovf.value = 0
    assert int(dut.tx_overflow.value) == 0
