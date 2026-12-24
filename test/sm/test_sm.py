# SPDX-License-Identifier: Apache-2.0
"""sm.v unit tests. Python plays the instruction memory and the TX FIFO."""

from collections import deque

import cocotb
from cocotb.clock import Clock
from cocotb.triggers import ClockCycles, FallingEdge, RisingEdge, Timer

# ======================================================================
# Mini assembler: ISA v0 encoding
# ======================================================================
OP_JMP, OP_OUT, OP_PULL, OP_SET = 0x0, 0x3, 0x4, 0x7
DEST_PINS, DEST_X = 0b000, 0b001
COND_ALWAYS, COND_XDEC, COND_NOTX = 0b00, 0b01, 0b10
NOP = 0xF000  # reserved opcode -> NOP


def _enc(op, delay, operand):
    assert 0 <= delay <= 15 and 0 <= operand <= 0xFF
    return (op << 12) | (delay << 8) | operand


def SET_PINS(v, d=0):
    return _enc(OP_SET, d, (DEST_PINS << 5) | (v & 0x1F))


def SET_X(v, d=0):
    return _enc(OP_SET, d, (DEST_X << 5) | (v & 0x1F))


def OUT_PINS(n, d=0):
    return _enc(OP_OUT, d, (DEST_PINS << 5) | (n & 0x1F))


def OUT_X(n, d=0):
    return _enc(OP_OUT, d, (DEST_X << 5) | (n & 0x1F))


def PULL(d=0, block=1):
    return _enc(OP_PULL, d, block << 6)


def JMP(addr, cond=COND_ALWAYS, d=0):
    return _enc(OP_JMP, d, (cond << 6) | (addr & 0x3F))


# UART TX (8N1). 8 ticks per bit.
UART_PROG = [
    SET_PINS(1),             # 0: line idle = 1
    PULL(),                  # 1: loop: take a byte from the FIFO
    SET_PINS(0, d=6),        # 2: start bit (7 ticks)
    SET_X(7),                # 3:   + 1 tick = 8
    OUT_PINS(1, d=6),        # 4: bit: data bit (7 ticks)
    JMP(4, COND_XDEC),       # 5:   + 1 tick = 8
    SET_PINS(1, d=7),        # 6: stop bit (8 ticks)
    JMP(1),                  # 7: back to loop
]

# ======================================================================
# Test infrastructure
# ======================================================================
CFG_DEFAULTS = dict(
    clkdiv_int=1, clkdiv_frac=0,
    out_base=0, out_count=1,
    set_base=0, set_count=1,
    out_shiftdir=0, start_addr=0,
)


async def bus_model(dut, prog, fifo):
    """Instruction memory + TX FIFO model.

    On the falling edge: drive the instruction and FIFO state according to PC.
    On the rising edge: if the SM said tx_pop, remove one element from the FIFO.
    """
    while True:
        await FallingEdge(dut.clk)
        await Timer(1, unit="ns")    # prefetch: let the falling-edge inputs (en etc.) settle
        a = int(dut.imem_addr.value)
        dut.instr.value = prog[a] if a < len(prog) else NOP
        if fifo:
            dut.tx_empty.value = 0
            dut.tx_data.value = fifo[0]
        else:
            dut.tx_empty.value = 1
            dut.tx_data.value = 0
        await RisingEdge(dut.clk)
        if int(dut.tx_pop.value) == 1:
            fifo.popleft()


async def start_sm(dut, prog, fifo=None, period_ps=10_000, **cfg):
    """Clock, config, reset; then start the bus model and enable the SM."""
    c = dict(CFG_DEFAULTS)
    c.update(cfg)
    fifo = deque() if fifo is None else fifo

    cocotb.start_soon(Clock(dut.clk, period_ps, unit="ps").start())
    for name, value in c.items():
        getattr(dut, name).value = value
    dut.en.value = 0
    dut.wrap_en.value = 0
    dut.wrap_top.value = 0
    dut.wrap_bottom.value = 0
    dut.side_base.value = 0
    dut.side_count.value = 0
    dut.side_pindir.value = 0
    dut.side_opt.value = 0
    dut.release_on_disable.value = 0
    dut.cycle_cnt.value = 0
    dut.instr.value = NOP
    dut.tx_empty.value = 1
    dut.tx_data.value = 0

    dut.rst_n.value = 0
    await ClockCycles(dut.clk, 5)
    dut.rst_n.value = 1
    await ClockCycles(dut.clk, 2)

    cocotb.start_soon(bus_model(dut, prog, fifo))
    # Prefetch: the imem model must run before the SM is enabled so that instr_q is filled
    # with imem[start_addr] (on the real chip the host writes CTRL long after the program).
    await ClockCycles(dut.clk, 2, rising=False)
    dut.en.value = 1
    return fifo


async def sample_pins(dut, n, mask=0xFFFF):
    vals = []
    for _ in range(n):
        await RisingEdge(dut.clk)
        vals.append(int(dut.pins_out.value) & mask)
    return vals


def runs(seq):
    """[1,1,1,0,0] -> [[1,3],[0,2]]"""
    out = []
    for v in seq:
        if out and out[-1][0] == v:
            out[-1][1] += 1
        else:
            out.append([v, 1])
    return out


def distinct(seq):
    return [v for v, _ in runs(seq)]


def tx_bit(dut):
    return int(dut.pins_out.value) & 1


