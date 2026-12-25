# SPDX-License-Identifier: Apache-2.0
"""
Host library (host/protoemu_host.py), full system: the same code that will run on the board,
over the chip pins. The transport is the bit-bang SPI master in test/common/host.py (ui_in,
uo_out); the same tests also run in gate-level simulation (gl_test).

The library is synchronous (as on MicroPython): xfer() waits until the frame is done. Inside
cocotb, bridge/resume is used for this: the library code runs in a separate thread,
each xfer() drives one SPI frame in the simulation and returns when it is done.
"""

import os
import sys
import types

HERE = os.path.dirname(__file__)
sys.path.insert(0, os.path.join(HERE, "common"))
sys.path.insert(0, os.path.join(HERE, "..", "host"))
sys.path.insert(0, os.path.join(HERE, "..", "tools"))

import cocotb                                                           # noqa: E402
from cocotb.clock import Clock                                          # noqa: E402
from cocotb.task import bridge, resume                                  # noqa: E402
from cocotb.triggers import ClockCycles, FallingEdge, Timer             # noqa: E402

import protoemu_spi                                                     # noqa: E402
import asm                                                              # noqa: E402
import protoemu_host as ph                                              # noqa: E402
import protoemu_protocols as pp                                         # noqa: E402
from host import ProtoEmuHost                                           # noqa: E402
from i2c_timing import I2cTiming                                        # noqa: E402
from models.i2c_eeprom import I2CMonitor, I2CSlave                      # noqa: E402
from models.spi_flash import SPISlave                                   # noqa: E402
from protoemu import spi_init, spi_pinctrl, spi_xfer, uart_receive      # noqa: E402
# The board's pins (pull-ups, devices): the pad models of the system tests
from test import I2C_SDA, SPI_MISO, SPI_MOSI, SPI_SCK, i2c_pads, spi_pads  # noqa: E402

CLK_HZ = 40_000_000
PROGRAMS = os.path.join(HERE, "..", "tools", "programs")


def module(name, base=0):
    """asm.py -f module output, as if imported on the board."""
    prog = asm.assemble_file(os.path.join(PROGRAMS, name + ".haay"), base=base)
    mod = types.ModuleType(name)
    exec(prog.to_module(name), mod.__dict__)
    return mod


class CocotbTransport:
    """xfer(bytes) -> bytes: one CS_n-low frame, with ProtoEmuHost's bit-bang SPI."""

    def __init__(self, host):
        self._xfer = resume(host.xfer)
        self.frames = 0

    def xfer(self, data):
        self.frames += 1
        return bytes(self._xfer(list(data)))


async def start(dut):
    """Clock -> reset -> release (same as the start in test.py)."""
    cocotb.start_soon(Clock(dut.clk, 25000, unit="ps").start())
    host = ProtoEmuHost(dut)
    dut.ena.value = 1
    dut.uio_in.value = 0
    dut.rst_n.value = 0
    await ClockCycles(dut.clk, 10)
    dut.rst_n.value = 1
    await ClockCycles(dut.clk, 10)
    return ph.ProtoEmu(CocotbTransport(host), max_polls=2000)


class SimPin:
    """value() like machine.Pin: a pad of the chip. Every access takes PIN_NS in the simulation
    (as on MicroPython, a read falls at a moment after the driven edge)."""

    PIN_NS = 150                    # 6 clocks: longer than the chip's MISO delay (4 clocks)

    def __init__(self, dut, signal, bit):
        self.dut, self.signal, self.bit = dut, signal, bit
        self.value = resume(self._value)

    async def _value(self, v=None):
        await Timer(self.PIN_NS, unit="ns")
        port = getattr(self.dut, self.signal)
        if v is None:
            return (int(port.value) >> self.bit) & 1
        port.value = (int(port.value) & ~(1 << self.bit)) | (v << self.bit)
        await Timer(1, unit="ps")           # let the write be processed before the next access


