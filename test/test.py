# SPDX-License-Identifier: Apache-2.0
"""
System testleri: butun cip (spi_slave + host_ctrl + core) sadece pinlerinden test edilir.
RP2350'nin yapacagi seyi taklit ederiz: SPI ile program ve config yukle, SM'i baslat,
cikis pinini UART alicisi ile oku, RX FIFO'yu SPI ile oku.
Gate-level simulasyonda (gl_test) da ayni testler kosar.
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "common"))

import cocotb
from cocotb.clock import Clock
from cocotb.triggers import ClockCycles, FallingEdge, Timer

from protoemu import (JMP, SET_PINDIRS, UART_RX_PROG, pack_clkdiv, pack_pinctrl_v1,
                      uart_receive, uart_rx_v2, uart_tx_v2_with_oe, uart_tx_with_oe)
from host import (ProtoEmuHost, REG_CTRL, REG_STATUS, REG_CLKDIV, REG_PINCTRL,
                  rx_empty, rx_overflow)

CLK_HZ = 40_000_000
BAUD = 115_200

# UART programi bit basina 8 tick kullanir: tick = CLK / (8 * BAUD) = 43.403 cycle
DIV = CLK_HZ / (8 * BAUD)
DIV_INT = int(DIV)                         # 43
DIV_FRAC = int((DIV - DIV_INT) * 256)      # 103 -> 43 + 103/256
BIT_CYCLES = round(CLK_HZ / BAUD)          # 347

# Reset'te 4 RX FIFO da bos: STATUS[15:12] = 1111
RX_ALL_EMPTY = 0xF << 12


def pin(dut, n):
    """uo_out[n]'in anlik degerini donduren fonksiyon (UART alicisi icin)."""
    return lambda: (int(dut.uo_out.value) >> n) & 1


async def start(dut):
    """Clock -> reset -> birak. Senkron reset oldugu icin clock once baslar."""
    cocotb.start_soon(Clock(dut.clk, 25000, unit="ps").start())
    host = ProtoEmuHost(dut)               # ui_in idle: CS=1
    dut.ena.value = 1
    dut.uio_in.value = 0
    dut.rst_n.value = 0
    await ClockCycles(dut.clk, 10)
    dut.rst_n.value = 1
    await ClockCycles(dut.clk, 10)
    return host


@cocotb.test()
async def test_uart_via_spi(dut):
    """SPI ile UART programi yuklenir, SM0 baslatilir, 'Hi' uo_out[0]'dan 115200 baud cikar."""
    host = await start(dut)

    prog, start_addr = uart_tx_with_oe(0)                    # UART_PROG + pindirs prologu
    await host.imem_write(0, prog)
    await host.reg_write(REG_CLKDIV(0), pack_clkdiv(DIV_INT, DIV_FRAC))
    await host.reg_write(REG_PINCTRL(0), pack_pinctrl_v1(start_addr=start_addr))  # pin 0
    await host.reg_write(REG_CTRL, 0b0001)                  # config'ten sonra enable

    rx = cocotb.start_soon(uart_receive(dut.clk, pin(dut, 0), BIT_CYCLES, 2))
    await host.tx_bytes(0, b"Hi")
    got = await rx

    dut._log.info(f"uo_out[0]: {got!r}")
    assert got == b"Hi"


@cocotb.test()
async def test_reg_readback(dut):
    """Config geri okunur; STATUS'ta full/empty/overflow bitleri ve W1C dogru calisir."""
    host = await start(dut)

    await host.reg_write(REG_CLKDIV(2), 0x12345600)
    await host.reg_write(REG_PINCTRL(3), 0x0055AA33)
    assert await host.reg_read(REG_CLKDIV(2)) == 0x12345600
    assert await host.reg_read(REG_PINCTRL(3)) == 0x0055AA33

    # Baslangicta: butun TX ve RX FIFO'lar bos, dolu yok, overflow yok
    assert await host.reg_read(REG_STATUS) == RX_ALL_EMPTY | 0x0F0

    # SM1 kapali, TX FIFO'suna 5 byte: 4'u sigar, 5. overflow
    await host.tx_bytes(1, bytes(5))
    status = await host.reg_read(REG_STATUS)
    expected = RX_ALL_EMPTY | (1 << 9) | (0b1101 << 4) | (1 << 1)  # ovf SM1, SM1 dolu
    assert status == expected, f"STATUS = {status:#07x}, beklenen {expected:#07x}"

    # W1C: overflow temizlenir, full/empty ayni kalir
    await host.reg_write(REG_STATUS, 1 << 9)
    status = await host.reg_read(REG_STATUS)
    expected = RX_ALL_EMPTY | (0b1101 << 4) | (1 << 1)
    assert status == expected, f"STATUS = {status:#07x}, beklenen {expected:#07x}"


@cocotb.test()
async def test_uio_hiz_in_reset(dut):
    """uio pinlerini suren SM varken reset gelirse uio_oe clock beklemeden 0 olmali."""
    host = await start(dut)

    # uio[0..1] (SM pin 8..9) icin pindirs'i ac ve bekle
    await host.imem_write(0, [SET_PINDIRS(0b11), JMP(1)])
    await host.reg_write(REG_CLKDIV(0), pack_clkdiv(1))
    await host.reg_write(REG_PINCTRL(0), pack_pinctrl_v1(out_base=8, out_count=2,
                                                         set_base=8, set_count=2))
    assert int(dut.uio_oe.value) == 0, "SM baslamadan (pindirs = 0) uio surulmemeli"
    await host.reg_write(REG_CTRL, 0b0001)
    await ClockCycles(dut.clk, 10)
    assert int(dut.uio_oe.value) == 0b11, f"uio_oe = {int(dut.uio_oe.value):#04x}"

    dut.rst_n.value = 0
    await Timer(1, unit="ns")                               # bir clock kenari bile beklemeden
    assert int(dut.uio_oe.value) == 0


