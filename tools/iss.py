# SPDX-License-Identifier: Apache-2.0
"""
iss.py - Protocol Emulator instruction set simulator (ISA v1 + wrap + side-set, docs/isa.md).

Clock-accurate model of a single SM: one step() call = one clock (rising edge).

The model was written from docs/isa.md, not from the RTL. Its author had written the first
version of isa.md from the RTL, so it is a second implementation, not an independent reading of
the intent. In the lockstep test this model runs side by side with the RTL; if they
differ, there is a bug either in the RTL, in this model, or in the document. The
"isa.md x.y" references in the code comments point to the source of each behavior in the document.

As a library:
    from iss import Sm
    sm = Sm()                          # input_latency=2, output_latency=1: pad level
    sm.imem_write(0, words)            # program (assembler output)
    sm.set_clkdiv(0x0001_0000)         # SMn_CLKDIV
    sm.set_pinctrl(0x0000_2000)        # SMn_PINCTRL
    sm.set_execctrl(prog.execctrl_for(side_base=4))   # SMn_EXECCTRL (while the SM is disabled)
    sm.enable()
    st = sm.step(pins=0x0001)          # 1 clock; input pins at the pad
    st.pc, st.x, st.pins, st.pad_out   # state after the edge

Time model (one step = rising edge k):
  - Host calls made between step()s (set_*, enable, tx_push, rx_pop,
    clear_*_overflow) behave like a register written BEFORE edge k / a signal sampled at
    edge k: the SM uses the new value at edge k.
  - step(pins): pins is the value present at the input at edge k.
  - The returned State holds the register values after edge k.

Latencies (isa.md 3.7):
  - input_latency=2: pins is the value at the pad, the SM sees it 2 edges later (2-FF sync).
    input_latency=0: pins is directly the value the SM sees (lockstep at sm.v level).
  - output_latency=1: pad_out / pad_oe change 1 clock after the SM registers.
    output_latency=0: pad_out / pad_oe change at the same time as the SM registers.
"""

from collections import deque
from dataclasses import dataclass

IMEM_WORDS = 64
FIFO_DEPTH = 4
MASK32 = 0xFFFF_FFFF
MASK16 = 0xFFFF
MASK24 = 0xFF_FFFF

# Opcodes (isa.md 4.2)
OP_JMP, OP_WAIT, OP_IN, OP_OUT, OP_PULLPUSH, OP_SET = 0x0, 0x1, 0x2, 0x3, 0x4, 0x7


class IssError(Exception):
    """A state the model cannot run (e.g. executing an address that was never loaded)."""


# ======================================================================
# Configuration fields (isa.md 9.3, 9.4, 9.6)
# ======================================================================
@dataclass(frozen=True)
class ClkDiv:
    integer: int     # [31:16] clkdiv_int
    frac: int        # [15:8]  clkdiv_frac (1/256 clock)

    @classmethod
    def decode(cls, word):
        return cls(integer=(word >> 16) & 0xFFFF, frac=(word >> 8) & 0xFF)


@dataclass(frozen=True)
class PinCtrl:
    out_base: int        # [3:0]
    out_count: int       # [8:4]   0..16, above 16 behaves like 16 (isa.md 8.2)
    set_base: int        # [12:9]
    set_count: int       # [15:13] 0..7
    out_shiftdir: int    # [16]    0: right (LSB first), 1: left (MSB first)
    start_addr: int      # [22:17]
    in_base: int         # [26:23]
    jmp_pin: int         # [30:27] physical pin
    in_shiftdir: int     # [31]    0: new bits into bit 31, 1: into bit 0

    @classmethod
    def decode(cls, word):
        return cls(out_base=word & 0xF,
                   out_count=(word >> 4) & 0x1F,
                   set_base=(word >> 9) & 0xF,
                   set_count=(word >> 13) & 0x7,
                   out_shiftdir=(word >> 16) & 0x1,
                   start_addr=(word >> 17) & 0x3F,
                   in_base=(word >> 23) & 0xF,
                   jmp_pin=(word >> 27) & 0xF,
                   in_shiftdir=(word >> 31) & 0x1)

    @property
    def out_mask(self):
        return _group_mask(self.out_base, min(self.out_count, 16))

    @property
    def set_mask(self):
        return _group_mask(self.set_base, self.set_count)


