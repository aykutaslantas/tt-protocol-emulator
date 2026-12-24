# SPDX-License-Identifier: Apache-2.0
"""
Tests of the example programs on the ISS (pytest): python -m pytest tools/tests

tools/programs/*.haay are compiled with the assembler and run on the ISS (chip level:
input_latency=2, output_latency=1). The other side (UART receiver/transmitter, SPI slave, I2C
target) is written here from the description at the top of each program; the RTL and protoemu.py are
not used.

Pin model (isa.md 8.1):
  0-3, 7  : the input pad is driven from outside (ext); 0-6 the output pad from the SM.
  8-15    : bidirectional; if the SM does not drive, the external pull-up makes the line 1, a device
            can pull it to 0 open-drain.
"""

import pathlib
import sys

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools"))

import asm                       # noqa: E402
from i2c_timing import I2cTiming  # noqa: E402
from iss import Sm               # noqa: E402

PROGRAMS = ROOT / "tools" / "programs"
UIO = 0xFF00


def pinctrl(out_base=0, out_count=0, set_base=0, set_count=0, out_shiftdir=0,
            start_addr=0, in_base=0, jmp_pin=0, in_shiftdir=0):
    return (out_base | (out_count << 4) | (set_base << 9) | (set_count << 13)
            | (out_shiftdir << 16) | (start_addr << 17) | (in_base << 23)
            | (jmp_pin << 27) | (in_shiftdir << 31))


def clkdiv(integer, frac=0):
    return (integer << 16) | (frac << 8)


class Board:
    """One SM + pads + the devices on the other side, clock by clock."""

    def __init__(self, program, clk, pinctrl_fields, start_label=None, ext=0, side_base=0,
                 release_on_disable=False):
        prog = asm.assemble_file(PROGRAMS / program)
        self.labels = prog.labels
        if start_label:
            pinctrl_fields["start_addr"] = prog.labels[start_label]
        self.sm = Sm(input_latency=2, output_latency=1)
        self.sm.imem_write(0, prog.words)
        self.sm.set_clkdiv(clk)
        self.sm.set_pinctrl(pinctrl(**pinctrl_fields))
        # .wrap_target / .wrap / .side_set (0 if none); side_base is the pin placement
        self.sm.set_execctrl(prog.execctrl_for(side_base, release_on_disable))
        self.ext = ext            # values driven from outside to the input pads (0-3, 7)
        self.pull_low = 0         # devices pulling the uio lines to 0
        self.devices = []
        self.cycle = 0
        # On the real chip the SM is enabled long after the host writes the configuration: by then
        # the input synchronizer has taken the real value of the line (isa.md 3.7).
        for _ in range(4):
            self.sm.step(self.inputs())
        self.sm.enable()

    def line(self, pin):
        """The value of a pin as seen from outside."""
        st = self.sm
        if pin >= 8:
            driven = (st.pad_oe >> pin) & 1
            value = (st.pad_out >> pin) & 1 if driven else 1     # pull-up
            return value & (0 if (self.pull_low >> pin) & 1 else 1)
        return (st.pad_out >> pin) & 1

    def inputs(self):
        uio = sum(self.line(p) << p for p in range(8, 16))
        return (self.ext & 0x8F) | uio

    def step(self):
        self.sm.step(self.inputs())
        self.cycle += 1
        for dev in self.devices:
            dev.clock(self)

    def run_until(self, done, limit=200_000):
        for _ in range(limit):
            self.step()
            if done():
                return
        raise AssertionError("timeout")


# ======================================================================
# UART TX (uart_tx.haay): 8N1, LSB first, 8 ticks per bit
# ======================================================================
class LineRecorder:
    def __init__(self, pin):
        self.pin, self.samples = pin, []

    def clock(self, board):
        self.samples.append(board.line(self.pin))


class TxFeeder:
    """Host: the words to the TX FIFO, one by one while the FIFO is not full."""

    def __init__(self, words):
        self.words = list(words)

    def clock(self, board):
        if self.words and board.sm.state.tx_level < 4:
            board.sm.tx_push(self.words.pop(0))


def uart_decode(samples, bit):
    """Ideal sampling: at (k + 1.5) bits after the falling edge; the stop bit must be 1."""
    out, t = [], 0
    while True:
        try:
            t = next(i for i in range(t, len(samples) - 1)
                     if samples[i] == 1 and samples[i + 1] == 0) + 1
        except StopIteration:
            return out
        if t + 10 * bit > len(samples):
            return out
        val = sum(samples[int(t + (k + 1.5) * bit)] << k for k in range(8))
        assert samples[int(t + 9.5 * bit)] == 1, "stop bit is 0"
        out.append(val)
        t = int(t + 9.5 * bit)


UART_TX_PROGRAMS = ["uart_tx.haay", "uart_tx_wrap.haay"]
UART_RX_PROGRAMS = ["uart_rx.haay", "uart_rx_wrap.haay"]


