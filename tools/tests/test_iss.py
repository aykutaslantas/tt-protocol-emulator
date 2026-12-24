# SPDX-License-Identifier: Apache-2.0
"""
ISS tests (pytest): python -m pytest tools/tests

The expected value of each test comes from a sentence in docs/isa.md (the section number is in the
test's docstring). The RTL is not looked at: comparing with the RTL is the job of the lockstep test.

  1. Configuration fields (isa.md 9.3, 9.4) and pin groups (8.2)
  2. Clock divider (3.1)
  3. Execute, delay, enable/disable (3.2, 3.3, 3.6, 5.8)
  4. FIFOs (7.1, 9.2)
  5. Input / output latency (3.7)
  6. Instructions (5.1 - 5.8), shift directions (6), output enable (8.3)
  7. Timing: stall + delay time (3.5), response time and min pulse (3.7)
  8. Wrap and EXECCTRL (3.8, 9.5, 9.6)
  9. Instruction register (3.2)
 10. Side-set and release_on_disable (3.6, 3.9, 9.6)
"""

import pathlib
import sys

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools"))

import asm                       # noqa: E402
import iss                       # noqa: E402
from iss import Sm               # noqa: E402

NOP = 0xF000                     # reserved opcode: a 1-tick NOP (isa.md 5.8)


def clkdiv(integer, frac=0):
    return (integer << 16) | (frac << 8)


def nop_sm(clkdiv_word=clkdiv(1), start=0, fill=NOP, **kw):
    """A running SM with the same word at every address (default NOP)."""
    sm = Sm(**kw)
    sm.imem_write(0, [fill] * iss.IMEM_WORDS)
    sm.set_clkdiv(clkdiv_word)
    sm.set_pinctrl(start << 17)
    sm.step()                    # one clock while disabled: pc <- start_addr
    sm.enable()
    return sm


def tick_cycles(sm, n):
    """Among the next n clocks, the ticks, numbered from 1 counting from enable."""
    return [i + 1 for i, st in enumerate(sm.run(n)) if st.tick]


# ======================================================================
# 1. Configuration fields
# ======================================================================
def test_pinctrl_fields():
    """isa.md 9.4: each field is read from its own bits."""
    word = (0x5 | (12 << 4) | (0x9 << 9) | (6 << 13) | (1 << 16) | (0x2A << 17)
            | (0xB << 23) | (0xD << 27) | (1 << 31))
    p = iss.PinCtrl.decode(word)
    assert (p.out_base, p.out_count, p.set_base, p.set_count) == (5, 12, 9, 6)
    assert (p.out_shiftdir, p.start_addr, p.in_base, p.jmp_pin, p.in_shiftdir) == \
        (1, 0x2A, 0xB, 0xD, 1)


def test_clkdiv_fields():
    """isa.md 9.3: [31:16] int, [15:8] frac, [7:0] ignored."""
    c = iss.ClkDiv.decode(0x1234_56FF)
    assert (c.integer, c.frac) == (0x1234, 0x56)


@pytest.mark.parametrize("base,count,mask", [
    (0, 1, 0x0001),
    (3, 4, 0x0078),
    (14, 4, 0xC000),             # the group does not wrap: 16, 17 are not included (isa.md 8.2)
    (0, 16, 0xFFFF),
    (0, 0, 0x0000),
])
def test_group_mask(base, count, mask):
    assert iss._group_mask(base, count) == mask


def test_out_count_above_16_acts_as_16():
    """isa.md 8.2: out_count above 16 acts like 16."""
    p = iss.PinCtrl.decode(31 << 4)
    assert p.out_mask == 0xFFFF


# ======================================================================
# 2. Clock divider
# ======================================================================
@pytest.mark.parametrize("integer", [0, 1])
def test_divider_every_clock(integer):
    """isa.md 3.1: clkdiv_int 0 or 1, frac 0: tick on every clock."""
    sm = nop_sm(clkdiv(integer))
    assert tick_cycles(sm, 5) == [1, 2, 3, 4, 5]


def test_divider_integer():
    """isa.md 3.1: with frac 0 every period is exactly clkdiv_int clocks; the first tick is at the
    clkdiv_int-th clock."""
    sm = nop_sm(clkdiv(3))
    assert tick_cycles(sm, 12) == [3, 6, 9, 12]


def test_divider_frac_ignored_when_int_zero():
    """isa.md 3.1 table: clkdiv_int 0, whatever frac is, tick on every clock."""
    sm = nop_sm(clkdiv(0, 0x80))
    assert tick_cycles(sm, 6) == [1, 2, 3, 4, 5, 6]


@pytest.mark.parametrize("integer,frac", [(1, 0x40), (2, 0x80), (65, 26), (3, 0xFF)])
def test_divider_fractional_average(integer, frac):
    """isa.md 3.1: the periods are int and int+1; the average of 256 ticks is exactly int +
    frac/256."""
    sm = nop_sm(clkdiv(integer, frac))
    ticks = tick_cycles(sm, 256 * (integer + 1) + 10)[:257]
    periods = [b - a for a, b in zip(ticks, ticks[1:])]
    assert set(periods) <= {integer, integer + 1}
    assert sum(periods) == 256 * integer + frac


def test_divider_edge_deviation_below_one_clock():
    """isa.md 3.1: the deviation of a single tick from its ideal position is less than 1 clock."""
    integer, frac = 2, 0x55
    sm = nop_sm(clkdiv(integer, frac))
    ticks = tick_cycles(sm, 2000)
    period = integer + frac / 256
    first = ticks[0]
    for k, t in enumerate(ticks):
        assert abs(t - (first + k * period)) < 1


def test_divider_restarts_after_disable():
    """isa.md 3.1: while disabled the divider is in its initial state; on enable the first tick is
    again at the clkdiv_int-th clock."""
    sm = nop_sm(clkdiv(4))
    sm.run(6)                    # at tick 4, counter in the middle
    sm.enable(False)
    sm.run(3)
    sm.enable()
    assert tick_cycles(sm, 8) == [4, 8]


# ======================================================================
# 3. Execute, delay, enable/disable
# ======================================================================
def test_nop_executes_every_tick():
    """isa.md 3.2, 5.8: 0xF000 is a one-tick NOP; pc increments every tick."""
    sm = nop_sm(clkdiv(1))
    pcs = [st.pc for st in sm.run(4)]
    assert pcs == [1, 2, 3, 4]


