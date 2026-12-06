# SPDX-License-Identifier: Apache-2.0
"""spi_slave.v testleri. Python RP2350'nin SPI master'ini oynar."""

import random

import cocotb
from cocotb.clock import Clock
from cocotb.triggers import ClockCycles, ReadWrite, RisingEdge, Timer

IDLE_BYTE = 0xA5   # paketin ilk byte'inda MISO'dan gelecek deger


# ======================================================================
# SPI master modeli (mode 0, MSB once)
# ======================================================================
async def spi_xfer(dut, data, half_ns=50):
    """CS'i dusur, byte'lari gonder, MISO'dan gelenleri topla, CS'i kaldir.
    Zamanlama ns cinsinden: SCK, sistem clock'una senkron DEGIL (gercekteki gibi)."""
    dut.cs_n_i.value = 0
    await Timer(half_ns, unit="ns")
    miso = []
    for b in data:
        r = 0
        for i in range(7, -1, -1):
            dut.mosi_i.value = (b >> i) & 1        # SCK dusukken MOSI'yi degistir
            await Timer(half_ns, unit="ns")
            dut.sck_i.value = 1                    # yukselen kenar:
            r = (r << 1) | int(dut.miso_o.value)   #   master MISO'yu okur
            await Timer(half_ns, unit="ns")
            dut.sck_i.value = 0
        miso.append(r)
    await Timer(half_ns, unit="ns")
    dut.cs_n_i.value = 1
    await Timer(4 * half_ns, unit="ns")            # paketler arasi CS bosta
    return miso


# ======================================================================
# DUT tarafi yardimcilari
# ======================================================================
async def responder(dut):
    """host_ctrl'un yerine: paket basinda IDLE_BYTE, sonra 'alinan byte + 1'.
    rx_valid cycle'inda (ReadWrite fazinda) tx_byte'i gunceller -> combinational gibi."""
    dut.tx_byte.value = IDLE_BYTE
    while True:
        await RisingEdge(dut.clk)
        await ReadWrite()
        if int(dut.frame_active.value) == 0:
            dut.tx_byte.value = IDLE_BYTE
        elif int(dut.rx_valid.value) == 1:
            dut.tx_byte.value = (int(dut.rx_byte.value) + 1) & 0xFF


async def monitor(dut, got, frames):
    """rx_valid darbelerini ve frame_start'lari say."""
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
# Testler
# ======================================================================
@cocotb.test()
async def test_rx_tx(dut):
    """Gonderilen byte'lar alinmali; MISO'dan beklenen cevaplar gelmeli."""
    got, frames = await setup(dut)
    data = [0x01, 0x00, 0xA5, 0xFF, 0x3C]
    miso = await spi_xfer(dut, data, half_ns=50)
    await ClockCycles(dut.clk, 5)
    assert got == data, f"Alinan: {[hex(b) for b in got]}"
    assert miso == expected_miso(data), f"MISO: {[hex(b) for b in miso]}"
    assert len(frames) == 1


@cocotb.test()
async def test_speeds(dut):
    """Farkli SCK hizlarinda, rastgele veriyle. clk=10 ns -> 30 ns yari periyot,
    40 MHz sistemde 6.67 MHz SCK'ye denk gelir (6 clock / SCK periyodu)."""
    got, frames = await setup(dut)
    for half_ns in [30, 37, 55, 123, 400]:
        got.clear()
        data = [random.getrandbits(8) for _ in range(8)]
        miso = await spi_xfer(dut, data, half_ns=half_ns)
        await ClockCycles(dut.clk, 5)
        assert got == data, f"half={half_ns} ns: alinan {[hex(b) for b in got]}"
        assert miso == expected_miso(data), f"half={half_ns} ns: MISO {[hex(b) for b in miso]}"
        dut._log.info(f"half={half_ns} ns (SCK = clk/{2 * half_ns / 10:.1f}): OK")


@cocotb.test()
async def test_abort(dut):
    """Paket yarida kesilirse (3 bit sonra CS kalkarsa) sonraki paket temiz baslamali."""
    got, frames = await setup(dut)
    half = 50

    # Yarim paket: sadece 3 bit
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

    # Tam paket
    data = [0x12, 0x34]
    miso = await spi_xfer(dut, data, half_ns=half)
    await ClockCycles(dut.clk, 5)
    assert got == data, f"Yarim paket sizmis: {[hex(b) for b in got]}"
    assert miso == expected_miso(data)
    assert len(frames) == 2, "Iki frame_start bekleniyordu (yarim + tam)"


@cocotb.test()
async def test_many_frames(dut):
    """Arka arkaya 20 paket, her biri farkli uzunlukta."""
    got, frames = await setup(dut)
    for n in range(20):
        got.clear()
        data = [random.getrandbits(8) for _ in range(random.randint(1, 6))]
        miso = await spi_xfer(dut, data, half_ns=random.choice([30, 45, 80]))
        await ClockCycles(dut.clk, 5)
        assert got == data, f"paket {n}"
        assert miso == expected_miso(data), f"paket {n} MISO"
    assert len(frames) == 20