def run_uart_tx(data, clk, program="uart_tx.haay"):
    b = Board(program, clk, dict(out_base=2, out_count=1, set_base=2, set_count=1),
              start_label="entry")
    rec = LineRecorder(2)
    b.devices += [TxFeeder(data), rec]
    b.run_until(lambda: not b.devices[0].words and b.sm.state.tx_level == 0)
    for _ in range(int(12 * 8 * ((clk >> 16) + 1))):
        b.step()
    return rec.samples


@pytest.mark.parametrize("program", UART_TX_PROGRAMS)
def test_uart_tx_bytes(program):
    data = [0x48, 0x69, 0x00, 0xFF, 0x55, 0xA3]
    samples = run_uart_tx(data, clkdiv(1), program)
    assert uart_decode(samples, 8) == data


@pytest.mark.parametrize("program", UART_TX_PROGRAMS)
def test_uart_tx_exact_waveform(program):
    """uart_tx.haay: start 8 ticks, each data bit 8 ticks, stop at least 9 ticks; line 1 when
    idle."""
    samples = run_uart_tx([0x4B], clkdiv(1), program)
    idle = samples.index(1)                              # the program started driving the line
    assert not any(samples[:idle])                       # before: undriven uo_out pin is 0 (isa.md 8.1)
    t = samples.index(0, idle)
    assert all(samples[idle:t])                          # 1 when idle
    bits = [0] + [(0x4B >> k) & 1 for k in range(8)]
    expected = [b for b in bits for _ in range(8)]
    assert samples[t:t + 72] == expected
    assert all(samples[t + 72:])                         # stop and after it 1


def frame_starts(samples, bit):
    """The samples where start bits begin (same scan as uart_decode)."""
    out, t = [], 0
    while True:
        try:
            t = next(i for i in range(t, len(samples) - 1)
                     if samples[i] == 1 and samples[i + 1] == 0) + 1
        except StopIteration:
            return out
        out.append(t)
        t = int(t + 9.5 * bit)


def test_uart_tx_wrap_saves_one_tick_per_byte():
    """uart_tx_wrap.haay: no closing 'jmp loop' (isa.md 3.8). In back-to-back bytes the high
    level between two frames is stop + pull = 9 ticks instead of stop + jmp + pull = 10 ticks:
    frame period 81 instead of 82 ticks, same data."""
    data = [0x48, 0x69, 0x00]
    v1 = run_uart_tx(data, clkdiv(1), "uart_tx.haay")
    v2 = run_uart_tx(data, clkdiv(1), "uart_tx_wrap.haay")
    period = lambda s: {b - a for a, b in zip(frame_starts(s, 8), frame_starts(s, 8)[1:])}  # noqa: E731
    assert period(v1) == {82}
    assert period(v2) == {81}
    assert uart_decode(v2, 8) == data


def test_uart_tx_115200_fractional():
    """uart_tx.haay: 115200 baud @ 40 MHz -> CLKDIV 43 + 103/256 (8 ticks/bit)."""
    data = [0x55, 0xC3]
    samples = run_uart_tx(data, clkdiv(43, 103))
    assert uart_decode(samples, 40e6 / 115200) == data


# ======================================================================
# UART RX (uart_rx.haay): 8N1, 16 ticks/bit, byte = word >> 24
# ======================================================================
class UartSource:
    """Drives the bytes onto the line back to back with bit period `bit` clocks; `idle` clocks idle
    first."""

    def __init__(self, pin, frames, bit, idle=50, gap_bits=0):
        self.pin, self.wave = pin, []
        t = 0.0
        levels = [(1, idle)]
        for f in frames:
            bits = [0] + [(f["byte"] >> k) & 1 for k in range(8)] + [f.get("stop", 1)]
            levels += [(v, bit) for v in bits] + [(1, gap_bits * bit)]
        for v, dur in levels:
            n = round(t + dur) - round(t)
            self.wave += [v] * n
            t += dur
        self.wave += [1] * 400

    def clock(self, board):
        c = min(board.cycle, len(self.wave) - 1)
        board.ext = (board.ext & ~(1 << self.pin)) | (self.wave[c] << self.pin)


class RxDrain:
    def __init__(self):
        self.words = []

    def clock(self, board):
        w = board.sm.rx_pop()
        if w is not None:
            self.words.append(w)


def run_uart_rx(frames, bit, program="uart_rx.haay"):
    b = Board(program, clkdiv(1), dict(in_base=3, jmp_pin=3), ext=1 << 3)
    src, drain = UartSource(3, frames, bit), RxDrain()
    b.devices += [src, drain]
    for _ in range(len(src.wave)):
        b.step()
    return [w >> 24 for w in drain.words]


DATA = [0x00, 0xFF, 0x55, 0xAA, 0x4B, 0x80, 0x01, 0xC3]


@pytest.mark.parametrize("program", UART_RX_PROGRAMS)
@pytest.mark.parametrize("bit", [16, 16 * 0.955, 16 * 1.035])
def test_uart_rx_back_to_back(bit, program):
    """uart_rx.haay / isa.md 10: gapless back-to-back frames, nominal and -4.5% / +3.5%.
    uart_rx_wrap.haay with the same tolerance (isa.md 10.5: timing does not change)."""
    assert run_uart_rx([{"byte": d} for d in DATA], bit, program) == DATA


