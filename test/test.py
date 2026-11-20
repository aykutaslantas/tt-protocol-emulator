# SPDX-License-Identifier: Apache-2.0

import cocotb
from cocotb.clock import Clock
from cocotb.triggers import ClockCycles, RisingEdge

CLK_HZ = 60_000_000
BAUD = 115_200
BIT_CYCLES = round(CLK_HZ / BAUD)  # 521, RTL'deki DIV ile ayni


def tx_bit(dut):
    """uo_out[0] pinindeki UART TX hattinin anlik degeri."""
    return int(dut.uo_out.value) & 1


async def uart_receive_byte(dut):
    """Bir UART frame'i (8N1) okuyup byte olarak dondurur."""

    # 1) Start bitini bekle: hat 1'den 0'a dusmeli
    waited = 0
    while tx_bit(dut) == 1:
        await RisingEdge(dut.clk)
        waited += 1
        assert waited < 2 * BIT_CYCLES, "Start bit gelmedi (timeout)"

    # 2) Start bitinin ortasina git ve hala 0 oldugunu kontrol et
    await ClockCycles(dut.clk, BIT_CYCLES // 2)
    assert tx_bit(dut) == 0, "Start bit ortasinda 0 degil"

    # 3) 8 data bit, her biri bir bit suresi sonra, LSB once
    value = 0
    for i in range(8):
        await ClockCycles(dut.clk, BIT_CYCLES)
        value |= tx_bit(dut) << i

    # 4) Stop bit 1 olmali
    await ClockCycles(dut.clk, BIT_CYCLES)
    assert tx_bit(dut) == 1, "Stop bit 1 degil"

    return value


@cocotb.test()
async def test_uart_hello(dut):
    """Reset'ten sonra uo[0]'dan surekli 'Hello\\r\\n' gelmeli."""

    # ~60 MHz clock. Test cycle saydigi icin tam frekans onemli degil.
    clock = Clock(dut.clk, 16666, unit="ps")
    cocotb.start_soon(clock.start())

    # Reset
    dut.ena.value = 1
    dut.ui_in.value = 0
    dut.uio_in.value = 0
    dut.rst_n.value = 0
    await ClockCycles(dut.clk, 10)

    # Reset sirasinda hat idle (1) olmali
    assert tx_bit(dut) == 1, "Reset sirasinda TX hatti 1 degil"

    dut.rst_n.value = 1

    # Iki tur oku: string sonunda basa donmeyi de test eder
    expected = b"Hello\r\n" * 2
    received = bytearray()
    for _ in range(len(expected)):
        received.append(await uart_receive_byte(dut))

    dut._log.info(f"Alinan: {bytes(received)!r}")
    assert bytes(received) == expected
