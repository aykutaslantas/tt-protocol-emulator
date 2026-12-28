# SPDX-License-Identifier: Apache-2.0
"""
I2C and SPI master tests with side-set (core level, ISA v1 + wrap + side-set).

Programs: tools/programs/i2c_master_v2.haay and spi_master_v2.haay (compiled with the
assembler, the side-set fields of EXECCTRL come from the assembler, side_base is chosen here).
The other side: the slave models in test_i2c.py and test_spi.py (EEPROM-like I2C slave
+ protocol decoder, small SPI flash). The line models are here: same rules, with one difference:

Chip-level input delay: the core's pins_in goes through the 2-FF synchronizer in project.v
(isa.md 3.7). The line model here delays pins_in by 2 clocks; the core's pin
outputs are already registered. So the programs run with the timing of the chip (the timing
notes in the headers of the v2 programs are based on this delay).

Speed: with clkdiv 1, 8 and 60 (like test_spi.py) and once at the chip's real clock
(40 MHz): I2C 100 kHz, SPI CLKDIV 1 = 8 MHz SCK.
"""

import os
import sys
from collections import deque

import cocotb
from cocotb.triggers import FallingEdge
from cocotb.utils import get_sim_time

HERE = os.path.dirname(__file__)
sys.path.insert(0, os.path.join(HERE, "..", "common"))
sys.path.insert(0, os.path.join(HERE, "..", "..", "tools"))

import asm                                                        # noqa: E402
from protoemu import pack_clkdiv, pack_pinctrl_v1                # noqa: E402
from test_core import NSM, configure, feeder, load_program, rx_read, setup  # noqa: E402
from test_i2c import ADDR, R, W, I2CMonitor, I2CSlave            # noqa: E402
from test_spi import SPISlave                                    # noqa: E402

PROGRAMS = os.path.join(HERE, "..", "..", "tools", "programs")
I2C_V2 = asm.assemble_file(os.path.join(PROGRAMS, "i2c_master_v2.haay"))
SPI_V2 = asm.assemble_file(os.path.join(PROGRAMS, "spi_master_v2.haay"))
SYNC = 2                             # input synchronizer of project.v: 2 clocks
CLK_PS = 25000                       # 40 MHz


def delayed_inputs():
    """A line that delays pins_in by SYNC clocks: one value enters each clock, the one entered
    SYNC clocks earlier leaves."""
    return deque([0] * SYNC)


# ======================================================================
# I2C v2: SDA = 8 (uio[0]), SCL = 9 (uio[1]); host format: BYTE data [30:22]
# ======================================================================
SDA, SCL = 8, 9


def i2c_start():
    return (0b10 << 30) | (0b01 << 28)


def i2c_stop():
    return (0b11 << 30) | (0b10 << 28)


def i2c_write_v2(byte):
    return ((~byte & 0xFF) << 1) << 22


def i2c_read_v2(ack=True):
    return (1 if ack else 0) << 22


def i2c_result(word):
    return (word >> 1) & 0xFF, word & 1


def i2c_v2_pinctrl():
    """SDA = out_base = in_base, MSB first, bits into ISR from bit 0; no SET group."""
    return pack_pinctrl_v1(out_base=SDA, out_count=1, set_base=0, set_count=0, shiftdir=1,
                           in_base=SDA, in_shiftdir=1)


async def i2c_bus(dut, slave, mon, stats):
    """Open-drain line model: 0 if the SM (pindirs) or the slave pulls the line, otherwise 1.
    The SM sees the line SYNC clocks later. Records how long SCL stayed high."""
    sync = delayed_inputs()
    prev_scl, run = 1, 0
    while True:
        drv = int(dut.pins_driven.value)
        out = int(dut.pins_out.value)
        for p in (SDA, SCL):
            assert not ((drv >> p) & 1 and (out >> p) & 1), f"pin {p} is driven to 1"
        if not (drv >> SCL) & 1 and slave.scl_low:
            slave.held += 1
        sda = 0 if ((drv >> SDA) & 1) or slave.sda_low else 1
        scl = 0 if ((drv >> SCL) & 1) or slave.scl_low else 1
        if scl != prev_scl:
            stats["high" if prev_scl else "low"].append(run)
            if (drv >> SDA) & 1 != stats["sda_drv"]:
                stats["same_edge"] += 1          # the master changed SDA on the same clock as SCL
            run = 0
        run += 1
        prev_scl = scl
        stats["sda_drv"] = (drv >> SDA) & 1
        sync.append((sda << SDA) | (scl << SCL))
        dut.pins_in.value = sync.popleft()
        mon.step(scl, sda)
        slave.step(scl, sda)
        await FallingEdge(dut.clk)


