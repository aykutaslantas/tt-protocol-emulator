# SPDX-License-Identifier: Apache-2.0
"""
I2C master testleri (core seviyesinde, ISA v1).

Python tarafinda kucuk bir "I2C dunyasi" var:
  - i2c_bus:    open-drain hat modeli. Bir hatti SM (pindirs) ya da slave 0'a
                cekiyorsa hat 0, kimse cekmiyorsa pull-up ile 1.
  - I2CSlave:   EEPROM benzeri slave (adres 0x50), test/common/models/i2c_eeprom.py.
  - I2CMonitor: hattan bagimsiz protokol cozucu (ayni dosyada). Test, beklenen islem
                dizisini bununla karsilastirir.
SDA = pin 8 (uio[0]), SCL = pin 9 (uio[1]): open-drain icin okunabilir pin lazim.
"""

import os
import sys

import cocotb
from cocotb.triggers import FallingEdge

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "common"))

from protoemu import (I2C_PROG, i2c_pinctrl, i2c_read, i2c_result,  # noqa: E402
                      i2c_start, i2c_stop, i2c_write, pack_clkdiv)
from test_core import NSM, configure, feeder, load_program, rx_read, setup  # noqa: E402
from models.i2c_eeprom import I2CMonitor, I2CSlave           # noqa: E402

SDA, SCL = 8, 9
ADDR = 0x50
W, R = ADDR << 1, (ADDR << 1) | 1                   # 0xA0, 0xA1


# ======================================================================
# Open-drain hat modeli
# ======================================================================
async def i2c_bus(dut, slave, mon):
    """Once yaz, sonra bekle: SM'in gordugu pins_in her zaman guncel."""
    while True:
        drv = int(dut.pins_driven.value)
        out = int(dut.pins_out.value)
        for p in (SDA, SCL):
            assert not ((drv >> p) & 1 and (out >> p) & 1), \
                f"pin {p} 1'e suruluyor: open-drain ihlali"
        if not (drv >> SCL) & 1 and slave.scl_low:
            slave.held += 1                              # stretching gercekten bekletiyor
        sda = 0 if ((drv >> SDA) & 1) or slave.sda_low else 1
        scl = 0 if ((drv >> SCL) & 1) or slave.scl_low else 1
        dut.pins_in.value = (sda << SDA) | (scl << SCL)
        mon.step(scl, sda)
        slave.step(scl, sda)
        await FallingEdge(dut.clk)


async def run_i2c(dut, words, n_rx, slave, clkdiv=4):
    """I2C programini SM0'da kostur, komut word'lerini gonder, n_rx sonucu oku."""
    mon = I2CMonitor()
    await load_program(dut, I2C_PROG)
    await configure(dut, clkdivs=[pack_clkdiv(clkdiv)] * NSM,
                    pinctrls=[i2c_pinctrl(SDA)] + [0] * (NSM - 1))
    cocotb.start_soon(i2c_bus(dut, slave, mon))
    cocotb.start_soon(feeder(dut, {0: words}))
    dut.sm_en.value = 0b0001
    rx = await rx_read(dut, 0, n_rx, timeout=50000)
    for _ in range(400):                                 # son STOP tamamlansin
        await FallingEdge(dut.clk)
    return [i2c_result(w) for w in rx], mon.log


# ======================================================================
# Testler
# ======================================================================
@cocotb.test()
async def test_i2c_write_then_read(dut):
    """EEPROM'a 2 byte yaz, repeated START ile geri oku."""
    await setup(dut)
    slave = I2CSlave()
    words = [i2c_start(), i2c_write(W), i2c_write(0x10), i2c_write(0x42), i2c_write(0x43),
             i2c_stop(),
             i2c_start(), i2c_write(W), i2c_write(0x10),
             i2c_start(), i2c_write(R), i2c_read(ack=True), i2c_read(ack=False),
             i2c_stop()]
    res, log = await run_i2c(dut, words, 9, slave)
    dut._log.info(f"RX: {[(hex(d), a) for d, a in res]}")
    dut._log.info(f"bus: {log}")

    written = [W, 0x10, 0x42, 0x43, W, 0x10, R]
    for (data, ack), b in zip(res[:7], written):
        assert ack == 0, f"{b:#04x} icin ACK bekleniyordu"
        assert data == b, f"SDA geri okuma {data:#04x} != {b:#04x}"
    assert bytes(slave.mem[0x10:0x12]) == b"\x42\x43"
    assert res[7] == (0x42, 0), f"1. okuma {res[7]}"     # master ACK verdi
    assert res[8] == (0x43, 1), f"2. okuma {res[8]}"     # master NACK verdi
    assert log == ["S", (W, 0), (0x10, 0), (0x42, 0), (0x43, 0), "P",
                   "S", (W, 0), (0x10, 0),
                   "S", (R, 0), (0x42, 0), (0x43, 1), "P"], log


@cocotb.test()
async def test_i2c_nack_wrong_address(dut):
    """Olmayan adres (0x58): slave cevap vermez, ACK biti 1 (NACK)."""
    await setup(dut)
    slave = I2CSlave()
    res, log = await run_i2c(dut, [i2c_start(), i2c_write(0xB0), i2c_stop()], 1, slave)
    assert res == [(0xB0, 1)], res
    assert log == ["S", (0xB0, 1), "P"], log
    assert not any(slave.mem)


@cocotb.test()
async def test_i2c_clock_stretching(dut):
    """Slave her byte'tan sonra SCL'yi 200 cycle tutar: program bekler, veri bozulmaz."""
    await setup(dut)
    slave = I2CSlave(stretch=200)
    words = [i2c_start(), i2c_write(W), i2c_write(0x20), i2c_write(0x5A), i2c_stop(),
             i2c_start(), i2c_write(W), i2c_write(0x20),
             i2c_start(), i2c_write(R), i2c_read(ack=False), i2c_stop()]
    res, log = await run_i2c(dut, words, 7, slave)
    assert slave.stretches >= 7, f"stretch sayisi {slave.stretches}"
    assert slave.held > 0, "SM, slave SCL'yi tutarken hic beklemedi"
    dut._log.info(f"stretching: {slave.stretches} kez, SM {slave.held} cycle bekledi")
    assert slave.mem[0x20] == 0x5A
    assert res[6] == (0x5A, 1), res[6]
    assert log == ["S", (W, 0), (0x20, 0), (0x5A, 0), "P",
                   "S", (W, 0), (0x20, 0),
                   "S", (R, 0), (0x5A, 1), "P"], log
