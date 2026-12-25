# SPDX-License-Identifier: Apache-2.0
"""
uart_sniff.haay tests (pytest): python -m pytest tools/tests

The program runs on the ISS, at chip level (2 clock input synchronizer). Several SMs see the same
shared counter: every clock all get the same cycle_cnt.
Line generator and decoder: test/common/models/uart.py (the RTL test uses the same file).
"""

import math
import pathlib
import random
import sys

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools"))
sys.path.insert(0, str(ROOT / "test" / "common"))

import asm                                                    # noqa: E402
from iss import Sm                                            # noqa: E402
from models.uart import CNT_MASK, UartLine, decode_sniff      # noqa: E402

PROG = asm.assemble_file(ROOT / "tools" / "programs" / "uart_sniff.haay")
LATENCY = 2                               # input synchronizer (isa.md 3.7)
CNT0 = 0x31_4159                          # value of the counter at the moment of enable


def clkdiv(integer, frac=0):
    return (integer << 16) | (frac << 8)


def run(lines, clk, cnt0=CNT0, tail=2000):
    """lines: {pin: UartLine}. One SM per line (in_base = jmp_pin = pin); the host reads every
    RX FIFO on every clock. Returns: {pin: [(time, byte), ...]}."""
    sms = {}
    for pin in lines:
        sm = Sm(input_latency=LATENCY)
        sm.imem_write(0, PROG.words)
        sm.set_clkdiv(clk)
        sm.set_pinctrl((pin << 23) | (pin << 27))      # in_base, jmp_pin; in_shiftdir = 0
        sm.set_execctrl(PROG.execctrl)
        sms[pin] = sm
    end = max(s for line in lines.values() for s, _, _ in line.frames) + 12 * max(
        line.bit for line in lines.values()) + tail
    words = {pin: [] for pin in lines}

    def pins(clock):
        return sum(line.level(clock) << pin for pin, line in lines.items())

    for clock in range(-5, 0):                         # disabled: synchronizer sees an idle line
        for sm in sms.values():
            sm.step(pins=pins(clock), cycle_cnt=(cnt0 + clock) & CNT_MASK)
    for sm in sms.values():
        sm.enable()
    for clock in range(int(end)):
        for pin, sm in sms.items():
            w = sm.rx_pop()
            if w is not None:
                words[pin].append(w)
            sm.step(pins=pins(clock), cycle_cnt=(cnt0 + clock) & CNT_MASK)
    return {pin: decode_sniff(w) for pin, w in words.items()}


def offsets(got, line, cnt0=CNT0):
    """The difference between the time of each word and the clock the line falls at the start bit.
    With a fractional bit time the line falls at the first whole clock after the start time."""
    return [(t - cnt0 - math.ceil(s)) & CNT_MASK for (t, _), (s, _) in zip(got, line.good)]


def test_program_size_and_wrap():
    assert len(PROG.words) == 11
    assert PROG.execctrl & (1 << 12)                 # wrap_en


@pytest.mark.parametrize("seed", range(3))
def test_bytes_and_time_stamps(seed):
    """CLKDIV 4 (64 clocks/bit): random bytes at random intervals. The bytes are correct;
    the timestamp is 2 (synchronizer) + 1..2 ticks after the start bit: tick = 4 clocks."""
    rng = random.Random(seed)
    line, t = UartLine(bit=64), 100
    for _ in range(20):
        t = line.send(t, rng.randrange(256)) + rng.randint(0, 300)
    got = run({0: line}, clkdiv(4))[0]
    assert [b for _, b in got] == [b for _, b in line.good]
    assert all(LATENCY + 4 <= d < LATENCY + 8 for d in offsets(got, line)), offsets(got, line)


@pytest.mark.parametrize("error", [-0.04, 0.0, 0.03])
def test_115200_back_to_back(error):
    """115200 baud, 40 MHz, CLKDIV 21 + 180/256: back-to-back frames, bits 4 % too short to 3 % too
    long (same bit timing as uart_rx_wrap.haay). The stamps increase over consecutive frames."""
    bit = 40e6 / 115200 * (1 + error)
    line = UartLine(bit=bit)
    data = bytes(range(0x30, 0x30 + 24))
    line.send_stream(500, data)
    got = run({5: line}, clkdiv(21, 180))[5]
    assert bytes(b for _, b in got) == data
    assert all(LATENCY + 21 <= d < LATENCY + 2 * 22 for d in offsets(got, line))