def test_delay_reserved_opcode_16_ticks():
    """isa.md 5.8: 0xFF00 waits 16 ticks (1 execute + 15 delay)."""
    sm = nop_sm(clkdiv(1), fill=0xFF00)
    states = sm.run(48)
    exec_cycles = [i + 1 for i, st in enumerate(states) if st.executed]
    assert exec_cycles == [1, 17, 33]
    assert [st.delay for st in states[:3]] == [15, 14, 13]


def test_delay_counts_ticks_not_clocks():
    """isa.md 3.3: the delay counter decrements on ticks; clkdiv 3 and delay 2 -> one execute in 9
    clocks."""
    sm = nop_sm(clkdiv(3), fill=0xF200)
    exec_cycles = [i + 1 for i, st in enumerate(sm.run(30)) if st.executed]
    assert exec_cycles == [3, 12, 21, 30]


def test_pc_wraps_modulo_64():
    """isa.md 5: pc = pc + 1 (modulo 64)."""
    sm = nop_sm(start=62)
    assert [st.pc for st in sm.run(3)] == [63, 0, 1]


def test_disabled_pc_follows_start_addr():
    """isa.md 3.6: while disabled pc = start_addr on every clock; delay is cleared."""
    sm = nop_sm(clkdiv(1), fill=0xF500)
    sm.run(2)
    assert sm.state.delay > 0
    sm.enable(False)
    sm.set_pinctrl(17 << 17)
    st = sm.step()
    assert (st.pc, st.delay, st.tick, st.executed) == (17, 0, False, False)


def test_enable_starts_at_start_addr():
    """isa.md 3.6: on enable the instruction at start_addr runs on the first tick."""
    sm = nop_sm(clkdiv(2), start=40)
    st1, st2 = sm.run(2)
    assert (st1.executed, st1.pc) == (False, 40)
    assert (st2.executed, st2.pc) == (True, 41)


def test_unloaded_instruction_raises():
    """isa.md 2.3: imem is not reset; running an address that was not loaded is an error in the
    model."""
    sm = Sm()
    sm.imem_write(0, NOP)
    sm.enable()
    sm.step()
    with pytest.raises(iss.IssError, match="address 1 was never loaded"):
        sm.step()


def test_reset_values():
    """isa.md 2.1, 9.1: at reset the registers are 0, SM disabled; imem is kept."""
    sm = nop_sm()
    sm.run(5)
    sm.reset()
    st = sm.step()
    assert (st.pc, st.x, st.osr, st.isr, st.pins, st.pindirs, st.delay) == (0, 0, 0, 0, 0, 0, 0)
    assert not st.en and sm.clkdiv_word == 0 and sm.pinctrl_word == 0
    assert sm.imem[0] == NOP


# ======================================================================
# 4. FIFOs (host side)
# ======================================================================
def push_words(sm, words):
    for w in words:
        sm.tx_push(w)
        sm.step()


def test_tx_fifo_depth_and_overflow():
    """isa.md 7.1: 4 words; a word written to a full FIFO is dropped, overflow is set."""
    sm = Sm()
    push_words(sm, [1, 2, 3, 4])
    assert (sm.state.tx_level, sm.state.tx_overflow) == (4, False)
    push_words(sm, [5])
    assert (sm.state.tx_level, sm.state.tx_overflow) == (4, True)
    assert list(sm.tx.words) == [1, 2, 3, 4]


def test_overflow_write_one_to_clear():
    """isa.md 9.2: the overflow flag is cleared by writing 1."""
    sm = Sm()
    push_words(sm, [0] * 5)
    sm.clear_tx_overflow()
    assert sm.step().tx_overflow is False


def test_overflow_and_clear_same_clock_stays_set():
    """isa.md 9.2: new overflow + clear on the same clock: the flag stays set."""
    sm = Sm()
    push_words(sm, [0] * 5)
    sm.clear_tx_overflow()
    sm.tx_push(9)
    assert sm.step().tx_overflow is True


def test_rx_pop_empty_returns_none():
    """isa.md 7.3: reading an empty FIFO returns 0 and does not pop (model: None)."""
    sm = Sm()
    assert sm.rx_pop() is None


def test_one_host_write_per_clock():
    sm = Sm()
    sm.tx_push(1)
    with pytest.raises(iss.IssError):
        sm.tx_push(2)


# ======================================================================
# 5. Input / output latency
# ======================================================================
@pytest.mark.parametrize("latency", [0, 1, 2, 3])
def test_input_latency(latency):
    """isa.md 3.7: the SM sees a change at the pad input_latency edges later.
    (0: sm.v level; 2: chip; 3: in the future if needed)"""
    sm = Sm(input_latency=latency)
    seen = [sm.step(0x0001 if c >= 5 else 0).pins_in for c in range(12)]
    assert seen.index(0x0001) == 5 + latency


def test_invalid_latency_rejected():
    with pytest.raises(ValueError):
        Sm(input_latency=-1)
    with pytest.raises(ValueError):
        Sm(output_latency=2)


# ======================================================================
# 6. Instructions
# ======================================================================
def pinctrl(out_base=0, out_count=0, set_base=0, set_count=0, out_shiftdir=0,
            start_addr=0, in_base=0, jmp_pin=0, in_shiftdir=0):
    """SMn_PINCTRL word, from the fields in isa.md 9.4."""
    return (out_base | (out_count << 4) | (set_base << 9) | (set_count << 13)
            | (out_shiftdir << 16) | (start_addr << 17) | (in_base << 23)
            | (jmp_pin << 27) | (in_shiftdir << 31))


def make(source, clk=clkdiv(1), input_latency=0, output_latency=1, execctrl=None,
         side_base=0, release_on_disable=False, **pc_fields):
    """Loads the program with the assembler, keeps the SM disabled for one clock and enables it.
    input_latency=0: pins_in is directly the value the SM sees (for the instruction tests).
    execctrl: if not given, from the program's .wrap_target / .wrap / .side_set, with side_base and
    release_on_disable (0 if none)."""
    prog = asm.assemble(source)
    sm = Sm(input_latency=input_latency, output_latency=output_latency)
    sm.imem_write(0, prog.words)
    sm.set_clkdiv(clk)
    sm.set_pinctrl(pinctrl(**pc_fields))
    if execctrl is None:
        execctrl = prog.execctrl_for(side_base, release_on_disable)
    sm.set_execctrl(execctrl)
    sm.step()
    sm.enable()
    return sm


def execute(sm, n=1, pins=0):
    """step() until n instructions have executed; the last state."""
    done = 0
    for _ in range(10_000):
        st = sm.step(pins)
        done += st.executed
        if done == n:
            return st
    raise AssertionError("instructions did not execute")


