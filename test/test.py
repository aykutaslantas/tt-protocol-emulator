# SPDX-License-Identifier: Apache-2.0
"""
System tests: the whole chip (spi_slave + host_ctrl + core) is tested only through its pins.
We imitate what the RP2350 will do: load program and config over SPI, start the SM,
read the output pin with a UART receiver, read the RX FIFO over SPI.
The same tests also run in gate-level simulation (gl_test).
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

# The UART program uses 8 ticks per bit: tick = CLK / (8 * BAUD) = 43.403 cycles
DIV = CLK_HZ / (8 * BAUD)
DIV_INT = int(DIV)                         # 43
DIV_FRAC = int((DIV - DIV_INT) * 256)      # 103 -> 43 + 103/256
BIT_CYCLES = round(CLK_HZ / BAUD)          # 347

# At reset all 4 RX FIFOs are empty: STATUS[15:12] = 1111
RX_ALL_EMPTY = 0xF << 12


def pin(dut, n):
    """A function returning the instantaneous value of uo_out[n] (for the UART receiver)."""
    return lambda: (int(dut.uo_out.value) >> n) & 1


async def start(dut):
    """Clock -> reset -> release. The clock starts first because the reset is synchronous."""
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
    """The UART program is loaded over SPI, SM0 is started, 'Hi' comes out of uo_out[0] at
    115200 baud."""
    host = await start(dut)

    prog, start_addr = uart_tx_with_oe(0)                    # UART_PROG + pindirs prologue
    await host.imem_write(0, prog)
    await host.reg_write(REG_CLKDIV(0), pack_clkdiv(DIV_INT, DIV_FRAC))
    await host.reg_write(REG_PINCTRL(0), pack_pinctrl_v1(start_addr=start_addr))  # pin 0
    await host.reg_write(REG_CTRL, 0b0001)                  # enable after the config

    rx = cocotb.start_soon(uart_receive(dut.clk, pin(dut, 0), BIT_CYCLES, 2))
    await host.tx_bytes(0, b"Hi")
    got = await rx

    dut._log.info(f"uo_out[0]: {got!r}")
    assert got == b"Hi"


@cocotb.test()
async def test_reg_readback(dut):
    """The config is read back; the full/empty/overflow bits in STATUS and W1C work correctly."""
    host = await start(dut)

    await host.reg_write(REG_CLKDIV(2), 0x12345600)
    await host.reg_write(REG_PINCTRL(3), 0x0055AA33)
    assert await host.reg_read(REG_CLKDIV(2)) == 0x12345600
    assert await host.reg_read(REG_PINCTRL(3)) == 0x0055AA33

    # Initially: all TX and RX FIFOs empty, none full, no overflow
    assert await host.reg_read(REG_STATUS) == RX_ALL_EMPTY | 0x0F0

    # SM1 disabled, 5 bytes to its TX FIFO: 4 fit, the 5th overflows
    await host.tx_bytes(1, bytes(5))
    status = await host.reg_read(REG_STATUS)
    expected = RX_ALL_EMPTY | (1 << 9) | (0b1101 << 4) | (1 << 1)  # ovf SM1, SM1 full
    assert status == expected, f"STATUS = {status:#07x}, expected {expected:#07x}"

    # W1C: overflow is cleared, full/empty stay the same
    await host.reg_write(REG_STATUS, 1 << 9)
    status = await host.reg_read(REG_STATUS)
    expected = RX_ALL_EMPTY | (0b1101 << 4) | (1 << 1)
    assert status == expected, f"STATUS = {status:#07x}, expected {expected:#07x}"


@cocotb.test()
async def test_uio_hiz_in_reset(dut):
    """If a reset comes while an SM is driving the uio pins, uio_oe must go to 0 without
    waiting for a clock."""
    host = await start(dut)

    # open pindirs for uio[0..1] (SM pin 8..9) and wait
    await host.imem_write(0, [SET_PINDIRS(0b11), JMP(1)])
    await host.reg_write(REG_CLKDIV(0), pack_clkdiv(1))
    await host.reg_write(REG_PINCTRL(0), pack_pinctrl_v1(out_base=8, out_count=2,
                                                         set_base=8, set_count=2))
    assert int(dut.uio_oe.value) == 0, "uio must not be driven before the SM starts (pindirs = 0)"
    await host.reg_write(REG_CTRL, 0b0001)
    await ClockCycles(dut.clk, 10)
    assert int(dut.uio_oe.value) == 0b11, f"uio_oe = {int(dut.uio_oe.value):#04x}"

    dut.rst_n.value = 0
    await Timer(1, unit="ns")                               # without waiting even one clock edge
    assert int(dut.uio_oe.value) == 0


@cocotb.test()
async def test_uart_loopback_via_spi(dut):
    """Full system loopback: SPI -> SM0 UART TX -> uio[0] -> (wire) -> uio_in[0] ->
    synchronizer -> SM1 UART RX -> RX FIFO -> SPI RX_READ.
    The UART is fast so gl_test finishes quickly: CLKDIV 4 -> 32 cycles per bit."""
    host = await start(dut)

    async def wire_uio0():
                # The wire on uio[0] on the board: 1 via the pull-up when not driven (UART idle)
        while True:
            oe = int(dut.uio_oe.value) & 1
            val = (int(dut.uio_out.value) & 1) if oe else 1
            dut.uio_in.value = val
            await FallingEdge(dut.clk)

    cocotb.start_soon(wire_uio0())

    PIN = 8                                                 # uio[0] = SM pin 8
    tx_prog, tx_start = uart_tx_with_oe(base=len(UART_RX_PROG))
    await host.imem_write(0, UART_RX_PROG + tx_prog)        # RX at 0, TX behind it
    await host.reg_write(REG_CLKDIV(0), pack_clkdiv(4))    # TX: 8 ticks/bit -> 32 cycles/bit
    await host.reg_write(REG_CLKDIV(1), pack_clkdiv(2))    # RX: 16 ticks/bit -> 32 cycles/bit
    await host.reg_write(REG_PINCTRL(0), pack_pinctrl_v1(out_base=PIN, set_base=PIN,
                                                         start_addr=tx_start))
    await host.reg_write(REG_PINCTRL(1), pack_pinctrl_v1(out_count=0, set_count=0,
                                                         start_addr=0, in_base=PIN,
                                                         jmp_pin=PIN))
    await host.reg_write(REG_CTRL, 0b0011)

    msg = b"Hi!"
    await host.tx_bytes(0, msg)

    words = []
    for _ in range(50):                                     # look at STATUS, read if any
        status = await host.reg_read(REG_STATUS)
        assert not rx_overflow(status, 1), f"RX overflow, STATUS = {status:#07x}"
        if not rx_empty(status, 1):
            words += await host.rx_read(1, 1)
            if len(words) == len(msg):
                break
    got = bytes(w >> 24 for w in words)                     # byte is in ISR[31:24]
    dut._log.info(f"RX_READ: {[hex(w) for w in words]} -> {got!r}")
    assert got == msg

def REG_EXECCTRL(n):
    return 0x18 + n


@cocotb.test()
async def test_uart_loopback_v2_via_spi(dut):
    """ISA v2 wrap, end to end: EXECCTRL is written over SPI, RX v2 (10 words) at 0,
    TX v2 (7 words + prologue) behind it. Same loopback: SM0 TX -> uio[0] -> SM1 RX -> RX_READ.
    The v1 loopback used 24 words, this one 20."""
    host = await start(dut)

    async def wire_uio0():
                # The wire on uio[0] on the board: 1 via the pull-up when not driven (UART idle)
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
    await host.reg_write(REG_CLKDIV(0), pack_clkdiv(4))    # TX: 8 ticks/bit -> 32 cycles/bit
    await host.reg_write(REG_CLKDIV(1), pack_clkdiv(2))    # RX: 16 ticks/bit -> 32 cycles/bit
    await host.reg_write(REG_PINCTRL(0), pack_pinctrl_v1(out_base=PIN, set_base=PIN,
                                                         start_addr=tx_start))
    await host.reg_write(REG_PINCTRL(1), pack_pinctrl_v1(out_count=0, set_count=0,
                                                         start_addr=0, in_base=PIN,
                                                         jmp_pin=PIN))
    await host.reg_write(REG_EXECCTRL(0), tx_exec)
    await host.reg_write(REG_EXECCTRL(1), rx_exec)
    assert await host.reg_read(REG_EXECCTRL(0)) == tx_exec
    assert await host.reg_read(REG_EXECCTRL(1)) == rx_exec
    await host.reg_write(REG_CTRL, 0b0011)                  # enable after the config

    msg = b"Hi!"
    await host.tx_bytes(0, msg)

    words = []
    for _ in range(50):                                     # look at STATUS, read if any
        status = await host.reg_read(REG_STATUS)
        assert not rx_overflow(status, 1), f"RX overflow, STATUS = {status:#07x}"
        if not rx_empty(status, 1):
            words += await host.rx_read(1, 1)
            if len(words) == len(msg):
                break
    got = bytes(w >> 24 for w in words)                     # byte is in ISR[31:24]
    dut._log.info(f"v2 RX_READ: {[hex(w) for w in words]} -> {got!r}")
    assert got == msg


# ======================================================================
# SPI and I2C, end to end: program and commands from the SPI host, the device on the pins
# ======================================================================
from models.i2c_eeprom import I2CMonitor, I2CSlave                      # noqa: E402
from models.spi_flash import SPISlave                                   # noqa: E402
from protoemu import (I2C_PROG, SPI_PROG, i2c_pinctrl, i2c_read,         # noqa: E402
                      i2c_result, i2c_start, i2c_stop, i2c_write, spi_init,
                      spi_pinctrl, spi_xfer)


async def transact(host, sm, words, n_rx, max_polls=4000):
    """Send the TX words, read n_rx words from RX; both interleaved.
    The TX FIFO holds 4 words: a word is sent only while tx_full = 0 (otherwise overflow).
    The SPI and I2C programs use 'push block': if the host does not read, the SM stops after 4
    results and does not drain TX either. So after every STATUS read RX is looked at first."""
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
    raise AssertionError(f"transact did not finish: {len(words)} words not sent, "
                         f"{len(rx)}/{n_rx} results read")


# SPI pins. MISO is on a uio pin: the host model (ProtoEmuHost) drives ui_in, if
# MISO were there two models would write the same port.
SPI_MOSI, SPI_SCK, SPI_CS, SPI_MISO = 0, 8, 9, 10     # uo_out[0], uio[0], uio[1], uio[2]


async def spi_pads(dut, slave, stats, mode=0):
    """The SPI side of the board: pull-up on CS (1 when not driven), SCK 0 when not driven.
    MOSI uo_out[0]: uo_out pins give 0 when not driven. Every cycle it checks the mode 0 rules
    and gives the slave's MISO bit to uio_in."""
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
        if sck != psck and not cs and (psck == cpol) != bool(cpha):   # sampling edge
            assert mosi == pmosi, f"mode {mode} violation: MOSI changed on the sampling edge"
            stats["edges"] += 1
        if cs != pcs:
            assert sck == cpol, f"mode {mode} violation: SCK active on a CS edge"
        prev = (cs, sck, mosi)
        dut.uio_in.value = slave.miso << (SPI_MISO - 8)
        slave.step(cs, sck, mosi)
        await FallingEdge(dut.clk)


