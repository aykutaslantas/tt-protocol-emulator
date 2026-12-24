# SPDX-License-Identifier: Apache-2.0
"""spi_slave.v tests. Python plays the SPI master of the RP2350."""

import random

import cocotb
from cocotb.clock import Clock
from cocotb.triggers import ClockCycles, ReadWrite, RisingEdge, Timer

IDLE_BYTE = 0xA5   # value that will come on MISO in the first byte of the packet


# ======================================================================
# SPI master model (mode 0, MSB first)
# ======================================================================
async def spi_xfer(dut, data, half_ns=50):
    """Lower CS, send the bytes, collect what comes on MISO, raise CS.
    Timing in ns: SCK is NOT synchronous to the system clock (as in reality)."""
    dut.cs_n_i.value = 0
    await Timer(half_ns, unit="ns")
    miso = []
    for b in data:
        r = 0
        for i in range(7, -1, -1):
            dut.mosi_i.value = (b >> i) & 1        # change MOSI while SCK is low
            await Timer(half_ns, unit="ns")
            dut.sck_i.value = 1                    # rising edge:
            r = (r << 1) | int(dut.miso_o.value)   #   the master reads MISO
            await Timer(half_ns, unit="ns")
            dut.sck_i.value = 0
        miso.append(r)
    await Timer(half_ns, unit="ns")
    dut.cs_n_i.value = 1
    await Timer(4 * half_ns, unit="ns")            # CS idle between packets
    return miso


# ======================================================================
# DUT-side helpers
# ======================================================================
async def responder(dut):
    """In place of host_ctrl: IDLE_BYTE at the start of a packet, then 'received byte + 1'.
    Updates tx_byte in the rx_valid cycle (ReadWrite phase) -> like combinational."""
    dut.tx_byte.value = IDLE_BYTE
    while True:
        await RisingEdge(dut.clk)
        await ReadWrite()
        if int(dut.frame_active.value) == 0:
            dut.tx_byte.value = IDLE_BYTE
        elif int(dut.rx_valid.value) == 1:
            dut.tx_byte.value = (int(dut.rx_byte.value) + 1) & 0xFF


async def monitor(dut, got, frames):
    """Count the rx_valid pulses and the frame_starts."""
    while True:
        await RisingEdge(dut.clk)
        if int(dut.rx_valid.value) == 1:
            got.append(int(dut.rx_byte.value))
        if int(dut.frame_start.value) == 1:
            frames.append(1)


async def setup(dut):
    cocotb.start_soon(Clock(dut.clk, 10, unit="ns").start())
    dut.sck_i.value = 0
    dut.cs_n_i.value = 1
    dut.mosi_i.value = 0
    dut.tx_byte.value = IDLE_BYTE
    dut.rst_n.value = 0
    await ClockCycles(dut.clk, 5)
    dut.rst_n.value = 1
    await ClockCycles(dut.clk, 5)
    got, frames = [], []
    cocotb.start_soon(responder(dut))
    cocotb.start_soon(monitor(dut, got, frames))
    return got, frames


def expected_miso(data):
    return [IDLE_BYTE] + [(b + 1) & 0xFF for b in data[:-1]]


# ======================================================================
# Tests
# ======================================================================
@cocotb.test()
async def test_rx_tx(dut):
    """The sent bytes must be received; the expected replies must come on MISO."""
    got, frames = await setup(dut)
    data = [0x01, 0x00, 0xA5, 0xFF, 0x3C]
    miso = await spi_xfer(dut, data, half_ns=50)
    await ClockCycles(dut.clk, 5)
    assert got == data, f"Received: {[hex(b) for b in got]}"
    assert miso == expected_miso(data), f"MISO: {[hex(b) for b in miso]}"
    assert len(frames) == 1


@cocotb.test()
async def test_speeds(dut):
    """At different SCK speeds, with random data. clk=10 ns -> 30 ns half period,
    which corresponds to a 6.67 MHz SCK on a 40 MHz system (6 clocks / SCK period)."""
    got, frames = await setup(dut)
    for half_ns in [30, 37, 55, 123, 400]:
        got.clear()
        data = [random.getrandbits(8) for _ in range(8)]
        miso = await spi_xfer(dut, data, half_ns=half_ns)
        await ClockCycles(dut.clk, 5)
        assert got == data, f"half={half_ns} ns: received {[hex(b) for b in got]}"
        assert miso == expected_miso(data), f"half={half_ns} ns: MISO {[hex(b) for b in miso]}"
        dut._log.info(f"half={half_ns} ns (SCK = clk/{2 * half_ns / 10:.1f}): OK")


@cocotb.test()
async def test_abort(dut):
    """If a packet is cut in the middle (CS rises after 3 bits) the next packet must start clean."""
    got, frames = await setup(dut)
    half = 50

    # Half packet: only 3 bits
    dut.cs_n_i.value = 0
    await Timer(half, unit="ns")
    for bit in [1, 0, 1]:
        dut.mosi_i.value = bit
        await Timer(half, unit="ns")
        dut.sck_i.value = 1
        await Timer(half, unit="ns")
        dut.sck_i.value = 0
    await Timer(half, unit="ns")
    dut.cs_n_i.value = 1
    await Timer(4 * half, unit="ns")

    # Full packet
    data = [0x12, 0x34]
    miso = await spi_xfer(dut, data, half_ns=half)
    await ClockCycles(dut.clk, 5)
    assert got == data, f"Half packet leaked: {[hex(b) for b in got]}"
    assert miso == expected_miso(data)
    assert len(frames) == 2, "Two frame_starts expected (half + full)"


@cocotb.test()
async def test_many_frames(dut):
    """20 packets back to back, each of a different length."""
    got, frames = await setup(dut)
    for n in range(20):
        got.clear()
        data = [random.getrandbits(8) for _ in range(random.randint(1, 6))]
        miso = await spi_xfer(dut, data, half_ns=random.choice([30, 45, 80]))
        await ClockCycles(dut.clk, 5)
        assert got == data, f"packet {n}"
        assert miso == expected_miso(data), f"packet {n} MISO"
    assert len(frames) == 20