HALT = "halt: jmp halt"


# ---------------- JMP (isa.md 5.1) ----------------
@pytest.mark.parametrize("x,taken", [(0, False), (1, True), (5, True)])
def test_jmp_x_dec(x, taken):
    """isa.md 5.1: x-- -> jumps if x != 0; with the x from before the decrement; x decrements in
    every case."""
    sm = make(f"set x, {x}\n jmp x--, far\n nop: set pins, 0\n far: {HALT}")
    st = execute(sm, 2)
    assert st.pc == (3 if taken else 2)
    assert st.x == (x - 1) & 0xFFFF_FFFF


def test_jmp_x_dec_wraps_to_all_ones():
    """isa.md 5.1: with x = 0 jmp x-- does not jump and x becomes 0xFFFFFFFF."""
    sm = make(f"set x, 0\n jmp x--, 0\n {HALT}")
    assert execute(sm, 2).x == 0xFFFF_FFFF


@pytest.mark.parametrize("x,taken", [(0, True), (3, False)])
def test_jmp_not_x(x, taken):
    """isa.md 5.1: !x -> jumps if x == 0, x does not change."""
    sm = make(f"set x, {x}\n jmp !x, far\n set pins, 0\n far: {HALT}")
    st = execute(sm, 2)
    assert (st.pc, st.x) == ((3 if taken else 2), x)


@pytest.mark.parametrize("level", [0, 1])
def test_jmp_pin_physical(level):
    """isa.md 5.1, 8.2: jmp pin looks at the physical jmp_pin, not in_base."""
    sm = make(f"jmp pin, far\n set pins, 0\n far: {HALT}", jmp_pin=9, in_base=4)
    st = execute(sm, 1, pins=level << 9)
    assert st.pc == (2 if level else 1)


def test_loop_runs_n_plus_one_times():
    """isa.md 5.1: set x, N ... jmp x--, top runs the body N + 1 times."""
    sm = make("set x, 3\n top: in null, 1\n jmp x--, top\n" + HALT, in_shiftdir=1)
    states = sm.run(40)
    body = sum(1 for st, prev in zip(states[1:], states) if prev.pc == 1 and st.executed)
    assert body == 4


# ---------------- WAIT (isa.md 5.2) ----------------
def test_wait_gpio_absolute():
    """isa.md 5.2: gpio -> physical pin; stalls until the level comes, pc does not change."""
    sm = make(f"wait 1 gpio 6\n {HALT}", in_base=3)
    for _ in range(5):
        st = sm.step(1 << 9)                 # in_base + 6 = 9: wrong pin
        assert (st.stalled, st.pc) == (True, 0)
    assert sm.step(1 << 6).executed


def test_wait_pin_relative_wraps_mod_16():
    """isa.md 5.2: pin -> (in_base + idx) mod 16."""
    sm = make(f"wait 1 pin 3\n {HALT}", in_base=14)
    assert sm.step(0).stalled
    assert sm.step(1 << 1).executed          # (14 + 3) mod 16 = 1


def test_wait_reserved_source_never_stalls():
    """isa.md 5.2: src 1x reserved: never stalls."""
    sm = Sm(input_latency=0)
    sm.imem_write(0, [0x1000 | (1 << 7) | (0b10 << 5) | 2, 0x0001])
    sm.enable()
    assert sm.step(0).executed


def test_wait_is_level_not_edge():
    """isa.md 5.2: WAIT looks at the level; if the pin is already at the level it passes
    immediately."""
    sm = make(f"wait 0 pin 0\n {HALT}")
    assert sm.step(0).executed


# ---------------- IN (isa.md 5.3, 6.2) ----------------
def test_in_pins_from_in_base():
    """isa.md 5.3: bit 0 = pin in_base, bit 1 = in_base + 1 ..."""
    sm = make(f"in pins, 4\n {HALT}", in_base=5, in_shiftdir=1)
    assert execute(sm, 1, pins=0b1011 << 5).isr == 0b1011


def test_in_pins_does_not_wrap():
    """isa.md 5.3: in pins does not wrap, pins above 15 read as 0."""
    sm = make(f"in pins, 4\n {HALT}", in_base=14, in_shiftdir=1)
    assert execute(sm, 1, pins=0xFFFF).isr == 0b0011


@pytest.mark.parametrize("src,expected", [("x", 0b10110), ("null", 0)])
def test_in_x_and_null(src, expected):
    sm = make(f"set x, 22\n in {src}, 5\n {HALT}", in_shiftdir=1)
    assert execute(sm, 2).isr == expected


def test_in_reserved_source_reads_zero():
    """isa.md 5.3: a reserved source gives 0."""
    sm = Sm(input_latency=0)
    sm.set_pinctrl(pinctrl(in_shiftdir=1))
    sm.imem_write(0, [0x2000 | (0b111 << 5) | 3, 0x0001])   # in <reserved>, 3
    sm.isr = 0b1
    sm.enable()
    assert execute(sm, 1, pins=0xFFFF).isr == 0b1000


IN_CNT = 0x2000 | (0b010 << 5)            # in cnt, n (not in the assembler yet)


def cnt_sm(*words, clk=clkdiv(1)):
    sm = Sm(input_latency=0)
    sm.set_clkdiv(clk)
    sm.set_pinctrl(pinctrl(in_shiftdir=1))
    sm.imem_write(0, list(words) + [0x0000 | len(words)])     # halt at the end
    sm.enable()
    return sm


def test_in_cnt_reads_cycle_cnt_input():
    """IN source 010: shared cycle counter, given to step() from outside."""
    sm = cnt_sm(IN_CNT | 24)
    assert sm.step(cycle_cnt=0x12_3456).isr == 0x12_3456


def test_in_cnt_is_24_bits():
    """The counter is 24 bits: in cnt, 32 reads the upper 8 bits as 0."""
    sm = cnt_sm(IN_CNT | 0)
    assert sm.step(cycle_cnt=0xFFFF_FFFF).isr == 0x00FF_FFFF


def test_in_cnt_default_is_zero():
    sm = cnt_sm(IN_CNT | 8)
    sm.isr = 0xFF
    assert sm.step().isr == 0xFF00


