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
                  rx_empty, rx_overflow, tx_full)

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


# ======================================================================
# SPI ve I2C, uctan uca: program ve komutlar SPI host'tan, cihaz pinlerde
# ======================================================================
from models.i2c_eeprom import I2CMonitor, I2CSlave                      # noqa: E402
from models.spi_flash import SPISlave                                   # noqa: E402
from protoemu import (I2C_PROG, SPI_PROG, i2c_pinctrl, i2c_read,         # noqa: E402
                      i2c_result, i2c_start, i2c_stop, i2c_write, spi_init,
                      spi_pinctrl, spi_xfer)


async def transact(host, sm, words, n_rx, max_polls=4000):
    """TX kelimelerini gonder, RX'ten n_rx word oku; ikisi ic ice.
    TX FIFO 4 word tutar: kelime ancak tx_full = 0 iken gonderilir (yoksa overflow).
    SPI ve I2C programlari 'push block' kullanir: host okumazsa SM 4 sonuctan sonra
    durur ve TX'i de bosaltmaz. Bu yuzden her STATUS okumasindan sonra once RX'e bakilir."""
    words = list(words)
    rx = []
    for _ in range(max_polls):
        if not words and len(rx) >= n_rx:
            return rx
        status = await host.reg_read(REG_STATUS)
        assert not rx_overflow(status, sm), f"RX overflow, STATUS = {status:#07x}"
        if len(rx) < n_rx and not rx_empty(status, sm):
            rx += await host.rx_read(sm, 1)
        elif words and not tx_full(status, sm):
            await host.tx_words(sm, [words.pop(0)])
    raise AssertionError(f"transact bitmedi: {len(words)} kelime gonderilmedi, "
                         f"{len(rx)}/{n_rx} sonuc okundu")


# SPI pinleri. MISO bir uio pininde: ui_in'i host modeli (ProtoEmuHost) surer,
# MISO orada olsaydi iki model ayni portu yazardi.
SPI_MOSI, SPI_SCK, SPI_CS, SPI_MISO = 0, 8, 9, 10     # uo_out[0], uio[0], uio[1], uio[2]


async def spi_pads(dut, slave, stats, mode=0):
    """Kartin SPI tarafi: CS'de pull-up (surulmezken 1), SCK surulmezken 0.
    MOSI uo_out[0]: uo_out pinleri surulmezken 0 verir. Her cycle mode 0 kurallarini
    denetler ve slave'in MISO bitini uio_in'e verir."""
    cpol, cpha = mode >> 1, mode & 1
    prev = (1, cpol, 0)                                # cs, sck, mosi
    while True:
        oe, uo = int(dut.uio_oe.value), int(dut.uio_out.value)

        def uio(p, idle):
            b = p - 8
            return (uo >> b) & 1 if (oe >> b) & 1 else idle

        cs, sck = uio(SPI_CS, 1), uio(SPI_SCK, cpol)
        mosi = (int(dut.uo_out.value) >> SPI_MOSI) & 1
        pcs, psck, pmosi = prev
        if sck != psck and not cs and (psck == cpol) != bool(cpha):   # ornekleme kenari
            assert mosi == pmosi, f"mode {mode} ihlali: MOSI ornekleme kenarinda degisti"
            stats["edges"] += 1
        if cs != pcs:
            assert sck == cpol, f"mode {mode} ihlali: CS kenarinda SCK aktif"
        prev = (cs, sck, mosi)
        dut.uio_in.value = slave.miso << (SPI_MISO - 8)
        slave.step(cs, sck, mosi)
        await FallingEdge(dut.clk)