async def run_i2c(dut, words, n_rx, slave, clkdiv=pack_clkdiv(4), release_on_disable=True):
    mon = I2CMonitor()
    stats = {"high": [], "low": [], "same_edge": 0, "sda_drv": 0}
    await load_program(dut, I2C_V2.words)
    await configure(dut, clkdivs=[clkdiv] * NSM, pinctrls=[i2c_v2_pinctrl()] + [0] * (NSM - 1))
    dut.cfg_execctrl.value = I2C_V2.execctrl_for(side_base=SCL,
                                                 release_on_disable=release_on_disable)
    cocotb.start_soon(i2c_bus(dut, slave, mon, stats))
    cocotb.start_soon(feeder(dut, {0: words}))
    dut.sm_en.value = 0b0001
    ticks = (clkdiv >> 16) + 1
    rx = await rx_read(dut, 0, n_rx, timeout=2000 * ticks * len(words))
    for _ in range(100 * ticks):                     # let the last STOP complete
        await FallingEdge(dut.clk)
    return [i2c_result(w) for w in rx], mon.log, stats


async def i2c_write_then_read(dut, clkdiv):
    slave = I2CSlave()
    words = [i2c_start(), i2c_write_v2(W), i2c_write_v2(0x10), i2c_write_v2(0x42),
             i2c_write_v2(0x43), i2c_stop(),
             i2c_start(), i2c_write_v2(W), i2c_write_v2(0x10),
             i2c_start(), i2c_write_v2(R), i2c_read_v2(ack=True), i2c_read_v2(ack=False),
             i2c_stop()]
    res, log, stats = await run_i2c(dut, words, 9, slave, clkdiv)
    written = [W, 0x10, 0x42, 0x43, W, 0x10, R]
    assert res[:7] == [(b, 0) for b in written], res
    assert res[7:] == [(0x42, 0), (0x43, 1)], res
    assert bytes(slave.mem[0x10:0x12]) == b"\x42\x43"
    assert log == ["S", (W, 0), (0x10, 0), (0x42, 0), (0x43, 0), "P",
                   "S", (W, 0), (0x10, 0),
                   "S", (R, 0), (0x42, 0), (0x43, 1), "P"], log
    assert stats["same_edge"] == 0, "SDA changed on the same clock as SCL"
    return stats


@cocotb.test()
async def test_i2c_v2_clkdiv1(dut):
    """clkdiv 1: SCL high 7 clocks (WAIT sees the line 3 clocks late), low 5 clocks."""
    await setup(dut)
    stats = await i2c_write_then_read(dut, pack_clkdiv(1))
    assert 7 in stats["high"] and min(stats["low"]) == 5, stats


@cocotb.test()
async def test_i2c_v2_clkdiv8(dut):
    """clkdiv 8: SCL high 4 ticks (32 clocks), low 5 ticks (40 clocks)."""
    await setup(dut)
    stats = await i2c_write_then_read(dut, pack_clkdiv(8))
    assert 32 in stats["high"] and min(stats["high"]) == 32 and min(stats["low"]) == 40, stats


@cocotb.test()
async def test_i2c_v2_clkdiv60(dut):
    await setup(dut)
    stats = await i2c_write_then_read(dut, pack_clkdiv(60))
    assert min(stats["high"]) == 240 and min(stats["low"]) == 300, stats


@cocotb.test()
async def test_i2c_v2_clock_stretching(dut):
    """The slave holds SCL for 200 cycles after every byte. 'wait 1 pin SCL side 0' releases SCL
    at issue time and waits (isa.md 3.9); the data is not corrupted."""
    await setup(dut)
    slave = I2CSlave(stretch=200)
    words = [i2c_start(), i2c_write_v2(W), i2c_write_v2(0x20), i2c_write_v2(0x5A), i2c_stop(),
             i2c_start(), i2c_write_v2(W), i2c_write_v2(0x20),
             i2c_start(), i2c_write_v2(R), i2c_read_v2(ack=False), i2c_stop()]
    res, log, _ = await run_i2c(dut, words, 7, slave)
    assert slave.stretches >= 7 and slave.held > 0
    assert slave.mem[0x20] == 0x5A
    assert res[6] == (0x5A, 1), res[6]
    assert log == ["S", (W, 0), (0x20, 0), (0x5A, 0), "P",
                   "S", (W, 0), (0x20, 0),
                   "S", (R, 0), (0x5A, 1), "P"], log