@pytest.mark.parametrize("program", UART_RX_PROGRAMS)
def test_uart_rx_framing_error_dropped(program):
    """uart_rx.haay: if the stop bit is 0 the byte is dropped, the program continues when the line
    goes idle."""
    frames = [{"byte": 0x12}, {"byte": 0x00, "stop": 0}, {"byte": 0x34}]
    b = Board(program, clkdiv(1), dict(in_base=3, jmp_pin=3), ext=1 << 3)
    src = UartSource(3, frames[:2], 16)
    src2 = UartSource(3, frames[2:], 16, idle=0)
    src.wave = src.wave[:-400] + [1] * 40 + src2.wave
    drain = RxDrain()
    b.devices += [src, drain]
    for _ in range(len(src.wave)):
        b.step()
    assert [w >> 24 for w in drain.words] == [0x12, 0x34]


# ======================================================================
# SPI master (spi_master.haay): mode 0, MSB first, 6 ticks/bit
# ======================================================================
MOSI, MISO, SCK, CS = 0, 3, 8, 9


class SpiTarget:
    """Mode 0 slave: when CS falls drives the first bit, when SCK rises reads MOSI,
    when SCK falls drives the next bit. Sends one byte from replies in each byte.
    tco: how many clocks after seeing the edge MISO changes (output delay)."""

    def __init__(self, replies, tco=0):
        self.replies = list(replies)
        self.tco = tco
        self.pending = []           # (remaining clocks, MISO bit)
        self.received, self.frames = [], []
        self.prev_sck = self.prev_cs = 1
        self.shift_in = self.nbits = 0
        self.out = 0
        self.preloaded = False    # the reply loaded after the last byte is left for the next window
        self.sck_high_runs, self.sck_low_runs = [], []
        self._run = 0

    def _load(self, board):
        if not self.preloaded:
            self.out = self.replies.pop(0) if self.replies else 0
        self.preloaded = False
        self._drive(board)

    def _drive(self, board):
        self.pending.append([self.tco, (self.out >> 7) & 1])

    def _settle(self, board):
        while self.pending and self.pending[0][0] <= 0:
            bit = self.pending.pop(0)[1]
            board.ext = (board.ext & ~(1 << MISO)) | (bit << MISO)
        for p in self.pending:
            p[0] -= 1

    def clock(self, board):
        self._step(board)
        self._settle(board)

    def _step(self, board):
        sck, cs = board.line(SCK), board.line(CS)
        if self.prev_cs and not cs:                 # CS fell: new window
            self.frames.append([])
            self.nbits = 0
            self._load(board)
        elif not cs and self.preloaded and sck and not self.prev_sck:
            self.preloaded = False                  # used in the same window
        if not cs:
            if sck != self.prev_sck:
                (self.sck_high_runs if self.prev_sck else self.sck_low_runs).append(self._run)
                self._run = 0
            self._run += 1
            if sck and not self.prev_sck:           # rising: sample
                self.shift_in = ((self.shift_in << 1) | board.line(MOSI)) & 0xFF
                self.nbits += 1
                if self.nbits == 8:
                    self.received.append(self.shift_in)
                    self.frames[-1].append(self.shift_in)
            if not sck and self.prev_sck:           # falling: next bit
                if self.nbits == 8:
                    self.nbits = 0
                    self._load(board)
                    self.preloaded = True
                else:
                    self.out = (self.out << 1) & 0xFF
                    self._drive(board)
        self.prev_sck, self.prev_cs = sck, cs


def spi_word(byte, last):
    return (byte << 24) | (int(last) << 23)


SPI_PROGRAMS = ["spi_master.haay", "spi_master_v2.haay"]


def run_spi(xfers, replies, program="spi_master.haay", clk=1, tco=0):
    b = Board(program, clkdiv(clk),
              dict(out_base=MOSI, out_count=1, set_base=SCK, set_count=2, out_shiftdir=1,
                   in_base=MISO, in_shiftdir=1), side_base=SCK)
    words = [1 << 31]                                # init: MOSI output
    for xf in xfers:
        words += [spi_word(d, i == len(xf) - 1) for i, d in enumerate(xf)]
    target, drain = SpiTarget(replies, tco), RxDrain()
    b.devices += [TxFeeder(words), target, drain]
    n = sum(len(x) for x in xfers)
    b.run_until(lambda: len(drain.words) == n and b.line(CS) == 1)
    for _ in range(50):
        b.step()
    return target, [w & 0xFF for w in drain.words], b


