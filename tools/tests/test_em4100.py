# SPDX-License-Identifier: Apache-2.0
"""EM4100 tag with spdif_tx.haay (unchanged) on the ISS, checked by the reader model.

One test runs at the real rate (512 us per bit); the others run the same words 256 times faster,
with the model's times scaled by the same factor.
"""

import pathlib
import sys

import pytest

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parents[1] / "test" / "common"))

from models import em4100                                         # noqa: E402
from test_iss_programs import PROGRAMS, Board, clkdiv             # noqa: E402

NS_PER_CLOCK = 25
TAG = 0x3A5C0F1E27


class Run:
    def __init__(self, div=em4100.FAST, bit_ns=em4100.FAST_BIT_NS, program="spdif_tx.haay"):
        self.div, self.words = div[0] + div[1] / 256, []
        self.line = em4100.TagLine(bit_ns)
        self.board = Board(program, clkdiv(*div),
                           dict(out_base=0, out_count=1, set_base=0, set_count=1))
        self.board.devices.append(self)

    def clock(self, board):
        st = board.sm
        self.line.step(board.cycle * NS_PER_CLOCK, st.pad_out & st.pad_oe & 1)
        if self.words and st.state.tx_level < 4:
            st.tx_push(self.words.pop(0))

    def send(self, words):
        self.words = list(words)
        for _ in range(int((64 * len(words) + 16) * self.div)):
            self.board.step()
        return self.line.decode()


@pytest.mark.parametrize("tag", [TAG, 0x0000000000, 0xFFFFFFFFFF, 0x8000000001])
def test_three_repetitions(tag):
    run = Run()
    assert run.send(em4100.build(tag, repeat=3)) == [tag] * 3
    assert run.line.errors == [], run.line.errors


def test_real_rate_on_the_pin():
    """125 kHz / 64: from the middle of the first bit to the middle of the last one there are
    63 bits of 512 us."""
    run = Run(em4100.CLKDIV, em4100.BIT_NS)
    assert run.send(em4100.build(TAG)) == [TAG]
    assert run.line.errors == [], run.line.errors
    first, last = run.line.edges[1][0], run.line.edges[-1][0]
    assert abs((last - first) / 63 - 512_000) < 1


def test_model_catches_rate_error():
    run = Run(div=(23, 0))                                        # 15 % slow
    run.send(em4100.build(TAG))
    assert any("pulse of" in e for e in run.line.errors), run.line.errors


def flipped(*positions):
    """The words of TAG with some of the 64 bits inverted."""
    bits = em4100.code(TAG)
    for n in positions:
        bits[n] ^= 1
    return em4100.words(bits)


@pytest.mark.parametrize("words, text", [
    (flipped(4), "header wrong"),
    (flipped(25), "parity of row 3 wrong"),
    (flipped(24, 25), "parity of column 0 wrong"),
    (flipped(63), "stop bit wrong"),
    ([em4100.build(TAG)[0] ^ (1 << 20)] + em4100.build(TAG)[1:], "pulse of 2.00 bits"),
    (em4100.build(TAG)[:3], "only 48 bits"),
])
def test_model_catches_word_errors(words, text):
    run = Run()
    run.send(words)
    assert any(text in e for e in run.line.errors), run.line.errors


@pytest.mark.parametrize("old, new, text", [
    ("        set x, 29", "        set x, 28", "no edge in the middle of bit 16"),
    ("out pins, 1             ; 30 half-cells", "out pins, 1 [1]         ; 30 half-cells",
     "pulse of 0.75 bits"),
])
def test_model_catches_program_errors(tmp_path, old, new, text):
    src = (PROGRAMS / "spdif_tx.haay").read_text()
    assert src.count(old) == 1, "mutation did not apply"
    bad = tmp_path / "em4100_bad.haay"
    bad.write_text(src.replace(old, new))
    run = Run(program=str(bad))
    run.send(em4100.build(TAG))
    assert any(text in e for e in run.line.errors), run.line.errors
