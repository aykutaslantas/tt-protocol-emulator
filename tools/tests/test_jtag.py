# SPDX-License-Identifier: Apache-2.0
"""
jtag.haay, on the ISS (with chip-level delays), against the JTAG TAP model.

TAP model and host helpers: test/common/models/jtag.py (16-state TAP, IDCODE,
BYPASS, USER register; TMS/TDI setup and hold and the TCK high/low times are checked).
The model writes everything that breaks the rules to errors; the tests require errors == [].
"""

import pathlib
import sys

import pytest

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(ROOT / "test" / "common"))

from models.jtag import (IDCODE, USER, JtagChain, JtagSeq, JtagTap,   # noqa: E402
                         bits_value, pack_words, tdo_bits)
from test_iss_programs import Board, RxDrain, TxFeeder, clkdiv      # noqa: E402

TDI, TMS, TCK = 0, 1, 2          # uo_out[0..2]
TDO = 8                          # uio[0] (in the system test the SPI host model drives ui_in)
NS_PER_CLOCK = 25
PINS = dict(out_base=TDI, out_count=2, set_base=TCK, set_count=1, in_base=TDO)
INIT = 0b11                      # TDI and TMS outputs
ID0, ID1 = 0x1BEEF0DD, 0x0A5C3001


class JtagPads:
    """The target attached to the board (a single TAP or a chain): gives the chip pins to it with ns
    timing, writes TDO to the uio line (pull if 0, pull-up if 1). Records the TCK edges (clock)."""

    def __init__(self, target):
        self.target = target
        self.edges = []
        self._tck = 0

    @staticmethod
    def out(board, pin):
        """uo_out pin: if the SM does not drive (pindir 0) the chip output is 0 (project.v)."""
        st = board.sm
        return (st.pad_out >> pin) & 1 if (st.pad_oe >> pin) & 1 else 0

    def clock(self, board):
        tck = self.out(board, TCK)
        if tck != self._tck:
            self.edges.append((board.cycle, tck))
            self._tck = tck
        tdo = self.target.step(board.cycle * NS_PER_CLOCK, tck, self.out(board, TMS),
                               self.out(board, TDI))
        board.pull_low = (board.pull_low & ~(1 << TDO)) | ((1 - tdo) << TDO)


def run(target, seq, div=1, pad_tms=0):
    """Pack seq into host words, send with the init word; read one RX word per word.
    Returns: (TDO bits per cycle, pads)."""
    words = pack_words(seq.cycles, pad_tms)
    b = Board("jtag.haay", clkdiv(div), dict(PINS))
    pads, drain = JtagPads(target), RxDrain()
    b.devices += [TxFeeder([INIT] + words), pads, drain]
    b.run_until(lambda: len(drain.words) == len(words), limit=200_000 * div)
    return tdo_bits(drain.words), pads


# ----------------------------------------------------------------------
@pytest.mark.parametrize("div", [1, 2, 8])
def test_idcode_after_reset(div):
    """After reset the instruction is IDCODE: 32-bit DR is read."""
    tap = JtagTap(ID0)
    seq = JtagSeq().reset()
    idx = seq.shift_dr(0, 32)
    tdo, _ = run(tap, seq, div)
    assert bits_value(tdo, idx) == ID0
    assert tap.errors == []
    assert tap.state == "RTI"


def test_ir_capture_and_instructions():
    """Shift-IR gives out the Capture-IR value (..01); IDCODE is selected again and read,
    when BYPASS is selected DR is 1 bit and 0 in Capture-DR."""
    tap = JtagTap(ID0, ir_len=4)
    seq = JtagSeq().reset()
    cap = seq.shift_ir(IDCODE, 4)
    idc = seq.shift_dr(0, 32)
    seq.shift_ir(tap.bypass(), 4)
    byp = seq.shift_dr(0b1011, 4)                  # BYPASS: 1 bit delay, first bit 0
    tdo, _ = run(tap, seq)
    assert bits_value(tdo, cap) & 0b11 == 0b01
    assert bits_value(tdo, idc) == ID0
    assert bits_value(tdo, byp) == (0b1011 << 1) & 0xF
    assert tap.ir == tap.bypass()
    assert tap.errors == []


@pytest.mark.parametrize("div", [1, 8])
def test_user_register_write_read(div):
    """Write the USER register (Update-DR), then read: the written value comes back; the new value
    written during the read is also taken with Update-DR."""
    tap = JtagTap(ID0, user_len=8)
    seq = JtagSeq().reset()
    seq.shift_ir(USER, 4)
    seq.shift_dr(0xA5, 8)
    rd = seq.shift_dr(0x3C, 8)
    seq.idle(3)
    tdo, _ = run(tap, seq, div)
    assert bits_value(tdo, rd) == 0xA5
    assert tap.user == 0x3C
    assert [v for ir, v in tap.updates if ir == USER] == [0xA5, 0x3C]
    assert tap.errors == []