async def run_spi_system(dut, data_words, n_rx, slave, clkdiv, program=SPI_PROG, mode=0):
    """SPI master programini SPI host uzerinden SM0'a yukle ve kostur."""
    host = await start(dut)
    stats = {"edges": 0}
    cocotb.start_soon(spi_pads(dut, slave, stats, mode))
    await host.imem_write(0, program)
    await host.reg_write(REG_CLKDIV(0), pack_clkdiv(clkdiv))
    await host.reg_write(REG_PINCTRL(0), spi_pinctrl(SPI_MOSI, SPI_SCK, SPI_MISO))
    await host.reg_write(REG_CTRL, 0b0001)
    rx = await transact(host, 0, [spi_init()] + data_words, n_rx)
    await ClockCycles(dut.clk, 100 * clkdiv)           # son byte'tan sonra CS kalksin
    return [w & 0xFF for w in rx], stats


@cocotb.test()
async def test_spi_flash_via_spi(dut):
    """SPI master, tam sistem: flash'a 2 byte yaz (0x02), ayri bir CS penceresinde
    geri oku (0x03). Program, config ve veri SPI host'tan; flash uio pinlerinde."""
    slave = SPISlave()
    words = spi_xfer([0x02, 0x10, 0xDE, 0xAD]) + spi_xfer([0x03, 0x10, 0x00, 0x00])
    rx, stats = await run_spi_system(dut, words, 8, slave, clkdiv=2)
    dut._log.info(f"MISO: {[hex(b) for b in rx]}  CS pencereleri: {slave.transactions}")
    assert slave.transactions == [[0x02, 0x10, 0xDE, 0xAD], [0x03, 0x10, 0x00, 0x00]]
    assert bytes(slave.mem[0x10:0x12]) == b"\xde\xad"
    assert rx[6:8] == [0xDE, 0xAD], [hex(b) for b in rx]
    assert stats["edges"] == 64, f"SCK kenari {stats['edges']} != 8 byte x 8"


@cocotb.test()
async def test_spi_max_speed_via_spi(dut):
    """clkdiv 1 (6.67 MHz SCK), tam sistem. Core testinden farki: MISO cipe
    2-flop synchronizer uzerinden girer ve SCK cikisi registered; MISO'nun dogru
    kenarda orneklendigini bu gecikmelerle birlikte gosterir."""
    slave = SPISlave()
    slave.mem[0x40:0x44] = bytes([0x12, 0x34, 0x56, 0x78])
    rx, stats = await run_spi_system(dut, spi_xfer([0x03, 0x40, 0, 0, 0, 0]), 6, slave,
                                     clkdiv=1)
    assert rx[2:] == [0x12, 0x34, 0x56, 0x78], [hex(b) for b in rx]
    assert slave.transactions == [[0x03, 0x40, 0, 0, 0, 0]], slave.transactions
    assert stats["edges"] == 48


# I2C pinleri: open drain icin okunabilir (uio) pinler
I2C_SDA, I2C_SCL = 8, 9                                # uio[0], uio[1]
I2C_W, I2C_R = 0x50 << 1, (0x50 << 1) | 1              # 0xA0, 0xA1


async def i2c_pads(dut, slave, mon, timing=None):
    """Open drain hat: cip (uio_oe = 1, uio_out = 0) ya da slave cekiyorsa 0,
    kimse cekmiyorsa pull-up ile 1. Cip bir hatti 1'e surerse hata."""
    bs, bc = I2C_SDA - 8, I2C_SCL - 8
    while True:
        oe, uo = int(dut.uio_oe.value), int(dut.uio_out.value)
        for b in (bs, bc):
            assert not ((oe >> b) & 1 and (uo >> b) & 1), \
                f"uio[{b}] 1'e suruluyor: open drain ihlali"
        if not (oe >> bc) & 1 and slave.scl_low:
            slave.held += 1                            # stretching SM'i gercekten bekletiyor
        sda = 0 if (oe >> bs) & 1 or slave.sda_low else 1
        scl = 0 if (oe >> bc) & 1 or slave.scl_low else 1
        dut.uio_in.value = (sda << bs) | (scl << bc)
        mon.step(scl, sda)
        if timing is not None:
            timing.step(scl, sda)
        slave.step(scl, sda)
        await FallingEdge(dut.clk)