async def uart_receive_byte(dut, bit_cycles):
    """Read a UART frame (8N1) from pins_out[0]."""
    waited = 0
    while tx_bit(dut) == 0:                     # first let the line be idle (1)
        await RisingEdge(dut.clk)
        waited += 1
        assert waited < 4 * bit_cycles, "Line did not go idle (1)"
    waited = 0
    while tx_bit(dut) == 1:                     # wait for the start bit
        await RisingEdge(dut.clk)
        waited += 1
        assert waited < 4 * bit_cycles, "Start bit did not arrive"
    await ClockCycles(dut.clk, bit_cycles // 2)
    assert tx_bit(dut) == 0, "Start bit is not 0 in the middle"
    value = 0
    for i in range(8):
        await ClockCycles(dut.clk, bit_cycles)
        value |= tx_bit(dut) << i
    await ClockCycles(dut.clk, bit_cycles)
    assert tx_bit(dut) == 1, "Stop bit is not 1"
    return value


# ======================================================================
# Tests
# ======================================================================
@cocotb.test()
async def test_encoding(dut):
    """Does the mini assembler produce the hex values in the ISA v0 table?"""
    assert UART_PROG == [0x7001, 0x4040, 0x7600, 0x7027,
                         0x3601, 0x0044, 0x7701, 0x0001]


@cocotb.test()
async def test_set_and_delay(dut):
    """SET pins + delay: SET with [3] delay must take 4 ticks, SET + JMP 2 ticks."""
    prog = [
        SET_PINS(1, d=3),   # 0: pin=1, 1+3 = 4 ticks
        SET_PINS(0),        # 1: pin=0, 1 tick
        JMP(0),             # 2:        +1 tick (pin is still 0)
    ]
    await start_sm(dut, prog)
    r = runs(await sample_pins(dut, 40, mask=1))[1:-1]   # drop the half first/last run
    assert r, "Pin never changed"
    for value, length in r:
        expected = 4 if value == 1 else 2
        assert length == expected, f"pin={value} {length} tick surdu, {expected} bekleniyordu"


@cocotb.test()
async def test_jmp_xdec(dut):
    """SET x + JMP x--: with X=3 the loop must run 4 times (4 pulses)."""
    prog = [
        SET_X(3),               # 0
        SET_PINS(1),            # 1: loop
        SET_PINS(0),            # 1: loop
        JMP(1, COND_XDEC),      # 3
        JMP(4),                 # 4: stop (jump to itself)
    ]
    await start_sm(dut, prog)
    seq = await sample_pins(dut, 60, mask=1)
    pulses = sum(1 for a, b in zip(seq, seq[1:]) if a == 0 and b == 1)
    assert pulses == 4, f"{pulses} pulses, 4 expected"


@cocotb.test()
async def test_pull_stall(dut):
    """PULL must wait while the FIFO is empty; when data arrives it must write to the OUT pins."""
    prog = [
        PULL(),         # 0
        OUT_PINS(8),    # 1
        JMP(0),         # 2
    ]
    fifo = await start_sm(dut, prog, out_count=8)

    await ClockCycles(dut.clk, 30)                      # FIFO empty
    assert int(dut.pins_out.value) == 0x00
    assert int(dut.pc_o.value) == 0, "PC must not advance during a stall"

    fifo.append(0xA5)
    await ClockCycles(dut.clk, 10)
    assert int(dut.pins_out.value) & 0xFF == 0xA5
    assert len(fifo) == 0, "The word must be taken exactly once"

    fifo.append(0x3C)
    await ClockCycles(dut.clk, 10)
    assert int(dut.pins_out.value) & 0xFF == 0x3C


async def _shift_case(dut, word, shiftdir):
    prog = [
        PULL(),               # 0
        OUT_PINS(4, d=3),     # 1: first 4 bits
        OUT_PINS(4, d=3),     # 2: next 4 bits
        JMP(3),               # 3: stop
    ]
    await start_sm(dut, prog, deque([word]), out_count=4, out_shiftdir=shiftdir)
    seq = await sample_pins(dut, 30, mask=0xF)
    assert distinct(seq) == [0x0, 0xA, 0xB], f"Pin sequence: {[hex(v) for v in distinct(seq)]}"


@cocotb.test()
async def test_out_shift_right(dut):
    """Shift right (LSB first): 0x000000BA -> first 0xA, then 0xB."""
    await _shift_case(dut, 0x0000_00BA, shiftdir=0)


@cocotb.test()
async def test_out_shift_left(dut):
    """Shift left (MSB first): 0xAB000000 -> first 0xA, then 0xB."""
    await _shift_case(dut, 0xAB00_0000, shiftdir=1)


@cocotb.test()
async def test_uart_hello_fast(dut):
    """UART program, clkdiv=1 (8 clocks per bit): fast test."""
    msg = b"Hello\r\n"
    await start_sm(dut, UART_PROG, deque(msg), clkdiv_int=1)
    got = bytearray()
    for _ in msg:
        got.append(await uart_receive_byte(dut, bit_cycles=8))
    dut._log.info(f"Received: {bytes(got)!r}")
    assert bytes(got) == msg


@cocotb.test()
async def test_uart_hello_115200(dut):
    """Same program, real setting: 40 MHz, clkdiv = 43 + 103/256 -> 115200 baud."""
    msg = b"Hello\r\n"
    await start_sm(dut, UART_PROG, deque(msg), period_ps=25_000,
                   clkdiv_int=43, clkdiv_frac=103)
    got = bytearray()
    for _ in msg:
        got.append(await uart_receive_byte(dut, bit_cycles=round(40_000_000 / 115_200)))
    dut._log.info(f"Received: {bytes(got)!r}")
    assert bytes(got) == msg
