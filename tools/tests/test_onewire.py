# SPDX-License-Identifier: Apache-2.0
"""
1-Wire tests (pytest): python -m pytest tools/tests

  1. Model (test/common/models/onewire.py): CRC8, ROM, and presence, commands and timing
     violations against a hand-made ideal master waveform.
  2. Program (tools/programs/onewire.haay) on the ISS, at chip level (40 MHz, CLKDIV 40):
     presence, READ ROM, scratchpad write/read (with CRC8), no presence when there is no device,
     master timing, the worst-case device (holds the 0 bit 15 us) and the sampling margin.
"""

import pathlib
import sys

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools"))
sys.path.insert(0, str(ROOT / "test" / "common"))
sys.path.insert(0, str(ROOT / "tools" / "tests"))

from models.onewire import READ0_LOW_MIN, US, OneWireTarget, crc8  # noqa: E402
from test_iss_programs import Board                         # noqa: E402

ROM = OneWireTarget.make_rom(0x2D, 0x0123456789AB)


# ======================================================================
# 1. Model
# ======================================================================
def test_crc8_known_value():
    """1-Wire CRC8 (CRC-8/MAXIM): the standard check value "123456789" -> 0xA1; the 8th byte of a
    known ROM is the CRC of the first 7; the CRC of data with its CRC appended is 0."""
    assert crc8(b"123456789") == 0xA1
    assert crc8(bytes([0x02, 0x1C, 0xB8, 0x01, 0x00, 0x00, 0x00])) == 0xA2
    assert crc8(ROM) == 0
    assert crc8(b"") == 0


def test_bad_rom_rejected():
    with pytest.raises(ValueError):
        OneWireTarget(ROM[:7] + bytes([ROM[7] ^ 1]))


class IdealMaster:
    """An ideal master with 1 us steps to test the model (independent of the program)."""

    def __init__(self, dev, low_1=6, low_0=65, slot=69, reset_low=500):
        self.dev, self.t = dev, 0.0
        self.low_1, self.low_0, self.slot, self.reset_low = low_1, low_0, slot, reset_low
        self.pull = False

    def _run(self, us, master_low):
        """Every us: does the master or the device (the decision of the previous step) pull the
        line."""
        samples = []
        for _ in range(us):
            line = 0 if (master_low or self.pull) else 1
            self.pull = self.dev.step(self.t, line)
            samples.append(line)
            self.t += US
        return samples

    def reset(self):
        self._run(self.reset_low, True)
        s = self._run(480, False)
        return not all(s[60:80])                     # around 70 us low: presence

    def touch(self, byte):
        out = 0
        for i in range(8):
            bit = (byte >> i) & 1
            low = self.low_1 if bit else self.low_0
            s = self._run(low, True) + self._run(self.slot - low, False)
            out |= s[15] << i
        return out


def test_model_presence_and_read_rom():
    dev = OneWireTarget(ROM)
    m = IdealMaster(dev)
    assert m.reset()
    m.touch(0x33)
    assert bytes(m.touch(0xFF) for _ in range(8)) == ROM
    assert dev.errors == []


def test_model_scratchpad_roundtrip():
    dev = OneWireTarget(ROM)
    m = IdealMaster(dev)
    m.reset(); m.touch(0xCC); m.touch(0x4E)
    for b in b"\x11\x22\x33":
        m.touch(b)
    m.reset(); m.touch(0xCC); m.touch(0xBE)
    data = bytes(m.touch(0xFF) for _ in range(9))
    assert data[:3] == b"\x11\x22\x33" and crc8(data) == 0
    assert dev.errors == []


@pytest.mark.parametrize("kw,text", [
    (dict(low_1=20), "neither a 1"),           # 1 bit 20 us: above the 15 us limit
    (dict(low_0=40), "neither a 1"),           # 0 bit 40 us: below the 60 us limit
    (dict(slot=55, low_0=50), "slot too short"),
])
def test_model_reports_master_timing_errors(kw, text):
    dev = OneWireTarget(ROM)
    m = IdealMaster(dev, **kw)
    m.reset()
    m.touch(0xCC)
    assert any(text in e for _, e in dev.errors), dev.errors


def test_model_short_reset_no_presence():
    dev = OneWireTarget(ROM)
    m = IdealMaster(dev, reset_low=400)
    assert not m.reset()


# ======================================================================
# 2. Program, on the ISS
# ======================================================================
DQ = 10
MHZ = 40                                     # chip clock: CLKDIV 40 -> 1 tick = 1 us


class Bus:
    """Attaches the device to the Board: gives the line level every clock, applies its pull."""

    def __init__(self, dev):
        self.dev = dev
        self.low_runs = []           # low times shared by the master and the device (clocks)
        self._run = 0

    def clock(self, board):
        if self.dev is None:
            return
        t = board.cycle * 1000 / MHZ
        pull = self.dev.step(t, board.line(DQ))
        board.pull_low = (board.pull_low & ~(1 << DQ)) | (int(pull) << DQ)