async def run_i2c_system(dut, words, n_rx, slave, clkdiv=4, program=I2C_PROG, timing=None):
    """I2C master programini SPI host uzerinden SM0'a yukle ve kostur."""
    host = await start(dut)
    mon = I2CMonitor()
    cocotb.start_soon(i2c_pads(dut, slave, mon, timing))
    await host.imem_write(0, program)
    await host.reg_write(REG_CLKDIV(0), pack_clkdiv(clkdiv))
    await host.reg_write(REG_PINCTRL(0), i2c_pinctrl(I2C_SDA))
    await host.reg_write(REG_CTRL, 0b0001)
    rx = await transact(host, 0, words, n_rx)
    await ClockCycles(dut.clk, 400 * clkdiv)           # son STOP tamamlansin
    return [i2c_result(w) for w in rx], mon.log


@cocotb.test()
async def test_i2c_eeprom_via_spi(dut):
    """I2C master, tam sistem: EEPROM'a 2 byte yaz, repeated START ile geri oku
    (ilk okumada ACK, ikincide NACK)."""
    slave = I2CSlave()
    W, R = I2C_W, I2C_R
    words = [i2c_start(), i2c_write(W), i2c_write(0x10), i2c_write(0x42), i2c_write(0x43),
             i2c_stop(),
             i2c_start(), i2c_write(W), i2c_write(0x10),
             i2c_start(), i2c_write(R), i2c_read(ack=True), i2c_read(ack=False),
             i2c_stop()]
    res, log = await run_i2c_system(dut, words, 9, slave)
    dut._log.info(f"RX: {[(hex(d), a) for d, a in res]}  bus: {log}")
    for (data, ack), b in zip(res[:7], [W, 0x10, 0x42, 0x43, W, 0x10, R]):
        assert ack == 0, f"{b:#04x} icin ACK bekleniyordu"
        assert data == b, f"SDA geri okuma {data:#04x} != {b:#04x}"
    assert bytes(slave.mem[0x10:0x12]) == b"\x42\x43"
    assert res[7] == (0x42, 0), f"1. okuma {res[7]}"
    assert res[8] == (0x43, 1), f"2. okuma {res[8]}"
    assert log == ["S", (W, 0), (0x10, 0), (0x42, 0), (0x43, 0), "P",
                   "S", (W, 0), (0x10, 0),
                   "S", (R, 0), (0x42, 0), (0x43, 1), "P"], log


@cocotb.test()
async def test_i2c_stretch_nack_via_spi(dut):
    """I2C, tam sistem: olmayan adrese NACK, sonra her byte'tan sonra SCL'yi 200 cycle
    tutan slave ile yazma ve okuma. SCL, synchronizer uzerinden okunur."""
    slave = I2CSlave(stretch=200)
    W, R = I2C_W, I2C_R
    words = [i2c_start(), i2c_write(0xB0), i2c_stop(),
             i2c_start(), i2c_write(W), i2c_write(0x20), i2c_write(0x5A), i2c_stop(),
             i2c_start(), i2c_write(W), i2c_write(0x20),
             i2c_start(), i2c_write(R), i2c_read(ack=False), i2c_stop()]
    res, log = await run_i2c_system(dut, words, 8, slave)
    dut._log.info(f"stretching: {slave.stretches} kez, SM {slave.held} cycle bekledi")
    assert res[0] == (0xB0, 1), f"olmayan adres: {res[0]}"
    assert slave.stretches >= 7, f"stretch sayisi {slave.stretches}"
    assert slave.held > 0, "SM, slave SCL'yi tutarken hic beklemedi"
    assert slave.mem[0x20] == 0x5A
    assert res[7] == (0x5A, 1), res[7]
    assert log == ["S", (0xB0, 1), "P",
                   "S", (W, 0), (0x20, 0), (0x5A, 0), "P",
                   "S", (W, 0), (0x20, 0),
                   "S", (R, 0), (0x5A, 1), "P"], log


