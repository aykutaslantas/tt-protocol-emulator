# SPDX-License-Identifier: Apache-2.0
"""
sm.v ISA v1 unit tests: WAIT, IN, PUSH, PINDIRS, JMP PIN and the UART RX program.

The test imitates imem (pc_o -> instr) and the FIFOs itself. All inputs change on the
falling edge of clk.
"""

import os
import random
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "common"))

import cocotb
from cocotb.clock import Clock
from cocotb.triggers import ClockCycles, FallingEdge, ReadOnly, RisingEdge, Timer

from protoemu import (NOP, SET_PINS, SET_X, OUT_PINDIRS, PULL, JMP, COND_PIN,
                      WAIT, WAIT_GPIO, WAIT_PIN, IN_PINS, IN_X, IN_NULL, PUSH,
                      SET_PINDIRS, UART_RX_PROG, UART_RX_TICKS_PER_BIT)


# ------------------------------------------------------------------
# Helpers
# ------------------------------------------------------------------
class Bench:
    def __init__(self, dut, prog):
        self.dut = dut
        self.prog = prog
        self.pins = 0                  # copy of pins_in
        self.pushes = []               # list of (rx_data)

    async def imem(self):
        """Combinational imem imitation: give the instruction at imem_addr (prefetch).
        imem_addr also depends on the inputs the test drives on the falling edge (JMP PIN ->
        pins_in), so it is read 1 ns AFTER the falling edge: inputs settled, rising edge 4 ns
        away."""
        while True:
            await FallingEdge(self.dut.clk)
            await Timer(1, unit="ns")
            a = int(self.dut.imem_addr.value)
            self.dut.instr.value = self.prog[a] if a < len(self.prog) else NOP

    async def rx_monitor(self):
        # rx_push and rx_data are COMBINATIONAL: the FIFO samples them on the rising edge with their
        # values from BEFORE the edge. The monitor must see the same values too: on the falling edge
        # (after imem gives the new instruction) and before the next rising edge.
        while True:
            await FallingEdge(self.dut.clk)
            await ReadOnly()
            if int(self.dut.rx_push.value):
                self.pushes.append(int(self.dut.rx_data.value))

    def set_pin(self, idx, v):
        if v:
            self.pins |= 1 << idx
        else:
            self.pins &= ~(1 << idx)
        self.dut.pins_in.value = self.pins


# setup() can be called several times in the same test: the clock starts once,
# the imem/monitor coroutines of the previous bench are cancelled.
_ctx = {"clk": None, "tasks": []}


async def setup(dut, prog, pins_init=0, **cfg):
    """Reset, config, then enable (config is written before enable)."""
    if _ctx["clk"] is None or _ctx["clk"].done():
        _ctx["clk"] = cocotb.start_soon(Clock(dut.clk, 10, unit="ns").start())
    for t in _ctx["tasks"]:
        t.cancel()
    _ctx["tasks"] = []
    b = Bench(dut, prog)
    b.pins = pins_init
    defaults = dict(clkdiv_int=1, clkdiv_frac=0, out_base=0, out_count=0, set_base=0,
                    set_count=1, out_shiftdir=0, start_addr=0, in_base=0, in_shiftdir=0,
                    jmp_pin=0, wrap_en=0, wrap_top=0, wrap_bottom=0,
                    side_base=0, side_count=0, side_pindir=0, side_opt=0,
                    release_on_disable=0, cycle_cnt=0)
    defaults.update(cfg)
    dut.rst_n.value = 0
    dut.en.value = 0
    for k, v in defaults.items():
        getattr(dut, k).value = v
    dut.tx_data.value = 0
    dut.tx_empty.value = 1
    dut.rx_full.value = 0
    dut.pins_in.value = b.pins
    dut.instr.value = NOP
    for _ in range(3):
        await FallingEdge(dut.clk)
    dut.rst_n.value = 1
    _ctx["tasks"] = [cocotb.start_soon(b.imem()), cocotb.start_soon(b.rx_monitor())]
    await ClockCycles(dut.clk, 2, rising=False)
    dut.en.value = 1
    return b


