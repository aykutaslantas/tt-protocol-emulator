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
  - SPISlave:  kucuk bir "SPI flash": 0x02 adr data... (yaz), 0x03 adr ... (oku).
               Her CS penceresindeki MOSI byte'larini transactions'a kaydeder.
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

from protoemu import (SPI_PROG, pack_clkdiv, spi_init, spi_pinctrl,  # noqa: E402
                      spi_xfer)
from test_core import NSM, configure, feeder, load_program, rx_read, setup  # noqa: E402

MOSI, MISO, SCK, CS = 0, 3, 8, 9
SPI_PINS = (1 << MOSI) | (1 << SCK) | (1 << CS)


# ======================================================================
# SPI slave modeli (mode 0, kucuk bir flash)
# ======================================================================
class SPISlave:
    def __init__(self):
        self.mem = bytearray(256)
        self.transactions = []          # her CS penceresinde gelen MOSI byte'lari
        self.miso = 0
        self.prev_cs, self.prev_sck = 1, 0
        self.cur = []
        self.nbit, self.shift, self.tx = 0, 0, 0
        self.state, self.cmd, self.ptr = "cmd", 0, 0

    def _handle(self, b):
        """Bir byte geldi: bir sonraki gonderilecek byte'i (tx) hazirla."""
        if self.state == "cmd":
            self.cmd, self.state, self.tx = b, "addr", 0
        elif self.state == "addr":
            self.ptr, self.state = b, "data"
            self.tx = self.mem[self.ptr] if self.cmd == 0x03 else 0
        else:
            if self.cmd == 0x02:
                self.mem[self.ptr] = b
                self.tx = 0
            self.ptr = (self.ptr + 1) & 0xFF
            if self.cmd == 0x03:
                self.tx = self.mem[self.ptr]

    def step(self, cs, sck, mosi):
        if self.prev_cs and not cs:                      # CS dustu: yeni islem
            self.cur, self.nbit, self.shift = [], 0, 0
            self.state, self.tx = "cmd", 0
            self.miso = 0
        elif not self.prev_cs and cs:                    # CS kalkti: islem bitti
            self.transactions.append(self.cur)
        elif not cs:
            if sck and not self.prev_sck:                # yukselen kenar: MOSI'yi oku
                self.shift = ((self.shift << 1) | mosi) & 0xFF
                self.nbit += 1
                if self.nbit == 8:
                    self.cur.append(self.shift)
                    self._handle(self.shift)
                    self.nbit, self.shift = 0, 0
            elif not sck and self.prev_sck:              # dusen kenar: sonraki MISO biti
                self.miso = (self.tx >> (7 - self.nbit)) & 1
        self.prev_cs, self.prev_sck = cs, sck


# ======================================================================
# Pin modeli + mode 0 denetcisi
# ======================================================================
async def spi_bus(dut, slave, stats):
    prev = (1, 0, 0)                                     # cs, sck, mosi
    while True:
        drv = int(dut.pins_driven.value)
        out = int(dut.pins_out.value)

        def line(p, idle):
            return (out >> p) & 1 if (drv >> p) & 1 else idle

        # surulmezken: CS pull-up (1), SCK 0, MOSI (uo_out) 0
        cs, sck, mosi = line(CS, 1), line(SCK, 0), line(MOSI, 0)
        pcs, psck, pmosi = prev
        if sck and not psck and not cs:
            assert mosi == pmosi, "mode 0 ihlali: MOSI, SCK yukselirken degisti"
            stats["edges"] += 1
        if cs != pcs:
            assert not sck, "mode 0 ihlali: CS kenarinda SCK 1"
        prev = (cs, sck, mosi)

        dut.pins_in.value = slave.miso << MISO
        slave.step(cs, sck, mosi)
        await FallingEdge(dut.clk)


async def run_spi(dut, data_words, n_rx, slave, clkdiv=2):
    """SPI programini SM0'da kostur. Host her byte icin bir RX word okur:
    PUSH bloklu oldugu icin okunmazsa SM 4 byte'tan sonra durur."""
    stats = {"edges": 0}
    await load_program(dut, SPI_PROG)
    await configure(dut, clkdivs=[pack_clkdiv(clkdiv)] * NSM,
                    pinctrls=[spi_pinctrl(MOSI, SCK, MISO)] + [0] * (NSM - 1))
    cocotb.start_soon(spi_bus(dut, slave, stats))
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