# ======================================================================
# I2C Fast-mode (400 kHz), tam sistem: zamanlama cipin pinlerinde olculur
# ======================================================================
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "tools"))
import asm                                                              # noqa: E402
from i2c_timing import I2cTiming                                        # noqa: E402

I2C_FAST_PROG = asm.assemble_file(os.path.join(os.path.dirname(__file__), "..", "tools",
                                               "programs", "i2c_master_fast.haay")).words


@cocotb.test()
async def test_i2c_fast_mode_via_spi(dut):
    """i2c_master_fast.haay, CLKDIV 10 = 400 kHz, tam sistem: program SPI host'tan,
    EEPROM uio pinlerinde. SCL ve SDA pad'de (output register ve input synchronizer ile)
    Fast-mode sinirlarina karsi olculur; gl_test'te ayni olcum netlist uzerinde yapilir."""
    slave = I2CSlave()
    timing = I2cTiming(clock_ns=25)
    W, R = I2C_W, I2C_R
    words = [i2c_start(), i2c_write(W), i2c_write(0x30), i2c_write(0x9A), i2c_stop(),
             i2c_start(), i2c_write(W), i2c_write(0x30),
             i2c_start(), i2c_write(R), i2c_read(ack=False), i2c_stop()]
    res, log = await run_i2c_system(dut, words, 7, slave, clkdiv=10, program=I2C_FAST_PROG,
                                    timing=timing)
    dut._log.info("Fast-mode zamanlama (pad):\n" + timing.report("fast"))
    assert slave.mem[0x30] == 0x9A
    assert res[6] == (0x9A, 1), res
    assert log == ["S", (W, 0), (0x30, 0), (0x9A, 0), "P",
                   "S", (W, 0), (0x30, 0),
                   "S", (R, 0), (0x9A, 1), "P"], log
    assert timing.violations("fast") == [], timing.violations("fast")
    assert timing.min["period"] == 2500, timing.min["period"]


# ======================================================================
# SPI mode 1-3, tam sistem (tools/programs/spi_modeN.haay)
# ======================================================================
SPI_MODE_PROGS = {m: asm.assemble_file(os.path.join(os.path.dirname(__file__), "..", "tools",
                                                    "programs", f"spi_mode{m}.haay")).words
                  for m in (1, 2, 3)}


async def spi_mode_via_spi(dut, mode):
    """clkdiv 1, flash'a yaz ve geri oku; pad'de mode'un kurallari denetlenir."""
    slave = SPISlave(mode)
    words = spi_xfer([0x02, 0x20, 0xC3, 0x3C]) + spi_xfer([0x03, 0x20, 0x00, 0x00])
    rx, stats = await run_spi_system(dut, words, 8, slave, clkdiv=1,
                                     program=SPI_MODE_PROGS[mode], mode=mode)
    dut._log.info(f"mode {mode}: MISO {[hex(b) for b in rx]}")
    assert slave.transactions == [[0x02, 0x20, 0xC3, 0x3C], [0x03, 0x20, 0x00, 0x00]]
    assert rx[6:8] == [0xC3, 0x3C], [hex(b) for b in rx]
    assert stats["edges"] == 64


@cocotb.test()
async def test_spi_mode1_via_spi(dut):
    """SPI mode 1 (CPOL 0, CPHA 1), tam sistem, 5.71 MHz."""
    await spi_mode_via_spi(dut, 1)


@cocotb.test()
async def test_spi_mode2_via_spi(dut):
    """SPI mode 2 (CPOL 1, CPHA 0), tam sistem, 6.67 MHz. SCK bosta 1 (uio pull-up)."""
    await spi_mode_via_spi(dut, 2)


@cocotb.test()
async def test_spi_mode3_via_spi(dut):
    """SPI mode 3 (CPOL 1, CPHA 1), tam sistem, 5.71 MHz."""
    await spi_mode_via_spi(dut, 3)