async def run_spi_system(dut, data_words, n_rx, slave, clkdiv, program=SPI_PROG, mode=0):
    """Load the SPI master program to SM0 through the SPI host and run it."""
    host = await start(dut)
    stats = {"edges": 0}
    cocotb.start_soon(spi_pads(dut, slave, stats, mode))
    await host.imem_write(0, program)
    await host.reg_write(REG_CLKDIV(0), pack_clkdiv(clkdiv))
    await host.reg_write(REG_PINCTRL(0), spi_pinctrl(SPI_MOSI, SPI_SCK, SPI_MISO))
    await host.reg_write(REG_CTRL, 0b0001)
    rx = await transact(host, 0, [spi_init()] + data_words, n_rx)
    await ClockCycles(dut.clk, 100 * clkdiv)           # release CS after the last byte
    return [w & 0xFF for w in rx], stats


@cocotb.test()
async def test_spi_flash_via_spi(dut):
    """SPI master, full system: write 2 bytes to the flash (0x02), read them back (0x03) in a
    separate CS window. Program, config and data from the SPI host; the flash on the uio pins."""
    slave = SPISlave()
    words = spi_xfer([0x02, 0x10, 0xDE, 0xAD]) + spi_xfer([0x03, 0x10, 0x00, 0x00])
    rx, stats = await run_spi_system(dut, words, 8, slave, clkdiv=2)
    dut._log.info(f"MISO: {[hex(b) for b in rx]}  CS pencereleri: {slave.transactions}")
    assert slave.transactions == [[0x02, 0x10, 0xDE, 0xAD], [0x03, 0x10, 0x00, 0x00]]
    assert bytes(slave.mem[0x10:0x12]) == b"\xde\xad"
    assert rx[6:8] == [0xDE, 0xAD], [hex(b) for b in rx]
    assert stats["edges"] == 64, f"SCK edges {stats['edges']} != 8 byte x 8"


@cocotb.test()
async def test_spi_max_speed_via_spi(dut):
    """clkdiv 1 (6.67 MHz SCK), full system. Difference from the core test: MISO enters the chip
    through a 2-flop synchronizer and the SCK output is registered; shows that MISO is sampled
    on the right edge with these delays."""
    slave = SPISlave()
    slave.mem[0x40:0x44] = bytes([0x12, 0x34, 0x56, 0x78])
    rx, stats = await run_spi_system(dut, spi_xfer([0x03, 0x40, 0, 0, 0, 0]), 6, slave,
                                     clkdiv=1)
    assert rx[2:] == [0x12, 0x34, 0x56, 0x78], [hex(b) for b in rx]
    assert slave.transactions == [[0x03, 0x40, 0, 0, 0, 0]], slave.transactions
    assert stats["edges"] == 48


# I2C pins: readable (uio) pins for open drain
I2C_SDA, I2C_SCL = 8, 9                                # uio[0], uio[1]
I2C_W, I2C_R = 0x50 << 1, (0x50 << 1) | 1              # 0xA0, 0xA1


async def i2c_pads(dut, slave, mon, timing=None):
    """Open drain line: 0 if the chip (uio_oe = 1, uio_out = 0) or the slave pulls it,
    1 through the pull-up if nobody pulls. Error if the chip drives a line to 1."""
    bs, bc = I2C_SDA - 8, I2C_SCL - 8
    while True:
        oe, uo = int(dut.uio_oe.value), int(dut.uio_out.value)
        for b in (bs, bc):
            assert not ((oe >> b) & 1 and (uo >> b) & 1), \
                f"uio[{b}] driven to 1: open drain violation"
        if not (oe >> bc) & 1 and slave.scl_low:
            slave.held += 1                            # stretching really holds the SM
        sda = 0 if (oe >> bs) & 1 or slave.sda_low else 1
        scl = 0 if (oe >> bc) & 1 or slave.scl_low else 1
        dut.uio_in.value = (sda << bs) | (scl << bc)
        mon.step(scl, sda)
        if timing is not None:
            timing.step(scl, sda)
        slave.step(scl, sda)
        await FallingEdge(dut.clk)


async def run_i2c_system(dut, words, n_rx, slave, clkdiv=4, program=I2C_PROG, timing=None):
    """Load the I2C master program to SM0 through the SPI host and run it."""
    host = await start(dut)
    mon = I2CMonitor()
    cocotb.start_soon(i2c_pads(dut, slave, mon, timing))
    await host.imem_write(0, program)
    await host.reg_write(REG_CLKDIV(0), pack_clkdiv(clkdiv))
    await host.reg_write(REG_PINCTRL(0), i2c_pinctrl(I2C_SDA))
    await host.reg_write(REG_CTRL, 0b0001)
    rx = await transact(host, 0, words, n_rx)
    await ClockCycles(dut.clk, 400 * clkdiv)           # let the last STOP complete
    return [i2c_result(w) for w in rx], mon.log


@cocotb.test()
async def test_i2c_eeprom_via_spi(dut):
    """I2C master, full system: write 2 bytes to the EEPROM, read back with repeated START
    (ACK on the first read, NACK on the second)."""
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
        assert ack == 0, f"{b:#04x}: ACK expected"
        assert data == b, f"SDA readback {data:#04x} != {b:#04x}"
    assert bytes(slave.mem[0x10:0x12]) == b"\x42\x43"
    assert res[7] == (0x42, 0), f"1st read {res[7]}"
    assert res[8] == (0x43, 1), f"2nd read {res[8]}"
    assert log == ["S", (W, 0), (0x10, 0), (0x42, 0), (0x43, 0), "P",
                   "S", (W, 0), (0x10, 0),
                   "S", (R, 0), (0x42, 0), (0x43, 1), "P"], log


@cocotb.test()
async def test_i2c_stretch_nack_via_spi(dut):
    """I2C, full system: NACK for a nonexistent address, then write and read with a slave that
    holds SCL for 200 cycles after every byte. SCL is read through the synchronizer."""
    slave = I2CSlave(stretch=200)
    W, R = I2C_W, I2C_R
    words = [i2c_start(), i2c_write(0xB0), i2c_stop(),
             i2c_start(), i2c_write(W), i2c_write(0x20), i2c_write(0x5A), i2c_stop(),
             i2c_start(), i2c_write(W), i2c_write(0x20),
             i2c_start(), i2c_write(R), i2c_read(ack=False), i2c_stop()]
    res, log = await run_i2c_system(dut, words, 8, slave)
    dut._log.info(f"stretching: {slave.stretches} times, SM {slave.held} cycles waited")
    assert res[0] == (0xB0, 1), f"nonexistent address: {res[0]}"
    assert slave.stretches >= 7, f"stretch count {slave.stretches}"
    assert slave.held > 0, "SM never waited while the slave held SCL"
    assert slave.mem[0x20] == 0x5A
    assert res[7] == (0x5A, 1), res[7]
    assert log == ["S", (0xB0, 1), "P",
                   "S", (W, 0), (0x20, 0), (0x5A, 0), "P",
                   "S", (W, 0), (0x20, 0),
                   "S", (R, 0), (0x5A, 1), "P"], log


# ======================================================================
# I2C Fast-mode (400 kHz), full system: timing is measured on the chip pins
# ======================================================================
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "tools"))
import asm                                                              # noqa: E402
from i2c_timing import I2cTiming                                        # noqa: E402

I2C_FAST_PROG = asm.assemble_file(os.path.join(os.path.dirname(__file__), "..", "tools",
                                               "programs", "i2c_master_fast.haay")).words


@cocotb.test()
async def test_i2c_fast_mode_via_spi(dut):
    """i2c_master_fast.haay, CLKDIV 10 = 400 kHz, full system: program from the SPI host,
    EEPROM on the uio pins. SCL and SDA at the pad (with output register and input
    synchronizer) are measured against the Fast-mode limits; gl_test does it on the netlist."""
    slave = I2CSlave()
    timing = I2cTiming(clock_ns=25)
    W, R = I2C_W, I2C_R
    words = [i2c_start(), i2c_write(W), i2c_write(0x30), i2c_write(0x9A), i2c_stop(),
             i2c_start(), i2c_write(W), i2c_write(0x30),
             i2c_start(), i2c_write(R), i2c_read(ack=False), i2c_stop()]
    res, log = await run_i2c_system(dut, words, 7, slave, clkdiv=10, program=I2C_FAST_PROG,
                                    timing=timing)
    dut._log.info("Fast-mode timing (pad):\n" + timing.report("fast"))
    assert slave.mem[0x30] == 0x9A
    assert res[6] == (0x9A, 1), res
    assert log == ["S", (W, 0), (0x30, 0), (0x9A, 0), "P",
                   "S", (W, 0), (0x30, 0),
                   "S", (R, 0), (0x9A, 1), "P"], log
    assert timing.violations("fast") == [], timing.violations("fast")
    assert timing.min["period"] == 2500, timing.min["period"]


