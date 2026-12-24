# SPDX-License-Identifier: Apache-2.0
"""can_tx.haay, on the ISS: the frames are decoded and checked with the CAN model."""

import pathlib
import sys

import pytest

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parents[1] / "test" / "common"))

from models import can                                            # noqa: E402
from test_iss_programs import Board, clkdiv                       # noqa: E402

PINS = dict(out_base=0, out_count=1, set_base=0, set_count=1)
NS = 25


class Run:
    def __init__(self, div=10):
        self.board = Board("can_tx.haay", clkdiv(div), dict(PINS))
        self.bus = can.CanBus(bit_ns=80 * NS * div / 10)
        self.board.devices.append(self)
        self.tx = []

    def clock(self, board):
        st = board.sm
        level = (st.pad_out >> 0) & 1 if st.pad_oe & 1 else 1
        self.bus.step(board.cycle * NS * 1.0, level)
        if self.tx and st.state.tx_level < 4:
            st.tx_push(self.tx.pop(0))

    def push(self, bits):
        """Splits the finished bit sequence into words, gives them to the TX FIFO, runs until the
        last bit is out."""
        self.tx = can.words(bits)
        self.board.run_until(lambda: not self.tx and self.board.sm.state.tx_level == 0,
                             limit=100 * (len(bits) + 10) * 10)
        for _ in range(100 * 10):                  # finish the bits of the last word
            self.board.step()

    def send(self, ident, data, ack=1):
        self.push(can.build_frame(ident, data, ack))
        return self.bus.decode()


@pytest.mark.parametrize("ident, data", [
    (0x123, b"\x55"), (0x7FF, b""), (0x000, b"\x00" * 8), (0x555, b"\xFF" * 8),
    (0x1A2, bytes(range(8))), (0x0F0, b"\x80\x01"),
    (0x017, b""),        # the last 5 bits of the CRC are 1: a dominant stuff bit follows the CRC
])
def test_frames_decode(ident, data):
    run = Run()
    assert run.send(ident, data) == (ident, data)
    assert run.bus.errors == [], run.bus.errors


def test_two_frames_back_to_back():
    """Two frames in a single bit stream, SOF right after the intermission (no reset, no gap). The
    first model checks all edges, i.e. the bit time is constant across the frame boundary too; the
    second frame, from the second SOF on, is decoded with a separate model."""
    run = Run()
    first = can.build_frame(0x100, b"\xA5")
    second = can.build_frame(0x101, b"\x5A")
    run.push(first + second)
    assert run.bus.decode() == (0x100, b"\xA5")
    assert run.bus.errors == [], run.bus.errors
    t_sof2 = run.bus.edges[1][0] + len(first) * run.bus.bit_ns
    bus2 = can.CanBus(bit_ns=run.bus.bit_ns)
    for t, level in run.bus.edges[1:]:
        if t >= t_sof2 - bus2.tol:
            bus2.step(t, level)
    assert bus2.decode() == (0x101, b"\x5A")
    assert bus2.errors == [], bus2.errors


def test_bit_rate_is_500k():
    """CLKDIV 10, 40 MHz: the first edge after SOF is an exact multiple of the bit time (80
    clocks)."""
    run = Run()
    run.send(0x123, b"\x55")
    t = [e for e, _ in run.bus.edges[1:]]
    assert all((x - t[0]) % 2000 == 0 for x in t), t[:6]


def test_model_catches_errors():
    for mutate, text in ((lambda b: b[:30] + [1 - b[30]] + b[31:], "CRC|stuff"),
                         (lambda b: b[:-8] + [0] + b[-7:], "delimiter")):
        run = Run()
        run.push(mutate(can.build_frame(0x123, b"\x55")))
        run.bus.decode()
        assert run.bus.errors, text


def test_crc15_check_value():
    """Published reference: CRC-15/CAN catalogue value (reveng), "123456789" MSB first -> 0x059E."""
    bits = [(c >> i) & 1 for c in b"123456789" for i in range(7, -1, -1)]
    assert can.crc15(bits) == 0x059E


def test_model_stuff_bit_after_crc():
    """When the last 5 bits of the CRC are equal a stuff bit follows the CRC. The model must skip
    it: at 0x017 the stuff bit is dominant (the old model took it for the CRC delimiter and gave an
    error), at 0x009 recessive. Model only, no ISS."""
    for ident in (0x017, 0x009):
        bits = can.build_frame(ident, b"")
        bus = can.CanBus()
        for k, b in enumerate(bits):
            bus.step(1.0 + k * bus.bit_ns, b)
        assert bus.decode() == (ident, b"")
        assert bus.errors == [], (hex(ident), bus.errors)