@cocotb.test()
async def test_uart_loopback_via_spi(dut):
    """Tam sistem loopback: SPI -> SM0 UART TX -> uio[0] -> (kablo) -> uio_in[0] ->
    synchronizer -> SM1 UART RX -> RX FIFO -> SPI RX_READ.
    gl_test hizli bitsin diye UART hizli: CLKDIV 4 -> bit basina 32 cycle."""
    host = await start(dut)

    async def wire_uio0():
        # Kartta uio[0]'a takili kablo: surulmuyorsa pull-up ile 1 (UART idle)
        while True:
            oe = int(dut.uio_oe.value) & 1
            val = (int(dut.uio_out.value) & 1) if oe else 1
            dut.uio_in.value = val
            await FallingEdge(dut.clk)

    cocotb.start_soon(wire_uio0())

    PIN = 8                                                 # uio[0] = SM pin 8
    tx_prog, tx_start = uart_tx_with_oe(base=len(UART_RX_PROG))
    await host.imem_write(0, UART_RX_PROG + tx_prog)        # RX 0'da, TX arkasinda
    await host.reg_write(REG_CLKDIV(0), pack_clkdiv(4))    # TX: 8 tick/bit -> 32 cycle/bit
    await host.reg_write(REG_CLKDIV(1), pack_clkdiv(2))    # RX: 16 tick/bit -> 32 cycle/bit
    await host.reg_write(REG_PINCTRL(0), pack_pinctrl_v1(out_base=PIN, set_base=PIN,
                                                         start_addr=tx_start))
    await host.reg_write(REG_PINCTRL(1), pack_pinctrl_v1(out_count=0, set_count=0,
                                                         start_addr=0, in_base=PIN,
                                                         jmp_pin=PIN))
    await host.reg_write(REG_CTRL, 0b0011)

    msg = b"Hi!"
    await host.tx_bytes(0, msg)

    words = []
    for _ in range(50):                                     # STATUS'a bak, varsa oku
        status = await host.reg_read(REG_STATUS)
        assert not rx_overflow(status, 1), f"RX overflow, STATUS = {status:#07x}"
        if not rx_empty(status, 1):
            words += await host.rx_read(1, 1)
            if len(words) == len(msg):
                break
    got = bytes(w >> 24 for w in words)                     # byte ISR[31:24]'te
    dut._log.info(f"RX_READ: {[hex(w) for w in words]} -> {got!r}")
    assert got == msg

def REG_EXECCTRL(n):
    return 0x18 + n


@cocotb.test()
async def test_uart_loopback_v2_via_spi(dut):
    """ISA v2 wrap, uctan uca: EXECCTRL SPI ile yazilir, RX v2 (10 word) 0'da,
    TX v2 (7 word + prolog) arkasinda. Ayni loopback: SM0 TX -> uio[0] -> SM1 RX -> RX_READ.
    v1 loopback 24 word kullaniyordu, bu 20."""
    host = await start(dut)

    async def wire_uio0():
        # Kartta uio[0]'a takili kablo: surulmuyorsa pull-up ile 1 (UART idle)
        while True:
            oe = int(dut.uio_oe.value) & 1
            val = (int(dut.uio_out.value) & 1) if oe else 1
            dut.uio_in.value = val
            await FallingEdge(dut.clk)

    cocotb.start_soon(wire_uio0())

    PIN = 8                                                 # uio[0] = SM pin 8
    rx_prog, rx_exec = uart_rx_v2(0)
    tx_prog, tx_start, tx_exec = uart_tx_v2_with_oe(base=len(rx_prog))
    await host.imem_write(0, rx_prog + tx_prog)
    await host.reg_write(REG_CLKDIV(0), pack_clkdiv(4))    # TX: 8 tick/bit -> 32 cycle/bit
    await host.reg_write(REG_CLKDIV(1), pack_clkdiv(2))    # RX: 16 tick/bit -> 32 cycle/bit
    await host.reg_write(REG_PINCTRL(0), pack_pinctrl_v1(out_base=PIN, set_base=PIN,
                                                         start_addr=tx_start))
    await host.reg_write(REG_PINCTRL(1), pack_pinctrl_v1(out_count=0, set_count=0,
                                                         start_addr=0, in_base=PIN,
                                                         jmp_pin=PIN))
    await host.reg_write(REG_EXECCTRL(0), tx_exec)
    await host.reg_write(REG_EXECCTRL(1), rx_exec)
    assert await host.reg_read(REG_EXECCTRL(0)) == tx_exec
    assert await host.reg_read(REG_EXECCTRL(1)) == rx_exec
    await host.reg_write(REG_CTRL, 0b0011)                  # config'ten sonra enable

    msg = b"Hi!"
    await host.tx_bytes(0, msg)

    words = []
    for _ in range(50):                                     # STATUS'a bak, varsa oku
        status = await host.reg_read(REG_STATUS)
        assert not rx_overflow(status, 1), f"RX overflow, STATUS = {status:#07x}"
        if not rx_empty(status, 1):
            words += await host.rx_read(1, 1)
            if len(words) == len(msg):
                break
    got = bytes(w >> 24 for w in words)                     # byte ISR[31:24]'te
    dut._log.info(f"v2 RX_READ: {[hex(w) for w in words]} -> {got!r}")
    assert got == msg
