# SPDX-License-Identifier: Apache-2.0
"""spdif_tx.haay on the ISS: subframes decoded by the line model."""

import pathlib
import sys

import pytest

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parents[1] / "test" / "common"))

from models import spdif                                          # noqa: E402
from test_iss_programs import PROGRAMS, Board, clkdiv             # noqa: E402

PINS = dict(out_base=0, out_count=1, set_base=0, set_count=1)
SAMPLES = [(0x8001, 0x7FFE), (0x0000, 0xFFFF), (0x1234, 0xABCD), (0xFFFF, 0x0000),
           (0x5555, 0xAAAA), (0x0001, 0x8000), (0xDEAD, 0xBEEF), (0x0F0F, 0xF0F0)]


class Run:
    def __init__(self, program="spdif_tx.haay"):
        self.board = Board(program, clkdiv(*spdif.CLKDIV), dict(PINS))
        self.line = spdif.SpdifLine()
        self.board.devices.append(self)
        self.tx = []

    def clock(self, board):
        st = board.sm
        self.line.step(board.cycle * spdif.CLK_NS, (st.pad_out & 1) if st.pad_oe & 1 else 0)
        if self.tx and st.state.tx_level < 4:
            st.tx_push(self.tx.pop(0))

    def run_words(self, words):
        self.tx = list(words)
        for _ in range(int((len(words) * 32 + 40) * spdif.HALF_NS / spdif.CLK_NS)):
            self.board.step()
        return self.line.decode()

    def send(self, samples, **kw):
        return self.run_words(spdif.build(samples, **kw))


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
    """Measured on the pin: the time from the first to the last edge, divided by the number
    of half-cells between them in the host's level stream. 32 kHz +-0.1 %."""
    words = spdif.build(SAMPLES)
    levels = [(w >> k) & 1 for w in words for k in range(32)]
    first = levels.index(1)                                   # first edge after the idle 0
    last = max(k for k in range(1, len(levels)) if levels[k] != levels[k - 1])
    run = Run()
    run.run_words(words)
    t = [x[0] for x in run.line.edges[1:]]
    half = (t[-1] - t[0]) / (last - first)
    assert abs(half - spdif.HALF_NS) <= 0.001 * spdif.HALF_NS, half
    rate = 1e9 / (128 * half)                                 # 128 half-cells per frame
    assert abs(rate - 32000) <= 32, rate


@pytest.mark.parametrize("bit, why", [
    (31, "last half-cell of word 0 inverted: no transition at the next cell start"),
    (12, "one half-cell inside a cell inverted: data bit and parity change"),
])
def test_model_catches_word_errors(bit, why):
    words = spdif.build(SAMPLES)
    run = Run()
    run.run_words([words[0] ^ (1 << bit)] + words[1:])
    assert run.line.errors, why


@pytest.mark.parametrize("old, new, why", [
    ("        set x, 29", "        set x, 28", "31 half-cells per word instead of 32"),
    ("        out pins, 1             ; 30 half-cells", "        out pins, 1 [1]         ; 30 half-cells",
     "half-cells of 3 ticks inside the loop"),
])
def test_model_catches_program_errors(tmp_path, old, new, why):
    src = (PROGRAMS / "spdif_tx.haay").read_text()
    assert src.count(old) == 1, "mutation did not apply"
    bad = tmp_path / "spdif_bad.haay"
    bad.write_text(src.replace(old, new))
    run = Run(program=str(bad))
    got = run.send(SAMPLES)
    assert [g[1] for g in got] != [x for pair in SAMPLES for x in pair] or run.line.errors, why