def test_in_cnt_value_of_executing_clock():
    """The value read is the value at the clock where IN executes: the clocks that pass in
    delay and in the divider are not counted."""
    sm = cnt_sm(IN_CNT | 24 | (2 << 8), IN_CNT | 24, clk=clkdiv(3))
    cnt, got = 100, []
    for _ in range(40):
        st = sm.step(cycle_cnt=cnt)
        if st.executed and len(got) < 2:
            got.append((cnt, st.isr & 0xFF_FFFF))
        cnt += 1
    (c0, v0), (c1, v1) = got
    assert (v0, v1) == (c0, c1)
    assert c1 - c0 == 3 * 3                   # 1 + 2 delay ticks, 3 clocks per tick


def test_in_shift_right_byte_lands_in_top():
    """isa.md 6.2: shift right, 8 x in pins, 1 -> byte isr[31:24], the first bit at bit 24."""
    bits = [1, 1, 0, 1, 0, 0, 1, 0]          # 0x4B, LSB first
    sm = make("set x, 7\n l: in pins, 1\n jmp x--, l\n" + HALT)
    sm.step()                                # set x
    for b in bits:
        execute(sm, 2, pins=b)
    assert sm.isr >> 24 == 0x4B and sm.isr & 0xFF_FFFF == 0


def test_in_shift_left_byte_lands_in_bottom():
    """isa.md 6.2: shift left -> byte isr[7:0], the first bit at bit 7 (MSB first)."""
    bits = [0, 1, 0, 0, 1, 0, 1, 1]          # 0x4B, MSB first
    sm = make("set x, 7\n l: in pins, 1\n jmp x--, l\n" + HALT, in_shiftdir=1)
    sm.step()
    for b in bits:
        execute(sm, 2, pins=b)
    assert sm.isr == 0x4B


@pytest.mark.parametrize("shiftdir", [0, 1])
def test_in_32_replaces_isr(shiftdir):
    """isa.md 6.3: IN 32 bits (n = 0) replaces ISR completely with the source."""
    sm = make(f"set x, 19\n in x, 32\n {HALT}", in_shiftdir=shiftdir)
    sm.isr = 0xDEAD_BEEF
    assert execute(sm, 2).isr == 19


# ---------------- OUT (isa.md 5.4, 6.1) ----------------
def out_sequence(shiftdir, word, n_out=8):
    sm = make("pull\n set x, 7\n l: out pins, 1\n jmp x--, l\n" + HALT,
              out_base=2, out_count=1, out_shiftdir=shiftdir)
    sm.tx_push(word)
    execute(sm, 2)
    seq = []
    for _ in range(n_out):
        seq.append((execute(sm, 1).pins >> 2) & 1)
        execute(sm, 1)
    return seq


def test_out_lsb_first_example():
    """isa.md 6.1: out_shiftdir 0, byte 0x4B -> 1, 1, 0, 1, 0, 0, 1, 0."""
    assert out_sequence(0, 0x4B) == [1, 1, 0, 1, 0, 0, 1, 0]


def test_out_msb_first():
    """isa.md 6.1: out_shiftdir 1, byte in [31:24] -> MSB first."""
    assert out_sequence(1, 0x4B << 24) == [0, 1, 0, 0, 1, 0, 1, 1]


def test_out_pins_group_only():
    """isa.md 5.4: data bit 0 -> out_base; bits beyond out_count are dropped; pins outside the group
    do not change."""
    sm = make(f"set pins, 1\n pull\n out pins, 8\n {HALT}",
              set_base=0, set_count=1, out_base=4, out_count=3)
    sm.tx_push(0xFF)
    st = execute(sm, 3)
    assert st.pins == (0b111 << 4) | 0b1
    assert st.osr == 0


def test_out_x_and_osr_shift():
    sm = make(f"pull\n out x, 12\n {HALT}")
    sm.tx_push(0x1234_5678)
    st = execute(sm, 2)
    assert (st.x, st.osr) == (0x678, 0x0001_2345)


@pytest.mark.parametrize("shiftdir", [0, 1])
def test_out_32_empties_osr(shiftdir):
    """isa.md 6.3: OUT 32 moves the whole OSR, OSR becomes 0."""
    sm = make(f"pull\n out x, 32\n {HALT}", out_shiftdir=shiftdir)
    sm.tx_push(0xCAFE_F00D)
    st = execute(sm, 2)
    assert (st.x, st.osr) == (0xCAFE_F00D, 0)


def test_out_reserved_dest_still_shifts():
    """isa.md 5.4: reserved destination: no effect but OSR still shifts."""
    sm = Sm(input_latency=0)
    sm.imem_write(0, [0x4040, 0x3000 | (0b010 << 5) | 4, 0x0002])     # pull ; out rsv, 4
    sm.tx_push(0xAB)
    sm.enable()
    st = execute(sm, 2)
    assert (st.osr, st.x, st.pins, st.pindirs) == (0xA, 0, 0, 0)


def test_out_pindirs():
    sm = make(f"pull\n out pindirs, 4\n {HALT}", out_base=8, out_count=4)
    sm.tx_push(0b1010)
    assert execute(sm, 2).pindirs == 0b1010 << 8


# ---------------- PULL / PUSH (isa.md 5.5, 5.6, 7) ----------------
def test_pull_blocking_stalls_until_word():
    """isa.md 5.5: blocking PULL stalls while TX is empty; when the host puts a word it takes it on
    the next edge (FWFT)."""
    sm = make(f"pull\n {HALT}")
    for _ in range(3):
        assert sm.step().stalled
    sm.tx_push(0x55)
    assert sm.step().stalled                 # word written on this edge; the SM still sees empty
    st = sm.step()
    assert (st.executed, st.osr, st.tx_level) == (True, 0x55, 0)


def test_pull_noblock_empty_copies_x():
    """isa.md 5.5: noblock PULL, TX empty -> osr = x, no pop."""
    sm = make(f"set x, 9\n pull noblock\n {HALT}")
    assert execute(sm, 2).osr == 9


def test_push_value_and_clear():
    """isa.md 5.6: the pushed value is the ISR from before the clear; then isr = 0."""
    sm = make(f"set x, 21\n in x, 32\n push\n {HALT}")
    st = execute(sm, 3)
    assert (st.isr, st.rx_level, sm.rx_pop()) == (0, 1, 21)


def test_push_blocking_stalls_when_full():
    """isa.md 5.6: blocking PUSH stalls while RX is full."""
    sm = make("l: push\n jmp l")
    states = sm.run(20)
    assert states[-1].rx_level == 4 and states[-1].stalled and not states[-1].rx_overflow
    sm.rx_pop()
    sm.step()                                # the pop is on this edge
    assert sm.step().executed