@cocotb.test(timeout_time=5, timeout_unit="ms")
async def test_lib_bitbang_transport(dut):
    """protoemu_spi.BitBangSpi on the chip pins: STATUS, REG_WRITE/REG_READ and UART
    loopback (IMEM_WRITE, TX_BYTES, RX_READ). Reads depend on the MISO sampling moment."""
    await start(dut)
    rx_mod = module("uart_rx_wrap")
    tx_mod = module("uart_tx", base=len(rx_mod.WORDS))
    pin = 8                                                  # uio[0]

    async def wire_uio0():                                   # the wire in test_lib_uart_loopback
        while True:
            oe = int(dut.uio_oe.value) & 1
            dut.uio_in.value = (int(dut.uio_out.value) & 1) if oe else 1
            await FallingEdge(dut.clk)

    cocotb.start_soon(wire_uio0())

    @bridge
    def run():
        spi = protoemu_spi.BitBangSpi(cs=SimPin(dut, "ui_in", 4), sck=SimPin(dut, "ui_in", 5),
                                      mosi=SimPin(dut, "ui_in", 6),
                                      miso=SimPin(dut, "uo_out", 7))
        emu = ph.ProtoEmu(spi, max_polls=2000)
        emu.check_link()
        emu.reg_write(ph.REG_CLKDIV(3), 0xA5C35A00)
        assert emu.reg_read(ph.REG_CLKDIV(3)) == 0xA5C35A00
        emu.load(rx_mod)
        emu.load(tx_mod)
        emu.configure(0, ph.clkdiv_for(CLK_HZ, 8 * 1_250_000),
                      ph.pinctrl(out_base=pin, out_count=1, set_base=pin, set_count=1,
                                 start_addr=tx_mod.LABELS["entry"]),
                      ph.execctrl(tx_mod))
        emu.configure(1, ph.clkdiv_for(CLK_HZ, 16 * 1_250_000),
                      ph.pinctrl(in_base=pin, jmp_pin=pin, start_addr=rx_mod.BASE),
                      ph.execctrl(rx_mod))
        emu.start(0, 1)
        emu.send(0, b"bits")
        return bytes(w >> 24 for w in emu.receive(1, 4))

    got = await run()
    assert got == b"bits", got


@cocotb.test(timeout_time=5, timeout_unit="ms")
async def test_lib_uart_tx(dut):
    """The example in docs/host.md, with the library: UART TX 115200 baud on uo_out[0]. The
    message is longer than the TX FIFO (4 words): send() feeds it without overflow in STATUS."""
    emu = await start(dut)
    uart_tx = module("uart_tx")
    msg = b"Hello, TT host!"

    @bridge
    def run():
        emu.check_link()
        emu.load(uart_tx)
        emu.configure(0, ph.clkdiv_for(CLK_HZ, 8 * 115200),
                      ph.pinctrl(out_base=0, out_count=1, set_base=0, set_count=1,
                                 start_addr=uart_tx.LABELS["entry"]))
        emu.start(0)
        emu.send(0, msg)
        return emu.status()

    async def receiver():
        while not int(dut.uo_out.value) & 1:        # until the program pulls the line to 1
            await FallingEdge(dut.clk)
        return await uart_receive(dut.clk, lambda: int(dut.uo_out.value) & 1,
                                  round(CLK_HZ / 115200), len(msg))

    line = cocotb.start_soon(receiver())
    status = await run()
    assert not ph.tx_overflow(status, 0), f"STATUS = {status:#010x}"
    got = await line
    dut._log.info(f"uo_out[0]: {got!r}")
    assert got == msg


@cocotb.test(timeout_time=2, timeout_unit="ms")
async def test_lib_uart_loopback(dut):
    """UartTx and UartRx (protoemu_protocols.py): two programs at two addresses (uart_rx_wrap at 0,
    uart_tx at 10), the EXECCTRL of the wrapped RX comes from the module, both SMs start together.
    SM0 TX -> uio[0] -> SM1 RX; the host sends 4 bytes and reads 4 bytes, the message is longer
    than both FIFOs. 1.25 Mbaud = 32 clocks/bit (to keep gl_test short)."""
    emu = await start(dut)

    async def wire_uio0():
        # The wire on uio[0] on the board: 1 via the pull-up when not driven (UART idle)
        while True:
            oe = int(dut.uio_oe.value) & 1
            dut.uio_in.value = (int(dut.uio_out.value) & 1) if oe else 1
            await FallingEdge(dut.clk)

    cocotb.start_soon(wire_uio0())
    rx_mod = module("uart_rx_wrap")
    tx_mod = module("uart_tx", base=len(rx_mod.WORDS))
    pin = 8                                                  # uio[0]
    msg = bytes(range(0x41, 0x41 + 12))

    @bridge
    def run():
        emu.load(rx_mod)
        emu.load(tx_mod)
        tx = pp.UartTx(emu, 0, tx_mod, pin=pin, baud=1_250_000)
        rx = pp.UartRx(emu, 1, rx_mod, pin=pin, baud=1_250_000)
        emu.start(0, 1)
        got = b""
        for i in range(0, len(msg), 4):                      # send 4 bytes, read 4 bytes
            tx.write(msg[i:i + 4])
            got += rx.read(4)
        return got

    got = await run()
    dut._log.info(f"loopback: {got!r}")
    assert got == msg