@pytest.mark.parametrize("clk", [1, 8, 60])
@pytest.mark.parametrize("program", SPI_PROGRAMS)
def test_spi_transfer(program, clk):
    """MOSI bytes to the slave, the slave replies to the RX FIFO ([7:0])."""
    xfers = [[0x9F, 0x00, 0x00], [0xA5]]
    replies = [0x11, 0xEF, 0x40, 0x5A]
    target, rx, b = run_spi(xfers, replies, program, clk)
    assert target.frames == xfers                    # the last bit separated the CS windows
    assert rx == [0x11, 0xEF, 0x40, 0x5A]
    assert b.line(CS) == 1 and b.line(SCK) == 0      # idle: CS inactive, SCK low (mode 0)


def test_spi_sck_timing():
    """spi_master.haay: 6 ticks per bit, SCK 3 ticks high 3 ticks low (within a byte)."""
    target, _, _ = run_spi([[0x3C, 0xC3]], [0, 0])
    assert set(target.sck_high_runs) == {3}
    assert 3 in target.sck_low_runs


@pytest.mark.parametrize("clk", [1, 3])
def test_spi_v2_sck_timing(clk):
    """spi_master_v2.haay: 5 ticks per bit, SCK 2 ticks high, 3 ticks low within a byte."""
    target, _, _ = run_spi([[0x3C, 0xC3]], [0, 0], "spi_master_v2.haay", clk)
    assert set(target.sck_high_runs) == {2 * clk}
    assert 3 * clk in target.sck_low_runs and min(target.sck_low_runs) == 3 * clk


def spi_max_tco(program, clk):
    """The largest slave output delay (clocks) the program reads correctly."""
    best = -1
    for tco in range(0, 6 * clk):
        _, rx, _ = run_spi([[0x00, 0x00, 0x00]], [0x5A, 0xA5, 0x3C], program, clk, tco)
        if rx != [0x5A, 0xA5, 0x3C]:
            break
        best = tco
    return best


@pytest.mark.parametrize("clk, margin", [(1, 1), (2, 6), (8, 36)])
def test_spi_miso_margin(clk, margin):
    """MISO margin (chip level, 2 clock input delay): the slave changes MISO tco clocks after it
    sees SCK fall on the pin. In v2 the 'in' that lowers SCK reads MISO as it was
    2 clocks earlier (header of spi_master_v2.haay): the margin is the same as v1,
    at CLKDIV 1 tco <= 1 clock (within 2 clocks of SCK falling on the pin)."""
    assert spi_max_tco("spi_master.haay", clk) == margin
    assert spi_max_tco("spi_master_v2.haay", clk) == margin


# ======================================================================
# I2C master (i2c_master.haay): open-drain, 10 ticks/bit
# ======================================================================
SDA, SCL = 8, 9


def i2c_start():
    return (0b10 << 30) | (0b01 << 28)


def i2c_stop():
    return (0b11 << 30) | (0b10 << 28)


def i2c_write(byte):
    return ((~byte & 0xFF) << 1) << 21             # 1 = pull SDA; the ACK bit is released


def i2c_read(ack):
    return int(ack) << 21


def i2c_write_v2(byte):
    return ((~byte & 0xFF) << 1) << 22             # i2c_master_v2.haay: BYTE data [30:22]


def i2c_read_v2(ack):
    return int(ack) << 22


I2C_FORMATS = {"i2c_master.haay": (i2c_write, i2c_read),
               "i2c_master_v2.haay": (i2c_write_v2, i2c_read_v2)}


class I2cTarget:
    """A simple 7-bit address I2C target: collects the written bytes, serves reads from mem.
    stretch > 0: after each ACK holds SCL low for that many clocks (clock stretching)."""

    def __init__(self, addr, mem, stretch=0):
        self.addr, self.mem, self.stretch = addr, list(mem), stretch
        self.events, self.written = [], []
        self.state, self.prev = "idle", (1, 1)
        self.bit = self.shift = 0
        self.sda_low = False
        self.acking = False
        self.hold = 0
        self.out = 0
        self.k = 0
        self.master_ack = False

    def _apply(self, board):
        pl = board.pull_low & ~((1 << SDA) | (1 << SCL))
        if self.sda_low:
            pl |= 1 << SDA
        if self.hold > 0:
            pl |= 1 << SCL
        board.pull_low = pl

    def clock(self, board):
        if self.hold > 0:
            self.hold -= 1
        scl, sda = board.line(SCL), board.line(SDA)
        pscl, psda = self.prev
        if pscl and scl and psda and not sda:                       # START
            self.events.append("S")
            self.state, self.bit, self.shift, self.sda_low, self.acking = "addr", 0, 0, False, False
        elif pscl and scl and not psda and sda:                     # STOP
            self.events.append("P")
            self.state, self.sda_low = "idle", False
        elif not pscl and scl:                                      # rising
            if self.state in ("addr", "write") and not self.acking:
                self.shift = ((self.shift << 1) | sda) & 0xFF
                self.bit += 1
            elif self.state == "read" and self.k == 9:
                self.master_ack = not sda
        elif pscl and not scl:                                      # falling
            self._falling()
        self.prev = (board.line(SCL), board.line(SDA))
        self._apply(board)

    def _falling(self):
        if self.state in ("addr", "write"):
            if self.acking:                                         # ACK clock is over
                self.acking, self.sda_low = False, False
                self.bit = self.shift = 0
                self.hold = self.stretch
                if self.state == "addr":
                    self.state = "read" if self.rw else "write"
                    if self.rw:
                        self._load_read()
                return
            if self.bit == 8:
                if self.state == "addr":
                    if self.shift >> 1 != self.addr:
                        self.state = "ignore"
                        return
                    self.rw = self.shift & 1
                else:
                    self.written.append(self.shift)
                self.acking, self.sda_low = True, True
        elif self.state == "read":
            if self.k < 8:
                self.sda_low = not (self.out >> (7 - self.k)) & 1
                self.k += 1
            elif self.k == 8:
                self.sda_low, self.k = False, 9                    # release for the master's ACK
            else:
                if self.master_ack:
                    self._load_read()
                else:
                    self.state, self.sda_low = "ignore", False

    def _load_read(self):
        self.out = self.mem.pop(0) if self.mem else 0xFF
        self.sda_low = not (self.out >> 7) & 1
        self.k = 1


