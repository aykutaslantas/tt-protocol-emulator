# SPDX-License-Identifier: Apache-2.0
"""
uart_sniff testleri (core seviyesinde): zaman damgali UART dinleme.

Program: tools/programs/uart_sniff.haay (assembler ile derlenir). Hat uretici ve cozucu:
test/common/models/uart.py (ayni dosya ISS testlerinde de kullaniliyor).
Clock 40 MHz, CLKDIV 4: tick = 4 clock, 16 tick/bit = 64 clock/bit (625 kbaud).
Core'un girisleri senkronize gelir: start biti, IN'in okudugu sayaca gore 1..2 tick once.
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
from models.uart import CNT_MASK, UartLine, decode_sniff      # noqa: E402
from protoemu import pack_clkdiv, pack_pinctrl_v1             # noqa: E402
from test_core import NSM, configure, load_program, rx_word, setup  # noqa: E402

PROG = asm.assemble_file(os.path.join(HERE, "..", "..", "tools", "programs", "uart_sniff.haay"))
CLK_PS = 25000                                                # 40 MHz
DIV = 4
BIT = 16 * DIV


def sniff_pinctrl(pin):
    """in_base = jmp_pin = RX pini, saga kaydirma (uart_sniff.haay basligi)."""
    return pack_pinctrl_v1(out_count=0, set_count=0, in_base=pin, jmp_pin=pin)


async def start(dut, pins, cnt0=None):
    await setup(dut, CLK_PS, "ps")
    if cnt0 is not None:
        dut.cycle_cnt.value = cnt0
    await load_program(dut, PROG.words)
    pinctrls = [sniff_pinctrl(pins[i]) if i < len(pins) else 0 for i in range(NSM)]
    dut.cfg_execctrl.value = sum(PROG.execctrl << (32 * i) for i in range(len(pins)))
    dut.pins_in.value = sum(1 << p for p in pins)               # bos hat 1
    await configure(dut, [pack_clkdiv(DIV)] * NSM, pinctrls)
    dut.sm_en.value = (1 << len(pins)) - 1


async def drive(dut, lines, clocks):
    """Her dusen kenarda hatlari pins_in'e yazar; her start biti icin o anki sayaci kaydeder:
    {pin: [sayac, ...]} (line.good sirasiyla)."""
    starts = {pin: [s for s, _ in line.good] for pin, line in lines.items()}
    seen = {pin: [] for pin in lines}
    for clock in range(clocks):
        dut.pins_in.value = sum(line.level(clock) << pin for pin, line in lines.items())
        for pin in lines:
            if starts[pin] and clock >= starts[pin][0]:
                starts[pin].pop(0)
                seen[pin].append(int(dut.cycle_cnt.value))
        await FallingEdge(dut.clk)
    return seen


async def collect(dut, sms, out):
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


@cocotb.test(timeout_time=10, timeout_unit="ms")
async def test_sniff_both_directions(dut):
    """Iki SM bir UART baglantisinin iki yonunu (pin 3 ve pin 9) dinler; byte'lar rastgele
    zamanlarda, bazen bitisik. Her byte dogru, damga start bitinden 1..2 tick sonra, ve
    iki SM'in word'leri zamana gore birlestirilince gonderim sirasi cikar."""
    rng = random.Random(5)
    lines = {3: UartLine(bit=BIT), 9: UartLine(bit=BIT)}
    t = {3: 50, 9: 50 + rng.randint(0, 200)}
    for _ in range(24):
        pin = rng.choice([3, 9])
        t[pin] = lines[pin].send(t[pin], rng.randrange(256)) + rng.choice([0, 0, 40, 300])
    end = max(t.values()) + 4 * BIT

    cnt0 = CNT_MASK - 5000                                      # olcum sirasinda sarar
    await start(dut, [3, 9], cnt0=cnt0)
    words = {0: [], 1: []}
    cocotb.start_soon(collect(dut, [0, 1], words))
    seen = await drive(dut, lines, end)

    got = {3: decode_sniff(words[0]), 9: decode_sniff(words[1])}
    for sm_pin in (3, 9):
        assert [b for _, b in got[sm_pin]] == [b for _, b in lines[sm_pin].good]
        offs = [(tw - c) & CNT_MASK for (tw, _), c in zip(got[sm_pin], seen[sm_pin])]
        assert all(DIV <= d < 2 * DIV for d in offs), offs
    # sayac sardigi icin zamani baslangic degerine gore (mod 2^24) cevirip birlestir
    merged = sorted(((tw - cnt0) & CNT_MASK, b) for g in got.values() for tw, b in g)
    sent = sorted((s, b) for line in lines.values() for s, b in line.good)
    assert [b for _, b in merged] == [b for _, b in sent]


@cocotb.test(timeout_time=5, timeout_unit="ms")
async def test_sniff_framing_error(dut):
    """Stop biti 0 olan frame dusurulur, sonraki byte ve damgasi dogru."""
    line = UartLine(bit=BIT)
    line.send(100, 0x5A, stop=0)
    line.send(100 + 14 * BIT, 0xC3)
    await start(dut, [0])
    words = {0: []}
    cocotb.start_soon(collect(dut, [0], words))
    seen = await drive(dut, {0: line}, 100 + 30 * BIT)
    got = decode_sniff(words[0])
    assert [b for _, b in got] == [0xC3]
    assert DIV <= (got[0][0] - seen[0][0]) & CNT_MASK < 2 * DIV