@cocotb.test()
async def test_i2c_v2_100khz_release(dut):
    """Real clock (40 MHz), CLKDIV 44 + 114/256: bit period 10 us (100 kHz), SCL low
    >= 4.7 us, high >= 4.0 us. Then the SM is disabled in the middle of a byte:
    with release_on_disable = 1 both lines are released (isa.md 3.6)."""
    await setup(dut, CLK_PS, "ps")
    slave = I2CSlave()
    words = [i2c_start(), i2c_write_v2(W), i2c_write_v2(0x30), i2c_write_v2(0x99), i2c_stop()]
    res, log, stats = await run_i2c(dut, words, 3, slave, pack_clkdiv(44, 114))
    assert log == ["S", (W, 0), (0x30, 0), (0x99, 0), "P"], log
    us = CLK_PS / 1e6
    periods = sorted((h + l) * us for h, l in zip(stats["high"][1:], stats["low"][1:]))
    assert abs(periods[len(periods) // 2] - 10.0) < 0.03, periods
    assert min(stats["low"][1:]) * us >= 4.7 and min(stats["high"][1:]) * us >= 4.0, stats

    # A new START + byte; the SM is disabled while it pulls SCL
    cocotb.start_soon(feeder(dut, {0: [i2c_start(), i2c_write_v2(0x00)]}))
    for _ in range(40000):
        await FallingEdge(dut.clk)
        drv = int(dut.pins_driven.value)
        if (drv >> SCL) & 1 and (drv >> SDA) & 1 and int(dut.rx_empty.value) & 1:
            break
    else:
        raise AssertionError("SM did not pull SDA and SCL together")
    dut.sm_en.value = 0
    for _ in range(3):
        await FallingEdge(dut.clk)
    assert int(dut.pins_driven.value) & ((1 << SDA) | (1 << SCL)) == 0, "bus was not released"


# ======================================================================
# SPI v2: MOSI = 0 (uo_out[0]), MISO = 3 (ui_in[3]), SCK = 8, CS = 9 (uio)
# Host format same as spi_master.haay; RX: [7:0] (bit 8 is an extra sample)
# ======================================================================
MOSI, MISO, SCK, CS = 0, 3, 8, 9
SPI_PINS = (1 << MOSI) | (1 << SCK) | (1 << CS)


def spi_init():
    return 1 << 31


def spi_xfer(data):
    return [((b & 0xFF) << 24) | (int(i == len(data) - 1) << 23) for i, b in enumerate(data)]


def spi_v2_pinctrl():
    return pack_pinctrl_v1(out_base=MOSI, out_count=1, set_base=SCK, set_count=2, shiftdir=1,
                           in_base=MISO, in_shiftdir=1)


async def spi_bus(dut, slave, stats):
    """The mode 0 checker from test_spi.py; MISO reaches the SM with a delay of SYNC clocks."""
    sync = delayed_inputs()
    prev = (1, 0, 0)
    t_rise = None
    while True:
        drv = int(dut.pins_driven.value)
        out = int(dut.pins_out.value)

        def line(p, idle):
            return (out >> p) & 1 if (drv >> p) & 1 else idle

        cs, sck, mosi = line(CS, 1), line(SCK, 0), line(MOSI, 0)
        pcs, psck, pmosi = prev
        if sck and not psck and not cs:
            assert mosi == pmosi, "mode 0 violation: MOSI changed while SCK rose"
            stats["edges"] += 1
            now = get_sim_time("ps")
            if t_rise is not None:
                stats["periods"].append(now - t_rise)
            t_rise = now
        if cs != pcs:
            assert not sck, "mode 0 violation: SCK 1 on a CS edge"
            t_rise = None
        prev = (cs, sck, mosi)
        sync.append(slave.miso << MISO)
        dut.pins_in.value = sync.popleft()
        slave.step(cs, sck, mosi)
        await FallingEdge(dut.clk)


async def run_spi(dut, data_words, n_rx, slave, clkdiv=2):
    stats = {"edges": 0, "periods": []}
    await load_program(dut, SPI_V2.words)
    await configure(dut, clkdivs=[pack_clkdiv(clkdiv)] * NSM,
                    pinctrls=[spi_v2_pinctrl()] + [0] * (NSM - 1))
    dut.cfg_execctrl.value = SPI_V2.execctrl_for(side_base=SCK)
    cocotb.start_soon(spi_bus(dut, slave, stats))
    cocotb.start_soon(feeder(dut, {0: [spi_init()] + data_words}))
    dut.sm_en.value = 0b0001
    rx = await rx_read(dut, 0, n_rx, timeout=60000 * max(1, clkdiv))
    for _ in range(100 * max(1, clkdiv)):            # release CS at the end
        await FallingEdge(dut.clk)
    return [w & 0xFF for w in rx], stats


@cocotb.test()
async def test_spi_v2_write_then_read(dut):
    """Write 2 bytes to the flash (0x02), read them back in a separate CS window (0x03)."""
    await setup(dut)
    slave = SPISlave()
    words = spi_xfer([0x02, 0x10, 0xDE, 0xAD]) + spi_xfer([0x03, 0x10, 0x00, 0x00])
    rx, stats = await run_spi(dut, words, 8, slave)
    assert slave.transactions == [[0x02, 0x10, 0xDE, 0xAD], [0x03, 0x10, 0x00, 0x00]]
    assert bytes(slave.mem[0x10:0x12]) == b"\xde\xad"
    assert rx[6:8] == [0xDE, 0xAD], rx
    assert stats["edges"] == 64
    assert int(dut.pins_driven.value) & SPI_PINS == SPI_PINS, "MOSI/SCK/CS must be driven"


@cocotb.test()
async def test_spi_v2_cs_framing(dut):
    """Does the last bit release CS at the right place: three windows of 1 + 3 + 1 bytes."""
    await setup(dut)
    slave = SPISlave()
    words = spi_xfer([0xA5]) + spi_xfer([0x01, 0x02, 0x03]) + spi_xfer([0x5A])
    await run_spi(dut, words, 5, slave)
    assert slave.transactions == [[0xA5], [0x01, 0x02, 0x03], [0x5A]], slave.transactions
    assert (int(dut.pins_out.value) >> CS) & 1 == 1, "CS must be inactive (1) when the job is done"


async def spi_read_at_speed(dut, clkdiv):
    slave = SPISlave()
    slave.mem[0x40:0x44] = bytes([0x12, 0x34, 0x56, 0x78])
    rx, stats = await run_spi(dut, spi_xfer([0x03, 0x40, 0, 0, 0, 0]), 6, slave, clkdiv)
    assert rx[2:] == [0x12, 0x34, 0x56, 0x78], f"clkdiv {clkdiv}: {[hex(b) for b in rx]}"
    assert slave.transactions == [[0x03, 0x40, 0, 0, 0, 0]], slave.transactions
    assert stats["edges"] == 48
    return stats


@cocotb.test()
async def test_spi_v2_read_clkdiv1(dut):
    """clkdiv 1: 5 clocks per bit. The 'in' that lowers SCK reads MISO as it was 2 clocks
    earlier (synchronizer): the bit that just ended."""
    await setup(dut)
    await spi_read_at_speed(dut, 1)


@cocotb.test()
async def test_spi_v2_read_clkdiv8(dut):
    await setup(dut)
    await spi_read_at_speed(dut, 8)


@cocotb.test()
async def test_spi_v2_read_clkdiv60(dut):
    await setup(dut)
    await spi_read_at_speed(dut, 60)


@cocotb.test()
async def test_spi_v2_8mhz(dut):
    """Real clock (40 MHz), clkdiv 1: SCK period 125 ns (8 MHz) within a byte."""
    await setup(dut, CLK_PS, "ps")
    stats = await spi_read_at_speed(dut, 1)
    assert 5 * CLK_PS in stats["periods"] and min(stats["periods"]) == 5 * CLK_PS, \
        sorted(set(stats["periods"]))
