# SPDX-License-Identifier: Apache-2.0
"""imem.v unit tests."""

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
    """Write a word: drive on the falling edge, written on the rising edge."""
    dut.we.value = 1
    dut.waddr.value = addr
    dut.wdata.value = data
    await FallingEdge(dut.clk)
    dut.we.value = 0


async def read(dut, addrs):
    """Give 4 addresses to the 4 ports, read the combinational output (no clock wait)."""
    dut.raddr.value = sum(a << (i * AW) for i, a in enumerate(addrs))   # Concat
    await Timer(1, unit="ns")                                           # let the signals settle
    packed = int(dut.rdata.value)
    return [(packed >> (i * WIDTH)) & 0xFFFF for i in range(NPORTS)]    # Slice


async def fill(dut):
    """Fill all addresses with random values, return the model."""
    model = [random.getrandbits(WIDTH) for _ in range(WORDS)]
    for addr, data in enumerate(model):
        await write(dut, addr, data)
    return model


@cocotb.test()
async def test_write_read_all_ports(dut):
    """All 64 addresses must read correctly from each of the 4 ports."""
    await setup(dut)
    model = await fill(dut)

    # 4 ports read the same address
    for addr in range(WORDS):
        got = await read(dut, [addr] * NPORTS)
        assert got == [model[addr]] * NPORTS, f"address {addr}: {[hex(v) for v in got]}"

    # 4 ports read different addresses
    for base in range(WORDS):
        addrs = [(base + 16 * p) % WORDS for p in range(NPORTS)]
        got = await read(dut, addrs)
        assert got == [model[a] for a in addrs], f"addresses {addrs}"


@cocotb.test()
async def test_write_timing(dut):
    """In the write cycle the read gives the old value, in the next cycle the new value."""
    await setup(dut)
    await write(dut, 5, 0xAAAA)

    # In the same cycle we write 0x5555 to address 5 and read address 5
    dut.we.value = 1
    dut.waddr.value = 5
    dut.wdata.value = 0x5555
    got = await read(dut, [5, 5, 5, 5])
    assert got == [0xAAAA] * NPORTS, "The old value must be read in the write cycle"

    await FallingEdge(dut.clk)          # rising edge: the write happened
    dut.we.value = 0
    got = await read(dut, [5, 5, 5, 5])
    assert got == [0x5555] * NPORTS, "The new value must be read in the next cycle"


@cocotb.test()
async def test_random(dut):
    """Random writes + random reads from the 4 ports, Python list as golden model."""
    await setup(dut)
    model = await fill(dut)
    collisions = 0

    for _ in range(1000):
        we = int(random.random() < 0.3)
        waddr = random.randrange(WORDS)
        wdata = random.getrandbits(WIDTH)
        addrs = [random.randrange(WORDS) for _ in range(NPORTS)]
        if we and random.random() < 0.2:
            addrs[random.randrange(NPORTS)] = waddr     # sometimes the same address on purpose

        dut.we.value = we
        dut.waddr.value = waddr
        dut.wdata.value = wdata
        got = await read(dut, addrs)
        assert got == [model[a] for a in addrs], f"addresses {addrs}"
        if we and waddr in addrs:
            collisions += 1

        await FallingEdge(dut.clk)
        if we:
            model[waddr] = wdata

    dut.we.value = 0
    dut._log.info(f"Coverage: write+read of the same address in the same cycle = {collisions}")
    assert collisions > 0, "Write/read collision was never tested"