def pin_out(dut, n):
    return (int(dut.pins_out.value) >> n) & 1


def isr_model(isr, data, n, shiftdir):
    """Golden model of IN: shift the low n bits of data into ISR."""
    mask = (1 << n) - 1
    data &= mask
    if shiftdir:                                   # left: enters from the bottom
        return ((isr << n) | data) & 0xFFFFFFFF
    return ((isr >> n) | (data << (32 - n))) & 0xFFFFFFFF   # right: enters from the top


# ------------------------------------------------------------------
# Tests
# ------------------------------------------------------------------
@cocotb.test()
async def test_wait_absolute_and_relative(dut):
    """WAIT stalls until the condition holds; absolute and in_base-relative pin."""
    prog = [WAIT(1, 2, WAIT_GPIO),   # 0: wait until pin 2 = 1
            SET_PINS(1),             # 1
            WAIT(0, 1, WAIT_PIN),    # 2: wait until pin (in_base + 1) = 6 -> 0
            SET_PINS(0),             # 3
            JMP(4)]                  # 4: stop
    b = await setup(dut, prog, pins_init=1 << 6, in_base=5)

    await ClockCycles(dut.clk, 20, rising=False)
    assert int(dut.pc_o.value) == 0, "WAIT did not stall"
    assert pin_out(dut, 0) == 0

    b.set_pin(2, 1)
    await ClockCycles(dut.clk, 5, rising=False)
    assert pin_out(dut, 0) == 1, "WAIT 1 gpio 2 did not finish"

    await ClockCycles(dut.clk, 20, rising=False)
    assert int(dut.pc_o.value) == 2, "relative WAIT did not stall"

    b.set_pin(6, 0)
    await ClockCycles(dut.clk, 5, rising=False)
    assert pin_out(dut, 0) == 0, "WAIT 0 pin 1 (in_base=5 -> pin 6) did not finish"


@cocotb.test()
async def test_in_shift_both_directions(dut):
    """IN X / IN NULL / IN PINS, shift right and left; compared with the golden model."""
    for shiftdir in (0, 1):
        prog = [SET_X(0b10110),      # 0
                IN_X(5),             # 1
                IN_NULL(3),          # 2
                PUSH(),              # 3
                IN_PINS(4),          # 4: in_base = 4 -> pins_in[7:4]
                PUSH(),              # 5
                JMP(6)]              # 6: stop
        b = await setup(dut, prog, in_base=4, in_shiftdir=shiftdir)
        b.set_pin(4, 1)
        b.set_pin(6, 1)              # pins_in[7:4] = 0b0101
        await ClockCycles(dut.clk, 20, rising=False)

        isr = isr_model(0, 0b10110, 5, shiftdir)
        isr = isr_model(isr, 0, 3, shiftdir)
        exp1 = isr
        exp2 = isr_model(0, 0b0101, 4, shiftdir)     # PUSH clears ISR
        assert b.pushes == [exp1, exp2], \
            f"shiftdir={shiftdir}: {[hex(p) for p in b.pushes]} != {[hex(exp1), hex(exp2)]}"
        dut._log.info(f"shiftdir={shiftdir}: {[hex(p) for p in b.pushes]}")


@cocotb.test()
async def test_push_block_and_noblock(dut):
    """Full RX FIFO: block=1 stalls, block=0 still issues the push (the FIFO drops it)."""
    prog = [SET_X(1), IN_X(1), PUSH(block=1), SET_PINS(1), JMP(4)]
    b = await setup(dut, prog)
    dut.rx_full.value = 1
    await ClockCycles(dut.clk, 20, rising=False)
    assert b.pushes == [] and pin_out(dut, 0) == 0, "block=1 did not stall on a full FIFO"
    dut.rx_full.value = 0
    await ClockCycles(dut.clk, 5, rising=False)
    assert b.pushes == [0x80000000] and pin_out(dut, 0) == 1

    prog = [SET_X(1), IN_X(1), PUSH(block=0), SET_PINS(1), JMP(4)]
    b = await setup(dut, prog)
    dut.rx_full.value = 1
    await ClockCycles(dut.clk, 10, rising=False)
    assert b.pushes == [0x80000000], "block=0 did not issue the push"
    assert pin_out(dut, 0) == 1, "block=0 stalled"