def test_two_lines_merge_by_time():
    """Two SMs listen to the two directions of a UART link. When the words are merged by time the
    sending order comes out; the closest two start bits are exactly one tick (4 clocks) apart."""
    a, b = UartLine(bit=64), UartLine(bit=64)
    sends = [(100, a, 0x10), (104, b, 0x20), (900, b, 0x21), (1500, a, 0x11), (1504, a, 0x12),
             (3000, b, 0x22), (3004, a, 0x13)]
    t_a = t_b = 0
    for start, line, byte in sends:
        start = max(start, t_a if line is a else t_b)   # so they do not overlap on the same line
        end = line.send(start, byte)
        if line is a:
            t_a = end
        else:
            t_b = end
    got = run({2: a, 7: b}, clkdiv(4))
    merged = sorted(got[2] + got[7])
    expect = sorted([(s, x) for s, x in a.good] + [(s, x) for s, x in b.good])
    assert [x for _, x in merged] == [x for _, x in expect]


def test_framing_error_dropped_next_byte_clean():
    """A frame with stop bit 0 is dropped; the next byte's word is complete (stamp included): all
    32 bits of ISR are rewritten on every byte."""
    line = UartLine(bit=64)
    line.send(100, 0xA5, stop=0)
    line.send(2000, 0x3C)
    got = run({0: line}, clkdiv(4))[0]
    assert [b for _, b in got] == [0x3C]
    assert LATENCY + 4 <= offsets(got, line)[0] < LATENCY + 8


def test_counter_wrap():
    """The counter wraps at 2^24: the stamps are correct mod 2^24."""
    line = UartLine(bit=64)
    line.send_stream(100, b"\x01\x02\x03\x04")
    cnt0 = CNT_MASK - 1000
    got = run({0: line}, clkdiv(4), cnt0=cnt0)[0]
    times = [t for t, _ in got]
    assert any(y < x for x, y in zip(times, times[1:]))   # wrapping happened
    assert all(LATENCY + 4 <= d < LATENCY + 8 for d in offsets(got, line, cnt0))


def sample_clocks(program, line, clk):
    """The clocks at which the program's 'in pins' instructions execute."""
    prog = asm.assemble_file(ROOT / "tools" / "programs" / program)
    sm = Sm(input_latency=LATENCY)
    sm.imem_write(0, prog.words)
    sm.set_clkdiv(clk)
    sm.set_pinctrl(0)                                  # in_base = jmp_pin = 0
    sm.set_execctrl(prog.execctrl)
    sm.step(pins=1)
    sm.enable()
    out = []
    end = max(s for s, _, _ in line.frames) + 12 * line.bit
    for clock in range(int(end)):
        word = prog.words[sm.pc] if sm.delay == 0 else None
        st = sm.step(pins=line.level(clock), cycle_cnt=clock)
        if st.executed and word is not None and word >> 12 == 0x2 and (word >> 5) & 0b111 == 0:
            out.append(clock)
    return out


def test_same_sampling_as_uart_rx_wrap():
    """The claim in the program header: the bit timing is the same as uart_rx_wrap.haay. On the same
    line two programs read every data bit on the same clock (back-to-back frames and fractional
    CLKDIV)."""
    line = UartLine(bit=40e6 / 115200)
    line.send_stream(300, b"\x00\xff\x55\xaa")
    line.send(line.frames[-1][0] + 30 * line.bit, 0x81)
    ref = sample_clocks("uart_rx_wrap.haay", line, clkdiv(21, 180))
    assert len(ref) == 5 * 8
    assert sample_clocks("uart_sniff.haay", line, clkdiv(21, 180)) == ref


def test_line_model():
    """Generator: start 0, data LSB first, stop 1; idle line 1."""
    line = UartLine(bit=10)
    line.send(0, 0b1000_0001)
    assert [line.level(5 + 10 * k) for k in range(11)] == [0, 1, 0, 0, 0, 0, 0, 0, 1, 1, 1]