@cocotb.test(timeout_time=1, timeout_unit="ms")
async def test_lib_configure_refuses_running_sm(dut):
    """configure() on a running SM raises an error and the registers do not change (isa.md 9.5)."""
    emu = await start(dut)

    @bridge
    def run():
        emu.configure(2, ph.clkdiv(7), 0)
        emu.start(2)
        try:
            emu.configure(2, ph.clkdiv(9), 0)
        except ph.ProtoEmuError as e:
            err = str(e)
        else:
            err = None
        return err, emu.reg_read(ph.REG_CLKDIV(2)), emu.reg_read(ph.REG_CTRL)

    err, div, ctrl = await run()
    assert err is not None and "SM 2 is running" in err
    assert div == ph.clkdiv(7)
    assert ctrl == 0b0100


@cocotb.test(timeout_time=3, timeout_unit="ms")
async def test_lib_spi_flash_transfer(dut):
    """SPI master ('push block'), with the library's transfer(): write 14 bytes in one CS window,
    read 14 bytes in the second. The windows are longer than the RX FIFO (4 words): send() and then
    receive() would deadlock here; transfer() reads RX first after each STATUS.
    Pins same as the SPI system tests in test.py: MOSI uo_out[0], SCK uio[0], CS uio[1],
    MISO uio[2]."""
    emu = await start(dut)
    slave = SPISlave()

    async def pads():
        # CS pull-up (1 when not driven), SCK 0 when not driven
        while True:
            oe, uo = int(dut.uio_oe.value), int(dut.uio_out.value)
            cs = (uo >> 1) & 1 if (oe >> 1) & 1 else 1
            sck = uo & 1 if oe & 1 else 0
            mosi = int(dut.uo_out.value) & 1
            dut.uio_in.value = slave.miso << 2
            slave.step(cs, sck, mosi)
            await FallingEdge(dut.clk)

    cocotb.start_soon(pads())
    spi = module("spi_master")
    data = list(range(0xA0, 0xAC))
    write = [0x02, 0x40] + data
    read = [0x03, 0x40] + [0] * len(data)
    words = [spi_init()] + spi_xfer(write) + spi_xfer(read)

    @bridge
    def run():
        emu.load(spi)
        emu.configure(0, ph.clkdiv(2), spi_pinctrl(0, 8, 10))
        emu.start(0)
        rx = emu.transfer(0, words, len(words) - 1)       # the init word produces no response
        return rx, emu.status()

    rx, status = await run()
    await ClockCycles(dut.clk, 200)                        # release CS at the end
    got = [w & 0xFF for w in rx[-len(data):]]
    dut._log.info(f"read: {bytes(got).hex()}")
    assert slave.transactions == [write, read], slave.transactions
    assert list(slave.mem[0x40:0x40 + len(data)]) == data
    assert got == data
    assert not ph.rx_overflow(status, 0) and not ph.tx_overflow(status, 0)
@cocotb.test(timeout_time=2, timeout_unit="ms")
async def test_lib_spi_flash(dut):
    """SpiMaster, spi_master_v2.haay (side-set), CLKDIV 1 = 8 MHz SCK: write two bytes to the
    flash, read back in a separate CS window. The flash model is on the uio pins (mode 0 check)."""
    emu = await start(dut)
    slave, stats = SPISlave(), {"edges": 0}
    cocotb.start_soon(spi_pads(dut, slave, stats))
    mod = module("spi_master_v2")

    @bridge
    def run():
        emu.load(mod)
        spi = pp.SpiMaster(emu, 0, mod, mosi=SPI_MOSI, sck=SPI_SCK, miso=SPI_MISO)
        emu.start(0)
        spi.transfer(b"\x02\x10\xde\xad")
        return spi.transfer(b"\x03\x10\x00\x00")

    rx = await run()
    await ClockCycles(dut.clk, 100)                          # release CS at the end
    assert rx[2:] == b"\xde\xad", rx.hex()
    assert slave.transactions == [[0x02, 0x10, 0xDE, 0xAD], [0x03, 0x10, 0x00, 0x00]]
    assert stats["edges"] == 64


