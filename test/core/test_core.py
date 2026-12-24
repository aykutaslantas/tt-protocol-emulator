# SPDX-License-Identifier: Apache-2.0
"""core.v tests (ISA v1). Python plays the RP2350: loads the program, gives the config,
writes to the TX FIFOs, reads from the RX FIFOs."""

import os
import sys
from collections import deque

import cocotb
from cocotb.clock import Clock
from cocotb.triggers import ClockCycles, FallingEdge

# add the test/common/ folder to Python's search path
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "common"))

from protoemu import (IN_X, JMP, PUSH, SET_PINDIRS, SET_PINS, SET_X,  # noqa: E402
                      UART_RX_PROG, pack_clkdiv, pack_pinctrl_v1,
                      uart_receive, uart_tx_with_oe)

NSM = 4


# ======================================================================
# Program helpers
# ======================================================================


UART_PROG_OE, OE_START = uart_tx_with_oe(0)


def uart_pinctrl(pin):
    return pack_pinctrl_v1(out_base=pin, set_base=pin, start_addr=OE_START)


# ======================================================================
# "RP2350" helpers
# ======================================================================
async def reset(dut):
    dut.sm_en.value = 0
    dut.rst_n.value = 0
    await ClockCycles(dut.clk, 3)
    dut.rst_n.value = 1
    await FallingEdge(dut.clk)


async def setup(dut, period=10, unit="ns"):
    """Start the clock, zero all inputs, apply reset. All core tests use this:
    when a new input is added to the DUT only one place is updated."""
    cocotb.start_soon(Clock(dut.clk, period, unit=unit).start())
    dut.imem_we.value = 0
    dut.imem_waddr.value = 0
    dut.imem_wdata.value = 0
    dut.tx_push.value = 0
    dut.tx_push_data.value = 0
    dut.tx_clear_ovf.value = 0
    dut.rx_pop.value = 0
    dut.rx_clear_ovf.value = 0
    dut.pins_in.value = 0
    dut.cfg_clkdiv.value = 0
    dut.cfg_pinctrl.value = 0
    dut.cfg_execctrl.value = 0
    await reset(dut)


async def load_program(dut, prog, base=0):
    """Write the program to imem (in the system host_ctrl does this)."""
    for i, word in enumerate(prog):
        dut.imem_we.value = 1
        dut.imem_waddr.value = base + i
        dut.imem_wdata.value = word
        await FallingEdge(dut.clk)
    dut.imem_we.value = 0


async def configure(dut, clkdivs, pinctrls):
    """One register per SM: pack the list into the 128-bit bus.
    While the SM is disabled PC loads start_addr; wait 2 cycles before enable for this.
    Ends with FallingEdge: the testbench always drives its inputs on the falling edge."""
    dut.cfg_clkdiv.value = sum(v << (32 * i) for i, v in enumerate(clkdivs))
    dut.cfg_pinctrl.value = sum(v << (32 * i) for i, v in enumerate(pinctrls))
    await ClockCycles(dut.clk, 2)
    await FallingEdge(dut.clk)


async def feeder(dut, streams):
    """Write data to the TX FIFOs of several SMs. Since there is a single data bus,
    at most one FIFO is written per cycle; full FIFOs are waited for (flow control)."""
    streams = {sm: deque(data) for sm, data in streams.items()}
    while any(streams.values()):
        full = int(dut.tx_full.value)
        dut.tx_push.value = 0
        for sm, q in streams.items():
            if q and not (full >> sm) & 1:
                dut.tx_push.value = 1 << sm
                dut.tx_push_data.value = q.popleft()
                break
        await FallingEdge(dut.clk)
    dut.tx_push.value = 0


def rx_word(dut, sm):
    """The word at the head of the SM's RX FIFO (FWFT: visible without a pop).
    Convert only its own slice: the output of empty FIFOs is X (mem has no reset)."""
    bits = str(dut.rx_rdata.value)            # MSB first, 128 characters
    lo = len(bits) - 32 * (sm + 1)
    return int(bits[lo:lo + 32], 2)


async def rx_read(dut, sm, n, timeout=5000):
    """Read n words from the SM's RX FIFO: if not empty take the word, give rx_pop for 1 cycle."""
    out = []
    for _ in range(timeout):
        if len(out) == n:
            break
        if not (int(dut.rx_empty.value) >> sm) & 1:
            out.append(rx_word(dut, sm))
            dut.rx_pop.value = 1 << sm
            await FallingEdge(dut.clk)
            dut.rx_pop.value = 0
        else:
            await FallingEdge(dut.clk)
    assert len(out) == n, f"SM{sm}: {n} words expected, {len(out)} received"
    return out


