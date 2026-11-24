"""
host_ctrl birim testleri (byte seviyesi).

spi_slave yerine test, rx_byte/rx_valid/frame_active'i dogrudan surer.
core yerine test, imem/tx_push/tx_clear_ovf pulse'larini bir monitor ile toplar
ve tx_full/tx_empty/tx_overflow girislerini kendisi verir.
Butun girisler clk'nin dusen kenarinda degistirilir.
"""

import cocotb
from cocotb.clock import Clock
from cocotb.triggers import FallingEdge, RisingEdge, ReadOnly

NSM = 4


# ------------------------------------------------------------------
# Yardimcilar
# ------------------------------------------------------------------
async def monitor(dut, log):
    """Her yukselen kenarda core'a giden pulse'lari kaydet."""
    while True:
        await RisingEdge(dut.clk)
        await ReadOnly()
        if int(dut.imem_we.value):
            log["imem"].append((int(dut.imem_waddr.value), int(dut.imem_wdata.value)))
        push = int(dut.tx_push.value)
        if push:
            log["push"].append((push, int(dut.tx_push_data.value)))
        clr = int(dut.tx_clear_ovf.value)
        if clr:
            log["clr"].append(clr)


async def setup(dut):
    cocotb.start_soon(Clock(dut.clk, 16, unit="ns").start())
    dut.rst_n.value = 0
    dut.frame_active.value = 0
    dut.rx_valid.value = 0
    dut.rx_byte.value = 0
    dut.tx_full.value = 0
    dut.tx_empty.value = 0
    dut.tx_overflow.value = 0
    for _ in range(3):
        await FallingEdge(dut.clk)
    dut.rst_n.value = 1
    await FallingEdge(dut.clk)
    log = {"imem": [], "push": [], "clr": []}
    cocotb.start_soon(monitor(dut, log))
    return log


async def frame(dut, data, between=None):
    """CS low -> byte'lar -> CS high.
    Her byte'in rx_valid cycle'inda tx_byte'i okur ve liste olarak dondurur.
    (spi_slave o degeri bir SONRAKI byte'ta MISO'dan gonderir.)
    between(i): i. byte'tan sonra cagrilir (girisleri degistirmek icin)."""
    dut.frame_active.value = 1
    await FallingEdge(dut.clk)
    await FallingEdge(dut.clk)
    sampled = []
    for i, b in enumerate(data):
        dut.rx_byte.value = b
        dut.rx_valid.value = 1
        await ReadOnly()
        sampled.append(int(dut.tx_byte.value))
        await FallingEdge(dut.clk)
        dut.rx_valid.value = 0
        if between:
            between(i)
        for _ in range(3):                 # gercek SPI'da byte'lar arasi ~48 cycle var
            await FallingEdge(dut.clk)
    dut.frame_active.value = 0
    for _ in range(3):
        await FallingEdge(dut.clk)
    return sampled


async def reg_write(dut, addr, val, extra=()):
    await frame(dut, [0x02, addr, *val.to_bytes(4, "big"), *extra])


async def reg_read(dut, addr, between=None):
    s = await frame(dut, [0x03, addr, 0, 0, 0, 0], between)
    # s[1] adres byte'inda hazirlanan b3, s[2..4] dummy'lerde b2 b1 b0
    return int.from_bytes(bytes(s[1:5]), "big")


def cfg(dut, name, n):
    return (int(getattr(dut, name).value) >> (32 * n)) & 0xFFFFFFFF


# ------------------------------------------------------------------
# Testler
# ------------------------------------------------------------------
@cocotb.test()
async def test_imem_write(dut):
    """Adres otomatik artar, tek kalan byte yazilmaz, adres 63'ten 0'a sarar."""
    log = await setup(dut)
    await frame(dut, [0x01, 0x05, 0x70, 0x01, 0x40, 0x40, 0x76])
    assert log["imem"] == [(5, 0x7001), (6, 0x4040)], log["imem"]

    log["imem"].clear()
    await frame(dut, [0x01, 0x3F, 0x12, 0x34, 0x56, 0x78])
    assert log["imem"] == [(63, 0x1234), (0, 0x5678)], log["imem"]


