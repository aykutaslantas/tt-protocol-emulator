# SPDX-License-Identifier: Apache-2.0
"""TDM audio, 8 slots of 16 bits at 8 kHz, with tdm_tx.haay on the ISS, checked by the receiver
model of test/common/models/tdm.py."""

import pathlib
import sys

import pytest

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parents[1] / "test" / "common"))

from models import tdm                                            # noqa: E402
from test_iss_programs import PROGRAMS, Board, clkdiv             # noqa: E402

CLK, SYNC, DATA = 0, 1, 2        # uo_out[2:0]
PINS = dict(set_base=CLK, set_count=3, out_base=SYNC, out_count=2)
FRAMES = [(0x8001, 0x7FFE, 0x1234, 0xABCD, 0xFFFF, 0x0000, 0xDEAD, 0x0F0F),
          (0x0000, 0xFFFF, 0x5555, 0xAAAA, 0x0001, 0x8000, 0xBEEF, 0xF0F0),
          tuple(0x3000 + 0x111 * s for s in range(8)),
          tuple(0x4000 + 0x111 * s for s in range(8))]


class Run:
    def __init__(self, div=tdm.CLKDIV, program="tdm_tx.haay"):
        self.board = Board(program, clkdiv(*div), dict(PINS), side_base=CLK)
        self.line, self.words = tdm.TdmLine(), []
        self.board.devices.append(self)

    def clock(self, board):
        st = board.sm
        level = st.pad_out & st.pad_oe
        self.line.step(board.cycle * tdm.CLK_NS, *((level >> p) & 1 for p in (CLK, SYNC, DATA)))
        if self.words and st.state.tx_level < 4:
            st.tx_push(self.words.pop(0))

    def send(self, words):
        self.words = list(words)
        for _ in range(int((len(words) * tdm.BITS + 4) * tdm.BIT_NS / tdm.CLK_NS)):
            self.board.step()
        return self.line.decode()


def test_four_frames():
    run = Run()
    assert run.send(tdm.build(FRAMES)) == FRAMES
    assert run.line.errors == [], run.line.errors


def test_frame_rate_is_8k():
    """Measured on the pin between the first and the last sync pulse: 125 us per frame."""
    run = Run()
    run.send(tdm.build(FRAMES))
    pulses = [t for t, v in run.line.edges["sync"] if v]
    assert len(pulses) == len(FRAMES)
    frame = (pulses[-1] - pulses[0]) / (len(FRAMES) - 1)
    assert abs(frame - 125_000) <= tdm.CLK_NS, frame


def test_underrun_is_seen():
    """A word that comes too late stops the clock; the model reports the long period."""
    words = tdm.build(FRAMES[:1])
    run = Run()
    run.send(words[:5])
    run.send(words[5:])
    assert any("clock period" in e for e in run.line.errors), run.line.errors


SYNC_LAST = 1 << 30              # the sync level of the last bit of a word


def changed(changes):
    """The words of FRAMES with some words XORed: {index: mask}. Word 0 is the lead-in, the
    sync pulse of the second frame is in word 8."""
    return [w ^ changes.get(n, 0) for n, w in enumerate(tdm.build(FRAMES))]


@pytest.mark.parametrize("words, text", [
    (changed({8: SYNC_LAST, 9: 1}), "frame of 129 clocks"),
    (changed({9: 1}), "sync high for more than one clock"),
    (changed({8: SYNC_LAST}), "frame of 256 clocks"),
    (changed({})[:5] + changed({})[6:], "frame of 112 clocks"),
])
def test_model_catches_word_errors(words, text):
    run = Run()
    run.send(words)
    assert any(text in e for e in run.line.errors), run.line.errors


@pytest.mark.parametrize("old, new, text", [
    ("jmp x--, bit side 1 [1]", "jmp x--, bit side 1", "clock high of 0.2"),
    ("out pins, 2 side 0 [1]  ; bits 0..14", "out pins, 2 side 1 [1]  ; bits 0..14",
     "changed while the clock is high"),
    ("set x, 14 side 1        ; its high half", "set x, 13 side 1        ; its high half",
     "frame of 480 clocks"),
])
def test_model_catches_program_errors(tmp_path, old, new, text):
    src = (PROGRAMS / "tdm_tx.haay").read_text()
    assert src.count(old) == 1, "mutation did not apply"
    bad = tmp_path / "tdm_bad.haay"
    bad.write_text(src.replace(old, new))
    run = Run(program=str(bad))
    run.send(tdm.build(FRAMES))
    assert any(text in e for e in run.line.errors), run.line.errors