def pin(dut, n):
    return lambda: (int(dut.pins_out.value) >> n) & 1


# ======================================================================
# Tests: TX side (old tests, adapted to ISA v1)
# ======================================================================
@cocotb.test()
async def test_single_sm_uart(dut):
    """SM0, 'Hello' on pin 0: with the real imem + real FIFO."""
    await setup(dut)
    await load_program(dut, UART_PROG_OE)
    await configure(dut,
                    clkdivs=[pack_clkdiv(1)] * NSM,
                    pinctrls=[uart_pinctrl(0)] + [0] * (NSM - 1))
    msg = b"Hello"
    cocotb.start_soon(feeder(dut, {0: msg}))
    dut.sm_en.value = 0b0001

    got = await uart_receive(dut.clk, pin(dut, 0), bit_cycles=8, n=len(msg))
    dut._log.info(f"pin0: {got!r}")
    assert got == msg
    assert int(dut.pins_driven.value) == 0x0001, "Only pin 0 must be driven"
    assert int(dut.pins_out.value) & 0xFFFE == 0, "Unowned pins must be 0"


@cocotb.test()
async def test_two_sm_concurrent(dut):
    """SM0 'Hello' on pin 0, SM1 'World' on pin 1: at the same time, same program."""
    await setup(dut)
    await load_program(dut, UART_PROG_OE)
    await configure(dut,
                    clkdivs=[pack_clkdiv(1)] * NSM,
                    pinctrls=[uart_pinctrl(0), uart_pinctrl(1), 0, 0])
    cocotb.start_soon(feeder(dut, {0: b"Hello", 1: b"World"}))
    dut.sm_en.value = 0b0011

    rx0 = cocotb.start_soon(uart_receive(dut.clk, pin(dut, 0), 8, 5))
    rx1 = cocotb.start_soon(uart_receive(dut.clk, pin(dut, 1), 8, 5))
    got0, got1 = await rx0, await rx1
    dut._log.info(f"pin0: {got0!r}  pin1: {got1!r}")
    assert got0 == b"Hello"
    assert got1 == b"World"
    assert int(dut.pins_driven.value) == 0x0003


@cocotb.test()
async def test_different_speeds(dut):
    """SM1 at half speed (clkdiv=2): the two SMs are independent of each other."""
    await setup(dut)
    await load_program(dut, UART_PROG_OE)
    await configure(dut,
                    clkdivs=[pack_clkdiv(1), pack_clkdiv(2), 0, 0],
                    pinctrls=[uart_pinctrl(0), uart_pinctrl(1), 0, 0])
    cocotb.start_soon(feeder(dut, {0: b"Fast", 1: b"Slow"}))
    dut.sm_en.value = 0b0011

    rx0 = cocotb.start_soon(uart_receive(dut.clk, pin(dut, 0), 8, 4))
    rx1 = cocotb.start_soon(uart_receive(dut.clk, pin(dut, 1), 16, 4))
    got0, got1 = await rx0, await rx1
    dut._log.info(f"pin0 (8 clk/bit): {got0!r}  pin1 (16 clk/bit): {got1!r}")
    assert got0 == b"Fast"
    assert got1 == b"Slow"


@cocotb.test()
async def test_pin_priority(dut):
    """Of two SMs driving the same pin the higher-numbered wins; a non-driving SM overrides
    nothing."""
    await setup(dut)
    prog = [
        SET_PINDIRS(1), SET_PINS(1), JMP(2),   # 0-2: drive the pin, write 1, wait
        SET_PINDIRS(1), SET_PINS(0), JMP(5),   # 3-5: drive the pin, write 0, wait
        SET_PINS(0), JMP(7),                   # 6-7: write 0 but do NOT drive (pindirs = 0)
    ]
    await load_program(dut, prog)

    # SET group only (pin 2), no OUT group
    def pc_(start):
        return pack_pinctrl_v1(out_count=0, set_base=2, set_count=1, start_addr=start)

    async def run(start0, start1):
        # pindirs is kept when the SM is stopped too: reset before every scenario
        await reset(dut)
        await configure(dut, clkdivs=[pack_clkdiv(1)] * NSM,
                        pinctrls=[pc_(start0), pc_(start1), 0, 0])
        dut.sm_en.value = 0b0011
        await ClockCycles(dut.clk, 10)
        return (int(dut.pins_out.value) >> 2) & 1, int(dut.pins_driven.value)

    # 1) SM0 -> 1, SM1 -> 0, both driving: SM1 wins
    val, drv = await run(0, 3)
    assert val == 0, "SM1 should have won (0)"
    assert drv == 0x0004

    # 2) Reverse: SM0 -> 0, SM1 -> 1: SM1 wins again
    val, drv = await run(3, 0)
    assert val == 1, "SM1 should have won (1)"

    # 3) SM0 drives (1), SM1 holds the pin in its group but does not drive: SM0's value stays
    val, drv = await run(0, 6)
    assert val == 1, "A non-driving SM1 must not override SM0's value"
    assert drv == 0x0004


