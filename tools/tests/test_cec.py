# SPDX-License-Identifier: Apache-2.0
"""
HDMI-CEC tests (pytest): python -m pytest tools/tests

  1. Model (test/common/models/cec.py): message decoding against a hand-made ideal initiator
     waveform, ACK (direct / broadcast), timing violations.
  2. Program (tools/programs/cec.haay) on the ISS. The program depends only on the tick
     (1 tick = 50 us). The tests use a 1 MHz clock and CLKDIV 50: the same tick as
     40 MHz and CLKDIV 2000, 40 times fewer clocks.
"""

import pathlib
import sys

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools"))
sys.path.insert(0, str(ROOT / "test" / "common"))
sys.path.insert(0, str(ROOT / "tools" / "tests"))

from models.cec import MS, CecFollower                     # noqa: E402
from test_iss_programs import Board                        # noqa: E402

STEP = 0.01 * MS                                           # ideal initiator: 10 us step


# ======================================================================
# 1. Model
# ======================================================================
class IdealInitiator:
    def __init__(self, devices, low1=0.6, low0=1.5, period=2.4, start_low=3.7,
                 start_period=4.5):
        self.devices, self.t = devices, 0.0
        self.low1, self.low0, self.period = low1, low0, period
        self.start_low, self.start_period = start_low, start_period
        self.pulls = [False] * len(devices)

    def _run(self, ms, low):
        samples = []
        for _ in range(round(ms * MS / STEP)):
            line = 0 if (low or any(self.pulls)) else 1
            self.pulls = [d.step(self.t, line) for d in self.devices]
            samples.append(line)
            self.t += STEP
        return samples

    def idle(self, ms=10):
        self._run(ms, False)

    def frame(self, blocks):
        """blocks: list of bytes (the first is the header). Returns the ACKs (sampled on the
        line)."""
        self._run(self.start_low, True)
        self._run(self.start_period - self.start_low, False)
        acks = []
        for i, byte in enumerate(blocks):
            bits = [(byte >> (7 - k)) & 1 for k in range(8)] + [int(i == len(blocks) - 1), 1]
            for k, b in enumerate(bits):
                low = self.low1 if b else self.low0
                s = self._run(low, True) + self._run(self.period - low, False)
                if k == 9:
                    acks.append(s[round(1.05 * MS / STEP)])
        self.idle()
        return acks


def test_model_directed_frame_acked():
    tv = CecFollower(address=0)
    acks = IdealInitiator([tv]).frame([0x40, 0x04])            # 4 -> 0: Image View On
    assert acks == [0, 0]
    assert len(tv.frames) == 1
    f = tv.frames[0]
    assert (f.initiator, f.destination, f.data, f.acks) == (4, 0, [0x04], [0, 0])
    assert tv.errors == []


def test_model_other_address_not_acked():
    tv = CecFollower(address=0)
    acks = IdealInitiator([tv]).frame([0x45, 0x8F])            # 4 -> 5
    assert acks == [1, 1]
    assert tv.frames[0].destination == 5                         # listens but gives no ACK


def test_model_broadcast_not_pulled():
    """On broadcast the follower does not pull the line: the ACK bit stays 1 (accepted)."""
    tv = CecFollower(address=0)
    acks = IdealInitiator([tv]).frame([0x4F, 0x36])            # 4 -> 15: Standby
    assert acks == [1, 1] and tv.frames[0].data == [0x36]


def test_model_busy_follower_no_ack():
    tv = CecFollower(address=0, ack=False)
    assert IdealInitiator([tv]).frame([0x40]) == [1]


@pytest.mark.parametrize("kw,text", [
    (dict(low1=1.0), "neither a 1"),
    (dict(low0=1.1), "neither a 1"),
    (dict(period=2.9), "bit period"),
    (dict(start_period=5.0), "bit period"),
])
def test_model_reports_timing_errors(kw, text):
    tv = CecFollower(address=0)
    IdealInitiator([tv], **kw).frame([0x40, 0x04])
    assert any(text in e for _, e in tv.errors), tv.errors


# ======================================================================
# 2. Program, on the ISS
# ======================================================================
CEC = 10
CLK_NS = 1000.0                          # 1 MHz; CLKDIV 50 -> 50 us tick


class Bus:
    def __init__(self, devices):
        self.devices = devices
        self.pulls = [False] * len(devices)

    def clock(self, board):
        line = board.line(CEC)
        self.pulls = [d.step(board.cycle * CLK_NS, line) for d in self.devices]
        pl = board.pull_low & ~(1 << CEC)
        board.pull_low = pl | (int(any(self.pulls)) << CEC)


