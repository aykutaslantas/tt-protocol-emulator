# SPDX-License-Identifier: Apache-2.0
"""RC-6 mode 0 with nec_tx.haay (unchanged) on the ISS, checked by the line model.

One test runs at the real 36 kHz carrier; the others run the same words at CLKDIV 10 (37 times
faster), with the model's times scaled by the same factor.
"""

import pathlib
import sys

import pytest

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parents[1] / "test" / "common"))

from models import rc6                                            # noqa: E402
from test_iss_programs import PROGRAMS, Board, clkdiv             # noqa: E402

NS_PER_CLOCK = 25
KEY = (0, 0x5A, 0x3C)            # toggle, address, command


class Run:
    def __init__(self, div=rc6.FAST, period_ns=rc6.FAST_PERIOD_NS, program="nec_tx.haay"):
        self.div, self.words = div[0] + div[1] / 256, []
        self.line = rc6.Rc6Line(period_ns)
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
        for _ in range(int((rc6.duration_ticks(words) + 16) * self.div)):
            self.board.step()
        return self.line.decode()


@pytest.mark.parametrize("frame", [KEY, (1, 0x00, 0x00), (0, 0xFF, 0xFF), (1, 0xC3, 0x0F)])
def test_frame(frame):
    run = Run()
    assert run.send(rc6.build([frame])) == [frame]
    assert run.line.errors == [], run.line.errors


def test_key_held_then_pressed_again():
    """The toggle bit stays while a key is held and changes with the next press."""
    frames = [KEY, KEY, (1, 0x5A, 0x3C)]
    run = Run()
    assert run.send(rc6.build(frames)) == frames
    assert run.line.errors == [], run.line.errors


def test_real_carrier():
    """36 kHz at 40 MHz: the model checks the carrier period to 1 % and every mark and space
    to 5 % of T (22 us)."""
    run = Run(rc6.CLKDIV, rc6.PERIOD_NS)
    assert run.send(rc6.build([KEY])) == [KEY]
    assert run.line.errors == [], run.line.errors


def test_nec_carrier_is_rejected():
    """At the CLKDIV of the NEC test the carrier is 38 kHz, 5 % off."""
    run = Run((350, 225), rc6.PERIOD_NS)
    run.send(rc6.build([KEY])[:2])
    assert any("carrier period" in e for e in run.line.errors), run.line.errors


def short_trailer():
    """The trailer bit with halves of 1 T, like any other bit."""
    lv = rc6.levels(*KEY)
    return rc6.pairs(lv[:16] + lv[17:18] + lv[19:] + [0] * rc6.GAP_T)


@pytest.mark.parametrize("words, text", [
    ([rc6.build([KEY])[0] - 16] + rc6.build([KEY])[1:], "wrong leader"),
    (short_trailer(), "bit 4 is not Manchester coded"),
    (rc6.pairs(rc6.levels(*KEY, mode=1) + [0] * rc6.GAP_T), "mode 1"),
    (rc6.build([KEY, KEY], gap=4), "only 4.00 T without a signal"),
])
def test_model_catches_word_errors(words, text):
    run = Run()
    run.send(words)
    assert any(text in e for e in run.line.errors), run.line.errors


@pytest.mark.parametrize("old, new, text", [
    ("set pins, 0             ; carrier low", "set pins, 0 [1]         ; carrier low",
     "carrier period"),
    ("jmp x--, space          ; s + 1 ticks", "jmp x--, space [1]      ; s + 1 ticks",
     "space of"),
])
def test_model_catches_program_errors(tmp_path, old, new, text):
    src = (PROGRAMS / "nec_tx.haay").read_text()
    assert src.count(old) == 1, "mutation did not apply"
    bad = tmp_path / "rc6_bad.haay"
    bad.write_text(src.replace(old, new))
    run = Run(program=str(bad))
    run.send(rc6.build([KEY]))
    assert any(text in e for e in run.line.errors), run.line.errors