# ======================================================================
# SPI mode 1-3, full system (tools/programs/spi_modeN.haay)
# ======================================================================
SPI_MODE_PROGS = {m: asm.assemble_file(os.path.join(os.path.dirname(__file__), "..", "tools",
                                                    "programs", f"spi_mode{m}.haay")).words
                  for m in (1, 2, 3)}


async def spi_mode_via_spi(dut, mode):
    """clkdiv 1, write to the flash and read back; the mode's rules are checked at the pad."""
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
    """SPI mode 1 (CPOL 0, CPHA 1), full system, 5.71 MHz."""
    await spi_mode_via_spi(dut, 1)


@cocotb.test()
async def test_spi_mode2_via_spi(dut):
    """SPI mode 2 (CPOL 1, CPHA 0), full system, 6.67 MHz. SCK idles at 1 (uio pull-up)."""
    await spi_mode_via_spi(dut, 2)


@cocotb.test()
async def test_spi_mode3_via_spi(dut):
    """SPI mode 3 (CPOL 1, CPHA 1), full system, 5.71 MHz."""
    await spi_mode_via_spi(dut, 3)


# ======================================================================
# 1-Wire, WS2812, HDMI-CEC, pulse_capture, uart_sniff: full system
# Program and config from the SPI host, lines on the uio pins (the host model drives ui_in).
# Models with absolute time (1-Wire, CEC) run with a "fast tick" so they stay short in
# gl_test too: CLKDIV k times smaller, the time the model sees k times larger. The programs
# depend only on the tick; the chip's real settings run in the core tests (test/core).
# ======================================================================
from cocotb.utils import get_sim_time                                   # noqa: E402
from models.cec import CecFollower                                      # noqa: E402
from models.onewire import READ0_LOW_MIN, OneWireTarget, crc8           # noqa: E402
from models.pulse import PulseSource, decode, widths                    # noqa: E402
from models.uart import CNT_MASK, UartLine, decode_sniff                # noqa: E402
from models.ws2812 import Ws2812Chain                                   # noqa: E402

PROGRAMS = os.path.join(os.path.dirname(__file__), "..", "tools", "programs")


def program(name):
    return asm.assemble_file(os.path.join(PROGRAMS, name))


async def configure(host, prog, sms):
    """Load prog at 0; sms = {sm: (CLKDIV, PINCTRL)}; EXECCTRL from the assembler. Then enable."""
    await host.imem_write(0, prog.words)
    for sm, (clkdiv, pinctrl) in sms.items():
        await host.reg_write(REG_CLKDIV(sm), clkdiv)
        await host.reg_write(REG_PINCTRL(sm), pinctrl)
        await host.reg_write(REG_EXECCTRL(sm), prog.execctrl)
    await host.reg_write(REG_CTRL, sum(1 << sm for sm in sms))


async def collect(host, counts, max_polls=4000):
    """Reads the RX FIFOs of several SMs by looking at STATUS: counts = {sm: number of words}."""
    got = {sm: [] for sm in counts}
    for _ in range(max_polls):
        if all(len(got[sm]) >= n for sm, n in counts.items()):
            return got
        status = await host.reg_read(REG_STATUS)
        for sm in counts:
            assert not rx_overflow(status, sm), f"RX overflow, STATUS = {status:#07x}"
            if len(got[sm]) < counts[sm] and not rx_empty(status, sm):
                got[sm] += await host.rx_read(sm, 1)
    raise AssertionError(f"collect did not finish: {[len(w) for w in got.values()]} / {counts}")


async def open_drain_pad(dut, pin, devices, scale):
    """Open drain line (pull-up): 0 if the chip (uio_oe = 1) or a device pulls it. Devices
    see time scale times larger (fast tick). Error if the chip drives the line to 1."""
    b = pin - 8
    pulls = [False] * len(devices)
    while True:
        oe, uo = (int(dut.uio_oe.value) >> b) & 1, (int(dut.uio_out.value) >> b) & 1
        assert not (oe and uo), f"uio[{b}] driven to 1: open drain violation"
        line = 0 if oe or any(pulls) else 1
        dut.uio_in.value = line << b
        t = get_sim_time(unit="ns") * scale
        pulls = [d.step(t, line) for d in devices]
        await FallingEdge(dut.clk)


OW_DQ = 10                                             # uio[2]
OW_SCALE = 10                                          # CLKDIV 4: 1 tick = 100 ns


@cocotb.test()
async def test_onewire_via_spi(dut):
    """1-Wire, full system: reset + presence, READ ROM (8 bytes, CRC8). The device holds 0 bits
    only 15 us (worst case); the input synchronizer is in the chip. Fast tick: CLKDIV 4
    (100 ns), model time 10 times."""
    rom = OneWireTarget.make_rom(0x28, 0x0A1B2C3D4E5F)
    dev = OneWireTarget(rom, read0_low=READ0_LOW_MIN)
    host = await start(dut)
    cocotb.start_soon(open_drain_pad(dut, OW_DQ, [dev], OW_SCALE))
    pinctrl = pack_pinctrl_v1(out_base=OW_DQ, out_count=1, set_base=OW_DQ, set_count=1,
                              in_base=OW_DQ)
    await configure(host, program("onewire.haay"), {0: (pack_clkdiv(4), pinctrl)})
    words = [1, (~0x33 & 0xFF) << 1] + [0] * 8           # RESET, 0x33, 8 x read (0xFF)
    rx = await transact(host, 0, words, len(words))
    got = bytes(w >> 24 for w in rx[2:])
    dut._log.info(f"presence {rx[0] >> 31 == 0}, ROM {got.hex()}")
    assert rx[0] >> 31 == 0, "no presence"
    assert got == rom and crc8(got) == 0, got.hex()
    assert dev.errors == [], dev.errors


WS_PIN = 11                                            # uio[3]


async def ws2812_pad(dut, pin, chain):
    """Data line: uio_out while uio_oe = 1, otherwise 0. Every change goes to chain.edge (ns)."""
    b, prev = pin - 8, None
    while True:
        oe, uo = (int(dut.uio_oe.value) >> b) & 1, (int(dut.uio_out.value) >> b) & 1
        level = uo if oe else 0
        if level != prev:
            chain.edge(get_sim_time(unit="ns"), level)
            prev = level
        await FallingEdge(dut.clk)


@cocotb.test()
async def test_ws2812_via_spi(dut):
    """WS2812, full system: 8 LEDs; the host sends each word as room opens in the TX FIFO.
    Colors are correct, no timing error, every bit at the pad is exactly 1.125 us (45 clocks)."""
    pixels = [0xFF0000, 0x00FF00, 0x0000FF, 0xA5F00F, 0x123456, 0x000000, 0xFFFFFF, 0x010080]
    chain = Ws2812Chain()
    host = await start(dut)
    cocotb.start_soon(ws2812_pad(dut, WS_PIN, chain))
    pinctrl = pack_pinctrl_v1(out_base=WS_PIN, out_count=1, set_base=WS_PIN, set_count=1,
                              shiftdir=1)
    await configure(host, program("ws2812.haay"), {0: (pack_clkdiv(3), pinctrl)})
    await transact(host, 0, [p << 8 for p in pixels], 0)
    await ClockCycles(dut.clk, 6 * 24 * 45 + 4000)     # 4 LEDs in FIFO, 1 shifting + 50 us latch
    chain.finish(get_sim_time(unit="ns"))
    assert chain.errors == [], chain.errors
    assert chain.frames == [pixels], chain.frames
    rises = [r for r, _ in chain.pulses]
    assert {round(b - a) for a, b in zip(rises, rises[1:])} == {1125}


CEC_PIN = 12                                           # uio[4]
CEC_SCALE = 40                                         # CLKDIV 50: 1 tick = 1.25 us


def cec_block(byte, eom):
    bits = (byte << 2) | (int(eom) << 1) | 1           # ACK: the initiator sends 1
    return (~bits & 0x3FF) << 21


@cocotb.test()
async def test_cec_via_spi(dut):
    """HDMI-CEC, full system: 4 -> 0 Image View On (two blocks). The TV ACKs both blocks,
    the follower model finds no timing error. Fast tick: CLKDIV 50 (1.25 us), model time
    40 times (on the chip CLKDIV 2000 = 50 us)."""
    tv = CecFollower(address=0)
    host = await start(dut)
    cocotb.start_soon(open_drain_pad(dut, CEC_PIN, [tv], CEC_SCALE))
    pinctrl = pack_pinctrl_v1(out_base=CEC_PIN, out_count=1, set_base=CEC_PIN, set_count=1,
                              shiftdir=1, in_base=CEC_PIN, in_shiftdir=1)
    await configure(host, program("cec.haay"), {0: (pack_clkdiv(50), pinctrl)})
    blocks = [0x40, 0x04]
    words = [1 << 31] + [cec_block(b, i == len(blocks) - 1) for i, b in enumerate(blocks)]
    rx = await transact(host, 0, words, len(blocks))
    await ClockCycles(dut.clk, 4000)                   # let the last bit finish
    dut._log.info(f"CEC RX: {[hex(w) for w in rx]}")
    assert [(w >> 2) & 0xFF for w in rx] == blocks
    assert [w & 1 for w in rx] == [0, 0], "ACK expected"
    assert len(tv.frames) == 1
    f = tv.frames[0]
    assert (f.initiator, f.destination, f.data) == (4, 0, [0x04])
    assert tv.errors == [], tv.errors


PULSE_PIN = 13                                         # uio[5]


async def drive_uio(dut, sources):
    """sources = {pin: level(clock)}: drives uio_in every clock (clock: since the clock this
    coroutine started)."""
    clock = 0
    while True:
        dut.uio_in.value = sum(level(clock) << (pin - 8) for pin, level in sources.items())
        await FallingEdge(dut.clk)
        clock += 1