@dataclass(frozen=True)
class ExecCtrl:
    wrap_bottom: int     # [5:0]
    wrap_top: int        # [11:6]
    wrap_en: int         # [12]    0: ISA v1 behavior
    side_base: int = 0   # [16:13]
    side_count: int = 0  # [18:17] 0..2; 3 reserved: no side-set (isa.md 3.9)
    side_pindir: int = 0 # [19]    1: side bits go to pindirs
    side_opt: int = 0    # [20]    1: the topmost side bit is enable
    release_on_disable: int = 0   # [21] 1: a disabled SM drives no pin (isa.md 3.6)

    STORED = 0x3F_FFFF   # only [21:0] is stored, [31:22] reserved: reads 0 (isa.md 9.6)

    @classmethod
    def decode(cls, word):
        return cls(wrap_bottom=word & 0x3F,
                   wrap_top=(word >> 6) & 0x3F,
                   wrap_en=(word >> 12) & 0x1,
                   side_base=(word >> 13) & 0xF,
                   side_count=(word >> 17) & 0x3,
                   side_pindir=(word >> 19) & 0x1,
                   side_opt=(word >> 20) & 0x1,
                   release_on_disable=(word >> 21) & 0x1)

    @property
    def side_pins(self):
        """Number of side-set pins. side_count 3 reserved: 0 (isa.md 3.9)."""
        return self.side_count if self.side_count in (1, 2) else 0

    @property
    def side_bits(self):
        """Number of bits taken from the top of the delay field. side_opt has no effect without
        side-set (side_count 0 or 3 with side_opt = 1 reserved: delay stays 4 bits)."""
        n = self.side_pins
        return n + (1 if n and self.side_opt else 0)

    @property
    def side_mask(self):
        return _group_mask(self.side_base, self.side_pins)

    def split(self, instr):
        """[11:8] -> (delay, side value or None) (isa.md 3.9, 4.1).
        None: this instruction does not touch the side pins."""
        field = (instr >> 8) & 0xF
        delay_bits = 4 - self.side_bits
        delay = field & ((1 << delay_bits) - 1)
        if self.side_pins == 0:
            return delay, None
        side = field >> delay_bits
        if self.side_opt:
            if not (side >> self.side_pins) & 1:
                return delay, None               # en = 0
            side &= (1 << self.side_pins) - 1
        return delay, side


def _group_mask(base, count):
    """Pins base .. base+count-1; the group does not wrap, above 15 is not included (isa.md 8.2)."""
    return (((1 << count) - 1) << base) & MASK16


# ======================================================================
# FIFO (isa.md 7.1): 4 x 32 bit, first-word fall-through
# ======================================================================
class Fifo:
    def __init__(self):
        self.words = deque()
        self.overflow = False

    @property
    def empty(self):
        return not self.words

    @property
    def full(self):
        return len(self.words) == FIFO_DEPTH

    @property
    def head(self):
        return self.words[0] if self.words else None

    def edge(self, write, wdata, read, clear_overflow):
        """One clock edge. Decisions are made from the fullness BEFORE the edge (isa.md 7.1):
        a write to a full FIFO is rejected even with a simultaneous read; a read from an
        empty FIFO is ignored. Overflow + clear on the same clock: flag stays set (isa.md 9.2)."""
        was_full, was_empty = self.full, self.empty
        if clear_overflow:
            self.overflow = False
        if read and not was_empty:
            self.words.popleft()
        if write:
            if was_full:
                self.overflow = True
            else:
                self.words.append(wdata & MASK32)


