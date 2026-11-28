# SPDX-License-Identifier: Apache-2.0
"""core.v testleri (ISA v1). Python RP2350'yi oynar: program yukler, config verir,
TX FIFO'lara yazar, RX FIFO'lardan okur."""

import os
import sys
from collections import deque

import cocotb
from cocotb.clock import Clock
from cocotb.triggers import ClockCycles, FallingEdge

# test/common/ klasorunu Python'un arama yoluna ekle
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "common"))

from protoemu import (IN_X, JMP, PUSH, SET_PINDIRS, SET_PINS, SET_X,  # noqa: E402
                      UART_PROG, UART_RX_PROG, pack_clkdiv, pack_pinctrl_v1,
                      uart_receive)

NSM = 4


# ======================================================================
# Program yardimcilari
# ======================================================================
def relocate(prog, base):
    """Programi imem'de 'base' adresine tasimak icin JMP adreslerini kaydir.
    (Bunu ileride assembler/linker yapacak.)"""
    out = []
    for w in prog:
        if (w >> 12) == 0x0:                      # JMP: [5:0] adres
            w = (w & ~0x3F) | ((w + base) & 0x3F)
        out.append(w)
    return out


# ISA v1'de pindirs reset'te 0 (high-Z): pin surmek icin program once pindirs'i acmali.
# UART_PROG'un arkasina bir "prolog" ekliyoruz, SM buradan baslar:
#   once hatti idle (1) yap, SONRA surmeye basla (glitch olmasin), sonra programa atla.
def uart_tx_with_oe(base=0):
    prog = relocate(UART_PROG, base) + [SET_PINS(1), SET_PINDIRS(1), JMP(base)]
    start = base + len(UART_PROG)
    return prog, start


UART_PROG_OE, OE_START = uart_tx_with_oe(0)


def uart_pinctrl(pin):
    return pack_pinctrl_v1(out_base=pin, set_base=pin, start_addr=OE_START)


# ======================================================================
# "RP2350" yardimcilari
# ======================================================================
async def reset(dut):
    dut.sm_en.value = 0
    dut.rst_n.value = 0
    await ClockCycles(dut.clk, 3)
    dut.rst_n.value = 1
    await FallingEdge(dut.clk)


async def setup(dut):
    cocotb.start_soon(Clock(dut.clk, 10, unit="ns").start())
    dut.imem_we.value = 0
    dut.imem_waddr.value = 0
    dut.imem_wdata.value = 0
    dut.tx_push.value = 0
    dut.tx_push_data.value = 0
    dut.tx_clear_ovf.value = 0
    dut.rx_pop.value = 0
    dut.rx_clear_ovf.value = 0
    dut.pins_in.value = 0
    dut.cfg_clkdiv.value = 0
    dut.cfg_pinctrl.value = 0
    await reset(dut)


async def load_program(dut, prog, base=0):
    """Programi imem'e yaz (sistemde bunu host_ctrl yapiyor)."""
    for i, word in enumerate(prog):
        dut.imem_we.value = 1
        dut.imem_waddr.value = base + i
        dut.imem_wdata.value = word
        await FallingEdge(dut.clk)
    dut.imem_we.value = 0


async def configure(dut, clkdivs, pinctrls):
    """SM basina birer register: listeyi 128 bitlik bus'a paketle.
    SM kapaliyken PC start_addr'i yukler; bunun icin enable'dan once 2 cycle bekle.
    FallingEdge ile biter: testbench girisleri hep falling edge'de surer."""
    dut.cfg_clkdiv.value = sum(v << (32 * i) for i, v in enumerate(clkdivs))
    dut.cfg_pinctrl.value = sum(v << (32 * i) for i, v in enumerate(pinctrls))
    await ClockCycles(dut.clk, 2)
    await FallingEdge(dut.clk)