@cocotb.test()
async def test_pulse_capture_via_spi(dut):
    """pulse_capture, full system, CLKDIV 1: input uio[5]. All high and low widths, including
    the shortest pulses (4 clocks high, 3 clocks low), are correct to the clock: the input
    synchronizer delays every edge by the same amount. The host reads by looking at STATUS."""
    pulses = [(4, 1100), (1200, 3), (5, 1000), (800, 777), (37, 1500), (2000, 900)]
    host = await start(dut)
    await configure(host, program("pulse_capture.haay"),
                    {0: (pack_clkdiv(1), pack_pinctrl_v1(out_count=0, set_count=0,
                                                         in_base=PULSE_PIN, in_shiftdir=1))})
    src = PulseSource(pulses, start=200)
    cocotb.start_soon(drive_uio(dut, {PULSE_PIN: src.level}))
    rx = (await collect(host, {0: 2 * len(pulses)}))[0]
    expect = []
    for high, low in pulses:
        expect += [(1, high), (0, low)]
    dut._log.info(f"edges: {decode(rx)}")
    assert widths(decode(rx)) == expect[:-1]


SNIFF_A, SNIFF_B = 14, 15                              # uio[6], uio[7]
UART_BIT = CLK_HZ / 115200                             # 347.2 clocks
SNIFF_TICK = UART_BIT / 16                             # 21.7 clocks


@cocotb.test()
async def test_uart_sniff_via_spi(dut):
    """uart_sniff, full system: two SMs listen to the two directions of a UART link (115200 baud,
    CLKDIV 21 + 180/256). The bytes are correct; when the words are merged by time the sending
    order comes out (even if the two start bits are 30 clocks = 1.4 ticks apart) and the stamp
    differences equal the difference between the start bits within one tick."""
    a, b = UartLine(bit=UART_BIT), UartLine(bit=UART_BIT)
    t = a.send_stream(5000, b"AT\r")
    t = b.send_stream(t + 500, b"OK\r")
    a.send(t + 2000, 0x5A)
    b.send(t + 2030, 0xA5)                             # 30 clocks later: the order must be kept
    host = await start(dut)
    cocotb.start_soon(drive_uio(dut, {SNIFF_A: a.level, SNIFF_B: b.level}))
    sms = {sm: (pack_clkdiv(21, 180), pack_pinctrl_v1(out_count=0, set_count=0, in_base=pin,
                                                      jmp_pin=pin))
           for sm, pin in ((0, SNIFF_A), (1, SNIFF_B))}
    await configure(host, program("uart_sniff.haay"), sms)
    got = await collect(host, {0: len(a.good), 1: len(b.good)})
    rx = {0: decode_sniff(got[0]), 1: decode_sniff(got[1])}
    assert bytes(x for _, x in rx[0]) == b"AT\r\x5a"
    assert bytes(x for _, x in rx[1]) == b"OK\r\xa5"
    words = sorted(rx[0] + rx[1])
    sent = sorted(a.good + b.good)
    dut._log.info(f"by time: {[(t, hex(x)) for t, x in words]}")
    assert [x for _, x in words] == [x for _, x in sent]
    t0, s0 = words[0][0], sent[0][0]
    for (tw, _), (s, _) in zip(words, sent):
        assert abs(((tw - t0) & CNT_MASK) - (s - s0)) <= SNIFF_TICK + 1, (tw - t0, s - s0)


# ======================================================================
# Concurrency: UART TX, UART RX, SPI and I2C on four SMs at the same time (63 / 64 words)
# ======================================================================
CONC_TX = 1                                            # uo_out[1]
CONC_RX = 13                                           # uio[5]
CONC_SDA = 11                                          # uio[3]; SCL = uio[4]


async def concurrent_pads(dut, flash, eeprom, mon, timing, line, trace):
    """All devices of the board in a single coroutine (so only one writes uio_in): SPI flash,
    open drain I2C line and UART line generator. trace: the clocks of the SCK and TX edges."""
    sda_b, scl_b = CONC_SDA - 8, CONC_SDA - 7
    psck, ptx, clock, n_log = 0, 0, 0, 0
    while True:
        oe, uo, out = int(dut.uio_oe.value), int(dut.uio_out.value), int(dut.uo_out.value)

        def uio(p, idle):
            b = p - 8
            return (uo >> b) & 1 if (oe >> b) & 1 else idle

        cs, sck = uio(SPI_CS, 1), uio(SPI_SCK, 0)
        mosi, tx = (out >> SPI_MOSI) & 1, (out >> CONC_TX) & 1
        for b in (sda_b, scl_b):
            assert not ((oe >> b) & 1 and (uo >> b) & 1), f"uio[{b}] 1'e suruluyor"
        sda = 0 if (oe >> sda_b) & 1 or eeprom.sda_low else 1
        scl = 0 if (oe >> scl_b) & 1 or eeprom.scl_low else 1
        dut.uio_in.value = ((flash.miso << (SPI_MISO - 8)) | (sda << sda_b) | (scl << scl_b)
                            | (line.level(clock) << (CONC_RX - 8)))
        flash.step(cs, sck, mosi)
        mon.step(scl, sda)
        timing.step(scl, sda)
        eeprom.step(scl, sda)
        if len(mon.log) != n_log:                           # I2C span: first S, last P
            if mon.log[-1] in ("S", "P"):
                trace["i2c"].append(clock)
            n_log = len(mon.log)
        if sck and not psck:
            trace["sck"].append(clock)
        if tx != ptx:
            trace["tx"].append((clock, tx))
        psck, ptx = sck, tx
        trace["now"] = clock
        await FallingEdge(dut.clk)
        clock += 1


async def serve(host, tx, n_rx, max_polls=4000):
    """Serve the FIFOs of the four SMs with a single STATUS read. tx: {sm: [(frame, item)]},
    n_rx: {sm: expected number of words}."""
    rx = {sm: [] for sm in n_rx}
    for _ in range(max_polls):
        if not any(tx.values()) and all(len(rx[sm]) >= n for sm, n in n_rx.items()):
            return rx
        status = await host.reg_read(REG_STATUS)
        for sm, n in n_rx.items():
            assert not rx_overflow(status, sm), f"SM{sm} RX overflow, STATUS = {status:#07x}"
            if len(rx[sm]) < n and not rx_empty(status, sm):
                rx[sm] += await host.rx_read(sm, 1)
        for sm, items in tx.items():
            if items and not tx_full(status, sm):
                send, item = items.pop(0)
                await send(sm, [item])
    raise AssertionError(f"serve did not finish: {[len(v) for v in tx.values()]} items left, "
                         f"{[len(v) for v in rx.values()]} words read")


@cocotb.test()
async def test_four_protocols_concurrently_via_spi(dut):
    """Four protocols at the same time, each on its own SM: UART TX and RX 115200 baud, SPI
    6.67 MHz, I2C 400 kHz. The programs use 63 of the shared 64 words. The data is correct and
    the timing is as when they ran alone: SCK period exactly 6 clocks in every SPI byte,
    UART TX edges on the bit grid (except 1 clock of the fractional divider), I2C at the pad
    within the Fast-mode limits. The time spans of the four transfers really overlap."""
    progs, base = [], 0
    for name in ("uart_tx_wrap", "uart_rx_wrap", "spi_master", "i2c_master_fast"):
        p = asm.assemble_file(os.path.join(PROGRAMS, name + ".haay"), base=base)
        progs.append(p)
        base += len(p.words)
    assert base == 63, base
    tx_p, rx_p, spi_p, i2c_p = progs

    flash, eeprom, mon = SPISlave(), I2CSlave(), I2CMonitor()
    flash.mem[0x40:0x48] = bytes(range(0xC0, 0xC8))
    eeprom.mem[0x30:0x32] = b"\x7e\x81"
    timing = I2cTiming(clock_ns=25)
    line = UartLine(bit=UART_BIT)
    uart_in, uart_out = b"rx-data", b"tx-data"
    trace = {"sck": [], "tx": [], "i2c": [], "now": 0}

    host = await start(dut)
    cocotb.start_soon(concurrent_pads(dut, flash, eeprom, mon, timing, line, trace))
    for p in progs:
        await host.imem_write(p.base, p.words)
    config = [
        (pack_clkdiv(43, 103), pack_pinctrl_v1(out_base=CONC_TX, set_base=CONC_TX,
                                               start_addr=tx_p.labels["entry"])),
        (pack_clkdiv(21, 180), pack_pinctrl_v1(out_count=0, set_count=0, in_base=CONC_RX,
                                               jmp_pin=CONC_RX, start_addr=rx_p.base)),
        (pack_clkdiv(1), spi_pinctrl(SPI_MOSI, SPI_SCK, SPI_MISO, start_addr=spi_p.base)),
        (pack_clkdiv(10), i2c_pinctrl(CONC_SDA, start_addr=i2c_p.base)),
    ]
    for sm, (div, pins) in enumerate(config):
        await host.reg_write(REG_CLKDIV(sm), div)
        await host.reg_write(REG_PINCTRL(sm), pins)
    await host.reg_write(REG_EXECCTRL(0), tx_p.execctrl)
    await host.reg_write(REG_EXECCTRL(1), rx_p.execctrl)
    await host.reg_write(REG_CTRL, 0b1111)
    rx_start = trace["now"] + 400                           # SMs running: let the line start
    line.send_stream(rx_start, uart_in)

    W, R = I2C_W, I2C_R
    spi_words = [spi_init()] + spi_xfer([0x03, 0x40] + [0] * 8)
    i2c_words = [i2c_start(), i2c_write(W), i2c_write(0x30), i2c_start(), i2c_write(R),
                 i2c_read(ack=True), i2c_read(ack=False), i2c_stop()]
    tx = {0: [(host.tx_bytes, b) for b in uart_out],
          2: [(host.tx_words, w) for w in spi_words],
          3: [(host.tx_words, w) for w in i2c_words]}
    rx = await serve(host, tx, {1: len(uart_in), 2: 10, 3: 5})
    await ClockCycles(dut.clk, 4 * int(10 * UART_BIT))     # the last bytes in the TX FIFO

    # --- data ---
    assert bytes(w >> 24 for w in rx[1]) == uart_in
    assert bytes(w & 0xFF for w in rx[2][2:]) == bytes(range(0xC0, 0xC8))
    assert flash.transactions == [[0x03, 0x40] + [0] * 8], flash.transactions
    res = [i2c_result(w) for w in rx[3]]
    assert res[3:] == [(0x7E, 0), (0x81, 1)], res
    assert mon.log == ["S", (W, 0), (0x30, 0), "S", (R, 0), (0x7E, 0), (0x81, 1), "P"], mon.log

    # --- UART TX: decode the frames from the edges, every edge on the bit grid ---
    edges = trace["tx"][1:]                                 # the first one is the rise to idle (1)
    sent, i = [], 0
    while i < len(edges):
        t0, level = edges[i]
        assert level == 0, edges[i]
        bits, j = {}, i
        while j < len(edges) and edges[j][0] - t0 < 9.5 * UART_BIT:
            k = round((edges[j][0] - t0) / UART_BIT)
            assert abs(edges[j][0] - t0 - k * UART_BIT) <= 1.5, (j, edges[j][0] - t0)
            bits[k] = edges[j][1]
            j += 1
        value, level = 0, 0
        for k in range(1, 9):
            level = bits.get(k, level)
            value |= level << (k - 1)
        sent.append(value)
        i = j
    assert bytes(sent) == uart_out, bytes(sent)

    # --- SPI: the SCK period is constant within a byte ---
    sck = trace["sck"]
    assert len(sck) == 80, len(sck)
    periods = {b - a for n in range(10) for a, b in zip(sck[8 * n:8 * n + 7],
                                                        sck[8 * n + 1:8 * n + 8])}
    assert periods == {6}, periods

    # --- I2C: Fast-mode ---
    assert timing.violations("fast") == [], timing.violations("fast")

    # --- really concurrent: the start of every transfer is before the end of the others ---
    spans = {"uart_tx": (edges[0][0], edges[-1][0]),
             "uart_rx": (rx_start, rx_start + 10 * UART_BIT * len(uart_in)),
             "spi": (sck[0], sck[-1]),
             "i2c": (trace["i2c"][0], trace["i2c"][-1])}
    dut._log.info(f"active spans (clock): {spans}")
    overlap = (max(a for a, _ in spans.values()), min(b for _, b in spans.values()))
    assert overlap[0] < overlap[1], spans


