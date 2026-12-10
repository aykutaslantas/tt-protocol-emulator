# SPDX-License-Identifier: Apache-2.0
"""
pulse_capture testleri (core seviyesinde): ortak cycle sayaciyla kenar zaman damgasi.

Program: tools/programs/pulse_capture.haay (assembler ile derlenir). Kaynak ve cozucu:
test/common/models/pulse.py (ayni dosya ISS testlerinde de kullaniliyor).
Clock 40 MHz. Core'un girisleri senkronize gelir (senkronizer project.v'de), bu yuzden
bir kenar, surulmesinden 1 clock sonra IN ile okunur.
"""

import os
import random
import sys

import cocotb
from cocotb.triggers import FallingEdge

HERE = os.path.dirname(__file__)
sys.path.insert(0, os.path.join(HERE, "..", "common"))
sys.path.insert(0, os.path.join(HERE, "..", "..", "tools"))

import asm                                                    # noqa: E402
from models.pulse import CNT_MASK, PulseSource, decode, widths  # noqa: E402
from protoemu import pack_clkdiv, pack_pinctrl_v1             # noqa: E402
from test_core import NSM, configure, load_program, rx_word, setup  # noqa: E402

PROG = asm.assemble_file(os.path.join(HERE, "..", "..", "tools", "programs",
                                      "pulse_capture.haay"))
CLK_PS = 25000                                                # 40 MHz


def pulse_pinctrl(pin):
    """in_base = giris pini, in_shiftdir = 1 (pulse_capture.haay basligi)."""
    return pack_pinctrl_v1(out_count=0, set_count=0, in_base=pin, in_shiftdir=1)


async def start(dut, pins, clkdiv=1, cnt0=None):
    """cnt0: sayaci bu degere ayarla (sarmayi ve ust biti test icin)."""
    await setup(dut, CLK_PS, "ps")
    if cnt0 is not None:
        dut.cycle_cnt.value = cnt0           # dusen kenarda: sonraki yukselen kenarda gecerli
    await load_program(dut, PROG.words)
    pinctrls = [pulse_pinctrl(pins[i]) if i < len(pins) else 0 for i in range(NSM)]
    dut.cfg_execctrl.value = sum(PROG.execctrl << (32 * i) for i in range(len(pins)))
    await configure(dut, [pack_clkdiv(clkdiv)] * NSM, pinctrls)
    dut.sm_en.value = (1 << len(pins)) - 1


async def drive(dut, sources, clocks):
    """Her dusen kenarda kaynaklarin seviyesini pins_in'e yazar. Her kaynagin her kenari
    icin o an core'un sayacini kaydeder: {pin: [(clock, seviye, sayac), ...]}."""
    seen = {pin: [] for pin in sources}
    prev = {pin: 0 for pin in sources}
    for clock in range(clocks):
        word = 0
        for pin, src in sources.items():
            lvl = src.level(clock)
            word |= lvl << pin
            if lvl != prev[pin]:
                seen[pin].append((clock, lvl, int(dut.cycle_cnt.value)))
                prev[pin] = lvl
        dut.pins_in.value = word
        await FallingEdge(dut.clk)
    return seen


async def collect(dut, sms, out):
    """Host: her clock bos olmayan RX FIFO'lardan birinden bir word okur (core'da tek pop
    bus'i, SM basina bir bit)."""
    while True:
        empty = int(dut.rx_empty.value)
        pop = 0
        for sm in sms:
            if not (empty >> sm) & 1:
                out[sm].append(rx_word(dut, sm))
                pop |= 1 << sm
        dut.rx_pop.value = pop
        await FallingEdge(dut.clk)
        dut.rx_pop.value = 0


def true_widths(src):
    return [(lvl, t1 - t0) for (t0, lvl), (t1, _) in zip(src.edges, src.edges[1:])]


@cocotb.test(timeout_time=5, timeout_unit="ms")
async def test_pulse_widths(dut):
    """Rastgele darbeler (yuksek >= 4, dusuk >= 3 clock), en kisalari dahil: her sure tam
    olculur, her kenarin zamani surulmesinden 1 clock sonraki sayac degeri. Sayac sarmaya
    yakin baslar: olcum sirasinda 2^24'te sarar."""
    rng = random.Random(7)
    pulses = [(rng.randint(4, 400), rng.randint(3, 400)) for _ in range(25)] + [(4, 3)] * 3
    src = PulseSource(pulses, start=50)
    await start(dut, [2], cnt0=CNT_MASK - 4000)
    words = {0: []}
    cocotb.start_soon(collect(dut, [0], words))
    seen = await drive(dut, {2: src}, src.end + 100)

    edges = decode(words[0])
    assert widths(edges) == true_widths(src)
    assert [(lvl, (cnt + 1) & CNT_MASK) for _, lvl, cnt in seen[2]] == edges
    assert not (int(dut.rx_overflow.value) & 1)
    times = [t for _, t in edges]
    assert max(times) > 1 << 23 and any(b < a for a, b in zip(times, times[1:]))  # sardi


@cocotb.test(timeout_time=5, timeout_unit="ms")
async def test_two_sms_one_time_axis(dut):
    """Iki SM ayni programi farkli pinlerde kosturur; ikinci pin birinciyi 37 clock geriden
    izler. Ortak sayac sayesinde her kenar cifti tam 37 clock fark verir."""
    delay = 37
    pulses = [(40, 60), (5, 3), (123, 77), (9, 400)]
    a, b = PulseSource(pulses, start=30), PulseSource(pulses, start=30 + delay)
    await start(dut, [1, 9])
    words = {0: [], 1: []}
    cocotb.start_soon(collect(dut, [0, 1], words))
    await drive(dut, {1: a, 9: b}, b.end + 100)

    ea, eb = decode(words[0]), decode(words[1])
    assert len(ea) == len(eb) == 2 * len(pulses)
    assert [(lb, (tb - ta) & CNT_MASK) for (_, ta), (lb, tb) in zip(ea, eb)] == \
        [(lvl, delay) for _, lvl in a.edges]


@cocotb.test(timeout_time=5, timeout_unit="ms")
async def test_clkdiv_resolution(dut):
    """CLKDIV 5: olculen sureler 5'in kati ve gercekten 5 clock'tan az farkli."""
    div = 5
    rng = random.Random(11)
    pulses = [(rng.randint(4 * div, 60 * div), rng.randint(3 * div, 60 * div)) for _ in range(10)]
    src = PulseSource(pulses, start=40)
    await start(dut, [4], clkdiv=div)
    words = {0: []}
    cocotb.start_soon(collect(dut, [0], words))
    await drive(dut, {4: src}, src.end + 50 * div)

    got = widths(decode(words[0]))
    assert len(got) == len(true_widths(src))
    for (lvl, m), (tlvl, t) in zip(got, true_widths(src)):
        assert lvl == tlvl and m % div == 0 and abs(m - t) < div, (m, t)
