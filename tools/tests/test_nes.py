# SPDX-License-Identifier: Apache-2.0
"""NES controller with nes_pad.haay on the ISS, against the pad model.

The model reports LATCH and CLK widths and the number of clocks in a read; its DATA is valid
400 ns after an edge.
"""

import pathlib
import sys

import pytest

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parents[1] / "test" / "common"))

from models import nes                                            # noqa: E402
from test_iss_programs import PROGRAMS, Board, clkdiv             # noqa: E402

LATCH, CLK, DATA = 0, 1, 8       # uo_out[0], uo_out[1], uio[0] (pull-up)
NS_PER_CLOCK = 25
PINS = dict(out_base=0, out_count=0, set_base=LATCH, set_count=2, in_base=DATA)
STATES = [set(), {"A"}, {"B", "Start"}, {"Right"}, {"Up", "Left", "Select"},
          set(nes.BUTTONS), {"A", "Down"}]


class Host:
    def __init__(self, pad, program="nes_pad.haay"):
        self.pad = pad
        self.board = Board(program, clkdiv(nes.CLKDIV), dict(PINS))
        self.board.devices.append(self)
        self.tx, self.rx = 0, []

    def clock(self, board):
        st = board.sm
        level = st.pad_out & st.pad_oe
        data = self.pad.step(board.cycle * NS_PER_CLOCK, (level >> LATCH) & 1, (level >> CLK) & 1)
        board.pull_low = 0 if data else (1 << DATA)
        if self.tx and st.state.tx_level < 4:
            st.tx_push(0)
            self.tx -= 1
        got = st.rx_pop()
        if got is not None:
            self.rx.append(got)

    def read(self, n):
        self.tx += n
        total = len(self.rx) + n
        self.board.run_until(lambda: len(self.rx) == total, limit=200 * nes.CLKDIV * n)
        return self.rx[-n:]


def test_buttons_read_back():
    pad = nes.NesPad(STATES)
    words = Host(pad).read(len(STATES))
    assert words == [nes.word(s) for s in STATES]
    assert [nes.buttons(w) for w in words] == STATES
    assert pad.reads == STATES
    assert pad.check() == [], pad.check()


def test_each_button_alone():
    states = [{name} for name in nes.BUTTONS]
    words = Host(nes.NesPad(states)).read(len(states))
    assert [w >> 24 for w in words] == [0xFF ^ (1 << k) for k in range(8)]


@pytest.mark.parametrize("old, new, text", [
    ("LATCH_ON [11]", "LATCH_ON [9]", "LATCH high for 10000 ns"),
    ("CLK_LOW [5]", "CLK_LOW [3]", "CLK low for 4000 ns"),
    ("set x, 7", "set x, 6", "7 clocks"),
])
def test_model_catches_program_errors(tmp_path, old, new, text):
    src = (PROGRAMS / "nes_pad.haay").read_text()
    assert src.count(old) == 1, "mutation did not apply"
    bad = tmp_path / "nes_bad.haay"
    bad.write_text(src.replace(old, new))
    pad = nes.NesPad(STATES)
    Host(pad, program=str(bad)).read(2)
    assert any(text in e for e in pad.check()), pad.check()