@cocotb.test()
async def test_fifo_overflow_status(dut):
    """If 5 words are written to the TX FIFO while the SM is disabled the overflow bit must
    be set."""
    await setup(dut)
    for w in range(5):
        dut.tx_push.value = 1 << 3            # the FIFO of SM3
        dut.tx_push_data.value = w
        await FallingEdge(dut.clk)
    dut.tx_push.value = 0
    await FallingEdge(dut.clk)

    assert (int(dut.tx_full.value) >> 3) & 1 == 1
    assert int(dut.tx_overflow.value) == 0b1000, "Only SM3's overflow must be set"

    dut.tx_clear_ovf.value = 1 << 3
    await FallingEdge(dut.clk)
    dut.tx_clear_ovf.value = 0
    assert int(dut.tx_overflow.value) == 0


# ======================================================================
# Tests: RX side (ISA v1)
# ======================================================================
@cocotb.test()
async def test_rx_fifo_block_vs_noblock(dut):
    """SM0 blocking PUSH: waits when the FIFO is full, no data is lost.
    SM1 non-blocking PUSH: keeps writing to the full FIFO -> overflow."""
    await setup(dut)
    prog = [
        SET_X(21), IN_X(32), PUSH(block=1), JMP(1),   # 0-3: SM0
        SET_X(9),  IN_X(32), PUSH(block=0), JMP(5),   # 4-7: SM1
    ]
    await load_program(dut, prog)
    await configure(dut, clkdivs=[pack_clkdiv(1)] * NSM,
                    pinctrls=[pack_pinctrl_v1(out_count=0, set_count=0, start_addr=0),
                              pack_pinctrl_v1(out_count=0, set_count=0, start_addr=4),
                              0, 0])
    dut.sm_en.value = 0b0011
    await ClockCycles(dut.clk, 40)
    await FallingEdge(dut.clk)

    assert int(dut.rx_full.value) & 0b11 == 0b11, "Both RX FIFOs must be full"
    assert int(dut.rx_overflow.value) == 0b0010, "Only the non-blocking SM1 must overflow"
    assert int(dut.pins_driven.value) == 0, "These programs do not drive pins"

    # SM0: refills as it is read, always the same value
    words = await rx_read(dut, 0, 6)
    assert words == [21] * 6, f"SM0 RX: {words}"
    assert rx_word(dut, 1) == 9

    # Clear the overflow of SM1. If we clear while running the next push sets it again
    # (set has priority over clear), so stop SM1 first.
    dut.sm_en.value = 0b0001
    await ClockCycles(dut.clk, 2)
    await FallingEdge(dut.clk)
    dut.rx_clear_ovf.value = 0b0010
    await FallingEdge(dut.clk)
    dut.rx_clear_ovf.value = 0
    assert int(dut.rx_overflow.value) == 0


@cocotb.test()
async def test_uart_loopback(dut):
    """SM0 sends 'Hi!' on pin 8 (uio[0]) with UART TX; the pin is wired back to pins_in[8]
    from outside; SM1 receives with UART RX and pushes to the RX FIFO. The host reads from the
    FIFO."""
    await setup(dut)

    # imem: RX at 0 (UART_RX_PROG uses absolute addresses), TX + prologue behind it
    tx_prog, tx_start = uart_tx_with_oe(base=len(UART_RX_PROG))
    await load_program(dut, UART_RX_PROG + tx_prog)

    PIN = 8
    # 16 clocks per bit: TX 8 ticks/bit (clkdiv 2), RX 16 ticks/bit (clkdiv 1)
    await configure(dut, clkdivs=[pack_clkdiv(2), pack_clkdiv(1), pack_clkdiv(1), pack_clkdiv(1)],
                    pinctrls=[pack_pinctrl_v1(out_base=PIN, set_base=PIN, start_addr=tx_start),
                              pack_pinctrl_v1(out_count=0, set_count=0, start_addr=0,
                                              in_base=PIN, jmp_pin=PIN, in_shiftdir=0),
                              0, 0])

    async def loopback():
        # If the pin is not driven the line is 1 through the pull-up (UART idle level).
        # Write first, then wait: let the line already be idle on the first cycle the SM is enabled.
        while True:
            driven = (int(dut.pins_driven.value) >> PIN) & 1
            val = (int(dut.pins_out.value) >> PIN) & 1 if driven else 1
            dut.pins_in.value = val << PIN
            await FallingEdge(dut.clk)

    cocotb.start_soon(loopback())
    msg = b"Hi!"
    cocotb.start_soon(feeder(dut, {0: msg}))
    dut.sm_en.value = 0b0011

    words = await rx_read(dut, 1, len(msg))
    got = bytes(w >> 24 for w in words)        # byte is in ISR[31:24]
    dut._log.info(f"RX FIFO: {[hex(w) for w in words]} -> {got!r}")
    assert got == msg
    assert int(dut.rx_overflow.value) == 0
    assert int(dut.pins_driven.value) == 1 << PIN, "Only pin 8 must be driven"


