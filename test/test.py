# SPDX-License-Identifier: Apache-2.0
"""
System testleri: butun cip (spi_slave + host_ctrl + core) sadece pinlerinden test edilir.
RP2350'nin yapacagi seyi taklit ederiz: SPI ile program ve config yukle, SM'i baslat,
cikis pinini UART alicisi ile oku. Gate-level simulasyonda (gl_test) da ayni testler kosar.
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "common"))

import cocotb
from cocotb.clock import Clock
from cocotb.triggers import ClockCycles, Timer

from protoemu import UART_PROG, pack_clkdiv, pack_pinctrl, uart_receive
from host import ProtoEmuHost, REG_CTRL, REG_STATUS, REG_CLKDIV, REG_PINCTRL

CLK_HZ = 60_000_000
BAUD = 115_200

# UART programi bit basina 8 tick kullanir: tick = CLK / (8 * BAUD) = 65.104 cycle
DIV = CLK_HZ / (8 * BAUD)
DIV_INT = int(DIV)                         # 65
DIV_FRAC = int((DIV - DIV_INT) * 256)      # 26  -> 65 + 26/256
BIT_CYCLES = round(CLK_HZ / BAUD)          # 521


def pin(dut, n):
    """uo_out[n]'in anlik degerini donduren fonksiyon (UART alicisi icin)."""
    return lambda: (int(dut.uo_out.value) >> n) & 1


async def start(dut):
    """Clock -> reset -> birak. Senkron reset oldugu icin clock once baslar."""
    cocotb.start_soon(Clock(dut.clk, 16666, unit="ps").start())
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

    await host.imem_write(0, UART_PROG)
    await host.reg_write(REG_CLKDIV(0), pack_clkdiv(DIV_INT, DIV_FRAC))
    await host.reg_write(REG_PINCTRL(0), pack_pinctrl())    # OUT ve SET -> pin 0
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

    # Baslangicta: butun FIFO'lar bos, dolu yok, overflow yok
    assert await host.reg_read(REG_STATUS) == 0x0F0

    # SM1 kapali, FIFO'suna 5 byte: 4'u sigar, 5. overflow
    await host.tx_bytes(1, bytes(5))
    status = await host.reg_read(REG_STATUS)
    expected = (1 << 9) | (0b1101 << 4) | (1 << 1)          # ovf SM1, SM1 bos degil, SM1 dolu
    assert status == expected, f"STATUS = {status:#05x}, beklenen {expected:#05x}"

    # W1C: overflow temizlenir, full/empty ayni kalir
    await host.reg_write(REG_STATUS, 1 << 9)
    status = await host.reg_read(REG_STATUS)
    assert status == (0b1101 << 4) | (1 << 1), f"STATUS = {status:#05x}"


@cocotb.test()
async def test_uio_hiz_in_reset(dut):
    """uio pinlerini kullanan SM varken reset gelirse uio_oe clock beklemeden 0 olmali."""
    host = await start(dut)

    await host.imem_write(0, UART_PROG)
    await host.reg_write(REG_PINCTRL(0), pack_pinctrl(out_base=8, out_count=2,
                                                      set_base=8, set_count=1))
    await host.reg_write(REG_CTRL, 0b0001)
    await ClockCycles(dut.clk, 5)
    assert int(dut.uio_oe.value) == 0b11, f"uio_oe = {int(dut.uio_oe.value):#04x}"

    dut.rst_n.value = 0
    await Timer(1, unit="ns")                               # bir clock kenari bile beklemeden
    assert int(dut.uio_oe.value) == 0