def test_push_noblock_full_drops_and_sets_overflow():
    """isa.md 5.6: noblock PUSH to a full FIFO: the word is dropped, overflow, isr = 0."""
    sm = make("l: set x, 3\n in x, 32\n push noblock\n jmp l")
    pushes = [st for st in sm.run(40) if st.executed and st.pc == 3]   # right after the push
    assert len(pushes) > 5
    assert all(st.isr == 0 for st in pushes)
    assert [st.rx_level for st in pushes[:5]] == [1, 2, 3, 4, 4]
    assert [st.rx_overflow for st in pushes[:5]] == [False] * 4 + [True]


def test_tx_full_write_and_pull_same_clock():
    """isa.md 7.1: a write to a full FIFO is rejected even if a read happens on the same clock."""
    sm = make(f"pull\n {HALT}")
    sm.enable(False)
    push_words(sm, [1, 2, 3, 4])
    sm.enable()
    sm.tx_push(5)                            # the SM is doing a pull on this edge
    st = sm.step()
    assert (st.executed, st.osr, st.tx_level, st.tx_overflow) == (True, 1, 3, True)
    assert list(sm.tx.words) == [2, 3, 4]


# ---------------- SET (isa.md 5.7) ----------------
def test_set_pins_group():
    sm = make(f"set pins, 0b10110\n {HALT}", set_base=3, set_count=5)
    assert execute(sm, 1).pins == 0b10110 << 3


def test_set_large_group_upper_pins_zero():
    """isa.md 5.7: v is 5 bits: in a 7-pin group the 5th and 6th pins are always written 0."""
    sm = make(f"set pins, 31\n {HALT}", set_base=0, set_count=7)
    sm.pins = 0x7F
    assert execute(sm, 1).pins == 0x1F


def test_set_reserved_dest_no_effect():
    sm = Sm(input_latency=0)
    sm.set_pinctrl(pinctrl(set_count=5))
    sm.imem_write(0, [0x7000 | (0b011 << 5) | 31, 0x0001])
    sm.enable()
    st = execute(sm, 1)
    assert (st.pins, st.pindirs, st.x) == (0, 0, 0)


# ---------------- Reserved opcode, output enable ----------------
@pytest.mark.parametrize("opcode", [0x5, 0x6, 0x8, 0xC, 0xF])
def test_reserved_opcode_is_nop(opcode):
    """isa.md 5.8: reserved opcode: nothing changes except pc and delay."""
    sm = Sm(input_latency=0)
    sm.imem_write(0, [(opcode << 12) | 0x2FF, 0x0001])
    sm.enable()
    st = sm.step(0xFFFF)
    assert (st.pc, st.delay, st.x, st.osr, st.isr, st.pins, st.pindirs) == (1, 2, 0, 0, 0, 0, 0)


def test_output_enable_needs_group():
    """isa.md 8.3: pins_oe = pindirs & (out_mask | set_mask)."""
    sm = make(f"pull\n out pindirs, 16\n {HALT}", out_base=0, out_count=4,
              set_base=10, set_count=2)
    sm.tx_push(0xFFFF)
    st = execute(sm, 2)
    assert st.pindirs == 0x000F              # out pindirs writes only to its own group
    sm.pindirs = 0xFFFF
    assert sm.step().oe == 0x0C0F


# ======================================================================
# 7. Timing
# ======================================================================
def test_output_latency():
    """isa.md 3.7: the pad changes 1 clock after the SM register; with output_latency=0 at the same
    time."""
    for lat in (1, 0):
        sm = make(f"set pindirs, 1\n set pins, 1\n {HALT}", set_count=1, output_latency=lat)
        states = sm.run(4)
        sm_edge = next(i for i, st in enumerate(states) if st.pins)
        pad_edge = next(i for i, st in enumerate(states) if st.pad_out)
        assert pad_edge - sm_edge == lat


def test_duration_stall_plus_delay():
    """isa.md 3.5 example: wait 1 pin 1 [4], pin low for 50 ticks -> 50 + 1 + 4 = 55 ticks."""
    sm = make(f"wait 1 pin 1 [4]\n {HALT}")
    for _ in range(50):
        assert sm.step(0).stalled
    st = sm.step(0b10)
    assert st.executed
    assert st.delay == 4
    delays = [sm.step(0) for _ in range(4)]
    assert [(d.executed, d.delay) for d in delays] == [(False, 3), (False, 2), (False, 1), (False, 0)]
    assert sm.step(0).executed               # 56th tick: the next instruction


REACT = f"""
    set pindirs, 1
top:
    wait 1 pin 0
    set pins, 1
    wait 0 pin 0
    set pins, 0
    jmp top
"""


@pytest.mark.parametrize("P", [1, 4, 7])
def test_reaction_time_matches_spec(P):
    """isa.md 3.7: pad-to-pad response, with D = 0 P + 3 .. 2P + 3 clocks. The model counts edges:
    from the edge that first samples the input to the edge where the output changes P + 4 .. 2P + 3
    edges (same as the values measured in simulation)."""
    edges = set()
    for phase in range(P):
        sm = make(REACT, clk=clkdiv(P), input_latency=2, set_count=1)
        sm.run(20 + phase)
        for level in (1, 0, 1, 0):
            k = 0
            while True:
                k += 1
                if sm.step(level).pad_out & 1 == level:
                    break
            edges.add(k)
            sm.run(3 * P + 5, pins=level)
    assert edges == set(range(P + 4, 2 * P + 4))


@pytest.mark.parametrize("P", [2, 4, 7])
def test_min_pulse_width(P):
    """isa.md 3.7: a pulse lasting P clocks is seen in every phase; a pulse of P - 1 clocks can be
    missed."""
    def seen(width, phase):
        sm = make(REACT, clk=clkdiv(P), input_latency=2, set_count=1)
        sm.run(20 + phase)
        sm.run(width, pins=1)
        return any(st.pad_out & 1 for st in sm.run(4 * P + 10, pins=0))
    assert all(seen(P, ph) for ph in range(P))
    assert not all(seen(P - 1, ph) for ph in range(P))


# ======================================================================
# 8. Wrap and EXECCTRL
# ======================================================================
def execctrl(bottom, top, en=1):
    """SMn_EXECCTRL word, from the fields in isa.md 9.6."""
    return (en << 12) | (top << 6) | bottom