# ======================================================================
# Clock divider (isa.md 3.1)
# ======================================================================
class ClockDivider:
    """The counter starts at 1, increments every clock; on reaching the limit, tick and the counter
    returns to 1. The limit is clkdiv_int, or clkdiv_int + 1 if the frac sum overflowed at the
    previous tick. clkdiv_int = 0: tick every clock, frac has no effect."""

    def __init__(self):
        self.hold()

    def hold(self):
        """Initial state while the SM is disabled / at reset."""
        self.count = 1
        self.acc = 0
        self.extra = 0

    def edge(self, cfg):
        if cfg.integer == 0:
            return True
        if self.count >= cfg.integer + self.extra:
            self.count = 1
            total = self.acc + cfg.frac
            self.acc = total & 0xFF
            self.extra = total >> 8
            return True
        self.count += 1
        return False


# ======================================================================
# State: the snapshot returned after each step()
# ======================================================================
@dataclass(frozen=True)
class State:
    cycle: int        # how many clocks have passed (since reset)
    en: bool
    tick: bool        # there was a tick on this edge
    executed: bool    # an instruction was executed on this edge
    stalled: bool     # the instruction was stalled on this edge
    pins_in: int      # the input vector the SM saw on this edge (after latency)
    pc: int
    x: int
    osr: int
    isr: int
    pins: int
    pindirs: int
    oe: int           # pindirs & (out_mask | set_mask | side_mask)  (isa.md 8.3, 3.6)
    delay: int        # delay counter
    pad_out: int      # value going to the pad (after the output register)
    pad_oe: int       # output enable going to the pad
    tx_level: int
    rx_level: int
    tx_overflow: bool
    rx_overflow: bool