@cocotb.test()
async def test_pindirs(dut):
    """pindirs is 0 at reset; SET PINDIRS and OUT PINDIRS; pins_oe = pindirs & mask."""
    prog = [JMP(1),                  # 0: wait a bit
            SET_PINDIRS(0b11),       # 1: pin 8, 9 -> drive
            SET_PINDIRS(0b01),       # 2: pin 9 -> release
            PULL(),                  # 3: tx_data = 0b10 -> OSR
            OUT_PINDIRS(2),          # 4: pin 8 -> release, pin 9 -> drive
            JMP(5)]                  # 5: stop
    b = await setup(dut, prog, clkdiv_int=4, set_base=8, set_count=2,
                    out_base=8, out_count=2)
    dut.tx_data.value = 0b10
    dut.tx_empty.value = 0

    seen = []
    for _ in range(40):
        await FallingEdge(dut.clk)
        oe = int(dut.pins_oe.value)
        if not seen or seen[-1] != oe:
            seen.append(oe)
    assert seen == [0x0000, 0x0300, 0x0100, 0x0200], [hex(s) for s in seen]


@cocotb.test()
async def test_jmp_pin(dut):
    """JMP PIN: jumps if pins_in[jmp_pin] = 1."""
    prog = [JMP(3, COND_PIN),        # 0
            SET_PINS(0),             # 1
            JMP(0),                  # 2
            SET_PINS(1),             # 3
            JMP(0)]                  # 4
    b = await setup(dut, prog, jmp_pin=3)
    await ClockCycles(dut.clk, 10, rising=False)
    assert pin_out(dut, 0) == 0
    b.set_pin(3, 1)
    await ClockCycles(dut.clk, 10, rising=False)
    assert pin_out(dut, 0) == 1
    b.set_pin(3, 0)
    await ClockCycles(dut.clk, 10, rising=False)
    assert pin_out(dut, 0) == 0


async def uart_send(dut, b, pin, byte, bit_cycles, stop=1):
    """Send an 8N1 byte on the pin (LSB first)."""
    bits = [0] + [(byte >> i) & 1 for i in range(8)] + [stop]
    for bit in bits:
        b.set_pin(pin, bit)
        await ClockCycles(dut.clk, bit_cycles, rising=False)
    b.set_pin(pin, 1)


@cocotb.test()
async def test_uart_rx(dut):
    """UART RX program: random bytes, bits 3 % too short and too long, framing error."""
    RX_PIN, CLKDIV = 6, 2
    NOMINAL = UART_RX_TICKS_PER_BIT * CLKDIV   # 32 clocks / bit

    for err in (0.0, -0.03, +0.03):
        bit_cycles = round(NOMINAL * (1 + err))
        b = await setup(dut, UART_RX_PROG, pins_init=1 << RX_PIN,   # line idles at 1
                        clkdiv_int=CLKDIV, in_base=RX_PIN, jmp_pin=RX_PIN, in_shiftdir=0)
        await ClockCycles(dut.clk, 3 * NOMINAL, rising=False)

        data = [random.randrange(256) for _ in range(16)]
        for byte in data:
            await uart_send(dut, b, RX_PIN, byte, bit_cycles)
            await ClockCycles(dut.clk, random.randrange(0, 3 * NOMINAL), rising=False)
        await ClockCycles(dut.clk, 2 * NOMINAL, rising=False)

        got = [(p >> 24) & 0xFF for p in b.pushes]
        dut._log.info(f"error {err:+.0%}, {bit_cycles} clk/bit: {bytes(got).hex()}")
        assert got == data, f"error {err:+.0%}: {bytes(got).hex()} != {bytes(data).hex()}"

    # Framing error: a byte with stop bit 0 is dropped, the next byte is received correctly
    b = await setup(dut, UART_RX_PROG, pins_init=1 << RX_PIN,
                    clkdiv_int=CLKDIV, in_base=RX_PIN, jmp_pin=RX_PIN, in_shiftdir=0)
    await ClockCycles(dut.clk, 3 * NOMINAL, rising=False)
    await uart_send(dut, b, RX_PIN, 0x55, NOMINAL, stop=0)
    await ClockCycles(dut.clk, 2 * NOMINAL, rising=False)
    await uart_send(dut, b, RX_PIN, 0xA7, NOMINAL)
    await ClockCycles(dut.clk, 2 * NOMINAL, rising=False)
    got = [(p >> 24) & 0xFF for p in b.pushes]

    assert got == [0xA7], f"framing: {bytes(got).hex()}"