def nop_wrap_sm(word, start=0):
    """A running SM with NOP at every address and the given EXECCTRL."""
    sm = Sm()
    sm.imem_write(0, [NOP] * iss.IMEM_WORDS)
    sm.set_clkdiv(clkdiv(1))
    sm.set_pinctrl(start << 17)
    sm.set_execctrl(word)
    sm.step()
    sm.enable()
    return sm


def test_execctrl_fields_and_reserved_bits():
    """isa.md 9.6: [5:0] wrap_bottom, [11:6] wrap_top, [12] wrap_en, [16:13] side_base,
    [18:17] side_count, [19] side_pindir, [20] side_opt, [21] release_on_disable;
    only [21:0] is stored."""
    e = iss.ExecCtrl.decode(execctrl(0x15, 0x2A))
    assert (e.wrap_bottom, e.wrap_top, e.wrap_en) == (0x15, 0x2A, 1)
    assert (e.side_base, e.side_count, e.side_pindir, e.side_opt, e.release_on_disable) == \
        (0, 0, 0, 0, 0)
    e = iss.ExecCtrl.decode((0xB << 13) | (2 << 17) | (1 << 19) | (1 << 20) | (1 << 21))
    assert (e.wrap_en, e.side_base, e.side_count, e.side_pindir, e.side_opt,
            e.release_on_disable) == (0, 0xB, 2, 1, 1, 1)
    sm = Sm()
    sm.set_execctrl(0xFFFF_FFFF)
    assert sm.execctrl_word == 0x3F_FFFF


def test_execctrl_reset_value():
    """isa.md 3.8, 9.1: EXECCTRL is 0 at reset, wrap off."""
    sm = Sm()
    sm.set_execctrl(execctrl(1, 2))
    sm.reset()
    assert sm.execctrl_word == 0 and sm.execctrl.wrap_en == 0


def test_execctrl_write_while_enabled_raises():
    """isa.md 9.5: the effect of writing EXECCTRL while the SM runs is undefined; the model raises
    an error."""
    sm = nop_wrap_sm(0)
    with pytest.raises(iss.IssError, match="EXECCTRL written while the SM is enabled"):
        sm.set_execctrl(execctrl(0, 3))
    sm.enable(False)
    sm.set_execctrl(execctrl(0, 3))                 # free while disabled


def test_wrap_loop_costs_no_tick():
    """isa.md 3.8: after wrap_top pc = wrap_bottom; a loop of N instructions takes N ticks."""
    sm = nop_wrap_sm(execctrl(2, 5))
    states = sm.run(10)
    assert [st.pc for st in states] == [1, 2, 3, 4, 5, 2, 3, 4, 5, 2]
    assert all(st.executed for st in states)


def test_wrap_disabled_ignores_top_and_bottom():
    """isa.md 3.8: wrap_en = 0 -> pc increments as in ISA v1."""
    sm = nop_wrap_sm(execctrl(2, 5, en=0))
    assert [st.pc for st in sm.run(7)] == [1, 2, 3, 4, 5, 6, 7]


def test_wrap_one_instruction_loop():
    """isa.md 3.8: wrap_top = wrap_bottom is a one-instruction loop."""
    sm = nop_wrap_sm(execctrl(2, 2))
    assert [st.pc for st in sm.run(5)] == [1, 2, 2, 2, 2]


def test_wrap_bottom_above_top():
    """isa.md 3.8: wrap_bottom > wrap_top is possible; the addresses in between are skipped."""
    sm = nop_wrap_sm(execctrl(4, 1))
    assert [st.pc for st in sm.run(4)] == [1, 4, 5, 6]


WRAP_JMP = """
        set x, {x}
.wrap_target
loop:   in null, 1
        jmp x--, far        ; wrap_top
.wrap
        set pins, 1
far:    jmp far
"""


def test_wrap_taken_jmp_at_top_goes_to_target():
    """isa.md 3.8: a taken JMP at wrap_top goes to its target."""
    sm = make(WRAP_JMP.format(x=1))
    st = execute(sm, 3)
    assert (st.pc, st.x) == (4, 0)


def test_wrap_untaken_jmp_at_top_goes_to_bottom():
    """isa.md 3.8: a JMP with a false condition continues at wrap_bottom; jmp x-- still decrements
    x."""
    sm = make(WRAP_JMP.format(x=0))
    st = execute(sm, 3)
    assert (st.pc, st.x) == (1, 0xFFFF_FFFF)


def test_wrap_top_with_delay():
    """isa.md 3.8: pc becomes wrap_bottom while wrap_top executes; the delay is handled
    afterwards."""
    sm = make(".wrap_target\n in null, 1\n set x, 1 [3]\n.wrap")
    states = sm.run(11)
    assert (states[1].pc, states[1].delay) == (0, 3)
    assert [i + 1 for i, st in enumerate(states) if st.executed] == [1, 2, 6, 7, 11]


def test_wrap_top_stalls_as_usual():
    """isa.md 3.8: WAIT at wrap_top stalls, pc does not change; when the level comes,
    wrap_bottom."""
    sm = make(".wrap_target\n set x, 1\n wait 1 gpio 3\n.wrap")
    states = sm.run(6, pins=0)
    assert all(st.pc == 1 for st in states[1:]) and all(st.stalled for st in states[1:])
    st = sm.step(1 << 3)
    assert st.executed and st.pc == 0


# ======================================================================
# 9. Writing instruction memory while running (isa.md 3.2)
# ======================================================================
def word(text):
    return asm.assemble(text).words[0]


def loaded_sm(source):
    """Loads the program, keeps the SM disabled for two clocks (the copy is taken); the SM is still
    disabled."""
    sm = Sm(input_latency=0)
    sm.imem_write(0, asm.assemble(source).words)
    sm.set_clkdiv(clkdiv(1))
    sm.step()
    sm.step()
    return sm


def test_imem_write_at_current_address_keeps_old_word():
    """isa.md 3.2: writing to the address the SM is at (including the stalled instruction) does not
    change the current instruction; the new word is used the next time it goes to that address."""
    sm = loaded_sm("top: wait 1 gpio 0\n set x, 5\n jmp top")
    sm.enable()
    assert all(st.stalled and st.pc == 0 for st in sm.run(3, pins=0))
    sm.imem_write(0, word("set x, 7"))
    st = sm.step(1)                          # old word: WAIT passes
    assert (st.executed, st.pc, st.x) == (True, 1, 0)
    st = execute(sm, 3)                      # set x, 5 ; jmp top ; new word: set x, 7
    assert (st.pc, st.x) == (1, 7)