# ======================================================================
# PS/2 host (ps2_host.haay): full system. DATA and CLK on the uio pins, open drain.
# Device model: test/common/models/ps2.py (same as the ISS and core tests). Fast tick:
# CLKDIV 4 (100 ns), the time the model sees is 10 times (on the chip CLKDIV 40 = 1 us). The real
# settings run in the core tests (test/core/test_ps2.py).
# ======================================================================
from cocotb.utils import get_sim_time                                   # noqa: E402
from models.ps2 import ACK, US, Ps2Device, decode_frame, tx_word        # noqa: E402

PS2_DATA, PS2_CLK = 8, 9                               # uio[0], uio[1]
PS2_SCALE = 10                                         # CLKDIV 4: 1 tick = 100 ns


def ps2_pinctrl(start_addr=0):
    return pack_pinctrl_v1(out_base=PS2_DATA, out_count=1, set_base=PS2_DATA, set_count=2,
                           shiftdir=1, start_addr=start_addr, in_base=PS2_DATA,
                           in_shiftdir=0)


async def ps2_pads(dut, dev):
    """Two open drain lines (pull-up): 0 if the chip (uio_oe = 1) or the device pulls. Error if
    the chip drives a line to 1. The device sees time PS2_SCALE times larger."""
    bd, bc = PS2_DATA - 8, PS2_CLK - 8
    pull_clk = pull_data = False
    while True:
        oe, uo = int(dut.uio_oe.value), int(dut.uio_out.value)
        for b in (bd, bc):
            assert not ((oe >> b) & 1 and (uo >> b) & 1), f"uio[{b}] 1'e suruluyor"
        clk = 0 if (oe >> bc) & 1 or pull_clk else 1
        data = 0 if (oe >> bd) & 1 or pull_data else 1
        dut.uio_in.value = (data << bd) | (clk << bc)
        pull_clk, pull_data = dev.step(get_sim_time(unit="ns") * PS2_SCALE, clk, data)
        await FallingEdge(dut.clk)


@cocotb.test(timeout_time=5, timeout_unit="ms")
async def test_ps2_via_spi(dut):
    """PS/2, full system: the host starts from 'tx' and sends the 0xED (LED) command: inhibit,
    request to send, 10 bits, ACK word; the program switches to rx, the device's reply 0xFA
    comes. Then the device sends three keys (fastest clock, DATA 5 us after the edge; one with
    wrong parity): the host sees the bytes and the parity error. The device model finds no
    rule violation (inhibit >= 100 us, DATA changes only while CLK is low)."""
    dev = Ps2Device(half=30 * US, data_delay=5 * US, bad_parity={0x3C})
    host = await start(dut)
    cocotb.start_soon(ps2_pads(dut, dev))
    prog = program("ps2_host.haay")
    await configure(host, prog, {0: (pack_clkdiv(4), ps2_pinctrl(prog.labels["tx"]))})
    await host.tx_words(0, [tx_word(0xED)])
    rx = (await collect(host, {0: 2}))[0]
    dev.queue += [0x1C, 0x3C, 0x5A]
    rx += (await collect(host, {0: 3}))[0]
    dut._log.info(f"PS/2 RX: {[hex(w) for w in rx]}")
    assert dev.received == [0xED]
    assert rx[0] == ACK
    assert [decode_frame(w) for w in rx[1:]] == [(0xFA, []), (0x1C, []), (0x3C, ["parity"]),
                                                 (0x5A, [])]
    assert dev.errors == [], dev.errors


@cocotb.test(timeout_time=5, timeout_unit="ms")
async def test_ps2_interrupt_via_spi(dut):
    """PS/2, full system: the host sends a command while the device is sending a frame. The host
    stops the SM, writes start_addr = tx in PINCTRL, restarts it and writes the command. The
    device drops the frame (inhibit), receives the command, then sends its reply and the
    interrupted byte."""
    dev = Ps2Device(half=50 * US)
    host = await start(dut)
    cocotb.start_soon(ps2_pads(dut, dev))
    prog = program("ps2_host.haay")
    await configure(host, prog, {0: (pack_clkdiv(4), ps2_pinctrl())})
    # The byte enters the queue after configure: configure takes ~74 us over SPI, if the device
    # sends earlier the frame ends before the SM runs and there is no frame left to interrupt.
    dev.queue.append(0x1C)
    for _ in range(4000):                             # mid-frame (~700 clocks)
        if dev.state == "tx" and dev.k == 2:
            break
        await FallingEdge(dut.clk)
    else:
        raise AssertionError(f"device did not reach mid-frame: {dev.state}, k={dev.k}")
    await host.reg_write(REG_CTRL, 0)
    await host.reg_write(REG_PINCTRL(0), ps2_pinctrl(prog.labels["tx"]))
    await host.reg_write(REG_CTRL, 1)
    await host.tx_words(0, [tx_word(0xED)])
    rx = (await collect(host, {0: 3}))[0]
    dut._log.info(f"PS/2 RX: {[hex(w) for w in rx]}")
    assert dev.aborted == 1
    assert dev.received == [0xED]
    assert rx[0] == ACK
    assert sorted(decode_frame(w) for w in rx[1:]) == [(0x1C, []), (0xFA, [])]
    assert dev.errors == [], dev.errors


# ======================================================================
# JTAG master (jtag.haay): full system. TDI, TMS, TCK on uo_out[0..2], TDO on uio[0].
# TAP model: test/common/models/jtag.py (same as the ISS and core tests). CLKDIV 1:
# TCK 6.67 MHz, real speed (no fast tick needed).
# ======================================================================
from models.jtag import (USER as JTAG_USER, JtagChain, JtagSeq, JtagTap,  # noqa: E402
                         bits_value, pack_words, tdo_bits)

JTAG_TDI, JTAG_TMS, JTAG_TCK, JTAG_TDO = 0, 1, 2, 8   # uo_out[0..2], uio[0]


async def jtag_pads(dut, target):
    """Every clock: TDI/TMS/TCK on uo_out to the target, the target's TDO to uio_in[0]."""
    while True:
        uo = int(dut.uo_out.value)
        tdo = target.step(get_sim_time(unit="ns"), (uo >> JTAG_TCK) & 1,
                          (uo >> JTAG_TMS) & 1, (uo >> JTAG_TDI) & 1)
        dut.uio_in.value = tdo << (JTAG_TDO - 8)
        await FallingEdge(dut.clk)


@cocotb.test()
async def test_jtag_chain_via_spi(dut):
    """JTAG, full system, CLKDIV 1 (TCK 6.67 MHz): two TAPs in a chain. After reset two
    IDCODEs; then the first TAP BYPASS, the USER register of the second is written and read back.
    The host sends one word and reads one word for every 16 TCK cycles (transact: push blocking).
    The TAPs change TDO 10 ns after the falling edge; no setup/hold violation."""
    id0, id1 = 0x1BEEF0DD, 0x0A5C3001
    t0, t1 = JtagTap(id0, ir_len=4), JtagTap(id1, ir_len=5, user_len=8)
    seq = JtagSeq().reset()
    ids = seq.shift_dr(0, 64)
    seq.shift_ir((t0.bypass() << 5) | JTAG_USER, 9)
    seq.shift_dr(0x5A, 9)
    rd = seq.shift_dr(0, 9)
    words = pack_words(seq.cycles)
    host = await start(dut)
    cocotb.start_soon(jtag_pads(dut, JtagChain([t0, t1])))
    pinctrl = pack_pinctrl_v1(out_base=JTAG_TDI, out_count=2, set_base=JTAG_TCK, set_count=1,
                              shiftdir=0, in_base=JTAG_TDO, in_shiftdir=0)
    await configure(host, program("jtag.haay"), {0: (pack_clkdiv(1), pinctrl)})
    rx = await transact(host, 0, [0b11] + words, len(words))        # 0b11: init word
    tdo = tdo_bits(rx)
    v = bits_value(tdo, ids)
    dut._log.info(f"IDCODE {v >> 32:#010x} {v & 0xFFFFFFFF:#010x}, USER {t1.user:#04x}")
    assert (v & 0xFFFFFFFF, v >> 32) == (id1, id0)
    assert bits_value(tdo, rd) & 0xFF == 0x5A
    assert t0.ir == t0.bypass() and t1.ir == JTAG_USER
    assert t0.errors == [] and t1.errors == [], (t0.errors, t1.errors)