async def uart_send_stream(dut, b, pin, data, bit_cycles):
    """Send bytes without a gap between them (like FTDI). bit_cycles may be fractional:
    bit boundaries are rounded from the total time, the rounding error does not accumulate."""
    t, now = 0.0, 0
    for byte in data:
        for bit in [0] + [(byte >> i) & 1 for i in range(8)] + [1]:
            b.set_pin(pin, bit)
            t += bit_cycles
            n = round(t) - now
            await ClockCycles(dut.clk, n, rising=False)
            now += n
    b.set_pin(pin, 1)


@cocotb.test()
async def test_uart_rx_back_to_back(dut):
    """UART RX, back-to-back bytes (no gap), bits 3 % too short and too long.
    Regression: the old program (stop @ 9.5 bit, return with JMP 0) saw the next start bit
    late with a fast transmitter here."""
    RX_PIN, CLKDIV = 6, 8                      # 128 clocks / bit: fine time resolution
    NOMINAL = UART_RX_TICKS_PER_BIT * CLKDIV

    for err in (-0.03, 0.0, +0.03):
        b = await setup(dut, UART_RX_PROG, pins_init=1 << RX_PIN,
                        clkdiv_int=CLKDIV, in_base=RX_PIN, jmp_pin=RX_PIN, in_shiftdir=0)
        await ClockCycles(dut.clk, 3 * NOMINAL + random.randrange(NOMINAL), rising=False)

        data = [random.randrange(256) for _ in range(32)]
        await uart_send_stream(dut, b, RX_PIN, data, NOMINAL * (1 + err))
        await ClockCycles(dut.clk, 2 * NOMINAL, rising=False)

        got = [(p >> 24) & 0xFF for p in b.pushes]
        dut._log.info(f"back-to-back, error {err:+.0%}: {bytes(got).hex()}")
        assert got == data, f"back-to-back, error {err:+.0%}: {bytes(got).hex()} != {bytes(data).hex()}"


@cocotb.test()
async def test_prefetch_first_instruction(dut):
    """Prefetch: on the first clock after the SM is enabled, the instruction at start_addr runs
    (same as v1). This test breaks if instr_q is not filled with imem[start_addr] while the SM
    is disabled."""
    prog = [JMP(0), JMP(1), JMP(2),
            SET_PINS(1),             # 3: start_addr
            JMP(4)]
    b = await setup(dut, prog, start_addr=3)     # the falling edge returns at F0 with en=1
    assert pin_out(dut, 0) == 0
    await ClockCycles(dut.clk, 1, rising=False)  # F1: SET executes at R1
    assert pin_out(dut, 0) == 1, "the instruction at start_addr did not run on the first clock"


@cocotb.test()
async def test_prefetch_imem_change_while_disabled(dut):
    """If imem changes while the SM is disabled, the NEW instruction runs on the first clock
    after enable."""
    prog = [SET_PINS(1), JMP(1)]
    b = await setup(dut, prog)
    await ClockCycles(dut.clk, 5, rising=False)
    assert pin_out(dut, 0) == 1
    dut.en.value = 0
    b.prog[0] = SET_PINS(0)                      # like the host's IMEM_WRITE
    await ClockCycles(dut.clk, 3, rising=False)
    assert pin_out(dut, 0) == 1                  # pins are held while disabled
    dut.en.value = 1
    await ClockCycles(dut.clk, 1, rising=False)
    assert pin_out(dut, 0) == 0, "old instruction ran (instr_q was not refreshed)"