class Recorder:
    def __init__(self):
        self.samples = []

    def clock(self, board):
        self.samples.append(board.line(CEC))


def start_word():
    return 1 << 31


def block_word(byte, eom):
    bits = (byte << 2) | (int(eom) << 1) | 1                   # ACK: the initiator sends 1
    return (~bits & 0x3FF) << 21


def send(devices, blocks):
    """Sends a message; returns the RX word of each block (10 sampled bits)."""
    b = Board("cec.haay", 50 << 16,
              dict(out_base=CEC, out_count=1, set_base=CEC, set_count=1, out_shiftdir=1,
                   in_base=CEC, in_shiftdir=1))
    rec = Recorder()
    b.devices += [Bus(devices), rec]
    words = [start_word()] + [block_word(x, i == len(blocks) - 1) for i, x in enumerate(blocks)]
    rx = []
    for _ in range(round(5 * MS / CLK_NS) + len(blocks) * round(25 * MS / CLK_NS)):
        if words and b.sm.state.tx_level < 4:
            b.sm.tx_push(words.pop(0))
        b.step()
        w = b.sm.rx_pop()
        if w is not None:
            rx.append(w)
        if len(rx) == len(blocks):
            break
    for _ in range(5000):
        b.step()
    return rx, rec.samples


def test_program_directed_frame():
    """4 -> 0 Image View On: the TV ACKs both blocks, the message is received correctly."""
    tv = CecFollower(address=0)
    rx, _ = send([tv], [0x40, 0x04])
    assert [w & 1 for w in rx] == [0, 0]                       # ACK
    assert [(w >> 2) & 0xFF for w in rx] == [0x40, 0x04]       # read on the line = sent
    assert [(w >> 1) & 1 for w in rx] == [0, 1]                # EOM
    f = tv.frames[0]
    assert (f.initiator, f.destination, f.data) == (4, 0, [0x04])
    assert tv.errors == []


def test_program_polling_absent_device():
    """Polling (header only) to an empty address: no ACK."""
    tv = CecFollower(address=0)
    rx, _ = send([tv], [0x45])
    assert [w & 1 for w in rx] == [1]


def test_program_broadcast_two_followers():
    tv, amp = CecFollower(address=0), CecFollower(address=5)
    rx, _ = send([tv, amp], [0x4F, 0x36])
    assert [w & 1 for w in rx] == [1, 1]
    assert tv.frames[0].data == amp.frames[0].data == [0x36]
    assert tv.errors == amp.errors == []


def test_program_exact_timing():
    """cec.haay: start 3.7 ms low / 4.5 ms; every bit 2.4 ms (at the block boundary too),
    1 bit 0.6 ms, 0 bit 1.5 ms low."""
    _, line = send([], [0x40, 0x04, 0xA5])
    falls = [i for i in range(1, len(line)) if line[i - 1] and not line[i]]
    rises = [i for i in range(1, len(line)) if not line[i - 1] and line[i]]
    lows = [(r - f) * CLK_NS / MS for f, r in zip(falls, rises)]
    periods = [(b - a) * CLK_NS / MS for a, b in zip(falls, falls[1:])]
    assert lows[0] == 3.7 and periods[0] == 4.5
    assert set(lows[1:]) == {0.6, 1.5}
    assert set(periods[1:]) == {2.4}
    assert len(falls) == 1 + 30


class Contender:
    """Like a second initiator starting at the same time: holds the line low for 1.5 ms
    at the header's bit-th bit (sends 0)."""

    def __init__(self, bit):
        self.bit, self.n, self.until, self.prev = bit, -1, None, 1

    def step(self, t, line):
        if self.prev and not line:
            self.n += 1                               # 0: start bit, 1..: data bits
            if self.n == self.bit + 1:
                self.until = t + 1.5 * 1_000_000
        self.prev = line
        return self.until is not None and t < self.until


def test_program_arbitration_visible_to_host():
    """If another initiator sends 0 on a bit where we send 1 the sampled header is different:
    the host learns from the RX word that it lost arbitration."""
    rx, _ = send([Contender(bit=3)], [0x45])                  # header 0100 0101, bit 3 = 0
    assert (rx[0] >> 2) & 0xFF == 0x45                         # bit 3 is already 0: no difference
    rx, _ = send([Contender(bit=1)], [0x45])                  # bit 1 = 1, the rival makes it 0
    assert (rx[0] >> 2) & 0xFF == 0x05                         # 0100 0101 -> 0000 0101
