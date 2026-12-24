# SPDX-License-Identifier: Apache-2.0
"""LIN 2.x master on the ISS: can_tx.haay sends the header, uart_rx_wrap.haay reads the bus;
both programs unchanged, both in the shared imem (17 words), against the model of
test/common/models/lin.py.

Most tests run 6.5 times faster than 19200 bit/s (lin.FAST_*); the model scales its times.
"""

import pathlib
import sys

import pytest

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE.parents[1] / "test" / "common"))

import asm                                                        # noqa: E402
from iss import Sm                                                # noqa: E402
from models import lin                                            # noqa: E402
from test_iss_programs import PROGRAMS, clkdiv, pinctrl           # noqa: E402

TXD, RXD = 0, 8                  # uo_out[0], uio[0]: the two sides of a LIN transceiver
NS_PER_CLOCK = 25
TX_SRC = (PROGRAMS / "can_tx.haay").read_text()
RX_SRC = (PROGRAMS / "uart_rx_wrap.haay").read_text()


class Master:
    """Two SMs, the transceiver and the bus, clock by clock."""

    def __init__(self, bus, tx_div=lin.FAST_TX, rx_div=lin.FAST_RX, tx_src=TX_SRC,
                 rx_src=RX_SRC):
        self.bus, self.cycle, self.level, self.words, self.got = bus, 0, 0, [], []
        tx = asm.assemble(tx_src)
        rx = asm.assemble(rx_src, len(tx))
        self.tx, self.rx = Sm(), Sm()
        for sm, prog, div, pins in (
                (self.tx, tx, tx_div, dict(out_base=TXD, out_count=1, set_base=TXD,
                                           set_count=1)),
                (self.rx, rx, rx_div, dict(in_base=RXD, jmp_pin=RXD, start_addr=len(tx)))):
            sm.imem_write(0, tx.words + rx.words)
            sm.set_clkdiv(clkdiv(*div))
            sm.set_pinctrl(pinctrl(**pins))
            sm.set_execctrl(prog.execctrl)
        self.bits(1)
        self.tx.enable()         # first: the TX pin is 0 (dominant) until its SM drives it
        self.bits(2)
        self.rx.enable()
        self.bits(2)

    def step(self):
        if self.words and not self.tx.tx.full:
            self.tx.tx_push(self.words.pop(0))
        word = self.rx.rx_pop()
        if word is not None:
            self.got.append(word)
        for sm in (self.tx, self.rx):
            sm.step(self.level << RXD)
        self.cycle += 1
        txd = (self.tx.pad_out & self.tx.pad_oe) >> TXD & 1
        self.level = self.bus.step(self.cycle * NS_PER_CLOCK, txd)

    def bits(self, n):
        for _ in range(int(n * self.bus.bit / NS_PER_CLOCK)):
            self.step()

    def frame(self, words, n):
        """Sends header words; returns the RX words, at the latest after the longest frame."""
        self.words, self.got = list(words), []
        for _ in range(int(lin.max_bits(n))):
            self.bits(1)
            if len(self.got) == n + 3:
                break
        self.bits(3)
        return self.got

    def read(self, ident, n):
        return lin.decode(ident, self.frame(lin.header(lin.pid(ident)), n), n)


def fast_bus(responses, **kw):
    return lin.LinBus(responses, lin.FAST_BIT_NS, **kw)


def test_pid_and_checksum_known_values():
    """Diagnostic IDs and the checksum example of the LIN specification (classic)."""
    assert [lin.pid(i) for i in (0x00, 0x01, 0x3C, 0x3D)] == [0x80, 0xC1, 0x3C, 0x7D]
    assert lin.checksum(0x3C, [0x4A, 0x55, 0x93, 0xE5]) == 0xE6


@pytest.mark.parametrize("ident, data", [
    (0x10, b"\x00"), (0x2A, b"\xFF\x55"), (0x3B, b"\x01\x80\xFF\x00\x5A\xA5\x12\x34"),
    (0x3D, b"\x4A\x55\x93\xE5"),
])
def test_read_response(ident, data):
    bus = fast_bus({ident: data})
    assert Master(bus).read(ident, len(data)) == data
    assert bus.log == [ident]
    assert bus.errors == [], bus.errors


@pytest.mark.parametrize("rate", [0.98, 1.02])
def test_slave_rate_tolerance(rate):
    data = b"\x00\xFF\x7F\x80"
    bus = fast_bus({0x21: data}, slave_rate=rate)
    assert Master(bus).read(0x21, 4) == data
    assert bus.errors == [], bus.errors


def test_no_response_then_next_frame():
    bus = fast_bus({0x10: b"\x12\x34"})
    master = Master(bus)
    assert master.read(0x11, 2) is None
    assert master.read(0x10, 2) == b"\x12\x34"
    assert bus.log == [0x11, 0x10]
    assert bus.errors == [], bus.errors


def test_real_rate_on_the_pin():
    """19200 bit/s: the 13-bit break is 677.08 us on the pin."""
    bus = lin.LinBus({0x10: b"\x12"})
    assert Master(bus, lin.CLKDIV_TX, lin.CLKDIV_RX).read(0x10, 1) == b"\x12"
    assert bus.errors == [], bus.errors
    fall, rise = bus.edges[1][0], bus.edges[2][0]
    assert abs((rise - fall) - 13e9 / 19200) < 100


def test_model_catches_rate_error():
    bus = fast_bus({0x10: b"\x12"})
    Master(bus, tx_div=(40, 103)).frame(lin.header(lin.pid(0x10)), 1)      # 1 % slow
    assert any("master bit rate off by +1.0%" in e for e in bus.errors), bus.errors


@pytest.mark.parametrize("words, text", [
    (lin.header(lin.pid(0x10), break_bits=12), "break of 12.0 bits"),
    (lin.header(lin.pid(0x10), sync=0x54), "sync byte is not 0x55"),
    (lin.header(lin.pid(0x10) ^ 0x40), "parity of protected ID"),
])
def test_model_catches_word_errors(words, text):
    bus = fast_bus({0x10: b"\x12"})
    Master(bus).frame(words, 1)
    assert any(text in e for e in bus.errors), bus.errors


def test_host_catches_classic_checksum():
    """A slave that leaves the protected ID out of the checksum."""
    bus = fast_bus({0x10: b"\x12"}, checksum=lambda pid, data: lin.checksum(0x3C, data))
    with pytest.raises(lin.LinError, match="checksum"):
        Master(bus).read(0x10, 1)


def test_model_catches_tx_program_error():
    """7 ticks per bit instead of 8: the break is too short."""
    old, new = "out pins, 1 [6]", "out pins, 1 [5]"
    assert TX_SRC.count(old) == 1, "mutation did not apply"
    bus = fast_bus({0x10: b"\x12"})
    Master(bus, tx_src=TX_SRC.replace(old, new)).frame(lin.header(lin.pid(0x10)), 1)
    assert any("break of 11." in e for e in bus.errors), bus.errors


def test_host_catches_rx_program_error():
    """Sampling one bit early: the start bit becomes bit 0, the echo is never 0x55."""
    old, new = "set x, 6 [15]", "set x, 6"
    assert RX_SRC.count(old) == 1, "mutation did not apply"
    bus = fast_bus({0x10: b"\x12"})
    with pytest.raises(lin.LinError, match="echo"):
        Master(bus, rx_src=RX_SRC.replace(old, new)).read(0x10, 1)