# ------------------------------------------------------------------
# Wrap (EXECCTRL)
# ------------------------------------------------------------------
async def pc_trace(dut, n):
    """pc_o on n falling edges starting from the current falling edge.
    pc changes on the rising edge; the value read on the falling edge is the address of the
    next instruction.
    List = execute order (clkdiv 1: one tick per clock)."""
    t = []
    for i in range(n):
        if i:
            await FallingEdge(dut.clk)
        t.append(int(dut.pc_o.value))
    return t


@cocotb.test()
async def test_wrap_no_tick(dut):
    """Returning from wrap_top to wrap_bottom costs no extra tick: a 2-instruction loop = 2
    ticks."""
    prog = [SET_PINS(1),             # 0: wrap_bottom
            SET_PINS(0)]             # 1: wrap_top (no jmp)
    await setup(dut, prog, wrap_en=1, wrap_top=1, wrap_bottom=0)
    assert await pc_trace(dut, 8) == [0, 1] * 4
    # the pin changes every clock: period 2 clocks (the v1 loop with jmp would be 3)
    levels = []
    for _ in range(6):
        await FallingEdge(dut.clk)
        levels.append(pin_out(dut, 0))
    assert levels in ([1, 0] * 3, [0, 1] * 3), levels


@cocotb.test()
async def test_wrap_jmp_at_top(dut):
    """JMP at wrap_top: if not taken it wraps, if taken it goes to the target (jump wins)."""
    prog = [SET_PINS(0),             # 0: wrap_bottom
            JMP(4, COND_PIN),        # 1: wrap_top
            SET_PINS(1),             # 2: never runs if wrap is present
            JMP(2),                  # 3
            SET_PINS(1),             # 4: jump target
            JMP(4)]                  # 5
    # pin low: JMP not taken -> wrap_bottom (0) not pc+1 (2)
    await setup(dut, prog, jmp_pin=3, wrap_en=1, wrap_top=1, wrap_bottom=0)
    assert await pc_trace(dut, 6) == [0, 1, 0, 1, 0, 1]
    assert pin_out(dut, 0) == 0

    # pin high: JMP taken -> the target (4) not wrap
    await setup(dut, prog, pins_init=1 << 3, jmp_pin=3, wrap_en=1, wrap_top=1, wrap_bottom=0)
    assert await pc_trace(dut, 6) == [0, 1, 4, 5, 4, 5]


@cocotb.test()
async def test_wrap_disabled(dut):
    """wrap_en=0: v1 behavior (pc+1) even if wrap_top/wrap_bottom are filled in."""
    prog = [SET_PINS(1), SET_PINS(0)]            # NOP afterwards
    await setup(dut, prog, wrap_en=0, wrap_top=1, wrap_bottom=0)
    assert await pc_trace(dut, 6) == [0, 1, 2, 3, 4, 5]


@cocotb.test()
async def test_wrap_after_delay_and_stall(dut):
    """The instruction at wrap_top: PC stays there until delay and stall are over, then wraps."""
    prog = [SET_PINS(1, d=2),        # 0: wrap_bottom, 1 + 2 ticks
            WAIT(1, 3)]              # 1: wrap_top, stall until pin 3 is high
    b = await setup(dut, prog, wrap_en=1, wrap_top=1, wrap_bottom=0)
    # R1: SET, R2-R3: delay, R4..: WAIT stall (pin low) -> pc stays at 1
    assert await pc_trace(dut, 8) == [0, 1, 1, 1, 1, 1, 1, 1]
    b.set_pin(3, 1)
    # at the next rising edge WAIT passes and wraps
    await FallingEdge(dut.clk)
    assert await pc_trace(dut, 6) == [0, 1, 1, 1, 0, 1]

from protoemu import UART_RX_V2, UART_RX_V2_WRAP  # noqa: E402


