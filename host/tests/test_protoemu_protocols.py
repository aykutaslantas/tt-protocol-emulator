# SPDX-License-Identifier: Apache-2.0
"""
host/protoemu_protocols.py unit tests (CPython, pytest).

Host words and register values are compared against independent sources: the encoders of the
tests (test/common/protoemu.py) and the CLKDIV examples in the program headers.
Flow: a fake SM that obeys the 'push block' rule is attached to FakeChip (test_protoemu_host.py):
it takes no word from TX while the RX FIFO is full, like the real programs.
"""

import pathlib
import sys

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "host"))
sys.path.insert(0, str(ROOT / "test" / "common"))

import protoemu as ref                                        # noqa: E402
import protoemu_host as ph                                    # noqa: E402
import protoemu_protocols as pp                               # noqa: E402
from test_protoemu_host import FakeChip, module               # noqa: E402


def regs(chip, sm):
    return (chip.regs[ph.REG_CLKDIV(sm)], chip.regs[ph.REG_PINCTRL(sm)],
            chip.regs[ph.REG_EXECCTRL(sm)])


def blocking_sm(sm, answer):
    """On every frame: if there is room in the RX FIFO, takes one word from TX and, if
    answer(word) is not None, puts the response in RX (push block: waits if there is no room)."""
    taken = []

    def step(chip):
        if chip.tx[sm] and len(chip.rx[sm]) < 4:
            w = chip.tx[sm].pop(0)
            taken.append(w)
            r = answer(w)
            if r is not None:
                chip.push_rx(sm, r)
    return step, taken


# ----------------------------------------------------------------------
# UART
# ----------------------------------------------------------------------
def test_uart_tx_config_is_info_md_example():
    mod, _ = module("uart_tx")
    chip = FakeChip()
    pp.UartTx(ph.ProtoEmu(chip), 0, mod, pin=0, baud=115200)
    assert regs(chip, 0) == (0x002B6700, 0x00102010, 0)        # info.md: 02 10 / 02 11


def test_uart_rx_config():
    mod, prog = module("uart_rx_wrap")
    chip = FakeChip()
    pp.UartRx(ph.ProtoEmu(chip), 1, mod, pin=8, baud=115200)
    assert regs(chip, 1) == (ph.clkdiv(21, 180),                # header of uart_rx_wrap.haay
                             ref.pack_pinctrl_v1(out_count=0, set_count=0, in_base=8, jmp_pin=8),
                             prog.execctrl)


def test_uart_rx_bytes_from_top_of_word():
    mod, _ = module("uart_rx_wrap")
    chip = FakeChip()
    rx = pp.UartRx(ph.ProtoEmu(chip), 2, mod, pin=8, baud=9600)
    chip.rx[2] += [0x48000000, 0x69FFFFFF]
    assert rx.read(2) == b"Hi"


# ----------------------------------------------------------------------
# SPI
# ----------------------------------------------------------------------
@pytest.mark.parametrize("name", ["spi_master", "spi_master_v2", "spi_mode1", "spi_mode2",
                                  "spi_mode3"])
def test_spi_config(name):
    mod, prog = module(name)
    chip = FakeChip()
    pp.SpiMaster(ph.ProtoEmu(chip), 0, mod, mosi=0, sck=8, miso=10, div=2)
    assert regs(chip, 0) == (ph.clkdiv(2), ref.spi_pinctrl(0, 8, 10),
                             prog.execctrl_for(8 if prog.side_set else 0))


def spi_target():
    """Fake target: the first word (init) gets no response, each byte gets the inverted byte
    (+ bit 8 in v2). We recognize init by its order, not its value: a 0x80 byte also sets [31]."""
    first = [True]

    def answer(w):
        if first[0]:
            first[0] = False
            return None
        return 0x100 | (~(w >> 24) & 0xFF)
    return answer


def test_spi_words_match_test_encoder_and_no_deadlock():
    """10 bytes (more than two FIFOs): send then receive would deadlock, transfer finishes.
    The words are the same as the tests' encoder; init first in the first transfer."""
    mod, _ = module("spi_master")
    step, taken = blocking_sm(0, spi_target())
    chip = FakeChip(step)
    spi = pp.SpiMaster(ph.ProtoEmu(chip, max_polls=200), 0, mod, mosi=0, sck=8, miso=10)
    data = bytes(range(0xA0, 0xAA))
    assert spi.transfer(data) == bytes(~b & 0xFF for b in data)
    assert spi.transfer(b"\x03\x00") == b"\xfc\xff"
    assert taken == [ref.spi_init()] + ref.spi_xfer(data) + ref.spi_xfer(b"\x03\x00")


def test_send_then_receive_would_deadlock():
    """The reason for transfer: send() to the same fake SM gets stuck at more than 4 words."""
    step, _ = blocking_sm(0, spi_target())
    emu = ph.ProtoEmu(FakeChip(step), max_polls=50)
    with pytest.raises(ph.ProtoEmuError, match="TX FIFO full"):
        emu.send(0, ref.spi_xfer(bytes(10)), words=True)