class SclRuns:
    """SCL high/low times (clocks) and whether the master releases or pulls SDA on the clock SCL
    changes (risk of a false START/STOP)."""

    def __init__(self):
        self.high, self.low = [], []
        self.prev = None
        self.run = 0
        self.same_edge = 0

    def clock(self, board):
        scl, sda_oe = board.line(SCL), (board.sm.state.pad_oe >> SDA) & 1
        if self.prev is not None:
            pscl, psda_oe = self.prev
            if scl != pscl:
                (self.high if pscl else self.low).append(self.run)
                self.run = 0
                if sda_oe != psda_oe:
                    self.same_edge += 1
        self.run += 1
        self.prev = (scl, sda_oe)


class I2cProbe:
    """Measures the I2C timing of the line (tools/i2c_timing.py). 1 clock = 25 ns (40 MHz)."""

    def __init__(self):
        self.timing = I2cTiming(clock_ns=25)

    def clock(self, board):
        self.timing.step(board.line(SCL), board.line(SDA))


I2C_PROGRAMS = list(I2C_FORMATS)


def run_i2c(cmds, target, program="i2c_master.haay", clk=clkdiv(1), runs=None):
    """clk: SMn_CLKDIV word. v2 drives SCL with side-set, the others with SET."""
    fields = dict(out_base=SDA, out_count=1, out_shiftdir=1, in_base=SDA, in_shiftdir=1)
    if program != "i2c_master_v2.haay":
        fields.update(set_base=SCL, set_count=1)
    b = Board(program, clk, fields, side_base=SCL, release_on_disable=True)
    drain = RxDrain()
    feeder = TxFeeder(cmds)
    b.probe = I2cProbe()
    b.devices += [feeder, target, drain, b.probe] + ([runs] if runs else [])
    nbytes = sum(1 for c in cmds if c >> 31 == 0)
    top = b.labels["top"]
    b.run_until(lambda: len(drain.words) == nbytes and not feeder.words
                and b.sm.state.tx_level == 0 and b.sm.state.pc == top and b.sm.state.stalled)
    for _ in range(100 * max(1, clk >> 16)):
        b.step()
    return [((w >> 1) & 0xFF, w & 1) for w in drain.words], b


@pytest.mark.parametrize("clk", [1, 8, 60])
@pytest.mark.parametrize("program", I2C_PROGRAMS)
def test_i2c_write_then_read(program, clk):
    """Write (address + 2 bytes, all ACK), read with repeated START (ACK, NACK)."""
    wr, rd = I2C_FORMATS[program]
    t = I2cTarget(0x50, mem=[0xDE, 0xAD])
    cmds = [i2c_start(), wr(0x50 << 1), wr(0x12), wr(0x34),
            i2c_start(), wr((0x50 << 1) | 1), rd(True), rd(False),
            i2c_stop()]
    res, b = run_i2c(cmds, t, program, clkdiv(clk))
    assert t.events == ["S", "S", "P"]
    assert t.written == [0x12, 0x34]
    assert res[:3] == [(0xA0, 0), (0x12, 0), (0x34, 0)]               # write: all ACK
    assert res[3] == (0xA1, 0)
    assert res[4] == (0xDE, 0)                                       # read: master ACK (0)
    assert res[5] == (0xAD, 1)                                       # last byte: NACK (1)
    assert b.line(SDA) == 1 and b.line(SCL) == 1                     # bus idle


@pytest.mark.parametrize("program", I2C_PROGRAMS)
def test_i2c_wrong_address_nack(program):
    wr, _ = I2C_FORMATS[program]
    t = I2cTarget(0x50, mem=[])
    res, _ = run_i2c([i2c_start(), wr(0x51 << 1), i2c_stop()], t, program)
    assert res == [(0xA2, 1)]
    assert t.events == ["S", "P"]