async def feeder(dut, streams):
    """Birden fazla SM'in TX FIFO'suna veri yaz. Tek veri bus'i oldugu icin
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


def rx_word(dut, sm):
    """SM'in RX FIFO'sunun basindaki word (FWFT: pop etmeden gorunur).
    Sadece kendi dilimini cevir: bos FIFO'larin ciktisi X (mem reset'siz)."""
    bits = str(dut.rx_rdata.value)            # MSB once, 128 karakter
    lo = len(bits) - 32 * (sm + 1)
    return int(bits[lo:lo + 32], 2)


async def rx_read(dut, sm, n, timeout=5000):
    """SM'in RX FIFO'sundan n word oku: bos degilse word'u al, 1 cycle rx_pop ver."""
    out = []
    for _ in range(timeout):
        if len(out) == n:
            break
        if not (int(dut.rx_empty.value) >> sm) & 1:
            out.append(rx_word(dut, sm))
            dut.rx_pop.value = 1 << sm
            await FallingEdge(dut.clk)
            dut.rx_pop.value = 0
        else:
            await FallingEdge(dut.clk)
    assert len(out) == n, f"SM{sm}: {n} word bekleniyordu, {len(out)} geldi"
    return out


def pin(dut, n):
    return lambda: (int(dut.pins_out.value) >> n) & 1


# ======================================================================
# Testler: TX tarafi (eski testler, ISA v1'e uyarlandi)
# ======================================================================
@cocotb.test()
async def test_single_sm_uart(dut):
    """SM0, pin 0'dan 'Hello': gercek imem + gercek FIFO ile."""
    await setup(dut)
    await load_program(dut, UART_PROG_OE)
    await configure(dut,
                    clkdivs=[pack_clkdiv(1)] * NSM,
                    pinctrls=[uart_pinctrl(0)] + [0] * (NSM - 1))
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
    await load_program(dut, UART_PROG_OE)
    await configure(dut,
                    clkdivs=[pack_clkdiv(1)] * NSM,
                    pinctrls=[uart_pinctrl(0), uart_pinctrl(1), 0, 0])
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
    await load_program(dut, UART_PROG_OE)
    await configure(dut,
                    clkdivs=[pack_clkdiv(1), pack_clkdiv(2), 0, 0],
                    pinctrls=[uart_pinctrl(0), uart_pinctrl(1), 0, 0])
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
    """Ayni pini suren iki SM'den buyuk numarali kazanir; surmeyen SM hicbir seyi ezmez."""
    await setup(dut)
    prog = [
        SET_PINDIRS(1), SET_PINS(1), JMP(2),   # 0-2: pini sur, 1 yaz, bekle
        SET_PINDIRS(1), SET_PINS(0), JMP(5),   # 3-5: pini sur, 0 yaz, bekle
        SET_PINS(0), JMP(7),                   # 6-7: 0 yaz ama SURME (pindirs = 0)
    ]
    await load_program(dut, prog)

    # Sadece SET grubu (pin 2), OUT grubu yok
    def pc_(start):
        return pack_pinctrl_v1(out_count=0, set_base=2, set_count=1, start_addr=start)

    async def run(start0, start1):
        # pindirs, SM durdurulunca da korunur: her senaryodan once reset at
        await reset(dut)
        await configure(dut, clkdivs=[pack_clkdiv(1)] * NSM,
                        pinctrls=[pc_(start0), pc_(start1), 0, 0])
        dut.sm_en.value = 0b0011
        await ClockCycles(dut.clk, 10)
        return (int(dut.pins_out.value) >> 2) & 1, int(dut.pins_driven.value)

    # 1) SM0 -> 1, SM1 -> 0, ikisi de suruyor: SM1 kazanir
    val, drv = await run(0, 3)
    assert val == 0, "SM1 kazanmaliydi (0)"
    assert drv == 0x0004

    # 2) Ters: SM0 -> 0, SM1 -> 1: SM1 yine kazanir
    val, drv = await run(3, 0)
    assert val == 1, "SM1 kazanmaliydi (1)"

    # 3) SM0 suruyor (1), SM1 pini grubunda tutuyor ama surmuyor: SM0'in degeri kalir
    val, drv = await run(0, 6)
    assert val == 1, "Surmeyen SM1, SM0'in degerini ezmemeliydi"
    assert drv == 0x0004


@cocotb.test()
async def test_fifo_overflow_status(dut):
    """SM kapaliyken TX FIFO'ya 5 word yazilirsa overflow biti kalkmali."""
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