@cocotb.test()
async def test_uart_rx_v2(dut):
    """UART RX v2 (wrap 9 -> 0, no copy of 10-12): timing must be the same as v1.
    Back-to-back stream, including the edges of the tolerance (v1 measurement: -5% .. +4%),
    then a framing error. If wrap added a tick to the return, the next start would be seen
    late with a fast transmitter (-4.5%)."""
    RX_PIN, CLKDIV = 6, 8                      # 128 clocks / bit
    NOMINAL = UART_RX_TICKS_PER_BIT * CLKDIV
    bot, top = UART_RX_V2_WRAP
    kw = dict(pins_init=1 << RX_PIN, clkdiv_int=CLKDIV, in_base=RX_PIN, jmp_pin=RX_PIN,
              in_shiftdir=0, wrap_en=1, wrap_top=top, wrap_bottom=bot)

    for err in (-0.045, -0.03, 0.0, +0.03, +0.035):
        b = await setup(dut, UART_RX_V2, **kw)
        await ClockCycles(dut.clk, 3 * NOMINAL + random.randrange(NOMINAL), rising=False)

        data = [random.randrange(256) for _ in range(32)]
        await uart_send_stream(dut, b, RX_PIN, data, NOMINAL * (1 + err))
        await ClockCycles(dut.clk, 2 * NOMINAL, rising=False)

        got = [(p >> 24) & 0xFF for p in b.pushes]
        dut._log.info(f"v2 back-to-back, error {err:+.1%}: {bytes(got).hex()}")
        assert got == data, f"v2 back-to-back, error {err:+.1%}: {bytes(got).hex()} != {bytes(data).hex()}"

    # Framing error: a byte with stop bit 0 is dropped (path: 7-8, does not enter wrap), the
    # next is correct
    b = await setup(dut, UART_RX_V2, **kw)
    await ClockCycles(dut.clk, 3 * NOMINAL, rising=False)
    await uart_send(dut, b, RX_PIN, 0x55, NOMINAL, stop=0)
    await ClockCycles(dut.clk, 2 * NOMINAL, rising=False)
    await uart_send(dut, b, RX_PIN, 0xA7, NOMINAL)
    await ClockCycles(dut.clk, 2 * NOMINAL, rising=False)
    got = [(p >> 24) & 0xFF for p in b.pushes]
    assert got == [0xA7], f"v2 framing: {bytes(got).hex()}"

# ------------------------------------------------------------------
# Side-set and release_on_disable (EXECCTRL [21:13])
# ------------------------------------------------------------------
def side_field(count, opt, s=0, delay=0, en=1):
    """Set up the [11:8] field according to the side-set table (isa-v2-proposal 4.1).
    count + opt bits are taken from the top: [11] en (if opt=1), then s1 s0, delay at the bottom."""
    nb = count + opt
    assert 0 <= delay < (1 << (4 - nb)), "delay overflows into the side bits"
    f = delay
    if count:
        f |= s << (4 - nb)
    if opt and en:
        f |= 1 << 3
    return f


def with_side(word, field):
    """Add the [11:8] field to an instruction whose delay is 0."""
    assert word & 0x0F00 == 0
    return word | (field << 8)


async def trace(dut, n, f):
    """The value of f() on the next n falling edges."""
    out = []
    for _ in range(n):
        await FallingEdge(dut.clk)
        out.append(f())
    return out


def run_lengths(seq):
    """[1,1,0,0,0] -> [(1,2),(0,3)]"""
    out = []
    for v in seq:
        if out and out[-1][0] == v:
            out[-1][1] += 1
        else:
            out.append([v, 1])
    return [tuple(r) for r in out]


def pins_field(dut, base, width):
    return (int(dut.pins_out.value) >> base) & ((1 << width) - 1)


def oe_bit(dut, n):
    return (int(dut.pins_oe.value) >> n) & 1