# ======================================================================
# SM
# ======================================================================
class Sm:
    def __init__(self, input_latency=2, output_latency=1):
        if not isinstance(input_latency, int) or input_latency < 0:
            raise ValueError("input_latency must be an integer >= 0")
        if output_latency not in (0, 1):
            raise ValueError("output_latency must be 0 or 1")
        self.input_latency = input_latency
        self.output_latency = output_latency
        self.imem = [None] * IMEM_WORDS        # no reset: undefined until loaded (isa.md 2.3)
        self.reset()

    # ------------------------------------------------------------------
    # Reset (isa.md 2.1, 2.3, 9.1): everything except imem to its initial value
    # ------------------------------------------------------------------
    def reset(self):
        self.pc = 0
        self.x = 0
        self.osr = 0
        self.isr = 0
        self.pins = 0
        self.pindirs = 0
        self.delay = 0
        self.divider = ClockDivider()
        self.tx = Fifo()
        self.rx = Fifo()
        self.clkdiv_word = 0
        self.pinctrl_word = 0
        self.execctrl_word = 0                  # wrap_en = 0 (isa.md 3.8, 9.1)
        self.en = False
        # The input synchronizer has no reset in the RTL; 0 here to keep the model deterministic.
        self._sync = deque([0] * self.input_latency)
        self.pad_out = 0
        self.pad_oe = 0
        # Instruction register (isa.md 3.2): a copy of the word at pc. Read on every clock while the
        # SM moves to an address or is disabled; no reset in the RTL, the model starts with None.
        self._instr = None
        self._written = {}                     # addresses written on this clock -> old word
        self.cycle = 0
        self._host = self._no_host_ops()
        self._last = None

    @staticmethod
    def _no_host_ops():
        return {"tx_write": None, "rx_read": False, "clear_tx": False, "clear_rx": False}

    # ------------------------------------------------------------------
    # Host side (register writes and FIFO access)
    # ------------------------------------------------------------------
    def imem_write(self, addr, words):
        """IMEM_WRITE: writes the words starting at addr (address increments). The write takes
        effect at this clock's edge (isa.md 3.2): the copy the SM takes on the same edge is the
        old word. self.imem shows the new value immediately."""
        if isinstance(words, int):
            words = [words]
        for i, w in enumerate(words):
            a = addr + i
            if not 0 <= a < IMEM_WORDS:
                raise ValueError(f"imem address {a} out of range 0..{IMEM_WORDS - 1}")
            self._written.setdefault(a, self.imem[a])
            self.imem[a] = w & 0xFFFF

    def set_clkdiv(self, word):
        self.clkdiv_word = word & MASK32

    def set_pinctrl(self, word):
        self.pinctrl_word = word & MASK32

    def set_execctrl(self, word):
        """SMn_EXECCTRL. The effect of writing while the SM runs is undefined (isa.md 9.5):
        the model does not run it, raises an error."""
        if self.en:
            raise IssError("EXECCTRL written while the SM is enabled (undefined, isa.md 9.5)")
        self.execctrl_word = word & ExecCtrl.STORED

    def enable(self, on=True):
        self.en = bool(on)

    @property
    def clkdiv(self):
        return ClkDiv.decode(self.clkdiv_word)

    @property
    def pinctrl(self):
        return PinCtrl.decode(self.pinctrl_word)

    @property
    def execctrl(self):
        return ExecCtrl.decode(self.execctrl_word)

    def tx_push(self, word):
        """Host -> TX FIFO, at the next edge (at most one word per clock)."""
        if self._host["tx_write"] is not None:
            raise IssError("only one TX FIFO write per clock")
        self._host["tx_write"] = word & MASK32

    def rx_pop(self):
        """Returns the oldest word of the RX FIFO and pops it at the next edge.
        None if the FIFO is empty, nothing is popped (at most one read per clock)."""
        if self._host["rx_read"]:
            raise IssError("only one RX FIFO read per clock")
        if self.rx.empty:
            return None
        self._host["rx_read"] = True
        return self.rx.head

    def clear_tx_overflow(self):
        self._host["clear_tx"] = True

    def clear_rx_overflow(self):
        self._host["clear_rx"] = True

    # ------------------------------------------------------------------
    # One clock
    # ------------------------------------------------------------------
    def step(self, pins=0, cycle_cnt=0):
        """One clock. cycle_cnt: the value of the shared counter in the core at this clock (before
        the edge); an input coming from outside like the pins, `in cnt` reads it."""
        cfg_div = self.clkdiv
        cfg_pin = self.pinctrl
        cfg_exec = self.execctrl
        pins_in = self._input(pins & MASK16)

        # The output register captures the SM values from BEFORE the edge (isa.md 3.7)
        old_out, old_oe = self._drive(cfg_pin, cfg_exec, self.en)

        tick = executed = stalled = False
        tx_pop = False
        rx_push = None                       # None or the pushed word

        if not self.en:
            # isa.md 3.6: pc <- start_addr every clock, delay cleared, divider held
            self.pc = cfg_pin.start_addr
            self.delay = 0
            self.divider.hold()
            self._instr = self._read_before_edge(self.pc)   # isa.md 3.2: every clock
        else:
            tick = self.divider.edge(cfg_div)
            if tick:
                if self.delay != 0:
                    self.delay -= 1          # isa.md 3.3
                else:
                    # Issue (isa.md 3.9): delay is over, the instruction is tried on this tick
                    instr = self._fetch()
                    if self._stalled(instr, cfg_pin, pins_in):
                        stalled = True       # isa.md 3.4: nothing changes except side-set
                    else:
                        executed = True
                        tx_pop, rx_push = self._execute(instr, cfg_pin, cfg_exec, pins_in,
                                                                cycle_cnt)
                        # isa.md 3.2: the word at the new pc is read on the same edge
                        self._instr = self._read_before_edge(self.pc)
                    # Side-set applies at issue, even on stall; AFTER the instruction's own
                    # write: on the same pin side-set wins (isa.md 3.9)
                    self._side_set(instr, cfg_exec)

        # FIFOs on the same edge (isa.md 7.1)
        h = self._host
        self.tx.edge(write=h["tx_write"] is not None, wdata=h["tx_write"] or 0,
                     read=tx_pop, clear_overflow=h["clear_tx"])
        self.rx.edge(write=rx_push is not None, wdata=rx_push or 0,
                     read=h["rx_read"], clear_overflow=h["clear_rx"])
        self._host = self._no_host_ops()
        self._written.clear()

        new_out, new_oe = self._drive(cfg_pin, cfg_exec, self.en)
        if self.output_latency:
            self.pad_out, self.pad_oe = old_out, old_oe
        else:
            self.pad_out, self.pad_oe = new_out, new_oe

        self.cycle += 1
        self._last = State(
            cycle=self.cycle, en=self.en, tick=tick, executed=executed, stalled=stalled,
            pins_in=pins_in, pc=self.pc, x=self.x, osr=self.osr, isr=self.isr,
            pins=self.pins, pindirs=self.pindirs, oe=new_oe, delay=self.delay,
            pad_out=self.pad_out, pad_oe=self.pad_oe,
            tx_level=len(self.tx.words), rx_level=len(self.rx.words),
            tx_overflow=self.tx.overflow, rx_overflow=self.rx.overflow)
        return self._last

    def run(self, cycles, pins=0):
        """step() for cycles clocks; pins is a constant value or a cycle -> value function."""
        states = []
        for _ in range(cycles):
            p = pins(self.cycle) if callable(pins) else pins
            states.append(self.step(p))
        return states

    @property
    def state(self):
        return self._last

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------
    def _input(self, pins):
        """Input delay line: the SM sees the pad value from input_latency edges earlier."""
        if self.input_latency == 0:
            return pins
        self._sync.append(pins)
        return self._sync.popleft()

    def _drive(self, cfg_pin, cfg_exec, en):
        """The value going to the pad for a single SM: pins if driven, else 0 (isa.md 8.3, 8.4).
        release_on_disable = 1 and SM disabled: no pin is driven (isa.md 3.6)."""
        if cfg_exec.release_on_disable and not en:
            return 0, 0
        oe = self.pindirs & (cfg_pin.out_mask | cfg_pin.set_mask | cfg_exec.side_mask)
        return self.pins & oe, oe

    def _side_set(self, instr, cfg_exec):
        """isa.md 3.9: side value to the pins (pins or pindirs) starting at side_base."""
        _, side = cfg_exec.split(instr)
        if side is None:
            return
        mask = cfg_exec.side_mask
        if cfg_exec.side_pindir:
            self.pindirs = _merge(self.pindirs, side, cfg_exec.side_base, mask)
        else:
            self.pins = _merge(self.pins, side, cfg_exec.side_base, mask)

    def _read_before_edge(self, addr):
        """imem contents before the edge: the old word for the address written on this clock."""
        return self._written.get(addr, self.imem[addr])

    def _fetch(self):
        word = self._instr
        if word is None:
            # The copy is undefined: the address was never written when the copy was taken. In the
            # RTL instr_q would be X; it cannot happen over SPI (at least one frame between write
            # and enable). Here the model reads the memory; an address never loaded still errors.
            word = self.imem[self.pc]
        if word is None:
            raise IssError(f"instruction at address {self.pc} was never loaded")
        return word

    # ------------------------------------------------------------------
    # Instructions (isa.md 4, 5, 6)
    # ------------------------------------------------------------------
    @staticmethod
    def _wait_pin(instr, cfg_pin):
        """The physical pin WAIT tests; None for a reserved source (isa.md 5.2)."""
        src, idx = (instr >> 5) & 0x3, instr & 0xF
        if src == 0b00:
            return idx                               # gpio: absolute
        if src == 0b01:
            return (cfg_pin.in_base + idx) & 0xF     # pin: relative to in_base, mod 16
        return None                                  # 1x: reserved, never stalls

    def _stalled(self, instr, cfg_pin, pins_in):
        """Stall condition (isa.md 3.4, 5.2, 5.5, 5.6). Checked only when the delay counter is 0."""
        opcode = (instr >> 12) & 0xF
        if opcode == OP_WAIT:
            pin = self._wait_pin(instr, cfg_pin)
            level = (instr >> 7) & 1
            return pin is not None and ((pins_in >> pin) & 1) != level
        if opcode == OP_PULLPUSH and (instr >> 6) & 1:   # blocking form only
            is_push = (instr >> 7) & 1
            return self.rx.full if is_push else self.tx.empty
        return False

    def _execute(self, instr, cfg_pin, cfg_exec, pins_in, cycle_cnt=0):
        """All effects of the instruction on this edge, together (isa.md 3.2).
        Returns: (tx_pop, rx_push); rx_push is None or the word pushed to the RX FIFO."""
        opcode = (instr >> 12) & 0xF
        operand = instr & 0xFF
        self.delay, _ = cfg_exec.split(instr)        # isa.md 3.3, 3.9: except the side bits
        if cfg_exec.wrap_en and self.pc == cfg_exec.wrap_top:
            next_pc = cfg_exec.wrap_bottom           # isa.md 3.8: wrap point
        else:
            next_pc = (self.pc + 1) % IMEM_WORDS     # isa.md 5: default
        # A taken JMP overrides next_pc in both cases (isa.md 3.8, 5.1)
        tx_pop, rx_push = False, None

        if opcode == OP_JMP:                         # isa.md 5.1
            cond, addr = operand >> 6, operand & 0x3F
            if cond == 0b00:
                taken = True
            elif cond == 0b01:
                taken = self.x != 0                  # with x from BEFORE the decrement
                self.x = (self.x - 1) & MASK32       # decrements in every case
            elif cond == 0b10:
                taken = self.x == 0
            else:
                taken = bool((pins_in >> cfg_pin.jmp_pin) & 1)   # physical pin
            if taken:
                next_pc = addr

        elif opcode == OP_WAIT:                      # isa.md 5.2: the stall passed, no other effect
            pass

        elif opcode == OP_IN:                        # isa.md 5.3, 6.2
            src, n = operand >> 5, _bit_count(operand)
            if src == 0b000:
                value = pins_in >> cfg_pin.in_base   # does not wrap: above 15 is 0 (zero-extend)
            elif src == 0b001:
                value = self.x
            elif src == 0b010:
                value = cycle_cnt & MASK24           # cnt: 24 bits, upper 8 bits 0
            else:
                value = 0                            # null and reserved sources
            bits = value & _mask(n)
            if cfg_pin.in_shiftdir:
                self.isr = ((self.isr << n) | bits) & MASK32         # new bits into bit 0
            else:
                self.isr = (self.isr >> n) | ((bits << (32 - n)) & MASK32)  # into bit 31

        elif opcode == OP_OUT:                       # isa.md 5.4, 6.1
            dest, n = operand >> 5, _bit_count(operand)
            if cfg_pin.out_shiftdir:
                data = self.osr >> (32 - n)          # MSB first
                self.osr = (self.osr << n) & MASK32
            else:
                data = self.osr & _mask(n)           # LSB first
                self.osr = self.osr >> n
            mask = cfg_pin.out_mask
            if dest == 0b000:
                self.pins = _merge(self.pins, data, cfg_pin.out_base, mask)
            elif dest == 0b001:
                self.x = data
            elif dest == 0b100:
                self.pindirs = _merge(self.pindirs, data, cfg_pin.out_base, mask)
            # other destinations reserved: only OSR shifts

        elif opcode == OP_PULLPUSH:
            if operand >> 7:                         # PUSH, isa.md 5.6
                rx_push = self.isr                   # ISR before it is cleared
                self.isr = 0                         # cleared even if the FIFO is full (noblock)
            else:                                    # PULL, isa.md 5.5
                if self.tx.empty:                    # only the noblock form gets here
                    self.osr = self.x
                else:
                    self.osr = self.tx.head
                    tx_pop = True

        elif opcode == OP_SET:                       # isa.md 5.7
            dest, value = operand >> 5, operand & 0x1F
            mask = cfg_pin.set_mask
            if dest == 0b000:
                self.pins = _merge(self.pins, value, cfg_pin.set_base, mask)
            elif dest == 0b001:
                self.x = value
            elif dest == 0b100:
                self.pindirs = _merge(self.pindirs, value, cfg_pin.set_base, mask)
            # other destinations reserved: no effect

        # Other opcodes reserved: NOP, delay is valid (isa.md 5.8)

        self.pc = next_pc
        return tx_pop, rx_push