def test_imem_write_on_move_clock_keeps_old_word():
    """isa.md 3.2: if an address is written on the clock the SM moves to it, the SM takes the old
    word."""
    sm = loaded_sm("set x, 1\n set x, 2\nend: jmp end")
    sm.enable()
    sm.imem_write(1, word("set x, 9"))       # on the same edge: pc 0 -> 1
    st = sm.step()
    assert (st.executed, st.pc, st.x) == (True, 1, 1)
    assert sm.step().x == 2                  # old word


def test_imem_write_one_clock_before_move_takes_effect():
    """isa.md 3.2: an address written one clock earlier is read with the new word when the SM moves
    to it."""
    sm = loaded_sm("set x, 1\n set x, 2\nend: jmp end")
    sm.imem_write(1, word("set x, 9"))
    sm.step()                                # disabled: the write is on this edge
    sm.enable()
    sm.step()                                # pc 0 -> 1, the new word is read
    assert sm.step().x == 9


def test_imem_write_unreached_address_no_effect():
    """isa.md 3.2: writing to an address the SM does not visit has no effect."""
    sm = loaded_sm("loop: set x, 1\n jmp loop\n set x, 3")
    sm.enable()
    sm.run(3)
    sm.imem_write(2, word("set x, 9"))
    assert {st.x for st in sm.run(20)} == {1}


def test_imem_write_start_addr_while_disabled():
    """isa.md 3.2: the word written to start_addr while disabled is read on the next clock.
    An SM enabled on the same clock runs the old word, one enabled a clock later the new one."""
    sm = loaded_sm("set x, 1\nend: jmp end")
    sm.imem_write(0, word("set x, 9"))
    sm.step()                                # write + copy (old) on the same edge
    sm.enable()
    assert sm.step().x == 1
    sm = loaded_sm("set x, 1\nend: jmp end")
    sm.imem_write(0, word("set x, 9"))
    sm.step()
    sm.step()                                # the copy is now the new word
    sm.enable()
    assert sm.step().x == 9


# ======================================================================
# 10. Side-set and release_on_disable (isa.md 3.6, 3.9, 9.6)
# ======================================================================
def side_execctrl(base, count, opt=0, pindir=0, rod=0):
    """SMn_EXECCTRL side-set fields, from isa.md 9.6 (wrap off)."""
    return (base << 13) | (count << 17) | (pindir << 19) | (opt << 20) | (rod << 21)


def runs(values):
    """[1,1,0,0,0] -> [(1, 2), (0, 3)]: the lengths of runs of equal values."""
    out = []
    for v in values:
        if out and out[-1][0] == v:
            out[-1] = (v, out[-1][1] + 1)
        else:
            out.append((v, 1))
    return out


def pin(st, n, field="pins"):
    return (getattr(st, field) >> n) & 1


@pytest.mark.parametrize("count, opt, delay_bits", [(0, 0, 4), (1, 0, 3), (2, 0, 2),
                                                    (1, 1, 2), (2, 1, 1)])
def test_side_split_table(count, opt, delay_bits):
    """isa.md 4.1 table: side bits from the top of the delay field, delay the remaining low bits."""
    e = iss.ExecCtrl.decode(side_execctrl(0, count, opt))
    assert e.side_bits == 4 - delay_bits
    for field in range(16):
        delay, side = e.split(field << 8)
        assert delay == field & ((1 << delay_bits) - 1)
        top = field >> delay_bits
        if count == 0 or (opt and not top >> count):
            assert side is None
        else:
            assert side == top & ((1 << count) - 1)


def test_side_basic_same_edge():
    """isa.md 3.9: side_count = 2; s0 -> side_base, s1 -> side_base + 1, on the issue edge of
    the instruction. The side pins are added to the SM's pin mask: driven with pindirs."""
    sm = make(".side_set 2\n.wrap_target\nset x, 0 side 1\nset x, 1 side 2\nset x, 2 side 3\n"
              "set x, 3 side 0\n.wrap", side_base=4)
    sts = sm.run(5)
    assert [(st.pins >> 4) & 3 for st in sts] == [1, 2, 3, 0, 1]
    assert [st.x for st in sts] == [0, 1, 2, 3, 0]
    assert all(st.pins & ~0x30 == 0 and st.oe == 0 for st in sts)   # pindirs 0: not driven
    sm.pindirs = 0xFFFF
    assert sm.step().oe == 0x0030


@pytest.mark.parametrize("count, opt", [(1, 0), (2, 0), (1, 1), (2, 1)])
def test_side_delay_range(count, opt):
    """isa.md 3.9: delay works fully with the remaining low bits; the side bits do not leak into
    delay. s0 changes on every instruction: high and low runs of max_delay + 1 ticks."""
    max_delay = (1 << (4 - count - opt)) - 1
    sm = make(f".side_set {count}{' opt' if opt else ''}\n.wrap_target\n"
              f"set x, 0 side 1 [{max_delay}]\nset x, 0 side 0 [{max_delay}]\n.wrap", side_base=6)
    r = runs([pin(st, 6) for st in sm.run(8 * (max_delay + 1))])
    assert r and all(n == max_delay + 1 for _, n in r[1:-1]), r


def test_side_opt_enable():
    """isa.md 3.9: with side_opt = 1 an instruction without side (en = 0) does not touch the side
    pin."""
    sm = make(".side_set 1 opt\nset x, 0 side 1\nset x, 1\nset x, 2 side 0\nset x, 3\n" + HALT,
              side_base=4)
    assert [pin(st, 4) for st in sm.run(5)] == [1, 1, 0, 0, 0]


def test_side_pindir():
    """isa.md 3.9: with side_pindir = 1 the side bits are written to pindirs (open drain):
    the pin value stays 0, only the output enable changes."""
    sm = make(".side_set 1 opt pindirs\nset x, 0 side 1\nset x, 0 side 0\nset x, 0 side 1\n" + HALT,
              side_base=9)
    sts = sm.run(4)
    assert [pin(st, 9, "pindirs") for st in sts] == [1, 0, 1, 1]
    assert [pin(st, 9, "oe") for st in sts] == [1, 0, 1, 1]
    assert all(st.pins == 0 for st in sts)