@pytest.mark.parametrize("program", I2C_PROGRAMS)
def test_i2c_clock_stretching(program):
    """The target holds SCL low after every ACK (clock stretching). The master waits with 'wait 1
    pin SCL' (v2: 'side 0' releases SCL, then waits): when stretch goes from 40 to 80 the transfer
    gets exactly 2 x 40 clocks longer (2 ACKs), the results do not change."""
    wr, _ = I2C_FORMATS[program]
    cmds = [i2c_start(), wr(0x50 << 1), wr(0x77), i2c_stop()]
    runs = {}
    for stretch in (40, 80):
        t = I2cTarget(0x50, mem=[], stretch=stretch)
        res, b = run_i2c(list(cmds), t, program)
        assert res == [(0xA0, 0), (0x77, 0)]
        assert t.written == [0x77] and t.events == ["S", "P"]
        runs[stretch] = b.cycle
    assert runs[80] - runs[40] == 2 * 40


@pytest.mark.parametrize("clk, high", [(1, 7), (2, 10), (3, 15), (4, 16), (8, 32), (60, 240)])
def test_i2c_v2_bit_timing(clk, high):
    """i2c_master_v2.haay: SCL 5 ticks low within a byte; high 4 ticks, at CLKDIV 1-3 longer
    because WAIT sees SCL 3 clocks late (program header).
    SDA never changes on the clock SCL changes (no false START/STOP)."""
    tm = SclRuns()
    wr, rd = I2C_FORMATS["i2c_master_v2.haay"]
    cmds = [i2c_start(), wr(0x50 << 1), wr(0x5A), i2c_stop()]
    res, _ = run_i2c(cmds, I2cTarget(0x50, mem=[]), "i2c_master_v2.haay", clkdiv(clk), tm)
    assert res == [(0xA0, 0), (0x5A, 0)]
    assert tm.same_edge == 0
    bit_high = tm.high[1:-2]                       # except START and STOP
    assert set(bit_high) == {high}, tm.high
    assert 5 * clk in tm.low and min(tm.low) == 5 * clk