# ======================================================================
# SWD host (swd.haay): full system. SWCLK on uo_out[0], SWDIO on uio[0] (pull-up).
# Target model: test/common/models/swd.py (same as the ISS and core tests). CLKDIV 1:
# SWCLK 5 MHz, real speed.
# ======================================================================
from models import swd                                                    # noqa: E402

SWD_CLK, SWD_IO = 0, 8                                   # uo_out[0], uio[0]


async def swd_pads(dut, target):
    """Every clock: uo_out[0] and the SWDIO the chip drives to the target; the line value to
    uio_in[0]."""
    while True:
        oe, uo = int(dut.uio_oe.value) & 1, int(dut.uio_out.value) & 1
        host = uo if oe else None
        drive = target.step(get_sim_time(unit="ns"), (int(dut.uo_out.value) >> SWD_CLK) & 1,
                            host)
        dut.uio_in.value = host if oe else (1 if drive is None else drive)
        await FallingEdge(dut.clk)


@cocotb.test(timeout_time=20, timeout_unit="ms")
async def test_swd_via_spi(dut):
    """SWD, full system, CLKDIV 1 (SWCLK 5 MHz): switch from JTAG to SWD, DPIDR, CTRL/STAT
    write/read, write to the AP (one WAIT) and read back from RDBUFF. The host reads one RX word
    for every command word and decides on the data phase by looking at the ACK. The target drives
    SWDIO 75 ns after the rising edge; the input synchronizer is in the chip."""
    dpidr = 0x2BA01477
    target = swd.SwdTarget(dpidr, require_switch=True, waits=1, t_v=75)
    host = await start(dut)
    cocotb.start_soon(swd_pads(dut, target))
    pinctrl = pack_pinctrl_v1(out_base=SWD_IO, out_count=1, set_base=SWD_CLK, set_count=1,
                              shiftdir=0, in_base=SWD_IO, in_shiftdir=0)
    await configure(host, program("swd.haay"), {0: (pack_clkdiv(1), pinctrl)})

    async def send(words):
        return await transact(host, 0, words, len(words))

    async def header(apndp, rnw, addr):
        return swd.sample((await send(swd.header(apndp, rnw, addr)))[2], 3)

    async def read(apndp, addr):
        assert await header(apndp, 1, addr) == swd.ACK_OK
        rx = await send(swd.read_data())
        assert swd.sample(rx[1], 1) == swd.parity(rx[0]), "read parity"
        return rx[0]

    async def write(apndp, addr, value):
        ack = await header(apndp, 0, addr)
        await send(swd.write_data(value) if ack == swd.ACK_OK else [swd.release(1)])
        return ack

    await send(swd.switch_to_swd())
    got = await read(0, swd.DP_IDCODE)
    dut._log.info(f"DPIDR {got:#010x}")
    assert got == dpidr
    assert await write(0, swd.DP_CTRL_STAT, 0x50000000) == swd.ACK_OK
    assert await read(0, swd.DP_CTRL_STAT) == 0x50000000
    assert await write(1, 0x4, 0xDEADBEEF) == swd.ACK_WAIT
    assert await write(1, 0x4, 0xDEADBEEF) == swd.ACK_OK
    await read(1, 0x4)
    assert await read(0, swd.DP_RDBUFF) == 0xDEADBEEF
    assert target.errors == [], target.errors


# ======================================================================
# CAN 2.0A TX (can_tx.haay): full system, CLKDIV 10 (500 kbit/s). Pin uo_out[0].
# Line model: test/common/models/can.py (same as the ISS and core tests).
# ======================================================================
from models import can                                                    # noqa: E402


async def can_pad(dut, bus):
    while True:
        bus.step(get_sim_time(unit="ns"), int(dut.uo_out.value) & 1)
        await FallingEdge(dut.clk)


@cocotb.test(timeout_time=20, timeout_unit="ms")
async def test_can_tx_via_spi(dut):
    """CAN TX, full system: the host computes the CRC-15 and stuff bits, writes the finished
    bit sequence to the TX FIFO over SPI; the SM sends at 500 kbit/s. The model decodes the
    frame: stuffing, CRC, fixed bits, EOF and that the edges are on bit boundaries are
    checked."""
    bus = can.CanBus()
    host = await start(dut)
    pinctrl = pack_pinctrl_v1(out_base=0, out_count=1, set_base=0, set_count=1, shiftdir=0)
    await configure(host, program("can_tx.haay"), {0: (pack_clkdiv(10), pinctrl)})
        # The pin is not driven until the SM starts (uo_out = 0); the real bus has a pull-up. The
        # line model starts after the SM drives the pin to 1.
    await ClockCycles(dut.clk, 40)
    cocotb.start_soon(can_pad(dut, bus))
    bits = can.build_frame(0x1A5, b"\x00\xFF\x55")
    await transact(host, 0, can.words(bits), 0)
    await ClockCycles(dut.clk, 80 * (len(bits) + 5))
    got = bus.decode()
    dut._log.info(f"CAN frame: {got}")
    assert got == (0x1A5, b"\x00\xFF\x55")
    assert bus.errors == [], bus.errors


# ======================================================================
# NEC infrared remote (flexibility trial): nec_tx.haay at the real 38 kHz carrier
# ======================================================================
from host import tx_overflow                                             # noqa: E402
from models import nec                                                   # noqa: E402
from vcd import write_vcd                                                # noqa: E402

SIGROK_OUT = os.path.join(os.path.dirname(__file__), "sigrok_out")


async def ir_pad(dut, line):
    """Records uo_out[0] on every change of uo_out (cheaper than sampling every clock)."""
    while True:
        await dut.uo_out.value_change
        line.step(get_sim_time(unit="ns"), int(dut.uo_out.value) & 1)


async def send_paced(dut, host, sm, words, poll_clocks):
    """Writes words one at a time; while the TX FIFO is full, reads STATUS every
    poll_clocks clocks (fewer SPI frames than polling back to back)."""
    for w in words:
        while tx_full(await host.reg_read(REG_STATUS), sm):
            await ClockCycles(dut.clk, poll_clocks)
        await host.tx_words(sm, [w])


GATE_LEVEL = os.environ.get("GATES") == "yes"


@cocotb.test(timeout_time=200, timeout_unit="ms")
async def test_nec_ir_via_spi(dut):
    """NEC IR, whole chip, real 38 kHz carrier (one frame, 67.5 ms): the host writes
    (mark, space) words over SPI. The model checks carrier period and duty, every mark and
    period, and the inverted bytes. The pin is written to sigrok_out/nec_system.vcd for
    tools/sigrok_decode.sh.
    At gate level the same program and words run at CLKDIV 10 (35 times faster, the model
    scales its times): the real-time frame is 3 million clocks, too slow on the netlist."""
    div = (10, 0) if GATE_LEVEL else nec.CLKDIV
    clocks_per_tick = div[0] + div[1] / 256
    words = nec.build([("frame", 0x5A, 0x3C)])
    line = nec.NecLine(nec.tick_ns(*div))
    host = await start(dut)
    pinctrl = pack_pinctrl_v1(out_base=0, out_count=1, set_base=0, set_count=1, shiftdir=0)
    await configure(host, program("nec_tx.haay"), {0: (pack_clkdiv(*div), pinctrl)})
    cocotb.start_soon(ir_pad(dut, line))
    await send_paced(dut, host, 0, words, int(57 * clocks_per_tick))      # ~0.5 ms real
    # up to 4 words in the FIFO and one running
    await ClockCycles(dut.clk, int((nec.duration_ticks(words[-5:]) + 16) * clocks_per_tick))
    assert not tx_overflow(await host.reg_read(REG_STATUS), 0)
    if not GATE_LEVEL:
        write_vcd(os.path.join(SIGROK_OUT, "nec_system.vcd"), {"ir": line.edges},
                  timescale_ns=100)
    got = line.decode()
    dut._log.info(f"NEC ({'gate level, CLKDIV 10' if GATE_LEVEL else 'RTL, 38 kHz'}): {got}")
    assert got == [("frame", 0x5A, 0x3C)]
    assert line.errors == [], line.errors


# ======================================================================
# I2S transmitter (flexibility trial): i2s_tx.haay, 48 kHz, 16-bit stereo
# ======================================================================
from models import i2s                                                   # noqa: E402


async def i2s_pad(dut, line):
    """uo_out[0] = BCLK, [1] = LRCLK, [2] = SD; recorded on every change of uo_out."""
    while True:
        await dut.uo_out.value_change
        uo = int(dut.uo_out.value)
        line.step(get_sim_time(unit="ns"), uo & 1, (uo >> 1) & 1, (uo >> 2) & 1)


@cocotb.test(timeout_time=20, timeout_unit="ms")
async def test_i2s_via_spi(dut):
    """I2S, whole chip, 48 kHz: the host writes the SD enable word and nine stereo frames
    over SPI (without a gap); the model decodes them and checks BCLK and LRCLK. The three
    pins are written to sigrok_out/i2s_system.vcd for tools/sigrok_decode.sh."""
    frames = [(0x8001, 0x7FFE), (0x0000, 0xFFFF), (0x1234, 0xABCD), (0xFFFF, 0x0000),
              (0x5555, 0xAAAA), (0x0001, 0x8000), (0xDEAD, 0xBEEF), (0x0F0F, 0xF0F0),
              (0x0000, 0x0000)]      # ninth frame: sigrok reports a word at the next WS edge

    line = i2s.I2sLine()
    host = await start(dut)
    pinctrl = pack_pinctrl_v1(out_base=2, out_count=1, set_base=0, set_count=2, shiftdir=1)
    await configure(host, program("i2s_tx.haay"), {0: (pack_clkdiv(*i2s.CLKDIV), pinctrl)})
    cocotb.start_soon(i2s_pad(dut, line))
    await send_paced(dut, host, 0, i2s.build(frames), 400)
    await ClockCycles(dut.clk, 900 * 7)
    assert not tx_overflow(await host.reg_read(REG_STATUS), 0)
    write_vcd(os.path.join(SIGROK_OUT, "i2s_system.vcd"), line.edges, timescale_ns=25)
    got = line.decode()
    dut._log.info(f"I2S: {len(got)} frames")
    assert got == frames
    assert line.errors == [], line.errors
    assert line.gaps() == [], line.gaps()


