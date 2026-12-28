# SPDX-License-Identifier: Apache-2.0
"""
PS/2 host tests (core level, real timing).

Program: tools/programs/ps2_host.haay (compiled with the assembler). The other side: the PS/2 device
model test/common/models/ps2.py (the same model is also used in the ISS and system tests).
Both lines are open drain: the SM with pindirs, the device model with its own pull pulls the line to
0; when both release, the pull-up makes it 1. Clock 40 MHz, CLKDIV 40 -> 1 tick = 1 us (the setting
in the program header). The core has no input synchronizer (it is in project.v); the system test
covers that too.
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
from models.ps2 import (ACK, NACK, US, Ps2Device, decode_frame,  # noqa: E402
                        is_ack_word, tx_word)
from protoemu import pack_clkdiv, pack_pinctrl_v1             # noqa: E402
from test_core import NSM, configure, feeder, load_program, rx_read, setup  # noqa: E402

PROG = asm.assemble_file(os.path.join(HERE, "..", "..", "tools", "programs", "ps2_host.haay"))
CLK_PS = 25000                            # 40 MHz
DATA, CLK = 8, 9                          # uio[0], uio[1]; programda CLK = in_base + 1
FRAME_CLOCKS = 40 * 1500                  # one frame at most ~1.1 ms (half period 50 us)


def ps2_pinctrl(start_addr=0):
    return pack_pinctrl_v1(out_base=DATA, out_count=1, set_base=DATA, set_count=2,
                           shiftdir=1, start_addr=start_addr, in_base=DATA, in_shiftdir=0)


async def bus(dut, dev, chip_clk_low):
    """Every clock: does the SM or the device pull the line; the line levels go to the SM's input.
    If the SM drives a line to 1 (open drain violation) the test stops. The intervals (ns) in which
    the SM pulls CLK are written to chip_clk_low: the inhibit time."""
    pull_clk = pull_data = False
    low_since = None
    while True:
        await FallingEdge(dut.clk)
        driven, value = int(dut.pins_driven.value), int(dut.pins_out.value)
        for p in (DATA, CLK):
            assert not ((driven >> p) & 1 and (value >> p) & 1), f"pin {p} is driven to 1"
        chip_clk = (driven >> CLK) & 1
        chip_data = (driven >> DATA) & 1
        clk = 0 if chip_clk or pull_clk else 1
        data = 0 if chip_data or pull_data else 1
        dut.pins_in.value = (data << DATA) | (clk << CLK)
        t = get_sim_time(unit="ns")
        if chip_clk and low_since is None:
            low_since = t
        elif not chip_clk and low_since is not None:
            chip_clk_low.append((low_since, t))
            low_since = None
        pull_clk, pull_data = dev.step(t, clk, data)


async def start(dut, dev, start_label=None):
    """Program, config, line model; then start SM0. start_label: with 'tx' it starts by
    sending a command (the host chooses start_addr in PINCTRL)."""
    await setup(dut, CLK_PS, "ps")
    await load_program(dut, PROG.words)
    start_addr = PROG.labels[start_label] if start_label else 0
    dut.cfg_execctrl.value = PROG.execctrl                    # wrap: rx loop
    await configure(dut, [pack_clkdiv(40)] * NSM, [ps2_pinctrl(start_addr)] + [0] * (NSM - 1))
    chip_clk_low = []
    cocotb.start_soon(bus(dut, dev, chip_clk_low))
    await ClockCycles(dut.clk, 4)
    await FallingEdge(dut.clk)
    dut.sm_en.value = 1
    return chip_clk_low


@cocotb.test(timeout_time=30, timeout_unit="ms")
async def test_ps2_receive(dut):
    """Device -> host, the fastest clock of the spec (half period 30 us) and the worst DATA timing
    (5 us after the rising edge). One frame with wrong parity: the host sees it in the word."""
    keys = [0x1C, 0xF0, 0x1C, 0x3C, 0x5A]
    dev = Ps2Device(send=keys, half=30 * US, data_delay=5 * US, bad_parity={0x3C})
    await start(dut, dev)
    words = await rx_read(dut, 0, len(keys), timeout=len(keys) * FRAME_CLOCKS)
    frames = [decode_frame(w) for w in words]
    dut._log.info(f"PS/2 RX: {[hex(w) for w in words]}")
    assert frames == [(0x1C, []), (0xF0, []), (0x1C, []), (0x3C, ["parity"]), (0x5A, [])]
    assert not any(is_ack_word(w) for w in words)
    assert not (int(dut.rx_overflow.value) & 1)
    assert dev.errors == [], dev.errors


@cocotb.test(timeout_time=30, timeout_unit="ms")
async def test_ps2_send_command(dut):
    """Host -> device: inhibit (the SM pulls CLK for 128 us, spec >= 100 us), request to send, 10
    bits, ACK; then switches to rx and receives the device's reply (0xFA). Slow device (half period
    50 us)."""
    dev = Ps2Device(half=50 * US)
    chip_clk_low = await start(dut, dev, start_label="tx")
    await feeder(dut, {0: [tx_word(0xED)]})
    words = await rx_read(dut, 0, 2, timeout=3 * FRAME_CLOCKS)
    dut._log.info(f"PS/2: {[hex(w) for w in words]}, CLK low (us): "
                  f"{[(b - a) / US for a, b in chip_clk_low]}")
    assert dev.received == [0xED]
    assert words[0] == ACK
    assert decode_frame(words[1]) == (0xFA, [])
    assert len(chip_clk_low) == 1                              # SM pulls CLK only during inhibit
    held = (chip_clk_low[0][1] - chip_clk_low[0][0]) / US
    assert abs(held - 128) <= 1, f"inhibit {held} us"          # 128 ticks (program header)
    assert dev.errors == [], dev.errors


@cocotb.test(timeout_time=30, timeout_unit="ms")
async def test_ps2_send_without_ack(dut):
    """The device gives no ACK (DATA stays high on the ACK clock): the host gets the NACK word."""
    dev = Ps2Device(ack=False, answer=None, half=30 * US)
    await start(dut, dev, start_label="tx")
    await feeder(dut, {0: [tx_word(0xF4)]})
    assert await rx_read(dut, 0, 1, timeout=3 * FRAME_CLOCKS) == [NACK]
    assert dev.received == [0xF4]


@cocotb.test(timeout_time=40, timeout_unit="ms")
async def test_ps2_send_interrupts_device(dut):
    """While the device is sending a frame the host sends a command: stops the SM, restarts it
    with start_addr = tx. The device drops the frame, receives the command, and sends its reply
    and the interrupted byte afterwards."""
    dev = Ps2Device(send=[0x1C], half=40 * US)
    await start(dut, dev)
    while not (dev.state == "tx" and dev.k == 4):             # mid-frame
        await FallingEdge(dut.clk)
    dut.sm_en.value = 0
    dut.cfg_pinctrl.value = ps2_pinctrl(PROG.labels["tx"])
    await ClockCycles(dut.clk, 10)                             # while disabled pc <- start_addr
    await FallingEdge(dut.clk)
    dut.sm_en.value = 1
    await feeder(dut, {0: [tx_word(0xED)]})
    words = await rx_read(dut, 0, 3, timeout=5 * FRAME_CLOCKS)
    dut._log.info(f"PS/2: {[hex(w) for w in words]}")
    assert dev.aborted == 1
    assert dev.received == [0xED]
    assert words[0] == ACK
    assert sorted(decode_frame(w) for w in words[1:]) == [(0x1C, []), (0xFA, [])]
    assert dev.errors == [], dev.errors
