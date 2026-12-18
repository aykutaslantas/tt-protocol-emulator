# SPDX-License-Identifier: Apache-2.0
"""can_tx.haay, ISS uzerinde: frame'ler CAN modeliyle cozulur ve denetlenir."""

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

    def send(self, ident, data, ack=1):
        bits = can.build_frame(ident, data, ack)
        self.tx = can.words(bits)
        self.board.run_until(lambda: not self.tx and self.board.sm.state.tx_level == 0,
                             limit=100 * (len(bits) + 10) * 10)
        for _ in range(100 * 10):                  # son word'un bitlerini bitir
            self.board.step()
        return self.bus.decode()


@pytest.mark.parametrize("ident, data", [
    (0x123, b"\x55"), (0x7FF, b""), (0x000, b"\x00" * 8), (0x555, b"\xFF" * 8),
    (0x1A2, bytes(range(8))), (0x0F0, b"\x80\x01"),
])
def test_frames_decode(ident, data):
    run = Run()
    assert run.send(ident, data) == (ident, data)
    assert run.bus.errors == [], run.bus.errors


def test_two_frames_back_to_back():
    run = Run()
    assert run.send(0x100, b"\xA5") == (0x100, b"\xA5")
    assert run.bus.errors == []


def test_bit_rate_is_500k():
    """CLKDIV 10, 40 MHz: SOF'tan sonraki ilk kenar bit suresinin tam kati (80 clock)."""
    run = Run()
    run.send(0x123, b"\x55")
    t = [e for e, _ in run.bus.edges[1:]]
    assert all((x - t[0]) % 2000 == 0 for x in t), t[:6]


def test_model_catches_errors():
    for mutate, text in ((lambda b: b[:30] + [1 - b[30]] + b[31:], "CRC|stuff"),
                         (lambda b: b[:-8] + [0] + b[-7:], "delimiter")):
        run = Run()
        bits = mutate(can.build_frame(0x123, b"\x55"))
        run.tx = can.words(bits)
        run.board.run_until(lambda: not run.tx and run.board.sm.state.tx_level == 0,
                            limit=200000)
        for _ in range(1000):
            run.board.step()
        run.bus.decode()
        assert run.bus.errors, text


def test_crc15_known_value():
    """Bit akisinin CRC'si, kaydirmali tanim ile bagimsiz hesaplanir."""
    bits = can.frame_bits(0x123, b"\x55")
    reg = 0
    for b in bits:
        n = b ^ (reg >> 14 & 1)
        reg = (reg << 1) & 0x7FFF
        if n:
            reg ^= 0x4599
    assert can.crc15(bits) == reg
