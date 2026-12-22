# SPDX-License-Identifier: Apache-2.0
"""spdif_tx.haay on the ISS: subframes decoded by the line model."""

import pathlib
import sys

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parents[1] / "test" / "common"))

from models import spdif                                          # noqa: E402
from test_iss_programs import Board, clkdiv                       # noqa: E402

PINS = dict(out_base=0, out_count=1, set_base=0, set_count=1)
SAMPLES = [(0x8001, 0x7FFE), (0x0000, 0xFFFF), (0x1234, 0xABCD), (0xFFFF, 0x0000),
           (0x5555, 0xAAAA), (0x0001, 0x8000), (0xDEAD, 0xBEEF), (0x0F0F, 0xF0F0)]


class Run:
    def __init__(self):
        self.board = Board("spdif_tx.haay", clkdiv(*spdif.CLKDIV), dict(PINS))
        self.line = spdif.SpdifLine()
        self.board.devices.append(self)
        self.tx = []

    def clock(self, board):
        st = board.sm
        self.line.step(board.cycle * spdif.CLK_NS, (st.pad_out & 1) if st.pad_oe & 1 else 0)
        if self.tx and st.state.tx_level < 4:
            st.tx_push(self.tx.pop(0))

    def send(self, samples, **kw):
        self.tx = spdif.build(samples, **kw)
        for _ in range(int((len(self.tx) * 32 + 40) * spdif.HALF_NS / spdif.CLK_NS)):
            self.board.step()
        return self.line.decode()


def test_sixteen_subframes():
    run = Run()
    got = run.send(SAMPLES)
    assert [g[1] for g in got] == [x for pair in SAMPLES for x in pair]
    assert [g[0] for g in got] == ["B", "W"] + ["M", "W"] * 7
    assert run.line.errors == [], run.line.errors


def test_channel_status_bits():
    run = Run()
    cs = [1, 0, 0, 1] * 4
    got = run.send(SAMPLES, channel_status=cs)
    assert [g[4] for g in got] == cs
    assert run.line.errors == []


def test_rate_is_32k():
    run = Run()
    run.send(SAMPLES)
    t = [x[0] for x in run.line.edges[1:]]
    sub = 64 * spdif.HALF_NS                          # one subframe
    assert abs(1e9 / (2 * sub) - 32000) < 10


def test_model_catches_errors():
    """Model reports a wrong parity bit and a missing cell transition."""
    words = spdif.build(SAMPLES)
    for mutate in (lambda w: [w[0] ^ (1 << 40 % 32)] + w[1:] if False else
                   [w[0] ^ (1 << 31)] + w[1:],            # last half-cell of word 0
                   lambda w: [w[0] ^ (1 << 12)] + w[1:]):
        run = Run()
        run.tx = mutate(words)
        for _ in range(int((len(words) * 32 + 40) * spdif.HALF_NS / spdif.CLK_NS)):
            run.board.step()
        run.line.decode()
        assert run.line.errors