def test_chain_of_two():
    """Two TAPs in a chain (IR 4 and 5 bits): after reset the 64-bit DR gives the two IDCODEs
    (the one closer to TDO first). Then the first TAP BYPASS, the second USER: the second's USER
    register is written and read; the DR path is 1 + 8 bits."""
    t0, t1 = JtagTap(ID0, ir_len=4), JtagTap(ID1, ir_len=5, user_len=8)
    chain = JtagChain([t0, t1])                     # TDI -> t0 -> t1 -> TDO
    seq = JtagSeq().reset()
    ids = seq.shift_dr(0, 64)
    # In the chain the bits that enter first go to the TAP closer to TDO (t1): [4:0] t1, [8:5] t0
    seq.shift_ir((t0.bypass() << 5) | USER, 9)
    seq.shift_dr(0x5A, 9)                            # [7:0] t1 USER, [8] t0 bypass
    rd = seq.shift_dr(0, 9)
    tdo, _ = run(chain, seq)
    v = bits_value(tdo, ids)
    assert (v & 0xFFFFFFFF, v >> 32) == (ID1, ID0)
    assert t0.ir == t0.bypass() and t1.ir == USER
    assert t1.user == 0
    assert (bits_value(tdo, rd) & 0xFF) == 0x5A      # t1 (closer to TDO) first: 8 bits
    assert chain.errors == []


def test_long_sequence_reads_while_sending():
    """A sequence longer than one TX FIFO (20+ words): push blocking, the SM does not stop as long
    as the host keeps reading RX; the IDCODEs are correct."""
    tap = JtagTap(ID0)
    seq = JtagSeq().reset()
    reads = [seq.shift_dr(0, 32) for _ in range(10)]
    tdo, _ = run(tap, seq)
    assert len(seq.cycles) > 16 * 8
    assert [bits_value(tdo, r) for r in reads] == [ID0] * 10
    assert tap.errors == []


def test_padding_in_test_logic_reset():
    """The last word is filled with TMS = 1: the TAP stays in Test-Logic-Reset."""
    tap = JtagTap(ID0)
    seq = JtagSeq().reset()
    seq.shift_ir(USER, 4)
    for _ in range(5):
        seq._clock(1)
    tdo, _ = run(tap, seq, pad_tms=1)
    assert tap.state == "TLR" and tap.ir == IDCODE
    assert tap.errors == []


def test_tck_timing_at_clkdiv_1():
    """CLKDIV 1: TCK period 6 clocks (6.67 MHz) within a word, 2 clocks high, 4 clocks low.
    Between words the low time grows by 3 clocks (push, pull, set x)."""
    tap = JtagTap(ID0)
    seq = JtagSeq().reset()
    seq.shift_dr(0, 32)
    _, pads = run(tap, seq)
    rises = [c for c, v in pads.edges if v == 1]
    highs = [f - r for (r, v), (f, _) in zip(pads.edges, pads.edges[1:]) if v == 1]
    periods = [b - a for a, b in zip(rises, rises[1:])]
    assert set(highs) == {2}
    assert set(periods) == {6, 9}
    assert periods.count(9) == len(rises) // 16 - (len(rises) % 16 == 0)


def test_setup_and_hold_at_clkdiv_1():
    """TMS/TDI change 2 clocks (50 ns) before the rising edge at the pad and stay stable for 4
    clocks (100 ns): the model's setup/hold check is clean at exactly these values, gives an error
    with one clock more (the measurement itself is tested too)."""
    def errors(**kw):
        tap = JtagTap(ID0, **kw)
        seq = JtagSeq().reset()
        seq.shift_ir(USER, 4)
        seq.shift_dr(0xA5, 8)
        run(tap, seq)
        return tap.errors

    assert errors(t_setup=50, t_hold=100) == []
    assert any("setup" in e for _, e in errors(t_setup=75))
    assert any("hold" in e for _, e in errors(t_hold=125))


# TDO output delay tolerance: (CLKDIV, largest working t_v ns, non-working t_v ns)
TDO_DELAY = [(1, 25, 50), (2, 150, 175), (8, 900, 925)]


@pytest.mark.parametrize("div,ok,bad", TDO_DELAY)
def test_tdo_output_delay_tolerance(div, ok, bad):
    """The target changes TDO (at the pad) t_v after the falling edge. The output register and the
    input synchronizer take 3 clocks of this time. At the limit IDCODE is read correctly, one clock
    (25 ns) more it is not. The table in docs/protocols.md is these values."""
    for t_v, good in ((ok, True), (bad, False)):
        tap = JtagTap(ID0, t_v=t_v)
        seq = JtagSeq().reset()
        idx = seq.shift_dr(0, 32)
        tdo, _ = run(tap, seq, div)
        assert (bits_value(tdo, idx) == ID0) == good, (div, t_v)


def test_program_size():
    import asm
    p = asm.assemble_file(HERE.parent / "programs" / "jtag.haay")
    assert len(p.words) == 12