@cocotb.test(timeout_time=5, timeout_unit="ms")
async def test_lib_flush_tx(dut):
    """flush_tx(): two UART transmitters share one program. SM0 is stopped, gets four words it must
    not send, is flushed and started again: only the new bytes appear on uo_out[0], and the
    line stays idle until then. SM1 sends on uo_out[1] meanwhile and loses nothing."""
    emu = await start(dut)
    mod = module("uart_tx_wrap")
    baud0, baud1 = 1_250_000, 125_000

    @bridge
    def run():
        emu.load(mod)
        tx0 = pp.UartTx(emu, 0, mod, pin=0, baud=baud0)
        tx1 = pp.UartTx(emu, 1, mod, pin=1, baud=baud1)
        emu.start(0, 1)
        emu.stop(0)                                          # idle, the line is held at 1
        emu.tx_bytes(0, b"old!")
        tx1.write(b"other SM")
        before = emu.status()
        emu.flush_tx(0, 63)                                  # word 63 is free
        after = emu.status()
        emu.start(0)
        tx0.write(b"new")
        return before, after

    async def receiver(bit, baud, n):
        """n bytes; no limit on the idle time before a byte."""
        def line():
            return (int(dut.uo_out.value) >> bit) & 1

        clocks, out = round(CLK_HZ / baud), bytearray()
        while not line():                                    # until the program drives the line
            await FallingEdge(dut.clk)
        for _ in range(n):
            while line():
                await FallingEdge(dut.clk)
            await ClockCycles(dut.clk, clocks // 2)
            value = 0
            for i in range(9):                               # 8 data bits, stop bit
                await ClockCycles(dut.clk, clocks)
                value |= line() << i
            assert value >> 8, f"uo_out[{bit}]: stop bit is 0"
            out.append(value & 0xFF)
        return bytes(out)

    lines = [cocotb.start_soon(receiver(0, baud0, 3)), cocotb.start_soon(receiver(1, baud1, 8))]
    before, after = await run()
    assert ph.tx_full(before, 0) and ph.tx_empty(after, 0), f"{before:#010x} {after:#010x}"
    got = [await line for line in lines]
    dut._log.info(f"uo_out[0]: {got[0]!r}, uo_out[1]: {got[1]!r}")
    assert got == [b"new", b"other SM"]


@cocotb.test(timeout_time=3, timeout_unit="ms")
async def test_lib_i2c_eeprom_400khz(dut):
    """I2cMaster, i2c_master_v2.haay, 400 kHz: probe, write, read with repeated START, write to
    a nonexistent address gives I2cNack. Fast-mode timing is measured at the pad
    (tools/i2c_timing.py)."""
    emu = await start(dut)
    slave, mon, timing = I2CSlave(), I2CMonitor(), I2cTiming(clock_ns=25)
    cocotb.start_soon(i2c_pads(dut, slave, mon, timing))
    mod = module("i2c_master_v2")

    @bridge
    def run():
        emu.load(mod)
        i2c = pp.I2cMaster(emu, 0, mod, sda=I2C_SDA, freq=400_000)
        emu.start(0)
        found = [i2c.probe(0x50), i2c.probe(0x51)]
        i2c.write(0x50, b"\x20\x5a\xa5")
        data = i2c.write_read(0x50, b"\x20", 2)
        try:
            i2c.write(0x51, b"\x00")
            nack = None
        except pp.I2cNack as e:
            nack = str(e)
        return found, data, nack

    found, data, nack = await run()
    await ClockCycles(dut.clk, 4000)                         # last STOP
    dut._log.info("Fast-mode timing (pad):\n" + timing.report("fast"))
    assert found == [True, False]
    assert data == b"\x5a\xa5", data.hex()
    assert bytes(slave.mem[0x20:0x22]) == b"\x5a\xa5"
    assert nack is not None and "0x51" in nack
    assert timing.violations("fast") == [], timing.violations("fast")