# ======================================================================
# S/PDIF transmitter (flexibility trial): spdif_tx.haay, 32 kHz, 16-bit audio
# ======================================================================
from models import spdif                                                 # noqa: E402


@cocotb.test(timeout_time=20, timeout_unit="ms")
async def test_spdif_via_spi(dut):
    """S/PDIF, whole chip, 32 kHz: the host writes 16 subframes (8 stereo frames) as
    half-cell words over SPI, without a gap. The model decodes preambles, audio and parity
    and checks the half-cell grid. The pin is written to sigrok_out/spdif_system.vcd for
    tools/sigrok_decode.sh."""
    samples = [(0x8001, 0x7FFE), (0x0000, 0xFFFF), (0x1234, 0xABCD), (0xFFFF, 0x0000),
               (0x5555, 0xAAAA), (0x0001, 0x8000), (0xDEAD, 0xBEEF), (0x0F0F, 0xF0F0)]
    line = spdif.SpdifLine()
    host = await start(dut)
    pinctrl = pack_pinctrl_v1(out_base=0, out_count=1, set_base=0, set_count=1, shiftdir=0)
    await configure(host, program("spdif_tx.haay"), {0: (pack_clkdiv(*spdif.CLKDIV), pinctrl)})
    cocotb.start_soon(ir_pad(dut, line))                 # records uo_out[0]
    # The chip takes one word per 7.8 us, SPI needs ~9 us for a pair of words: the host
    # writes two words per subframe period (15.6 us) by the clock, two pairs ahead at first.
    # One lead-in frame (frame 191 of the previous block): the sigrok decoder spends the
    # first subframe on clock recovery, so the block start (preamble B) comes after it. One
    # lead-out frame: the decoder completes a subframe only when a following edge arrives.
    stream = [(0x0000, 0x0000)] + samples + [(0x0000, 0x0000)]
    words = spdif.build(stream, start_frame=191)
    t_next = get_sim_time(unit="ns")
    for i in range(0, len(words), 2):
        await host.tx_words(0, words[i:i + 2])
        if i >= 2:
            t_next += 64 * spdif.HALF_NS
            wait = t_next - get_sim_time(unit="ns")
            if wait > 0:
                await Timer(round(wait * 1000), unit="ps")
    await ClockCycles(dut.clk, 700 * 13)
    assert not tx_overflow(await host.reg_read(REG_STATUS), 0)
    # The capture starts one sample before the first edge (as a trigger would): the sigrok
    # decoder takes its clock from the first pulse widths and would count the idle time.
    start_ns = line.edges[1][0] - 25.0
    capture = [(0.0, 0)] + [(t - start_ns, v) for t, v in line.edges[1:]]
    write_vcd(os.path.join(SIGROK_OUT, "spdif_system.vcd"), {"spdif": capture},
              timescale_ns=25)
    got = line.decode()
    dut._log.info(f"S/PDIF: {len(got)} subframes")
    assert [g[1] for g in got] == [x for pair in stream for x in pair]
    assert [g[0] for g in got] == ["M", "W", "B", "W"] + ["M", "W"] * 8
    assert line.errors == [], line.errors


# ======================================================================
# MDIO clause 22 (flexibility trial, round 2): swd.haay unchanged, CLKDIV 3 (MDC 1.67 MHz).
# MDC on uo_out[0], MDIO on uio[0] (pull-up). PHY model: test/common/models/mdio.py
# ======================================================================
from models import mdio                                                  # noqa: E402


async def mdio_pads(dut, phy, trace):
    """Every clock: MDC and MDIO to the PHY, the line value to uio_in[0]; the changes of both
    wires go to trace."""
    prev = (None, None)
    while True:
        t = get_sim_time(unit="ns")
        mdc = int(dut.uo_out.value) & 1
        driven = (int(dut.uio_out.value) & 1) if int(dut.uio_oe.value) & 1 else None
        out = phy.step(t, mdc, driven)
        line = driven if driven is not None else (1 if out is None else out)
        dut.uio_in.value = line
        for name, old, new in zip(("mdc", "mdio"), prev, (mdc, line)):
            if new != old:
                trace[name].append((t, new))
        prev = (mdc, line)
        await FallingEdge(dut.clk)


@cocotb.test(timeout_time=20, timeout_unit="ms")
async def test_mdio_via_spi(dut):
    """MDIO, whole chip: read the PHY ID registers, write a register and read it back. The
    PHY's output is valid 300 ns after the rising edge (the latest allowed). Both wires are
    written to sigrok_out/mdio_system.vcd for tools/sigrok_decode.sh."""
    phy = mdio.MdioPhy(1, {2: 0x001C, 3: 0xC915, 4: 0x0000})
    trace = {"mdc": [], "mdio": []}
    host = await start(dut)
    pinctrl = pack_pinctrl_v1(out_base=8, out_count=1, set_base=0, set_count=1,
                              shiftdir=0, in_base=8, in_shiftdir=0)
    await configure(host, program("swd.haay"), {0: (pack_clkdiv(mdio.CLKDIV), pinctrl)})
    cocotb.start_soon(mdio_pads(dut, phy, trace))

    async def read(reg):
        rx = await transact(host, 0, mdio.read(1, reg), 3)
        return mdio.read_value(rx[-1])

    ids = [await read(2), await read(3)]
    dut._log.info(f"PHY ID {ids[0]:#06x} {ids[1]:#06x}")
    assert ids == [0x001C, 0xC915]
    await transact(host, 0, mdio.write(1, 4, 0x01E1), 4)
    assert await read(4) == 0x01E1
    t0 = trace["mdc"][0][0]
    write_vcd(os.path.join(SIGROK_OUT, "mdio_system.vcd"),
              {k: [(t - t0, v) for t, v in e] for k, e in trace.items()}, timescale_ns=25)
    assert phy.log == [("read", 2, 0x001C), ("read", 3, 0xC915), ("write", 4, 0x01E1),
                       ("read", 4, 0x01E1)]
    assert phy.errors == [], phy.errors


# ======================================================================
# LIN 2.x master (flexibility trial, round 2): can_tx.haay sends the header, uart_rx_wrap.haay
# reads the bus, both unchanged. TXD on uo_out[0], RXD on uio[0]. Model: models/lin.py
# ======================================================================
from models import lin                                                   # noqa: E402


async def lin_pads(dut, bus, clocks):
    """The transceiver: TXD to the bus model, the bus level to uio_in[0]."""
    while True:
        dut.uio_in.value = bus.step(get_sim_time(unit="ns"), int(dut.uo_out.value) & 1)
        await ClockCycles(dut.clk, clocks)
        await FallingEdge(dut.clk)


async def lin_read(dut, host, ident, n, bit):
    """One frame: header out, then the RX words, at the latest until the longest frame is
    over (bit: clocks per bit)."""
    await host.tx_words(0, lin.header(lin.pid(ident)))
    rx = []
    for _ in range(int(lin.max_bits(n) / 4) + 1):
        await ClockCycles(dut.clk, 4 * bit)
        status = await host.reg_read(REG_STATUS)
        assert not rx_overflow(status, 1), f"RX overflow, STATUS = {status:#07x}"
        if not rx_empty(status, 1):
            rx += await host.rx_read(1, 1)
        if len(rx) == n + 3:
            break
    await ClockCycles(dut.clk, 3 * bit)
    return lin.decode(ident, rx, n)


@cocotb.test(timeout_time=60, timeout_unit="ms")
async def test_lin_master_via_spi(dut):
    """LIN master, whole chip, 19200 bit/s: two headers, the slave answers with 2 and 4 bytes
    and the enhanced checksum. The bus is written to sigrok_out/lin_system.vcd for
    tools/sigrok_decode.sh.
    At gate level the same programs run 6.5 times faster (the model scales its times)."""
    if GATE_LEVEL:
        tx_div, rx_div, bit_ns, step = lin.FAST_TX, lin.FAST_RX, lin.FAST_BIT_NS, 1
    else:
        tx_div, rx_div, bit_ns, step = lin.CLKDIV_TX, lin.CLKDIV_RX, lin.BIT_NS, 8
    bit = int(bit_ns / 25)
    frames = {0x10: b"\x12\x34", 0x2A: b"\x00\xFF\x55\xA5"}
    bus = lin.LinBus(frames, bit_ns)
    host = await start(dut)
    tx = program("can_tx.haay")
    rx = asm.assemble_file(os.path.join(PROGRAMS, "uart_rx_wrap.haay"), base=len(tx))
    await host.imem_write(0, tx.words + rx.words)
    await host.reg_write(REG_CLKDIV(0), pack_clkdiv(*tx_div))
    await host.reg_write(REG_CLKDIV(1), pack_clkdiv(*rx_div))
    await host.reg_write(REG_PINCTRL(0), pack_pinctrl_v1(out_base=0, out_count=1, set_base=0,
                                                         set_count=1, shiftdir=0))
    await host.reg_write(REG_PINCTRL(1), pack_pinctrl_v1(out_count=0, set_count=0,
                                                         start_addr=len(tx), in_base=8,
                                                         jmp_pin=8, in_shiftdir=0))
    await host.reg_write(REG_EXECCTRL(0), tx.execctrl)
    await host.reg_write(REG_EXECCTRL(1), rx.execctrl)
    cocotb.start_soon(lin_pads(dut, bus, step))
    await host.reg_write(REG_CTRL, 0b01)            # TX first: its pin is 0 (dominant) until then
    await ClockCycles(dut.clk, 2 * bit)
    await host.reg_write(REG_CTRL, 0b11)
    await ClockCycles(dut.clk, 2 * bit)
    for ident, data in frames.items():
        got = await lin_read(dut, host, ident, len(data), bit)
        dut._log.info(f"LIN ID {ident:#04x}: {got}")
        assert got == data
    await ClockCycles(dut.clk, 30 * bit)            # the decoder ends a frame on an idle bus
    assert bus.log == list(frames)
    assert bus.errors == [], bus.errors
    if not GATE_LEVEL:
        t0 = bus.edges[0][0]
        edges = [(t - t0, v) for t, v in bus.edges + [(get_sim_time(unit="ns"), 1)]]
        write_vcd(os.path.join(SIGROK_OUT, "lin_system.vcd"), {"bus": edges}, timescale_ns=100)