def _bit_count(operand):
    """IN/OUT bit count: 0 = 32 (isa.md 6.3)."""
    return (operand & 0x1F) or 32


def _mask(n):
    return (1 << n) - 1


def _merge(reg, data, base, mask):
    """Writes data[15:0] to the pins of the group from base; other pins are unchanged."""
    return (reg & ~mask & MASK16) | (((data & MASK16) << base) & mask)


# ======================================================================
# Command line: runs a .haay program and prints the trace
# ======================================================================
def _parse_clkdiv(text):
    """'65' or '65:26' (int:frac) -> SMn_CLKDIV word."""
    integer, _, frac = text.partition(":")
    return ((int(integer, 0) & 0xFFFF) << 16) | ((int(frac or "0", 0) & 0xFF) << 8)


def main(argv=None):
    import argparse
    import sys
    import asm

    p = argparse.ArgumentParser(
        prog="iss.py",
        description="Protocol Emulator instruction set simulator (ISA v1 + wrap): runs one SM "
                    "and prints a clock-by-clock trace.")
    p.add_argument("source", help=".haay source file")
    p.add_argument("--clkdiv", type=_parse_clkdiv, default=_parse_clkdiv("1"),
                   help="tick period as INT or INT:FRAC (FRAC in 1/256 clock), default 1")
    p.add_argument("--pinctrl", type=lambda s: int(s, 0), default=0,
                   help="SMn_PINCTRL value (default 0)")
    p.add_argument("--execctrl", type=lambda s: int(s, 0), default=None,
                   help="SMn_EXECCTRL value (default: from the program's .wrap_target / .wrap)")
    p.add_argument("--start", help="label to start from (overrides start_addr in --pinctrl)")
    p.add_argument("--tx", type=lambda s: int(s, 0), nargs="*", default=[],
                   help="words for the TX FIFO, pushed while it is not full")
    p.add_argument("--pins", type=lambda s: int(s, 0), default=0,
                   help="constant value of the 16 input pins at the pads (default 0)")
    p.add_argument("--cycles", type=int, default=100, help="clocks to run (default 100)")
    p.add_argument("--all", action="store_true",
                   help="print every clock, not only the clocks on which an instruction executes")
    args = p.parse_args(argv)

    try:
        prog = asm.assemble_file(args.source)
    except asm.AsmError as e:
        print(e, file=sys.stderr)
        return 1
    pinctrl = args.pinctrl
    if args.start:
        if args.start not in prog.labels:
            print(f"error: no label '{args.start}' in {args.source}", file=sys.stderr)
            return 1
        pinctrl = (pinctrl & ~(0x3F << 17)) | (prog.labels[args.start] << 17)

    sm = Sm()
    sm.imem_write(0, prog.words)
    sm.set_clkdiv(args.clkdiv)
    sm.set_pinctrl(pinctrl)
    sm.set_execctrl(prog.execctrl if args.execctrl is None else args.execctrl)
    sm.step(args.pins)
    sm.step(args.pins)                   # let the input synchronizer fill
    sm.enable()
    tx = list(args.tx)
    rx = []

    print(f"{'clock':>6} {'pc':>3}  {'instruction':<24} {'x':>8} {'osr':>8} {'isr':>8}"
          f" {'pins':>4} {'dirs':>4} {'pad':>4}")
    for _ in range(args.cycles):
        if tx and len(sm.tx.words) < FIFO_DEPTH:
            sm.tx_push(tx.pop(0))
        pc = sm.pc
        st = sm.step(args.pins)
        word = sm.rx_pop()
        if word is not None:
            rx.append(word)
        if st.executed or args.all:
            if st.executed:
                text = asm.disassemble(sm.imem[pc])
            else:
                text = "(stall)" if st.stalled else "(delay)" if st.tick else ""
            print(f"{st.cycle:6d} {pc:3d}  {text:<24} {st.x:08X} {st.osr:08X} {st.isr:08X}"
                  f" {st.pins:04X} {st.pindirs:04X} {st.pad_out:04X}")
    if rx:
        print("RX FIFO: " + " ".join(f"{w:08X}" for w in rx))
    return 0


if __name__ == "__main__":
    import sys
    sys.exit(main())
