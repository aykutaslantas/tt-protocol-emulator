# SPDX-License-Identifier: Apache-2.0
"""fifo.v unit tests."""

import random
from collections import deque

import cocotb
from cocotb.clock import Clock
from cocotb.triggers import ClockCycles, FallingEdge

DEPTH = 4


async def setup(dut):
    cocotb.start_soon(Clock(dut.clk, 10, unit="ns").start())
    dut.push.value = 0
    dut.push_data.value = 0
    dut.pop.value = 0
    dut.clear_overflow.value = 0
    dut.rst_n.value = 0
    await ClockCycles(dut.clk, 3)
    dut.rst_n.value = 1
    await FallingEdge(dut.clk)


async def step(dut, push=0, data=0, pop=0, clear=0):
    """One clock cycle. Inputs are driven on the falling edge, applied on the rising edge;
    the function returns on the next falling edge (the outputs have settled)."""
    dut.push.value = push
    dut.push_data.value = data
    dut.pop.value = pop
    dut.clear_overflow.value = clear
    await FallingEdge(dut.clk)


def flags(dut):
    return int(dut.empty.value), int(dut.full.value), int(dut.overflow.value)


@cocotb.test()
async def test_order(dut):
    """Must read in the order written; FWFT: the first word is on the output as soon as it is
    written."""
    await setup(dut)
    vals = [0x1111_1111, 0x2222_2222, 0x3333_3333]

    await step(dut, push=1, data=vals[0])
    assert int(dut.pop_data.value) == vals[0], "FWFT: the first word must be on the output immediately"
    for v in vals[1:]:
        await step(dut, push=1, data=v)

    for v in vals:
        assert int(dut.empty.value) == 0
        assert int(dut.pop_data.value) == v, f"{int(dut.pop_data.value):#x} got, {v:#x} expected"
        await step(dut, pop=1)

    assert int(dut.empty.value) == 1


@cocotb.test()
async def test_full_empty(dut):
    """The empty/full flags must be correct at every fill level."""
    await setup(dut)
    assert flags(dut)[:2] == (1, 0), "Must be empty after reset"

    for i in range(DEPTH):
        await step(dut, push=1, data=i)
        expected_full = 1 if i == DEPTH - 1 else 0
        assert flags(dut)[:2] == (0, expected_full), f"{i + 1} words: wrong flags"

    for i in range(DEPTH):
        await step(dut, pop=1)
        expected_empty = 1 if i == DEPTH - 1 else 0
        assert flags(dut)[:2] == (expected_empty, 0), f"{i + 1} pops: wrong flags"


@cocotb.test()
async def test_overflow(dut):
    """A word written while full must be rejected, overflow must be sticky."""
    await setup(dut)
    for i in range(DEPTH):
        await step(dut, push=1, data=i)
    assert flags(dut) == (0, 1, 0)

    await step(dut, push=1, data=0xDEAD)               # write to a full FIFO
    assert int(dut.overflow.value) == 1, "Overflow flag was not set"
    assert int(dut.full.value) == 1

    for i in range(DEPTH):                             # contents must not be corrupted
        assert int(dut.pop_data.value) == i
        await step(dut, pop=1)
    assert int(dut.empty.value) == 1, "The rejected word got into the FIFO"

    assert int(dut.overflow.value) == 1, "Overflow must be sticky"
    await step(dut, clear=1)
    assert int(dut.overflow.value) == 0, "clear_overflow did not clear the flag"


@cocotb.test()
async def test_push_pop_same_cycle(dut):
    """Push + pop in the same cycle: when empty, half full and full."""
    await setup(dut)

    # When empty: pop is ignored, push happens
    await step(dut, push=1, data=0xA, pop=1)
    assert int(dut.empty.value) == 0
    assert int(dut.pop_data.value) == 0xA

    # When half full: both happen, the fill stays the same
    await step(dut, push=1, data=0xB)                  # FIFO: A, B
    await step(dut, push=1, data=0xC, pop=1)           # A leaves, C enters -> B, C
    assert int(dut.pop_data.value) == 0xB
    await step(dut, pop=1)
    assert int(dut.pop_data.value) == 0xC
    await step(dut, pop=1)
    assert int(dut.empty.value) == 1

    # When full: push is rejected (overflow), pop happens
    for i in range(DEPTH):
        await step(dut, push=1, data=i)
    await step(dut, push=1, data=0xEE, pop=1)
    assert int(dut.overflow.value) == 1
    assert int(dut.full.value) == 0, "Pop must happen, push must be rejected -> 3 words"


@cocotb.test()
async def test_random(dut):
    """Random push/pop, compared with a Python deque golden model."""
    await setup(dut)
    model = deque()
    model_ovf = False
    hits = {"empty": 0, "full": 0, "overflow": 0, "push_pop": 0}

    for block in range(20):
        p_push = random.uniform(0.2, 0.8)              # a different tendency in each block
        p_pop = random.uniform(0.2, 0.8)
        for _ in range(100):
            # 1) Is the hardware in the same state as the model?
            empty, full, ovf = flags(dut)
            assert empty == (len(model) == 0), "empty mismatch"
            assert full == (len(model) == DEPTH), "full mismatch"
            assert ovf == int(model_ovf), "overflow mismatch"
            if model:
                assert int(dut.pop_data.value) == model[0], "pop_data mismatch"

            # 2) Random inputs
            push = int(random.random() < p_push)
            pop = int(random.random() < p_pop)
            clear = int(random.random() < 0.05)
            data = random.getrandbits(32)

            # 3) Update the model (same rules as the hardware)
            do_push = push and len(model) < DEPTH
            do_pop = pop and len(model) > 0
            if push and len(model) == DEPTH:
                model_ovf = True
                hits["overflow"] += 1
            elif clear:
                model_ovf = False
            if do_push and do_pop:
                hits["push_pop"] += 1
            if do_pop:
                model.popleft()
            if do_push:
                model.append(data)
            hits["empty"] += len(model) == 0
            hits["full"] += len(model) == DEPTH

            # 4) Apply the same inputs to the hardware
            await step(dut, push=push, data=data, pop=pop, clear=clear)

    dut._log.info(f"Coverage: {hits}")
    for name, n in hits.items():
        assert n > 0, f"Random test never reached '{name}'"
