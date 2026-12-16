# SPDX-License-Identifier: Apache-2.0
"""
swd.haay, ISS uzerinde (cip seviyesi gecikmelerle), SWD target modeline karsi.

Target modeli ve host yardimcilari: test/common/models/swd.py. Model kurallara uymayan her
seyi errors'a yazar (contention, setup/hold, SWCLK sureleri, request ve parity).
"""

import pathlib
import sys

import pytest

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(ROOT / "test" / "common"))

from models import swd                                            # noqa: E402
from test_iss_programs import Board, clkdiv                       # noqa: E402

SWCLK, SWDIO = 0, 8              # uo_out[0], uio[0] (pull-up)
NS_PER_CLOCK = 25
PINS = dict(out_base=SWDIO, out_count=1, set_base=SWCLK, set_count=1, in_base=SWDIO)
DPIDR = 0x2BA01477


class Host:
    """Host: komut word'lerini TX FIFO'ya verir, her word icin bir RX word okur. Target
    pad'lere baglidir."""

    def __init__(self, target, div=1):
        self.target = target
        self.board = Board("swd.haay", clkdiv(div), dict(PINS))
        self.board.devices.append(self)
        self.limit = 2000 * div
        self.tx, self.rx = [], []
        self.edges = []
        self._clk = 0

    def clock(self, board):
        st = board.sm
        clk = (st.pad_out >> SWCLK) & (st.pad_oe >> SWCLK) & 1
        if clk != self._clk:
            self.edges.append((board.cycle, clk))
            self._clk = clk
        host = (st.pad_out >> SWDIO) & 1 if (st.pad_oe >> SWDIO) & 1 else None
        t = self.target.step(board.cycle * NS_PER_CLOCK, clk, host)
        board.pull_low = (1 << SWDIO) if t == 0 else 0
        if self.tx and st.state.tx_level < 4:
            st.tx_push(self.tx.pop(0))
        word = st.rx_pop()
        if word is not None:
            self.rx.append(word)

    def send(self, words):
        """Komutlari kostur; her komutun RX word'unu dondurur."""
        self.tx += words
        n = len(self.rx) + len(words)
        self.board.run_until(lambda: len(self.rx) == n, limit=self.limit * len(words))
        return self.rx[-len(words):]

    # --- islemler ---
    def connect(self, words=None):
        self.send(words or swd.line_reset())
        return self.read(0, swd.DP_IDCODE)

    def header(self, apndp, rnw, addr):
        return swd.sample(self.send(swd.header(apndp, rnw, addr))[2], 3)

    def read(self, apndp, addr):
        """(ack, deger ya da None). Veri fazi sadece ACK OK ise."""
        ack = self.header(apndp, 1, addr)
        if ack != swd.ACK_OK:
            self.send([swd.release(1)])                     # turnaround
            return ack, None
        rx = self.send(swd.read_data())
        value = rx[0]
        assert swd.sample(rx[1], 1) == swd.parity(value), "read parity"
        return ack, value

    def write(self, apndp, addr, value):
        ack = self.header(apndp, 0, addr)
        if ack != swd.ACK_OK:
            self.send([swd.release(1)])
            return ack
        self.send(swd.write_data(value))
        return ack


# ----------------------------------------------------------------------
@pytest.mark.parametrize("div", [1, 2, 8])
def test_dpidr_after_line_reset(div):
    target = swd.SwdTarget(DPIDR)
    host = Host(target, div)
    assert host.connect() == (swd.ACK_OK, DPIDR)
    assert target.errors == []


def test_jtag_to_swd_switch():
    """JTAG modundaki target secme dizisinden once cevap vermez (pull-up: ACK 111)."""
    target = swd.SwdTarget(DPIDR, require_switch=True)
    host = Host(target)
    assert host.connect() == (0b111, None)
    assert host.connect(swd.switch_to_swd()) == (swd.ACK_OK, DPIDR)
    assert target.errors == []


@pytest.mark.parametrize("value", [0x50000000, 0xFFFFFFFF, 0x80000001, 0])
def test_dp_write_read(value):
    target = swd.SwdTarget(DPIDR)
    host = Host(target)
    host.connect()
    assert host.write(0, swd.DP_CTRL_STAT, value) == swd.ACK_OK
    assert host.read(0, swd.DP_CTRL_STAT) == (swd.ACK_OK, value)
    assert target.ctrl_stat == value
    assert target.errors == []