# ======================================================================
# Testler: RX tarafi (ISA v1)
# ======================================================================
@cocotb.test()
async def test_rx_fifo_block_vs_noblock(dut):
    """SM0 bloklu PUSH: FIFO dolunca bekler, veri kaybolmaz.
    SM1 bloksuz PUSH: dolu FIFO'ya yazmaya devam eder -> overflow."""
    await setup(dut)
    prog = [
        SET_X(21), IN_X(32), PUSH(block=1), JMP(1),   # 0-3: SM0
        SET_X(9),  IN_X(32), PUSH(block=0), JMP(5),   # 4-7: SM1
    ]
    await load_program(dut, prog)
    await configure(dut, clkdivs=[pack_clkdiv(1)] * NSM,
                    pinctrls=[pack_pinctrl_v1(out_count=0, set_count=0, start_addr=0),
                              pack_pinctrl_v1(out_count=0, set_count=0, start_addr=4),
                              0, 0])
    dut.sm_en.value = 0b0011
    await ClockCycles(dut.clk, 40)
    await FallingEdge(dut.clk)

    assert int(dut.rx_full.value) & 0b11 == 0b11, "Iki RX FIFO da dolmus olmali"
    assert int(dut.rx_overflow.value) == 0b0010, "Sadece bloksuz SM1 tasmali"
    assert int(dut.pins_driven.value) == 0, "Bu programlar pin surmuyor"

    # SM0: okudukca yeniden doldurur, hep ayni deger
    words = await rx_read(dut, 0, 6)
    assert words == [21] * 6, f"SM0 RX: {words}"
    assert rx_word(dut, 1) == 9

    # SM1'in overflow'unu temizle. Calisirken temizlersek bir sonraki push yine
    # kaldirir (set, clear'dan oncelikli), o yuzden once SM1'i durdur.
    dut.sm_en.value = 0b0001
    await ClockCycles(dut.clk, 2)
    await FallingEdge(dut.clk)
    dut.rx_clear_ovf.value = 0b0010
    await FallingEdge(dut.clk)
    dut.rx_clear_ovf.value = 0
    assert int(dut.rx_overflow.value) == 0


@cocotb.test()
async def test_uart_loopback(dut):
    """SM0 UART TX ile pin 8'den (uio[0]) 'Hi!' gonderir; pin disaridan pins_in[8]'e
    geri baglanir; SM1 UART RX ile alir ve RX FIFO'ya push eder. Host FIFO'dan okur."""
    await setup(dut)

    # imem: RX 0'da (UART_RX_PROG mutlak adres kullaniyor), TX + prolog arkasinda
    tx_prog, tx_start = uart_tx_with_oe(base=len(UART_RX_PROG))
    await load_program(dut, UART_RX_PROG + tx_prog)

    PIN = 8
    await configure(dut, clkdivs=[pack_clkdiv(1)] * NSM,
                    pinctrls=[pack_pinctrl_v1(out_base=PIN, set_base=PIN, start_addr=tx_start),
                              pack_pinctrl_v1(out_count=0, set_count=0, start_addr=0,
                                              in_base=PIN, jmp_pin=PIN, in_shiftdir=0),
                              0, 0])

    async def loopback():
        # Pin surulmuyorsa hat pull-up ile 1 (UART idle seviyesi).
        # Once yaz, sonra bekle: SM acildigi ilk cycle'da hat zaten idle olsun.
        while True:
            driven = (int(dut.pins_driven.value) >> PIN) & 1
            val = (int(dut.pins_out.value) >> PIN) & 1 if driven else 1
            dut.pins_in.value = val << PIN
            await FallingEdge(dut.clk)

    cocotb.start_soon(loopback())
    msg = b"Hi!"
    cocotb.start_soon(feeder(dut, {0: msg}))
    dut.sm_en.value = 0b0011

    words = await rx_read(dut, 1, len(msg))
    got = bytes(w >> 24 for w in words)        # byte ISR[31:24]'te
    dut._log.info(f"RX FIFO: {[hex(w) for w in words]} -> {got!r}")
    assert got == msg
    assert int(dut.rx_overflow.value) == 0
    assert int(dut.pins_driven.value) == 1 << PIN, "Sadece pin 8 suruluyor olmali"
