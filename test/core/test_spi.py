# SPDX-License-Identifier: Apache-2.0
"""
SPI master testleri (core seviyesinde, ISA v1, mode 0).

Python tarafi:
  - spi_bus:   pinleri slave'e baglar ve cipin pad davranisini modeller:
               uo_out pinleri (MOSI) surulmezken 0 verir; uio pinleri (SCK, CS)
               surulmezken high-Z'dir: CS'de harici pull-up var (1 = pasif),
               SCK icin 0 varsayiyoruz (mode 0 bos seviyesi).
               Mode 0 kurallarini her cycle denetler: SCK yukselirken MOSI
               degismemeli, CS kenarlarinda SCK 0 olmali.
  - SPISlave:  kucuk bir "SPI flash" (test/common/models/spi_flash.py).
Pinler: MOSI = 0 (uo_out[0]), MISO = 3 (ui_in[3]), SCK = 8 (uio[0]), CS = 9 (uio[1]).
CS bir uio pininde: reset'ten programin ilk komutuna kadar high-Z + pull-up = pasif.
(uo_out pininde olsaydi bu surede 0 = aktif olurdu.)
Hiz: testler clkdiv 1, 2, 8 ve 60 ile kosar. Hizli ayarlarda simulasyondaki
gecikmeler yanlis kenarda ornekleme hatasini ortebiliyor; yavas ayarlar onu yakalar.
"""

import os
import sys

import cocotb
from cocotb.triggers import FallingEdge

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "common"))
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", "tools"))

from protoemu import (SPI_PROG, pack_clkdiv, spi_init, spi_pinctrl,  # noqa: E402
                      spi_xfer)
from test_core import NSM, configure, feeder, load_program, rx_read, setup  # noqa: E402
from models.spi_flash import SPISlave                         # noqa: E402
import asm                                                    # noqa: E402

MODE_PROGS = {m: asm.assemble_file(os.path.join(os.path.dirname(__file__), "..", "..",
                                             "tools", "programs", f"spi_mode{m}.haay")).words
              for m in (1, 2, 3)}

MOSI, MISO, SCK, CS = 0, 3, 8, 9
SPI_PINS = (1 << MOSI) | (1 << SCK) | (1 << CS)


# ======================================================================
# Pin modeli + mode 0 denetcisi
# ======================================================================
async def spi_bus(dut, slave, stats, mode=0):
    cpol, cpha = mode >> 1, mode & 1
    prev = (1, cpol, 0)                                  # cs, sck, mosi
    while True:
        drv = int(dut.pins_driven.value)
        out = int(dut.pins_out.value)

        def line(p, idle):
            return (out >> p) & 1 if (drv >> p) & 1 else idle

        # surulmezken: CS pull-up (1), SCK bos seviyede (CPOL), MOSI (uo_out) 0
        cs, sck, mosi = line(CS, 1), line(SCK, cpol), line(MOSI, 0)
        pcs, psck, pmosi = prev
        if sck != psck and not cs and (psck == cpol) != bool(cpha):   # ornekleme kenari
            assert mosi == pmosi, f"mode {mode} ihlali: MOSI ornekleme kenarinda degisti"
            stats["edges"] += 1
        if cs != pcs:
            assert sck == cpol, f"mode {mode} ihlali: CS kenarinda SCK aktif"
        prev = (cs, sck, mosi)

        dut.pins_in.value = slave.miso << MISO
        slave.step(cs, sck, mosi)
        await FallingEdge(dut.clk)


async def run_spi(dut, data_words, n_rx, slave, clkdiv=2, program=SPI_PROG, mode=0):
    """SPI programini SM0'da kostur. Host her byte icin bir RX word okur:
    PUSH bloklu oldugu icin okunmazsa SM 4 byte'tan sonra durur."""
    stats = {"edges": 0}
    await load_program(dut, program)
    await configure(dut, clkdivs=[pack_clkdiv(clkdiv)] * NSM,
                    pinctrls=[spi_pinctrl(MOSI, SCK, MISO)] + [0] * (NSM - 1))
    cocotb.start_soon(spi_bus(dut, slave, stats, mode))
    cocotb.start_soon(feeder(dut, {0: [spi_init()] + data_words}))
    dut.sm_en.value = 0b0001
    rx = await rx_read(dut, 0, n_rx, timeout=60000 * max(1, clkdiv))
    for _ in range(100 * max(1, clkdiv)):                # son CS kalksin
        await FallingEdge(dut.clk)
    return [w & 0xFF for w in rx], stats


# ======================================================================
# Testler
# ======================================================================
@cocotb.test()
async def test_spi_write_then_read(dut):
    """Flash'a 2 byte yaz (0x02), ayri bir CS penceresinde geri oku (0x03)."""
    await setup(dut)
    slave = SPISlave()
    words = spi_xfer([0x02, 0x10, 0xDE, 0xAD]) + spi_xfer([0x03, 0x10, 0x00, 0x00])
    rx, stats = await run_spi(dut, words, 8, slave)
    dut._log.info(f"MISO: {[hex(b) for b in rx]}  CS pencereleri: {slave.transactions}")

    assert slave.transactions == [[0x02, 0x10, 0xDE, 0xAD], [0x03, 0x10, 0x00, 0x00]]
    assert bytes(slave.mem[0x10:0x12]) == b"\xde\xad"
    assert rx[6:8] == [0xDE, 0xAD], rx
    assert stats["edges"] == 64, f"SCK kenari {stats['edges']} != 8 byte x 8"
    assert int(dut.pins_driven.value) & SPI_PINS == SPI_PINS, "MOSI/SCK/CS surulmeli"