@cocotb.test()
async def test_sideset_basic(dut):
    """side_count=2: every instruction writes s1 s0 to side_base, side_base+1, on the same clock.
    The side pins are added to pins_mask."""
    f = lambda s: side_field(2, 0, s)
    prog = [with_side(SET_X(0), f(0b01)),
            with_side(SET_X(0), f(0b10)),
            with_side(SET_X(0), f(0b11)),
            with_side(JMP(3), f(0b00))]
    await setup(dut, prog, side_base=4, side_count=2)
    assert await trace(dut, 5, lambda: pins_field(dut, 4, 2)) == [0b01, 0b10, 0b11, 0, 0]
    assert int(dut.pins_mask.value) & 0x0030 == 0x0030, hex(int(dut.pins_mask.value))
    assert int(dut.pins_oe.value) == 0, "side pins must not be driven while pindirs is 0"


@cocotb.test()
async def test_sideset_delay_range(dut):
    """In every row of the table: side bits do not leak into delay, delay works fully with the
    remaining bits. Pin s0 changes on every instruction; the high and low runs are exactly
    (max_delay + 1) ticks."""
    for count, opt, max_delay in ((1, 0, 7), (2, 0, 3), (1, 1, 3), (2, 1, 1)):
        ones = (1 << count) - 1
        prog = [with_side(SET_X(0), side_field(count, opt, ones, max_delay)),
                with_side(JMP(0), side_field(count, opt, 0, max_delay))]
        await setup(dut, prog, side_base=4, side_count=count, side_opt=opt)
        r = run_lengths(await trace(dut, 12 * (max_delay + 1), lambda: pins_field(dut, 4, 1)))
        r = r[1:-1]                                    # drop the half first/last run
        assert r, f"count={count} opt={opt}: pin did not change"
        assert all(n == max_delay + 1 for _, n in r), f"count={count} opt={opt}: {r}"


@cocotb.test()
async def test_sideset_opt_enable(dut):
    """side_opt=1: an instruction with en=0 does not touch the side pin, one with en=1 writes it."""
    f = lambda s, en: side_field(1, 1, s, en=en)
    prog = [with_side(SET_X(0), f(1, 1)),      # 0: pin = 1
            with_side(SET_X(0), f(0, 0)),      # 1: en=0 -> pin stays 1
            with_side(SET_X(0), f(0, 1)),      # 2: pin = 0
            with_side(JMP(3), f(1, 0))]        # 3: en=0 -> pin stays 0 (even if s=1)
    await setup(dut, prog, side_base=4, side_count=1, side_opt=1)
    assert await trace(dut, 5, lambda: pins_field(dut, 4, 1)) == [1, 1, 0, 0, 0]


@cocotb.test()
async def test_sideset_pindir(dut):
    """side_pindir=1: side bits are written to pindirs, not pins (open drain).
    The pin value stays 0, only the output enable changes."""
    f = lambda s: side_field(1, 0, s)
    prog = [with_side(SET_X(0), f(1)),         # 0: pindirs[8] = 1 (pull the line)
            with_side(SET_X(0), f(0)),         # 1: pindirs[8] = 0 (release)
            with_side(JMP(2), f(0))]
    await setup(dut, prog, side_base=8, side_count=1, side_pindir=1)
    oe, val = [], []
    for _ in range(4):
        await FallingEdge(dut.clk)
        oe.append(oe_bit(dut, 8))
        val.append(pins_field(dut, 8, 1))
    assert oe == [1, 0, 0, 0], oe
    assert val == [0, 0, 0, 0], val


@cocotb.test()
async def test_sideset_issue_time_on_stall(dut):
    """Side-set is applied at ISSUE, it does not wait for the stall (I2C clock stretching).
    'wait 1 gpio 9 side 0': SCL (pin 9) is released first, then waited on. If it were
    execute-time, SCL would stay pulled and the expected level 1 would never come (deadlock)."""
    f = lambda s: side_field(1, 1, s)
    prog = [with_side(SET_X(0), f(1)),                   # 0: pull SCL
            with_side(WAIT(1, 9, WAIT_GPIO), f(0)),      # 1: release SCL, wait for SCL=1
            SET_PINS(1),                                 # 2: passed marker (pin 0)
            JMP(3)]
    b = await setup(dut, prog, side_base=9, side_count=1, side_opt=1, side_pindir=1)
    await FallingEdge(dut.clk)
    assert oe_bit(dut, 9) == 1, "SET side 1 did not pull SCL"
    for i in range(10):                                  # pin 9 low: WAIT stalls
        await FallingEdge(dut.clk)
        assert oe_bit(dut, 9) == 0, f"clock {i} of the stall: SCL is still pulled (execute-time?)"
        assert int(dut.pc_o.value) == 1 and pin_out(dut, 0) == 0, "WAIT did not stall"
    b.set_pin(9, 1)                                      # the slave released SCL
    await ClockCycles(dut.clk, 4, rising=False)
    assert pin_out(dut, 0) == 1, "WAIT did not pass"