def test_i2c_v2_100khz_and_400khz():
    """The CLKDIV values in the header of i2c_master_v2.haay, at 40 MHz: bit period and
    the minimum SCL times of I2C (100 kHz: low 4.7 us, high 4.0 us; 400 kHz: 1.3 / 0.6 us)."""
    wr, _ = I2C_FORMATS["i2c_master_v2.haay"]
    for (integer, frac), (t_low, t_high), period in (((44, 114), (4.7, 4.0), 10.0),
                                                     ((11, 29), (1.3, 0.6), 2.5)):
        tm = SclRuns()
        b = Board("i2c_master_v2.haay", clkdiv(integer, frac),
                  dict(out_base=SDA, out_count=1, out_shiftdir=1, in_base=SDA, in_shiftdir=1),
                  side_base=SCL)
        drain = RxDrain()
        b.devices += [TxFeeder([i2c_start(), wr(0xA0), wr(0xFF)]), I2cTarget(0x50, []), drain, tm]
        b.run_until(lambda: len(drain.words) == 2)
        us = 0.025                                 # 40 MHz
        assert min(tm.low[1:]) * us >= t_low and min(tm.high[1:]) * us >= t_high
        periods = sorted((h + l) * us for h, l in zip(tm.high[1:], tm.low[1:]))
        assert abs(periods[len(periods) // 2] - period) <= 0.03, periods


def test_i2c_v2_release_on_disable():
    """An SM stopped with release_on_disable = 1 releases the bus: when the SM is disabled while
    pulling SCL in the middle of BYTE, both lines become 1 through the pull-up (isa.md 3.6)."""
    wr, _ = I2C_FORMATS["i2c_master_v2.haay"]
    t = I2cTarget(0x50, mem=[])
    b = Board("i2c_master_v2.haay", clkdiv(4),
              dict(out_base=SDA, out_count=1, out_shiftdir=1, in_base=SDA, in_shiftdir=1),
              side_base=SCL, release_on_disable=True)
    b.devices += [TxFeeder([i2c_start(), wr(0x00)]), t]
    b.run_until(lambda: b.sm.state.pc == b.labels["bitloop"] and b.line(SCL) == 0
                and b.line(SDA) == 0)
    b.sm.enable(False)
    for _ in range(3):
        b.step()
    assert b.line(SCL) == 1 and b.line(SDA) == 1


# ======================================================================
# I2C timing (I2C spec UM10204, Table 10): Standard-mode and Fast-mode
# ======================================================================
# Write, read with repeated START, STOP, then a new START (for t_BUF) and STOP:
# every interval in the spec occurs at least once.
TIMING_CMDS = [i2c_start(), i2c_write(0x50 << 1), i2c_write(0x12), i2c_write(0x34),
               i2c_start(), i2c_write((0x50 << 1) | 1), i2c_read(True), i2c_read(False),
               i2c_stop(), i2c_start(), i2c_write(0x50 << 1), i2c_stop()]
TIMING_RESULT = [(0xA0, 0), (0x12, 0), (0x34, 0), (0xA1, 0), (0xDE, 0), (0xAD, 1), (0xA0, 0)]


def run_timing(program, clk, stretch=0):
    t = I2cTarget(0x50, mem=[0xDE, 0xAD], stretch=stretch)
    res, b = run_i2c(list(TIMING_CMDS), t, program=program, clk=clk)
    assert res == TIMING_RESULT, res
    assert t.written == [0x12, 0x34]
    timing = b.probe.timing
    assert all(timing.count[k] for k in timing.count), f"interval that never occurred: {timing.count}"
    return timing


def test_i2c_standard_mode_timing():
    """i2c_master.haay, CLKDIV 40 (100 kHz): all intervals are above the Standard-mode limits
    (t_LOW 5.0 us >= 4.7, t_HIGH 5.0 us >= 4.0, ...)."""
    timing = run_timing("i2c_master.haay", clkdiv(40))
    print(timing.report("standard"))
    assert timing.violations("standard") == []
    assert timing.min["period"] == 10_000                        # exactly 100 kHz


def test_i2c_master_too_short_low_at_400k():
    """i2c_master.haay at CLKDIV 10 (400 kHz) does not meet Fast-mode: SCL 5 ticks low =
    1.25 us < 1.3 us. That is why i2c_master_fast.haay exists."""
    timing = run_timing("i2c_master.haay", clkdiv(10))
    assert timing.violations("fast") == ["t_LOW: 1250 ns < 1300 ns"]


def test_i2c_fast_mode_timing():
    """i2c_master_fast.haay, CLKDIV 10 (400 kHz): SCL 6 ticks low, 4 ticks high;
    all intervals above the Fast-mode limits."""
    timing = run_timing("i2c_master_fast.haay", clkdiv(10))
    print(timing.report("fast"))
    assert timing.violations("fast") == []
    assert timing.min["period"] == 2_500                         # exactly 400 kHz
    assert timing.min["t_LOW"] == 1_500 and timing.min["t_HIGH"] == 1_000


def test_i2c_fast_mode_clock_stretching():
    """i2c_master_fast.haay, 400 kHz, the target holds SCL for 100 clocks after every ACK:
    same results, timing still within Fast-mode (stretching only lengthens t_LOW)."""
    timing = run_timing("i2c_master_fast.haay", clkdiv(10), stretch=100)
    assert timing.violations("fast") == []


# ======================================================================
# SPI master, mode 1-3 (spi_mode1/2/3.haay): same host words as spi_master.haay
# ======================================================================
class SpiModeTarget:
    """Mode 0-3 slave. CPOL: the idle level of SCK. Leading edge = the edge where SCK leaves the
    idle level, trailing = the edge where it returns.
      CPHA 0: the first bit of a byte is driven when CS falls (in later bytes on trailing),
              samples on leading, drives the next bit on trailing.
      CPHA 1: drives the bit on leading, samples on trailing.
    tv: how many clocks after the drive edge MISO changes (the device's output delay t_V).
    Also checks the master's rules: SCK at the idle level on CS edges; on the sampling edge
    MOSI is the same as on the previous clock (at least one clock of setup)."""

    def __init__(self, mode, replies, tv=0):
        self.cpol, self.cpha = mode >> 1, mode & 1
        self.replies = list(replies)
        self.tv = tv
        self.frames = []
        self.prev_sck, self.prev_cs, self.prev_mosi = self.cpol, 1, 0
        self.shift_in = self.nbits = self.nout = 0
        self.out = None                   # the reply sent in this byte
        self.pending = []                 # [remaining clocks, bit]: delayed MISO changes
        self.violations = []
        self.sample_edges = 0

    def _drive(self):
        """The next bit to send; at the start of a byte a new reply is taken from replies."""
        if self.nout == 0:
            self.out = self.replies.pop(0) if self.replies else 0
        self.pending.append([self.tv, (self.out >> (7 - self.nout)) & 1])
        self.nout = (self.nout + 1) % 8

    def clock(self, board):
        for p in self.pending:
            p[0] -= 1
        while self.pending and self.pending[0][0] < 0:
            bit = self.pending.pop(0)[1]
            board.ext = (board.ext & ~(1 << MISO)) | (bit << MISO)
        sck, cs, mosi = board.line(SCK), board.line(CS), board.line(MOSI)
        if cs != self.prev_cs and sck != self.cpol:
            self.violations.append(f"clock {board.cycle}: SCK active on a CS edge")
        if self.prev_cs and not cs:                         # CS fell: new window
            self.frames.append([])
            self.nbits = self.nout = 0
            if self.cpha == 0:
                self._drive()
        elif not self.prev_cs and cs:                       # CS rose
            if self.nout and self.out is not None:          # started but not sent
                self.replies.insert(0, self.out)            # the reply goes to the next window
        elif not cs and sck != self.prev_sck:
            leading = self.prev_sck == self.cpol
            if leading != bool(self.cpha):                  # sampling edge
                self.sample_edges += 1
                if mosi != self.prev_mosi:
                    self.violations.append(f"clock {board.cycle}: MOSI changed on the sampling edge")
                self.shift_in = ((self.shift_in << 1) | mosi) & 0xFF
                self.nbits += 1
                if self.nbits == 8:
                    self.frames[-1].append(self.shift_in)
                    self.nbits = 0
            else:                                           # drive edge
                self._drive()
        self.prev_sck, self.prev_cs, self.prev_mosi = sck, cs, mosi


def run_spi_mode(mode, xfers, replies, clk=clkdiv(1), tv=0):
    """spi_master.haay for mode 0, spi_modeN.haay for the others. SCK and CS on the uio pins: the
    pull-up makes the line 1 when idle; with CPOL 0 SCK appears as 1 before the first command of the
    program, but since CS is also 1 (inactive) the slave does not count it as an edge."""
    program = "spi_master.haay" if mode == 0 else f"spi_mode{mode}.haay"
    b = Board(program, clk,
              dict(out_base=MOSI, out_count=1, set_base=SCK, set_count=2, out_shiftdir=1,
                   in_base=MISO, in_shiftdir=1))
    words = [1 << 31]                                # init: MOSI output
    for xf in xfers:
        words += [spi_word(d, i == len(xf) - 1) for i, d in enumerate(xf)]
    target, drain = SpiModeTarget(mode, replies, tv), RxDrain()
    b.devices += [TxFeeder(words), target, drain]
    n = sum(len(x) for x in xfers)
    b.run_until(lambda: len(drain.words) == n and b.line(CS) == 1)
    for _ in range(50):
        b.step()
    return target, [w & 0xFF for w in drain.words], b


SPI_XFERS = [[0x9F, 0x00, 0x00], [0xA5]]           # two CS windows
SPI_REPLIES = [0x11, 0xEF, 0x40, 0x5A]


@pytest.mark.parametrize("clk", [clkdiv(1), clkdiv(2), clkdiv(8)])
@pytest.mark.parametrize("mode", [0, 1, 2, 3])
def test_spi_modes_transfer(mode, clk):
    """spi_master.haay (mode 0) and spi_mode1/2/3.haay, against a slave built for the mode:
    MOSI bytes to the slave, replies to the RX FIFO, the master obeys the rules (SCK idle on
    CS edges, MOSI stable on the sampling edge), SCK = CPOL when idle."""
    target, rx, b = run_spi_mode(mode, SPI_XFERS, SPI_REPLIES, clk=clk)
    assert target.violations == []
    assert target.frames == SPI_XFERS
    assert rx == SPI_REPLIES
    assert target.sample_edges == 32
    assert b.line(CS) == 1 and b.line(SCK) == mode >> 1


@pytest.mark.parametrize("program_mode, device_mode", [(0, 1), (1, 0), (0, 2), (1, 3)])
def test_spi_wrong_mode_fails(program_mode, device_mode):
    """With a slave of the wrong mode the transfer breaks: the slave model really tells the modes
    apart (otherwise the tests above would prove nothing)."""
    program = "spi_master.haay" if program_mode == 0 else f"spi_mode{program_mode}.haay"
    b = Board(program, clkdiv(2),
              dict(out_base=MOSI, out_count=1, set_base=SCK, set_count=2, out_shiftdir=1,
                   in_base=MISO, in_shiftdir=1))
    words = [1 << 31] + [spi_word(d, i == 3) for i, d in enumerate([0x9F, 0x00, 0x00, 0xA5])]
    target, drain = SpiModeTarget(device_mode, list(SPI_REPLIES)), RxDrain()
    b.devices += [TxFeeder(words), target, drain]
    b.run_until(lambda: len(drain.words) == 4 and b.line(CS) == 1)
    rx = [w & 0xFF for w in drain.words]
    assert target.violations or target.frames != [[0x9F, 0x00, 0x00, 0xA5]] or rx != SPI_REPLIES


# The device's output delay (t_V, from the SCK edge to MISO changing): measured tolerance.
# One clock = 25 ns. At CLKDIV 1 MISO must change within the clock that sees the drive edge (in less
# than 25 ns); a typical SPI flash has t_V = 6..8 ns. For slower devices CLKDIV 2
# (up to 125 ns) or larger.
@pytest.mark.parametrize("mode", [0, 1, 2, 3])
@pytest.mark.parametrize("clk_int, tv_ok", [(1, 0), (2, 5), (8, 35)])
def test_spi_output_delay_tolerance(mode, clk_int, tv_ok):
    """Correct with a slave delayed by tv_ok clocks, read wrongly with one more clock."""
    t, rx, _ = run_spi_mode(mode, SPI_XFERS, SPI_REPLIES, clk=clkdiv(clk_int), tv=tv_ok)
    assert rx == SPI_REPLIES and t.violations == []
    _, rx, _ = run_spi_mode(mode, SPI_XFERS, SPI_REPLIES, clk=clkdiv(clk_int), tv=tv_ok + 1)
    assert rx != SPI_REPLIES