from models import nes                                                      # noqa: E402

NES_LATCH, NES_CLK, NES_DATA = 0, 1, 8                # uo_out[0], uo_out[1], uio[0]


async def nes_pads(dut, pad, trace):
    """Every clock: LATCH and CLK to the pad, DATA to uio_in[0]; the changes of the three
    wires go to trace."""
    prev = (None, None, None)
    while True:
        t = get_sim_time(unit="ns")
        out = int(dut.uo_out.value)
        latch, clk = (out >> NES_LATCH) & 1, (out >> NES_CLK) & 1
        data = pad.step(t, latch, clk)
        dut.uio_in.value = data
        for name, old, new in zip(("latch", "clk", "data"), prev, (latch, clk, data)):
            if new != old:
                trace[name].append((t, new))
        prev = (latch, clk, data)
        await FallingEdge(dut.clk)


@cocotb.test(timeout_time=20, timeout_unit="ms")
async def test_nes_via_spi(dut):
    """NES controller, whole chip: five reads with different button states. The three wires
    are written to sigrok_out/nes_system.vcd for tools/sigrok_decode.sh."""
    states = [{"A"}, {"B", "Start"}, {"Right"}, {"Up", "Left", "Select"}, set()]
    pad = nes.NesPad(states)
    trace = {"latch": [], "clk": [], "data": []}
    host = await start(dut)
    pinctrl = pack_pinctrl_v1(out_base=0, out_count=0, set_base=NES_LATCH, set_count=2,
                              shiftdir=0, in_base=NES_DATA, in_shiftdir=0)
    await configure(host, program("nes_pad.haay"), {0: (pack_clkdiv(nes.CLKDIV), pinctrl)})
    cocotb.start_soon(nes_pads(dut, pad, trace))
    words = await transact(host, 0, [0] * len(states), len(states))
    await ClockCycles(dut.clk, 400)
    dut._log.info(f"NES: {[sorted(nes.buttons(w)) for w in words]}")
    # the waveform starts 1 us before the first LATCH pulse, CLK idle
    t0 = next(t for t, v in trace["latch"] if v) - 1000
    wave = {}
    for name, edges in trace.items():
        before = [v for t, v in edges if t <= t0]
        wave[name] = [(0, before[-1])] + [(t - t0, v) for t, v in edges if t > t0]
    write_vcd(os.path.join(SIGROK_OUT, "nes_system.vcd"), wave, timescale_ns=25)
    assert [nes.buttons(w) for w in words] == states
    assert pad.check() == [], pad.check()


# ======================================================================
# RC-6 mode 0 infrared remote (flexibility trial, round 2): nec_tx.haay unchanged
# ======================================================================
from models import rc6                                                   # noqa: E402


@cocotb.test(timeout_time=200, timeout_unit="ms")
async def test_rc6_ir_via_spi(dut):
    """RC-6 mode 0, whole chip, real 36 kHz carrier: two key presses (60 ms). The model checks
    the carrier, every mark and space and the Manchester code. The envelope of the carrier,
    which an IR receiver module would put out, is written to sigrok_out/rc6_system.vcd for
    tools/sigrok_decode.sh.
    At gate level the same words run at CLKDIV 10 (37 times faster, the model scales its
    times)."""
    div, period_ns = (rc6.FAST, rc6.FAST_PERIOD_NS) if GATE_LEVEL else (rc6.CLKDIV, rc6.PERIOD_NS)
    clocks_per_tick = div[0] + div[1] / 256
    frames = [(0, 0x5A, 0x3C), (1, 0xC3, 0x0F)]
    words = rc6.build(frames)
    line = rc6.Rc6Line(period_ns)
    host = await start(dut)
    pinctrl = pack_pinctrl_v1(out_base=0, out_count=1, set_base=0, set_count=1, shiftdir=0)
    await configure(host, program("nec_tx.haay"), {0: (pack_clkdiv(*div), pinctrl)})
    cocotb.start_soon(ir_pad(dut, line))
    await send_paced(dut, host, 0, words, int(20 * clocks_per_tick))
    # up to 4 words in the FIFO and one running
    await ClockCycles(dut.clk, int((rc6.duration_ticks(words[-5:]) + 16) * clocks_per_tick))
    assert not tx_overflow(await host.reg_read(REG_STATUS), 0)
    if not GATE_LEVEL:
        envelope = [(0.0, 0)] + line.envelope() + [(get_sim_time(unit="ns"), 0)]
        write_vcd(os.path.join(SIGROK_OUT, "rc6_system.vcd"), {"ir": envelope},
                  timescale_ns=1000)
    got = line.decode()
    dut._log.info(f"RC-6 ({'gate level, CLKDIV 10' if GATE_LEVEL else 'RTL, 36 kHz'}): {got}")
    assert got == frames
    assert line.errors == [], line.errors


# ======================================================================
# EM4100 RFID tag (flexibility trial, round 2): spdif_tx.haay unchanged, 125 kHz / 64
# ======================================================================
from models import em4100                                                # noqa: E402


@cocotb.test(timeout_time=400, timeout_unit="ms")
async def test_em4100_tag_via_spi(dut):
    """EM4100 tag, whole chip, real rate (512 us per bit): the 64-bit code four times without a
    gap (131 ms). The model checks every pulse, the header, all parity bits and the stop bit.
    The pin is written to sigrok_out/em4100_system.vcd for tools/sigrok_decode.sh; the decoder
    completes a code only with the next one, so it reports three.
    At gate level the same words run 256 times faster (the model scales its times)."""
    tag = 0x3A5C0F1E27
    div, bit_ns = ((em4100.FAST, em4100.FAST_BIT_NS) if GATE_LEVEL
                   else (em4100.CLKDIV, em4100.BIT_NS))
    line = em4100.TagLine(bit_ns)
    host = await start(dut)
    pinctrl = pack_pinctrl_v1(out_base=0, out_count=1, set_base=0, set_count=1, shiftdir=0)
    await configure(host, program("spdif_tx.haay"), {0: (pack_clkdiv(*div), pinctrl)})
    cocotb.start_soon(ir_pad(dut, line))                 # records uo_out[0]
    await send_paced(dut, host, 0, em4100.build(tag, repeat=4), 8 * div[0])
    await ClockCycles(dut.clk, (64 * 5 + 16) * div[0])   # 4 words in the FIFO, one running
    assert not tx_overflow(await host.reg_read(REG_STATUS), 0)
    if not GATE_LEVEL:
        wave = line.edges + [(get_sim_time(unit="ns"), line.edges[-1][1])]
        write_vcd(os.path.join(SIGROK_OUT, "em4100_system.vcd"), {"data": wave},
                  timescale_ns=1000)
    got = line.decode()
    dut._log.info(f"EM4100: {[f'{t:010X}' for t in got]}")
    assert got == [tag] * 4
    assert line.errors == [], line.errors


# ======================================================================
# TDM audio (flexibility trial, round 2): tdm_tx.haay, 8 slots of 16 bits at 8 kHz
# ======================================================================
from models import tdm                                                   # noqa: E402


async def tdm_pads(dut, line):
    """uo_out[0] = CLK, [1] = SYNC, [2] = DATA; recorded on every change of uo_out."""
    while True:
        uo = int(dut.uo_out.value)
        line.step(get_sim_time(unit="ns"), uo & 1, (uo >> 1) & 1, (uo >> 2) & 1)
        await dut.uo_out.value_change


@cocotb.test(timeout_time=20, timeout_unit="ms")
async def test_tdm_via_spi(dut):
    """TDM audio, whole chip, 1.024 MHz bit clock: the host writes four frames of eight slots
    over SPI, one word per 15.6 us, without a gap. The model checks the clock, the sync pulses
    and every sample. The three pins are written to sigrok_out/tdm_system.vcd for
    tools/sigrok_decode.sh."""
    frames = [(0x8001, 0x7FFE, 0x1234, 0xABCD, 0xFFFF, 0x0000, 0xDEAD, 0x0F0F),
              (0x0000, 0xFFFF, 0x5555, 0xAAAA, 0x0001, 0x8000, 0xBEEF, 0xF0F0),
              tuple(0x3000 + 0x111 * s for s in range(8)),
              tuple(0x4000 + 0x111 * s for s in range(8))]
    line = tdm.TdmLine()
    host = await start(dut)
    prog = program("tdm_tx.haay")
    pinctrl = pack_pinctrl_v1(out_base=1, out_count=2, set_base=0, set_count=3, shiftdir=0)
    cocotb.start_soon(tdm_pads(dut, line))
    await configure(host, prog, {0: (pack_clkdiv(*tdm.CLKDIV), pinctrl)})      # side_base = 0
    await send_paced(dut, host, 0, tdm.build(frames), 50)
    await ClockCycles(dut.clk, 6 * 625)                  # 4 words in the FIFO, one running
    assert not tx_overflow(await host.reg_read(REG_STATUS), 0)
    t0 = line.edges["clk"][0][0]
    end = (get_sim_time(unit="ns"), 1)                   # the clock stopped high
    wave = dict(line.edges, clk=line.edges["clk"] + [end])
    write_vcd(os.path.join(SIGROK_OUT, "tdm_system.vcd"),
              {k: [(t - t0, v) for t, v in e] for k, e in wave.items()}, timescale_ns=25)
    got = line.decode()
    dut._log.info(f"TDM: {len(got)} frames")
    assert got == frames
    assert line.errors == [], line.errors