def test_spi_cs_must_be_uio():
    mod, _ = module("spi_master")
    with pytest.raises(ValueError, match="uio"):
        pp.SpiMaster(ph.ProtoEmu(FakeChip()), 0, mod, mosi=0, sck=2, miso=3)


# ----------------------------------------------------------------------
# I2C
# ----------------------------------------------------------------------
@pytest.mark.parametrize("name,freq,div", [
    ("i2c_master", 100_000, (40, 0)),          # i2c_master.haay: CLKDIV 40 -> 100 kHz
    ("i2c_master_fast", 400_000, (10, 0)),     # i2c_master_fast.haay: CLKDIV 10 -> 400 kHz
    ("i2c_master_v2", 100_000, (44, 114)),     # header of i2c_master_v2.haay
    ("i2c_master_v2", 400_000, (11, 29)),
])
def test_i2c_config(name, freq, div):
    mod, prog = module(name)
    chip = FakeChip()
    pp.I2cMaster(ph.ProtoEmu(chip), 3, mod, sda=8, freq=freq)
    clk, pctl, ex = regs(chip, 3)
    assert clk == ph.clkdiv(*div)
    if prog.side_set:
        assert pctl == ref.pack_pinctrl_v1(out_base=8, out_count=1, set_count=0, shiftdir=1,
                                           in_base=8, in_shiftdir=1)
        assert ex == prog.execctrl_for(9, release_on_disable=True)
    else:
        assert pctl == ref.i2c_pinctrl(8)
        assert ex == prog.execctrl


class FakeI2c:
    """Fake SM + target that decodes the host words: ACKs address 0x50, collects what is written,
    serves reads from mem. v2: the 9 bits of BYTE are [30:22], v1: [29:21]."""

    def __init__(self, shift, mem=b"\x11\x22\x33\x44"):
        self.shift, self.mem = shift, mem
        self.log, self.addr, self.idx = [], None, 0

    def answer(self, w):
        if w >> 31:
            self.log.append("S" if (w >> 30) & 1 == 0 else "P")
            self.addr = None
            return None
        bits = (w >> self.shift) & 0x1FF
        if self.addr is None:                           # first byte after START: address
            a = ~(bits >> 1) & 0xFF
            self.addr = a
            self.log.append(("A", a))
            return (a << 1) | (0 if a >> 1 == 0x50 else 1)
        if self.addr & 1:                               # read: the target drives, the master ACKs
            d = self.mem[self.idx]
            self.idx += 1
            self.log.append(("R", d, bits & 1))
            return (d << 1) | (0 if bits & 1 else 1)
        d = ~(bits >> 1) & 0xFF
        self.log.append(("W", d))
        return d << 1                                   # target ACK


@pytest.mark.parametrize("name", ["i2c_master", "i2c_master_v2"])
def test_i2c_write_read_probe(name):
    mod, prog = module(name)
    fake = FakeI2c(22 if prog.side_set else 21)
    step, taken = blocking_sm(0, fake.answer)
    chip = FakeChip(step)
    i2c = pp.I2cMaster(ph.ProtoEmu(chip, max_polls=200), 0, mod, sda=8)
    i2c.write(0x50, b"\x10\xde\xad")
    assert i2c.write_read(0x50, b"\x10", 3) == b"\x11\x22\x33"
    assert i2c.probe(0x50) and not i2c.probe(0x51)
    assert fake.log == ["S", ("A", 0xA0), ("W", 0x10), ("W", 0xDE), ("W", 0xAD), "P",
                        "S", ("A", 0xA0), ("W", 0x10),
                        "S", ("A", 0xA1), ("R", 0x11, 1), ("R", 0x22, 1), ("R", 0x33, 0), "P",
                        "S", ("A", 0xA0), "P", "S", ("A", 0xA2), "P"]
    if not prog.side_set:                               # v1: same as the tests' encoder
        assert taken[:6] == [ref.i2c_start(), ref.i2c_write(0xA0), ref.i2c_write(0x10),
                             ref.i2c_write(0xDE), ref.i2c_write(0xAD), ref.i2c_stop()]
        assert taken[11:14] == [ref.i2c_read(True), ref.i2c_read(True), ref.i2c_read(False)]


def test_i2c_nack_raises():
    mod, _ = module("i2c_master_v2")
    step, _ = blocking_sm(0, FakeI2c(22).answer)
    i2c = pp.I2cMaster(ph.ProtoEmu(FakeChip(step), max_polls=200), 0, mod, sda=8)
    with pytest.raises(pp.I2cNack, match="0x51"):
        i2c.write(0x51, b"\x00")
    with pytest.raises(pp.I2cNack, match="0x51"):
        i2c.read(0x51, 1)


def test_i2c_pins_must_be_uio():
    mod, _ = module("i2c_master")
    with pytest.raises(ValueError, match="uio"):
        pp.I2cMaster(ph.ProtoEmu(FakeChip()), 0, mod, sda=15)
