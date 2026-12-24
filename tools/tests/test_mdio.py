# SPDX-License-Identifier: Apache-2.0
"""MDIO clause 22 with swd.haay (unchanged), on the ISS, against the PHY model.

The model reports MDC widths, setup and hold, contention, undriven bits and frame errors; its
output is valid 300 ns after the rising edge, the latest IEEE 802.3 allows.
"""

import pathlib
import sys

import pytest

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parents[1] / "test" / "common"))

from models import mdio                                           # noqa: E402
from test_iss_programs import PROGRAMS, Board, clkdiv             # noqa: E402

MDC, MDIO = 0, 8                 # uo_out[0], uio[0] (pull-up)
NS_PER_CLOCK = 25
PINS = dict(out_base=MDIO, out_count=1, set_base=MDC, set_count=1, in_base=MDIO)
PHY = 1
IDS = {2: 0x001C, 3: 0xC915}


class Host:
    def __init__(self, phy, div=mdio.CLKDIV, program="swd.haay"):
        self.phy, self.div = phy, div
        self.board = Board(program, clkdiv(div), dict(PINS))
        self.board.devices.append(self)
        self.tx, self.rx, self.rises, self._mdc = [], [], [], 0

    def clock(self, board):
        st = board.sm
        mdc = (st.pad_out >> MDC) & (st.pad_oe >> MDC) & 1
        if mdc and not self._mdc:
            self.rises.append(board.cycle)
        self._mdc = mdc
        host = (st.pad_out >> MDIO) & 1 if (st.pad_oe >> MDIO) & 1 else None
        out = self.phy.step(board.cycle * NS_PER_CLOCK, mdc, host)
        board.pull_low = (1 << MDIO) if out == 0 else 0
        if self.tx and st.state.tx_level < 4:
            st.tx_push(self.tx.pop(0))
        word = st.rx_pop()
        if word is not None:
            self.rx.append(word)

    def send(self, words):
        self.tx += words
        n = len(self.rx) + len(words)
        self.board.run_until(lambda: len(self.rx) == n, limit=2000 * self.div * len(words))
        return self.rx[-len(words):]

    def write(self, phy, reg, value):
        self.send(mdio.write(phy, reg, value))

    def read(self, phy, reg):
        return mdio.read_value(self.send(mdio.read(phy, reg))[-1])


def test_read_phy_id():
    phy = mdio.MdioPhy(PHY, IDS)
    host = Host(phy)
    assert [host.read(PHY, 2), host.read(PHY, 3)] == [0x001C, 0xC915]
    assert phy.log == [("read", 2, 0x001C), ("read", 3, 0xC915)]
    assert phy.errors == [], phy.errors


@pytest.mark.parametrize("value", [0x01E1, 0x8000, 0x0001, 0xFFFF, 0x0000])
def test_write_then_read(value):
    phy = mdio.MdioPhy(PHY, {4: 0x5A5A})
    host = Host(phy)
    host.write(PHY, 4, value)
    assert phy.regs[4] == value
    assert host.read(PHY, 4) == value
    assert phy.errors == [], phy.errors


def test_no_phy_at_address():
    """The pull-up reads as 1 in the turnaround: the host sees that nobody answered."""
    phy = mdio.MdioPhy(PHY, IDS)
    host = Host(phy)
    assert host.read(PHY + 1, 2) is None
    host.write(PHY + 1, 2, 0x1234)
    assert phy.regs == IDS and phy.log == []
    assert host.read(PHY, 2) == 0x001C
    assert phy.errors == [], phy.errors


def test_mdc_rate_on_the_pin():
    """24 clocks between rising edges inside a command: 1.67 MHz (limit: 2.5 MHz)."""
    host = Host(mdio.MdioPhy(PHY, IDS))
    host.read(PHY, 2)
    assert min(b - a for a, b in zip(host.rises, host.rises[1:])) == 24


def test_clkdiv_2_is_too_fast():
    """At CLKDIV 2 the period is the allowed 400 ns, but MDC is high for only 150 ns."""
    phy = mdio.MdioPhy(PHY, IDS)
    Host(phy, div=2).read(PHY, 2)
    assert any("MDC high for 150 ns" in e for e in phy.errors), phy.errors


@pytest.mark.parametrize("words, text", [
    ([mdio.drive([1] * 11)] + mdio.read(PHY, 2)[1:], "preamble of 17 ones"),
    (mdio.read(PHY, 2)[:2] + [mdio.drive([1] * 18)], "station drives"),
    (mdio.write(PHY, 4, 0)[:2] + [mdio.drive([0, 1] + [0] * 16)], "turnaround of a write"),
])
def test_model_catches_word_errors(words, text):
    phy = mdio.MdioPhy(PHY, IDS)
    Host(phy).send(words)
    assert any(text in e for e in phy.errors), phy.errors


@pytest.mark.parametrize("old, new, text", [
    ("set pins, SWCLK_HIGH [2]", "set pins, SWCLK_HIGH", "MDC high for 75 ns"),
    ("        in pins, 1 ", "        out pins, 1 ", "preamble of 13 ones"),
])
def test_model_catches_program_errors(tmp_path, old, new, text):
    src = (PROGRAMS / "swd.haay").read_text()
    assert src.count(old) == 1, "mutation did not apply"
    bad = tmp_path / "mdio_bad.haay"
    bad.write_text(src.replace(old, new))
    phy = mdio.MdioPhy(PHY, IDS)
    Host(phy, program=str(bad)).read(PHY, 2)
    assert any(text in e for e in phy.errors), phy.errors