@cocotb.test()
async def test_spi_cs_framing(dut):
    """last biti CS'yi dogru yerde kaldiriyor mu: 1 + 3 + 1 byte'lik uc pencere."""
    await setup(dut)
    slave = SPISlave()
    words = spi_xfer([0xA5]) + spi_xfer([0x01, 0x02, 0x03]) + spi_xfer([0x5A])
    rx, _ = await run_spi(dut, words, 5, slave)
    assert slave.transactions == [[0xA5], [0x01, 0x02, 0x03], [0x5A]], slave.transactions
    assert (int(dut.pins_out.value) >> CS) & 1 == 1, "is bitince CS pasif (1) olmali"


@cocotb.test()
async def test_spi_max_speed(dut):
    """clkdiv = 1: bit basina 6 cycle (40 MHz'de 6.67 MHz SCK). Okuma dogru mu?"""
    await setup(dut)
    slave = SPISlave()
    slave.mem[0x40:0x44] = bytes([0x12, 0x34, 0x56, 0x78])
    words = spi_xfer([0x03, 0x40, 0, 0, 0, 0])
    rx, stats = await run_spi(dut, words, 6, slave, clkdiv=1)
    assert rx[2:] == [0x12, 0x34, 0x56, 0x78], [hex(b) for b in rx]
    assert stats["edges"] == 48
    assert slave.transactions == [[0x03, 0x40, 0, 0, 0, 0]], slave.transactions


async def read_at_speed(dut, clkdiv):
    """Flash'tan 4 byte oku; bit hizi clkdiv'e bagli (bit = 6 tick)."""
    await setup(dut)
    slave = SPISlave()
    slave.mem[0x40:0x44] = bytes([0x12, 0x34, 0x56, 0x78])
    rx, stats = await run_spi(dut, spi_xfer([0x03, 0x40, 0, 0, 0, 0]), 6, slave, clkdiv=clkdiv)
    assert rx[2:] == [0x12, 0x34, 0x56, 0x78], f"clkdiv {clkdiv}: {[hex(b) for b in rx]}"
    assert slave.transactions == [[0x03, 0x40, 0, 0, 0, 0]], slave.transactions
    assert stats["edges"] == 48


@cocotb.test()
async def test_spi_read_clkdiv8(dut):
    """Yavas hizda okuma: MISO'yu yanlis kenarda ornekleyen bir program burada bozulur."""
    await read_at_speed(dut, 8)


@cocotb.test()
async def test_spi_read_clkdiv60(dut):
    """Gercekci hiz: 40 MHz'de clkdiv 60 = 111 kHz SCK."""
    await read_at_speed(dut, 60)


# ======================================================================
# Mode 1-3 (tools/programs/spi_modeN.haay, assembler ile)
# ======================================================================
async def mode_write_read(dut, mode, clkdiv):
    """Mode'a gore yazilmis flash'a 2 byte yaz, ayri bir CS penceresinde geri oku.
    spi_bus mode'un kurallarini her cycle denetler (CS kenarinda SCK bosta, ornekleme
    kenarinda MOSI sabit)."""
    await setup(dut)
    slave = SPISlave(mode)
    words = spi_xfer([0x02, 0x10, 0xDE, 0xAD]) + spi_xfer([0x03, 0x10, 0x00, 0x00])
    rx, stats = await run_spi(dut, words, 8, slave, clkdiv=clkdiv, program=MODE_PROGS[mode],
                              mode=mode)
    dut._log.info(f"mode {mode}, clkdiv {clkdiv}: MISO {[hex(b) for b in rx]}")
    assert slave.transactions == [[0x02, 0x10, 0xDE, 0xAD], [0x03, 0x10, 0x00, 0x00]]
    assert bytes(slave.mem[0x10:0x12]) == b"\xde\xad"
    assert rx[6:8] == [0xDE, 0xAD], [hex(b) for b in rx]
    assert stats["edges"] == 64, f"ornekleme kenari {stats['edges']} != 8 byte x 8"
    assert (int(dut.pins_out.value) >> SCK) & 1 == mode >> 1, "bosta SCK = CPOL olmali"


@cocotb.test()
async def test_spi_mode1_max_speed(dut):
    """Mode 1 (CPOL 0, CPHA 1), clkdiv 1: 7 tick/bit = 5.71 MHz."""
    await mode_write_read(dut, 1, 1)


@cocotb.test()
async def test_spi_mode1_clkdiv8(dut):
    await mode_write_read(dut, 1, 8)


@cocotb.test()
async def test_spi_mode2_max_speed(dut):
    """Mode 2 (CPOL 1, CPHA 0), clkdiv 1: 6 tick/bit = 6.67 MHz."""
    await mode_write_read(dut, 2, 1)


@cocotb.test()
async def test_spi_mode2_clkdiv8(dut):
    await mode_write_read(dut, 2, 8)


@cocotb.test()
async def test_spi_mode3_max_speed(dut):
    """Mode 3 (CPOL 1, CPHA 1), clkdiv 1: 7 tick/bit = 5.71 MHz."""
    await mode_write_read(dut, 3, 1)


@cocotb.test()
async def test_spi_mode3_clkdiv8(dut):
    await mode_write_read(dut, 3, 8)