@cocotb.test()
async def test_sideset_priority(dut):
    """If the same instruction writes the same pin with both SET and side, side-set wins
    (separately for pins and pindirs)."""
    f = lambda s: side_field(1, 0, s)
    # pins: SET group = side pin = pin 0
    prog = [with_side(SET_PINS(1), f(0)),      # SET 1, side 0 -> 0
            with_side(SET_PINS(0), f(1)),      # SET 0, side 1 -> 1
            with_side(JMP(2), f(1))]
    await setup(dut, prog, side_base=0, side_count=1)
    assert await trace(dut, 3, lambda: pin_out(dut, 0)) == [0, 1, 1]

    # pindirs: SET pindirs and side_pindir on the same pin (pin 8)
    prog = [with_side(SET_PINDIRS(1), f(0)),   # SET pindirs 1, side 0 -> 0
            with_side(SET_PINDIRS(0), f(1)),   # SET pindirs 0, side 1 -> 1
            with_side(JMP(2), f(1))]
    await setup(dut, prog, set_base=8, side_base=8, side_count=1, side_pindir=1)
    assert await trace(dut, 3, lambda: oe_bit(dut, 8)) == [0, 1, 1]


@cocotb.test()
async def test_sideset_reserved_and_no_wrap(dut):
    """side_count=3 and (side_opt=1, side_count=0) reserved: no side-set, delay has all 4 bits.
    The side pins do not overflow past 15."""
    for count, opt in ((3, 0), (3, 1), (0, 1)):
        prog = [SET_PINS(1, d=15), SET_PINS(0, d=15)]
        await setup(dut, prog, side_base=0, side_count=count, side_opt=opt,
                    wrap_en=1, wrap_top=1, wrap_bottom=0)   # 2-instruction loop
        r = run_lengths(await trace(dut, 80, lambda: pin_out(dut, 0)))[1:-1]
        assert r and all(n == 16 for _, n in r), f"count={count} opt={opt}: {r}"
        assert int(dut.pins_mask.value) == 0x0001, hex(int(dut.pins_mask.value))

    await setup(dut, [JMP(0)], side_base=15, side_count=2)
    assert int(dut.pins_mask.value) == 0x8001, hex(int(dut.pins_mask.value))  # no pin 16


@cocotb.test()
async def test_release_on_disable(dut):
    """release_on_disable=1: pins_oe = 0 while the SM is disabled, pindirs is kept (comes back
    on enable). release_on_disable=0: v1 behavior, a disabled SM keeps driving its pins."""
    prog = [SET_PINDIRS(1), JMP(1)]
    for rod in (1, 0):
        await setup(dut, prog, set_base=8, release_on_disable=rod)
        await ClockCycles(dut.clk, 3, rising=False)
        assert oe_bit(dut, 8) == 1
        dut.en.value = 0
        await Timer(1, unit="ns")
        assert oe_bit(dut, 8) == (0 if rod else 1), f"rod={rod}: oe while disabled={oe_bit(dut, 8)}"
        await ClockCycles(dut.clk, 3, rising=False)
        assert oe_bit(dut, 8) == (0 if rod else 1)
        dut.en.value = 1
        await Timer(1, unit="ns")                      # no instruction has run yet
        assert oe_bit(dut, 8) == 1, f"rod={rod}: pindirs korunmamis"
