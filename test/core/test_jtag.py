# SPDX-License-Identifier: Apache-2.0
"""
JTAG master testleri (core seviyesinde).

Program: tools/programs/jtag.haay (assembler ile derlenir). Karsi taraf: JTAG TAP modeli
test/common/models/jtag.py (ayni model ISS ve system testlerinde de kullaniliyor).
TDI, TMS, TCK uo_out[0..2]'de (surulmuyorsa 0), TDO uio[0]'da. Clock 40 MHz.
Core'da giris senkronizeri yok (project.v'de): pad modeli TDO'yu 2 clock geciktirerek verir,
boylece program cipteki gibi okur. TDO gecikme toleransi ISS'te olculuyor.
"""

import os
import sys

import cocotb
from cocotb.triggers import ClockCycles, FallingEdge
from cocotb.utils import get_sim_time

HERE = os.path.dirname(__file__)
sys.path.insert(0, os.path.join(HERE, "..", "common"))
sys.path.insert(0, os.path.join(HERE, "..", "..", "tools"))

import asm                                                    # noqa: E402
from models.jtag import (USER, JtagChain, JtagSeq, JtagTap,   # noqa: E402
                         bits_value, pack_words, tdo_bits)
from protoemu import pack_clkdiv, pack_pinctrl_v1             # noqa: E402
from test_core import NSM, configure, feeder, load_program, rx_read, setup  # noqa: E402

PROG = asm.assemble_file(os.path.join(HERE, "..", "..", "tools", "programs", "jtag.haay"))
CLK_PS = 25000                            # 40 MHz
TDI, TMS, TCK, TDO = 0, 1, 2, 8
INIT = 0b11
ID0, ID1 = 0x1BEEF0DD, 0x0A5C3001


def jtag_pinctrl():
    return pack_pinctrl_v1(out_base=TDI, out_count=2, set_base=TCK, set_count=1,
                           shiftdir=0, in_base=TDO, in_shiftdir=0)


async def pads(dut, target, edges):
    """Her clock: uo pinleri (surulmuyorsa 0) hedefe, hedefin TDO'su pins_in'e. TCK
    kenarlari (clock sayisi, seviye) edges'e."""
    clock, prev = 0, 0
    sync = [0, 0]                       # project.v'deki 2 FF giris senkronizeri
    while True:
        await FallingEdge(dut.clk)
        clock += 1
        driven, value = int(dut.pins_driven.value), int(dut.pins_out.value)
        lvl = {p: (value >> p) & 1 if (driven >> p) & 1 else 0 for p in (TDI, TMS, TCK)}
        if lvl[TCK] != prev:
            edges.append((clock, lvl[TCK]))
            prev = lvl[TCK]
        tdo = target.step(get_sim_time(unit="ns"), lvl[TCK], lvl[TMS], lvl[TDI])
        sync.append(tdo)
        dut.pins_in.value = sync.pop(0) << TDO


async def run(dut, target, seq, div=1):
    """seq'i calistir; cycle basina TDO bitleri ve TCK kenarlari doner."""
    words = pack_words(seq.cycles)
    await setup(dut, CLK_PS, "ps")
    await load_program(dut, PROG.words)
    dut.cfg_execctrl.value = PROG.execctrl                    # wrap
    await configure(dut, [pack_clkdiv(div)] * NSM, [jtag_pinctrl()] + [0] * (NSM - 1))
    edges = []
    cocotb.start_soon(pads(dut, target, edges))
    await ClockCycles(dut.clk, 4)
    await FallingEdge(dut.clk)
    dut.sm_en.value = 1
    cocotb.start_soon(feeder(dut, {0: [INIT] + words}))
    rx = await rx_read(dut, 0, len(words), timeout=200 * div * (len(words) + 2))
    return tdo_bits(rx), edges


@cocotb.test(timeout_time=5, timeout_unit="ms")
async def test_jtag_idcode(dut):
    """Reset, IDCODE (32 bit DR); TAP modeli setup/hold ve TCK sure ihlali gormez. CLKDIV 1:
    bir word icinde TCK periyodu 6 clock (6.67 MHz), yuksek 2 clock."""
    tap = JtagTap(ID0, t_setup=50, t_hold=100)
    seq = JtagSeq().reset()
    idx = seq.shift_dr(0, 32)
    tdo, edges = await run(dut, tap, seq)
    assert bits_value(tdo, idx) == ID0
    assert tap.errors == [], tap.errors
    rises = [c for c, v in edges if v == 1]
    highs = [f - r for (r, v), (f, _) in zip(edges, edges[1:]) if v == 1]
    assert set(highs) == {2}
    assert set(b - a for a, b in zip(rises, rises[1:])) == {6, 9}


@cocotb.test(timeout_time=10, timeout_unit="ms")
async def test_jtag_user_register_clkdiv8(dut):
    """CLKDIV 8: USER register'ina yaz ve geri oku."""
    tap = JtagTap(ID0, user_len=8)
    seq = JtagSeq().reset()
    seq.shift_ir(USER, 4)
    seq.shift_dr(0xA5, 8)
    rd = seq.shift_dr(0x3C, 8)
    seq.idle(3)
    tdo, _ = await run(dut, tap, seq, div=8)
    assert bits_value(tdo, rd) == 0xA5
    assert tap.user == 0x3C
    assert tap.errors == [], tap.errors


@cocotb.test(timeout_time=5, timeout_unit="ms")
async def test_jtag_chain_of_two(dut):
    """Iki TAP zincirde: iki IDCODE, sonra biri BYPASS, digerinin USER register'i."""
    t0, t1 = JtagTap(ID0, ir_len=4), JtagTap(ID1, ir_len=5, user_len=8)
    seq = JtagSeq().reset()
    ids = seq.shift_dr(0, 64)
    seq.shift_ir((t0.bypass() << 5) | USER, 9)
    seq.shift_dr(0x5A, 9)
    rd = seq.shift_dr(0, 9)
    tdo, _ = await run(dut, JtagChain([t0, t1]), seq)
    v = bits_value(tdo, ids)
    assert (v & 0xFFFFFFFF, v >> 32) == (ID1, ID0)
    assert bits_value(tdo, rd) & 0xFF == 0x5A
    assert t0.errors == [] and t1.errors == []