# ======================================================================
# Cycle counter: IN source 010 (the shared 24-bit counter in the core)
# ======================================================================
CNT_MASK = (1 << 24) - 1


def IN_CNT(n=24):
    """in cnt, n: the low n bits of the shared cycle counter into ISR (IN, source 010)."""
    return 0x2000 | (0b010 << 5) | (n & 0x1F)


def with_delay(word, d):
    assert word & 0x0F00 == 0
    return word | (d << 8)


def cnt_pinctrl(start_addr=0):
    # in_shiftdir = 1: new bits enter at the bottom of ISR -> after a single IN ISR = counter
    return pack_pinctrl_v1(out_count=0, set_count=0, start_addr=start_addr, in_shiftdir=1)


# 0: read, 1: send (+5 ticks wait), 2: read, 3: send, 4: stop
# Exactly 7 ticks between two reads: IN(1) + PUSH(1 + 5 delay)
CNT_DELTA_PROG = [IN_CNT(), with_delay(PUSH(block=1), 5), IN_CNT(), PUSH(block=1), JMP(4)]


@cocotb.test()
async def test_cycle_counter_delta(dut):
    """The difference of two reads is a count of CLOCKS not ticks: with clkdiv k, 7 ticks = 7k
    clocks. A single setup(): for each clkdiv the SM is stopped, reconfigured, starts from
    start_addr."""
    await setup(dut)
    await load_program(dut, CNT_DELTA_PROG)
    for k in (1, 3, 8):
        dut.sm_en.value = 0
        await configure(dut, [pack_clkdiv(k)] * NSM, [cnt_pinctrl()] + [0] * (NSM - 1))
        dut.sm_en.value = 0b0001
        a, b = await rx_read(dut, 0, 2)
        assert a <= CNT_MASK and b <= CNT_MASK, (hex(a), hex(b))
        assert (b - a) & CNT_MASK == 7 * k, f"clkdiv {k}: difference {(b - a) & CNT_MASK}, expected {7 * k}"


@cocotb.test()
async def test_cycle_counter_shared(dut):
    """Four SMs start on the same cycle and read at the same time: all see the same value
    (a single time axis). The counter runs independent of sm_en: the second read is larger."""
    await setup(dut)
    await load_program(dut, [IN_CNT(), PUSH(block=1), JMP(2)])
    await configure(dut, [pack_clkdiv(1)] * NSM, [cnt_pinctrl()] * NSM)
    await ClockCycles(dut.clk, 20)
    await FallingEdge(dut.clk)
    dut.sm_en.value = 0b1111
    vals = [(await rx_read(dut, sm, 1))[0] for sm in range(NSM)]
    assert len(set(vals)) == 1, [hex(v) for v in vals]
    assert vals[0] >= 20, f"counter must count since reset: {vals[0]}"


@cocotb.test()
async def test_cycle_counter_wrap(dut):
    """A read is the counter value at the clock where IN executes; it wraps at 24 bits.
    The counter is set to 2^24 - 4: the first read is exactly this value, the second 3 (7
    clocks later)."""
    await setup(dut)
    await load_program(dut, CNT_DELTA_PROG)
    await configure(dut, [pack_clkdiv(1)] * NSM, [cnt_pinctrl()] + [0] * (NSM - 1))
    start = CNT_MASK - 3
    dut.cycle_cnt.value = start              # on the falling edge: read on the next rising edge
    dut.sm_en.value = 0b0001
    a, b = await rx_read(dut, 0, 2)
    assert a == start, f"first read {a:#x}, expected {start:#x}"
    assert b == (start + 7) & CNT_MASK == 3, f"second read {b:#x} (no wrap?)"
