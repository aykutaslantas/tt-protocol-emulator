# SPDX-License-Identifier: Apache-2.0
"""imem.v unit testleri."""

import random

import cocotb
from cocotb.clock import Clock
from cocotb.triggers import ClockCycles, FallingEdge, Timer

WORDS, WIDTH, NPORTS, AW = 64, 16, 4, 6


async def setup(dut):
    cocotb.start_soon(Clock(dut.clk, 10, unit="ns").start())
    dut.we.value = 0
    dut.waddr.value = 0
    dut.wdata.value = 0
    dut.raddr.value = 0
    await ClockCycles(dut.clk, 2)
    await FallingEdge(dut.clk)


async def write(dut, addr, data):
    """Bir word yaz: dusen kenarda sur, yukselen kenarda yazilir."""
    dut.we.value = 1
    dut.waddr.value = addr
    dut.wdata.value = data
    await FallingEdge(dut.clk)
    dut.we.value = 0


async def read(dut, addrs):
    """4 porta 4 adres ver, combinational cikisi oku (clock beklemeden)."""
    dut.raddr.value = sum(a << (i * AW) for i, a in enumerate(addrs))   # Concat
    await Timer(1, unit="ns")                                           # sinyaller otursun
    packed = int(dut.rdata.value)
    return [(packed >> (i * WIDTH)) & 0xFFFF for i in range(NPORTS)]    # Slice


async def fill(dut):
    """Butun adresleri rastgele degerlerle doldur, modeli dondur."""
    model = [random.getrandbits(WIDTH) for _ in range(WORDS)]
    for addr, data in enumerate(model):
        await write(dut, addr, data)
    return model


@cocotb.test()
async def test_write_read_all_ports(dut):
    """64 adresin hepsi, 4 portun her birinden dogru okunmali."""
    await setup(dut)
    model = await fill(dut)

    # 4 port ayni adresi okuyor
    for addr in range(WORDS):
        got = await read(dut, [addr] * NPORTS)
        assert got == [model[addr]] * NPORTS, f"adres {addr}: {[hex(v) for v in got]}"

    # 4 port farkli adresleri okuyor
    for base in range(WORDS):
        addrs = [(base + 16 * p) % WORDS for p in range(NPORTS)]
        got = await read(dut, addrs)
        assert got == [model[a] for a in addrs], f"adresler {addrs}"


@cocotb.test()
async def test_write_timing(dut):
    """Yazma cycle'inda okuma eski degeri, bir sonraki cycle'da yeni degeri vermeli."""
    await setup(dut)
    await write(dut, 5, 0xAAAA)

    # Ayni cycle'da adres 5'e 0x5555 yaziyoruz ve adres 5'i okuyoruz
    dut.we.value = 1
    dut.waddr.value = 5
    dut.wdata.value = 0x5555
    got = await read(dut, [5, 5, 5, 5])
    assert got == [0xAAAA] * NPORTS, "Yazma cycle'inda eski deger okunmali"

    await FallingEdge(dut.clk)          # yukselen kenar: yazma gerceklesti
    dut.we.value = 0
    got = await read(dut, [5, 5, 5, 5])
    assert got == [0x5555] * NPORTS, "Bir sonraki cycle'da yeni deger okunmali"


@cocotb.test()
async def test_random(dut):
    """Rastgele yazma + 4 porttan rastgele okuma, Python listesi golden model."""
    await setup(dut)
    model = await fill(dut)
    collisions = 0

    for _ in range(1000):
        we = int(random.random() < 0.3)
        waddr = random.randrange(WORDS)
        wdata = random.getrandbits(WIDTH)
        addrs = [random.randrange(WORDS) for _ in range(NPORTS)]
        if we and random.random() < 0.2:
            addrs[random.randrange(NPORTS)] = waddr     # bazen bilerek ayni adres

        dut.we.value = we
        dut.waddr.value = waddr
        dut.wdata.value = wdata
        got = await read(dut, addrs)
        assert got == [model[a] for a in addrs], f"adresler {addrs}"
        if we and waddr in addrs:
            collisions += 1

        await FallingEdge(dut.clk)
        if we:
            model[waddr] = wdata

    dut.we.value = 0
    dut._log.info(f"Coverage: ayni cycle'da ayni adrese yazma+okuma = {collisions}")
    assert collisions > 0, "Yazma/okuma cakismasi hic test edilmedi"
