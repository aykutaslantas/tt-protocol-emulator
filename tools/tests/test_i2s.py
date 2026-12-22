# SPDX-License-Identifier: Apache-2.0
"""i2s_tx.haay on the ISS: stereo frames decoded by the line model."""

import pathlib
import sys

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parents[1] / "test" / "common"))

from models import i2s                                            # noqa: E402
from test_iss_programs import Board, clkdiv                       # noqa: E402

BCLK, WS, SD = 0, 1, 2
PINS = dict(out_base=SD, out_count=1, set_base=BCLK, set_count=2, out_shiftdir=1)


class Run:
    def __init__(self, div=i2s.CLKDIV):
        self.board = Board("i2s_tx.haay", clkdiv(*div), dict(PINS))
        self.line = i2s.I2sLine()
        self.board.devices.append(self)
        self.tx = []

    def clock(self, board):
        st = board.sm
        v = st.pad_out if True else 0
        o = st.pad_oe
        bit = lambda p, idle: (v >> p) & 1 if (o >> p) & 1 else idle   # noqa: E731
        self.line.step(board.cycle * i2s.CLK_NS, bit(BCLK, 1), bit(WS, 0), bit(SD, 0))
        if self.tx and st.state.tx_level < 4:
            st.tx_push(self.tx.pop(0))

    def send(self, frames):
        self.tx = i2s.build(frames)
        for _ in range(int((len(frames) + 2) * 32 * i2s.NOMINAL_BCLK_NS / i2s.CLK_NS)):
            self.board.step()
        return self.line.decode()


def test_eight_frames():
    frames = [(0x8001, 0x7FFE), (0x0000, 0xFFFF), (0x1234, 0xABCD), (0xFFFF, 0x0000),
              (0x5555, 0xAAAA), (0x0001, 0x8000), (0xDEAD, 0xBEEF), (0x0F0F, 0xF0F0)]
    run = Run()
    assert run.send(frames) == frames
    assert run.line.errors == [], run.line.errors


def test_sample_rate_is_48k():
    run = Run()
    run.send([(1, 2)] * 4)
    r = run.line.rises
    frame = r[40][0] - r[8][0]                # 32 BCLK
    assert abs(frame - 32 * i2s.NOMINAL_BCLK_NS) < 2 * i2s.CLK_NS   # divisor 4.34: +-1 clock
    assert abs(1e9 / (frame) - 48000) < 100


def test_model_catches_bad_ws():
    run = Run()
    run.line.step(0, 1, 0, 0)
    run.line.step(5, 0, 0, 0)
    run.line.step(8, 1, 0, 0)
    run.line.step(10, 1, 1, 0)                # WS changes while BCLK is high
    assert run.line.errors
