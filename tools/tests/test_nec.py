# SPDX-License-Identifier: Apache-2.0
"""nec_tx.haay on the ISS: NEC frames and repeat codes, checked by the line model.

One test runs at the real 38 kHz carrier (CLKDIV 350 + 225/256, about a minute); the
others run the same program and the same words at CLKDIV 10 (35 times faster), with the
model's times scaled by the same factor.
"""

import pathlib
import sys

import pytest

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parents[1] / "test" / "common"))

from models import nec                                            # noqa: E402
from test_iss_programs import PROGRAMS, Board, clkdiv             # noqa: E402

PINS = dict(out_base=0, out_count=1, set_base=0, set_count=1)
FAST = (10, 0)


class Run:
    def __init__(self, div=FAST, program="nec_tx.haay"):
        self.board = Board(program, clkdiv(*div), dict(PINS))
        self.line = nec.NecLine(nec.tick_ns(*div))
        self.div = div
        self.board.devices.append(self)
        self.tx = []

    def clock(self, board):
        st = board.sm
        level = (st.pad_out & 1) if st.pad_oe & 1 else 0
        self.line.step(board.cycle * nec.CLK_NS, level)
        if self.tx and st.state.tx_level < 4:
            st.tx_push(self.tx.pop(0))

    def send(self, items):
        words = nec.build(items)
        self.tx = list(words)
        clocks = int((nec.duration_ticks(words) + 16) * (self.div[0] + self.div[1] / 256))
        for _ in range(clocks):
            self.board.step()
        return self.line.decode()


@pytest.mark.parametrize("addr, cmd", [(0x00, 0x45), (0xFF, 0x00), (0x5A, 0x3C), (0x81, 0x7E)])
def test_frame(addr, cmd):
    run = Run()
    assert run.send([("frame", addr, cmd)]) == [("frame", addr, cmd)]
    assert run.line.errors == [], run.line.errors


def test_frame_and_repeats():
    run = Run()
    got = run.send([("frame", 0x10, 0x20), ("repeat",), ("repeat",)])
    assert got == [("frame", 0x10, 0x20), ("repeat",), ("repeat",)]
    assert run.line.errors == [], run.line.errors


def test_real_carrier():
    """38 kHz carrier at 40 MHz: the model checks the carrier period to 1 %."""
    run = Run(div=nec.CLKDIV)
    assert run.send([("frame", 0x5A, 0x3C), ("repeat",)]) == [("frame", 0x5A, 0x3C), ("repeat",)]
    assert run.line.errors == [], run.line.errors


def test_program_fits():
    import asm
    assert len(asm.assemble_file(PROGRAMS / "nec_tx.haay").words) == 9


@pytest.mark.parametrize("mutate, why", [
    (lambda w: w[:3] + [w[3] + (40 << 16)] + w[4:], "one bit period too long"),
    (lambda w: [w[0] - 60] + w[1:], "leader mark too short"),
    (lambda w: w[:-1], "stop burst missing"),
])
def test_model_catches_word_errors(mutate, why):
    run = Run()
    run.tx = mutate(nec.build([("frame", 0x5A, 0x3C)]))
    for _ in range(int((nec.duration_ticks(run.tx) + 16) * 10)):
        run.board.step()
    run.line.decode()
    assert run.line.errors, why


@pytest.mark.parametrize("old, new", [
    ("        set pins, 0             ; carrier low", "        set pins, 0 [1]         ; carrier low"),
    ("        jmp x--, space          ; s + 1 ticks", "        jmp x--, space [1]      ; s + 1 ticks"),
])
def test_model_catches_program_errors(tmp_path, old, new):
    src = (PROGRAMS / "nec_tx.haay").read_text()
    assert src.count(old) == 1, "mutation did not apply"
    bad = tmp_path / "nec_bad.haay"
    bad.write_text(src.replace(old, new))
    run = Run(program=str(bad))
    run.send([("frame", 0x5A, 0x3C)])
    assert run.line.errors