@pytest.mark.parametrize("clk", [1, 3])
def test_side_issue_time_on_stalled_wait(clk):
    """isa.md 3.9: side-set is applied at issue, it does not wait for the stall. 'wait 1 pin SCL
    side 0' releases SCL and waits until SCL rises (clock stretching). If it were tied to the
    execute moment SCL would never rise (deadlock). The value is written again throughout the
    stall."""
    src = (".side_set 1 opt pindirs\nset pindirs, 0 side 1\nwait 1 pin 1 side 0\n"
           "set pindirs, 1\n" + HALT)
    sm = make(src, clk=clkdiv(clk), side_base=9, set_base=0, set_count=1, in_base=8)
    st = execute(sm, 1)
    assert pin(st, 9, "oe") == 1                       # SCL pulled
    sts = sm.run(10 * clk, pins=0)                     # SCL held low (stretching)
    first_tick = next(st for st in sts if st.tick)
    assert first_tick.stalled and pin(first_tick, 9, "oe") == 0   # released at the first issue
    assert all(st.pc == 1 and pin(st, 0, "oe") == 0 for st in sts)  # WAIT in stall
    assert all(pin(st, 9, "oe") == 0 for st in sts[sts.index(first_tick):])
    st = execute(sm, 1, pins=1 << 9)                   # SCL rose
    assert st.pc == 2
    st = execute(sm, 1, pins=1 << 9)
    assert pin(st, 0, "oe") == 1 and pin(st, 9, "oe") == 0


def test_side_issue_time_on_stalled_pull():
    """isa.md 3.9: 'pull block side 1' waiting on an empty FIFO also writes its pin immediately."""
    sm = make(".side_set 1\npull block side 1\nout x, 32 side 0\nhalt: jmp halt side 0", side_base=2)
    sts = sm.run(5)
    assert all(st.stalled and pin(st, 2) == 1 for st in sts)
    sm.tx_push(0x1234)
    st = execute(sm, 1)
    assert st.pc == 1 and pin(st, 2) == 1
    st = sm.step()
    assert st.x == 0x1234 and pin(st, 2) == 0


def test_side_not_during_delay():
    """isa.md 3.9: side-set only on the issue tick; the pin does not change while counting delay and
    on clocks that are not ticks."""
    sm = make(".side_set 1\nset x, 0 side 1 [3]\nset x, 0 side 0 [3]\njmp 0 side 0",
              clk=clkdiv(2), side_base=0)
    sts = sm.run(20)
    changes = [i for i in range(1, len(sts)) if pin(sts[i], 0) != pin(sts[i - 1], 0)]
    assert all(sts[i].tick and sts[i].delay == 3 for i in changes) and changes


def test_side_wins_over_set_and_out():
    """isa.md 3.9: if the same instruction also writes the same pin with OUT/SET, side-set wins,
    separately for pins and pindirs. The non-side pins of the group come from the instruction."""
    sm = make(".side_set 1\nset pins, 3 side 0\nhalt: jmp halt side 0",
              side_base=0, set_base=0, set_count=2)
    st = execute(sm, 1)
    assert st.pins & 3 == 0b10                          # pin 0: side 0, pin 1: SET 1
    sm = make(".side_set 1 pindirs\nset pindirs, 3 side 0\nhalt: jmp halt side 0",
              side_base=0, set_base=0, set_count=2)
    st = execute(sm, 1)
    assert st.pindirs & 3 == 0b10
    sm = make(".side_set 2\npull block side 0\nout pins, 4 side 3\nhalt: jmp halt side 3",
              side_base=1, out_base=0, out_count=4)
    sm.tx_push(0x0)
    st = execute(sm, 2)
    assert st.pins & 0xF == 0b0110                      # OUT 0000, side pins 1, 2


@pytest.mark.parametrize("count, opt", [(3, 0), (3, 1), (0, 1)])
def test_side_reserved_values(count, opt):
    """isa.md 3.9: side_count = 3 and (side_opt = 1, side_count = 0) reserved: no side-set,
    delay has all 4 bits (16 ticks), no pin is added to the mask."""
    sm = make("set pins, 1 [15]\nset pins, 0 [15]",
              execctrl=side_execctrl(4, count, opt) | execctrl(0, 1), set_base=0, set_count=1)
    sts = sm.run(80)
    r = runs([pin(st, 0) for st in sts])
    assert all(n == 16 for _, n in r[1:-1]), r
    assert all(st.pins & ~1 == 0 for st in sts)
    assert iss.ExecCtrl.decode(side_execctrl(4, count, opt)).side_mask == 0


def test_side_pins_do_not_wrap_above_15():
    """isa.md 3.9, 8.2: side_base = 15, side_count = 2: s1 would be pin 16, it does not enter the
    group."""
    e = iss.ExecCtrl.decode(side_execctrl(15, 2))
    assert e.side_mask == 0x8000
    sm = make(".side_set 2\nset x, 0 side 3\nhalt: jmp halt side 3", side_base=15)
    st = execute(sm, 1)
    assert st.pins == 0x8000


@pytest.mark.parametrize("rod", [0, 1])
def test_release_on_disable(rod):
    """isa.md 3.6: with release_on_disable = 1 a disabled SM drives no pin (oe = 0); pindirs is
    kept, the pins come back when the SM is enabled. 0: v1 behavior, a disabled SM drives."""
    sm = make("set pindirs, 1\nset pins, 1\n" + HALT, set_base=8, set_count=1,
              release_on_disable=bool(rod))
    st = execute(sm, 2)
    assert pin(st, 8, "oe") == 1
    sm.enable(False)
    sts = sm.run(3)
    assert all(pin(st, 8, "oe") == 1 - rod and st.pindirs == 1 << 8 for st in sts)
    assert pin(sts[-1], 8, "pad_oe") == 1 - rod
    sm.enable()
    st = sm.step()
    assert pin(st, 8, "oe") == 1 and st.pins == 1 << 8


def test_release_on_disable_pad_timing():
    """isa.md 3.6, 3.7: the release is not from the SM register but a direct result of CTRL: the pad
    changes on the edge after CTRL is written (output register). Model: since enable() takes effect
    on the next step(), oe and pad_oe change in the same step."""
    sm = make("set pindirs, 1\n" + HALT, set_count=1, release_on_disable=True)
    execute(sm, 1)
    sm.run(2)
    sm.enable(False)
    st = sm.step()
    assert st.oe == 0 and st.pad_oe == 0
    sm.enable()
    st = sm.step()
    assert st.oe == 1 and st.pad_oe == 1


def test_side_set_not_while_disabled():
    """isa.md 3.6, 3.9: a disabled SM issues no instruction: the side pins do not change."""
    sm = make(".side_set 1\nset x, 0 side 1\nhalt: jmp halt side 1", side_base=3)
    sm.enable(False)
    assert all(st.pins == 0 for st in sm.run(5))