@cocotb.test()
async def test_reg_write_read(dut):
    """Config ve CTRL yazilir, REG_READ ile geri okunur."""
    await setup(dut)
    await reg_write(dut, 0x10, 0x00411A00)        # SM0_CLKDIV = 65 + 26/256
    await reg_write(dut, 0x17, 0xDEADBEEF)        # SM3_PINCTRL
    await reg_write(dut, 0x00, 0x0000000A)        # CTRL: SM1 ve SM3

    assert cfg(dut, "cfg_clkdiv", 0) == 0x00411A00
    assert cfg(dut, "cfg_pinctrl", 3) == 0xDEADBEEF
    assert int(dut.sm_en.value) == 0xA

    assert await reg_read(dut, 0x10) == 0x00411A00
    assert await reg_read(dut, 0x17) == 0xDEADBEEF
    assert await reg_read(dut, 0x00) == 0x0000000A
    assert await reg_read(dut, 0x12) == 0          # SM1_CLKDIV hic yazilmadi


@cocotb.test()
async def test_atomic_write(dut):
    """Yarim kalan yazma register'i degistirmez; fazla byte'lar yok sayilir."""
    await setup(dut)
    await frame(dut, [0x02, 0x12, 0xAA, 0xBB, 0xCC])        # 3 byte'ta CS kalkti
    assert cfg(dut, "cfg_clkdiv", 1) == 0

    await reg_write(dut, 0x12, 0x11223344, extra=(0x55, 0x66))
    assert cfg(dut, "cfg_clkdiv", 1) == 0x11223344


@cocotb.test()
async def test_status_snapshot(dut):
    """STATUS, adres byte'inin geldigi andaki degeri verir; sonraki degisimler gorunmez."""
    await setup(dut)
    dut.tx_full.value = 0b0011
    dut.tx_empty.value = 0b1100
    dut.tx_overflow.value = 0b0001

    def change(i):
        if i == 1:                                  # adres byte'indan hemen sonra
            dut.tx_full.value = 0b1111
            dut.tx_empty.value = 0b0000
            dut.tx_overflow.value = 0b1111

    assert await reg_read(dut, 0x01, between=change) == 0x1C3
    assert await reg_read(dut, 0x01) == 0xF0F          # yeni okuma yeni degeri gorur


@cocotb.test()
async def test_status_w1c(dut):
    """STATUS'a yazinca [11:8]'de 1 olan SM'lerin overflow'u temizlenir."""
    log = await setup(dut)
    await reg_write(dut, 0x01, 0x00000500)
    assert log["clr"] == [0b0101], log["clr"]


@cocotb.test()
async def test_tx_bytes_align(dut):
    """shiftdir=0 (LSB once): byte [7:0]'a; shiftdir=1 (MSB once): byte [31:24]'e."""
    log = await setup(dut)
    await frame(dut, [0x11, 0x41, 0x42])                    # SM1, shiftdir=0
    assert log["push"] == [(0b0010, 0x41), (0b0010, 0x42)], log["push"]

    log["push"].clear()
    await reg_write(dut, 0x15, 0x00010000)                  # SM2_PINCTRL: shiftdir=1
    await frame(dut, [0x12, 0x9A])
    assert log["push"] == [(0b0100, 0x9A000000)], log["push"]


@cocotb.test()
async def test_tx_words(dut):
    """4 byte = 1 word (MSB once); eksik kalan son word gonderilmez."""
    log = await setup(dut)
    await frame(dut, [0x23, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11])
    assert log["push"] == [(0b1000, 0x01020304), (0b1000, 0x05060708)], log["push"]


@cocotb.test()
async def test_invalid_ignored(dut):
    """Gecersiz komutlar ve adresler hicbir seyi degistirmez."""
    log = await setup(dut)
    for cmd in (0x00, 0x04, 0x14, 0x2F, 0xFF):              # 0x14: SM4 yok
        await frame(dut, [cmd, 0x01, 0x10, 0x12, 0x34, 0x56, 0x78])
    await reg_write(dut, 0x30, 0xFFFFFFFF)                  # tanimsiz register
    await reg_write(dut, 0x18, 0xFFFFFFFF)                  # SM4_CLKDIV yok

    assert log == {"imem": [], "push": [], "clr": []}, log
    assert int(dut.cfg_clkdiv.value) == 0
    assert int(dut.cfg_pinctrl.value) == 0
    assert int(dut.sm_en.value) == 0
    assert await reg_read(dut, 0x30) == 0