def test_ap_access_is_posted():
    """AP okumasi bir onceki degeri dondurur; sonuncusu RDBUFF'ta."""
    target = swd.SwdTarget(DPIDR)
    host = Host(target)
    host.connect()
    host.write(1, 0x4, 0x20000000)
    host.write(1, 0xC, 0xDEADBEEF)
    host.read(1, 0x4)
    assert host.read(1, 0xC) == (swd.ACK_OK, 0x20000000)
    assert host.read(0, swd.DP_RDBUFF) == (swd.ACK_OK, 0xDEADBEEF)
    assert target.errors == []


def test_wait_then_retry():
    target = swd.SwdTarget(DPIDR, waits=2)
    host = Host(target)
    host.connect()
    assert host.write(1, 0x4, 0x1234) == swd.ACK_WAIT
    assert host.write(1, 0x4, 0x1234) == swd.ACK_WAIT
    assert host.write(1, 0x4, 0x1234) == swd.ACK_OK
    assert target.ap == {0x4: 0x1234}
    assert target.errors == []


def test_fault_until_abort():
    target = swd.SwdTarget(DPIDR)
    host = Host(target)
    host.connect()
    target.fault = True
    assert host.read(1, 0x0) == (swd.ACK_FAULT, None)
    assert host.write(0, swd.DP_ABORT, 0x1E) == swd.ACK_OK
    assert host.read(1, 0x0)[0] == swd.ACK_OK
    assert target.errors == []


def test_clock_timing():
    """CLKDIV 1: komut icinde SWCLK periyodu 8 clock (5 MHz), yuksek 3 clock."""
    target = swd.SwdTarget(DPIDR, t_setup=75, t_hold=75, t_high=75, t_low=125)
    host = Host(target)
    assert host.connect() == (swd.ACK_OK, DPIDR)
    rises = [c for c, v in host.edges if v]
    highs = {f - r for (r, v), (f, _) in zip(host.edges, host.edges[1:]) if v}
    assert highs == {3}
    assert min(b - a for a, b in zip(rises, rises[1:])) == 8
    assert target.errors == []


@pytest.mark.parametrize("div, t_v", [(1, 75.0), (2, 250.0), (8, 1300.0)])
def test_target_output_delay_tolerance(div, t_v):
    """Target SWDIO'yu yukselen kenardan en gec t_v sonra surerse okuma dogrudur; bir clock
    fazlasinda degildir (sinirin kendisi olculuyor)."""
    for delay, good in ((t_v, True), (t_v + NS_PER_CLOCK, False)):
        host = Host(swd.SwdTarget(DPIDR, t_v=delay), div)
        host.send(swd.line_reset())
        assert (host.header(0, 1, swd.DP_IDCODE) == swd.ACK_OK
                and host.send(swd.read_data())[0] == DPIDR) is good, delay


def test_no_sample_lost_when_host_reads_late():
    """Host cevaplari okumadan 8 komut gonderir: RX FIFO dolunca SM bekler (push block),
    hicbir ornek kaybolmaz."""
    board = Board("swd.haay", clkdiv(1), dict(PINS))
    words = [swd.release(n) for n in range(1, 9)]   # her komutun cevabi farkli
    rx = []
    for cycle in range(3000):
        if words and board.sm.state.tx_level < 4:
            board.sm.tx_push(words.pop(0))
        board.step()
        if cycle >= 1500:
            w = board.sm.rx_pop()
            if w is not None:
                rx.append(swd.sample(w, len(rx) + 1))
    assert rx == [(1 << n) - 1 for n in range(1, 9)]     # pull-up: hep 1


def test_model_reports_bad_parity_and_contention():
    """Model gercekten hata yaziyor: yanlis yazma parity'si ve target surerken host'un da
    surmesi."""
    target = swd.SwdTarget(DPIDR)
    host = Host(target)
    host.connect()
    assert host.header(0, 0, swd.DP_SELECT) == swd.ACK_OK
    words = swd.write_data(1)
    words[2] ^= 1 << (6 + 16)                   # parity biti
    host.send(words)
    assert any("parity" in text for _, text in target.errors), target.errors

    target = swd.SwdTarget(DPIDR)
    host = Host(target)
    host.connect()
    host.header(0, 1, swd.DP_IDCODE)
    host.send([swd.drive(0, 4)])                # veri fazinda host da suruyor
    assert any("same time" in text for _, text in target.errors), target.errors