class Host:
    """Sends one word per command, waits for its reply (the program does push block)."""

    def __init__(self, board):
        self.b = board

    def _cmd(self, word):
        self.b.sm.tx_push(word)
        for _ in range(MHZ * 2000):
            self.b.step()
            w = self.b.sm.rx_pop()
            if w is not None:
                self.b.step()
                return w
        raise AssertionError("no response")

    def reset(self):
        return (self._cmd(1) >> 31) == 0              # 0 = presence

    def touch(self, byte):
        return self._cmd((~byte & 0xFF) << 1) >> 24

    def write(self, data):
        for b in data:
            self.touch(b)

    def read(self, n):
        return bytes(self.touch(0xFF) for _ in range(n))


def run(dev, program="onewire.haay"):
    b = Board(program, MHZ << 16,
              dict(out_base=DQ, out_count=1, set_base=DQ, set_count=1, in_base=DQ))
    b.devices.append(Bus(dev))
    return Host(b), b


def test_program_read_rom():
    dev = OneWireTarget(ROM)
    host, _ = run(dev)
    assert host.reset()
    host.write([0x33])
    rom = host.read(8)
    assert rom == ROM and crc8(rom) == 0
    assert dev.errors == []


def test_program_scratchpad_with_crc():
    dev = OneWireTarget(ROM)
    host, _ = run(dev)
    assert host.reset()
    host.write([0xCC, 0x4E, 0xDE, 0xAD, 0xBE, 0xEF])
    assert host.reset()
    host.write([0xCC, 0xBE])
    data = host.read(9)
    assert data[:4] == b"\xDE\xAD\xBE\xEF" and crc8(data) == 0
    assert dev.errors == []
    assert dev.log.count(("reset",)) == 2


def test_program_no_device_no_presence():
    host, _ = run(None)
    assert not host.reset()


def test_program_write_echoes_line():
    """In write slots the sampling reads the line itself: the written byte comes back."""
    dev = OneWireTarget(ROM)
    host, _ = run(dev)
    host.reset()
    assert host.touch(0xCC) == 0xCC


def test_program_slot_timing():
    """onewire.haay: 1 bit 6 us, 0 bit 65 us low; slot 69 us; reset low 498 us. All leave a margin
    to the limits of the standard (an exactly 60 us 0 bit would be violated by the smallest drift in
    the clock)."""
    host, b = run(None)
    rec = []
    b.devices.append(type("R", (), {"clock": lambda self, bd: rec.append(bd.line(DQ))})())
    host.reset()
    host.touch(0b01010011)
    falls = [i for i in range(1, len(rec)) if rec[i - 1] and not rec[i]]
    rises = [i for i in range(1, len(rec)) if not rec[i - 1] and rec[i]]
    lows = [(r - f) / MHZ for f, r in zip(falls, rises)]
    assert lows[0] == 498
    assert lows[1:] == [6, 6, 65, 65, 6, 65, 6, 65]
    slots = [(b2 - a) / MHZ for a, b2 in zip(falls[1:], falls[2:])]
    assert set(slots) == {69}


def test_model_read0_low_option():
    """Model: read0_low cannot be shorter than 15 us (standard: the device holds 0 at least 15
    us)."""
    with pytest.raises(ValueError):
        OneWireTarget(ROM, read0_low=READ0_LOW_MIN - 1)
    assert OneWireTarget(ROM, read0_low=READ0_LOW_MIN).read0_low == 15 * US


def test_program_worst_case_device():
    """A device that holds the 0 bit only 15 us: READ ROM and scratchpad (CRC8) are read
    correctly."""
    dev = OneWireTarget(ROM, read0_low=READ0_LOW_MIN)
    host, _ = run(dev)
    assert host.reset()
    host.write([0x33])
    assert host.read(8) == ROM
    assert host.reset()
    host.write([0xCC, 0x4E, 0x00, 0x81, 0x7E, 0xFF])
    assert host.reset()
    host.write([0xCC, 0xBE])
    data = host.read(9)
    assert data[:4] == b"\x00\x81\x7E\xFF" and crc8(data) == 0
    assert dev.errors == []


def reads_rom_byte(hold_ns):
    """Does the program read the first byte of the ROM (0x2D) correctly while the device holds 0
    bits hold_ns."""
    dev = OneWireTarget(ROM)
    dev.read0_low = hold_ns              # below 15 us: only to measure the margin
    host, _ = run(dev)
    host.reset()
    host.write([0x33])
    return host.read(1) == ROM[:1]


def test_program_sampling_margin():
    """onewire.haay must sample the line at 13 us: with the pin delays (output 1, input 2 clocks)
    the shortest hold that can be read is 12.925 us. Margin to the worst-case device (15 us) 2
    us."""
    assert reads_rom_byte(12_925)
    assert not reads_rom_byte(12_900)
