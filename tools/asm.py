# SPDX-License-Identifier: Apache-2.0
"""
asm.py - Protocol Emulator assembler and disassembler (ISA v1 + wrap + side-set, docs/isa.md).

Source files have the .haay extension. The syntax is in docs/assembler.md, the encoding and
behavior of each instruction in docs/isa.md.

As a library:
    from asm import assemble, assemble_file, disassemble
    prog = assemble_file("tools/programs/uart_rx.haay", base=0)
    prog.words      # list of 16 bit instructions
    prog.labels     # {"top": 0, "bitloop": 3, ...}  (absolute address)
    prog.execctrl   # SMn_EXECCTRL value (.wrap_target / .wrap, .side_set; 0 if none)
    prog.execctrl_for(side_base=4, release_on_disable=True)   # with the pin placement

From the command line:
    python tools/asm.py tools/programs/uart_rx.haay              # listing
    python tools/asm.py tools/programs/uart_rx.haay -f frame     # IMEM_WRITE frame
    python tools/asm.py --disasm program.hex                     # hex -> source

Two passes:
    pass 1: lines are parsed, each instruction gets an address, labels are collected.
    pass 2: instructions are encoded (forward labels are now known).
"""

import argparse
import re
import sys
from dataclasses import dataclass, field

IMEM_WORDS = 64          # instruction memory size (6 bit address)
CMD_IMEM_WRITE = 0x01    # host SPI command: 01 addr hi lo hi lo ...

# ======================================================================
# ISA v1 table (docs/isa.md section 4.2 and 5). The assembler and disassembler
# read the encoding only from here.
# ======================================================================
OP_JMP, OP_WAIT, OP_IN, OP_OUT, OP_PULLPUSH, OP_SET = 0x0, 0x1, 0x2, 0x3, 0x4, 0x7

JMP_COND = {"x--": 0b01, "!x": 0b10, "pin": 0b11}        # 00: unconditional (no keyword)
WAIT_SRC = {"gpio": 0b00, "pin": 0b01}                    # 1x: reserved
IN_SRC = {"pins": 0b000, "x": 0b001, "cnt": 0b010, "null": 0b011}   # others reserved
OUT_DEST = {"pins": 0b000, "x": 0b001, "pindirs": 0b100}  # others reserved
SET_DEST = OUT_DEST
BLOCKING = {"block": 1, "noblock": 0}

# SMn_EXECCTRL (docs/isa.md section 9.6): [5:0] wrap_bottom, [11:6] wrap_top, [12] wrap_en,
# [16:13] side_base, [18:17] side_count, [19] side_pindir, [20] side_opt,
# [21] release_on_disable
EXECCTRL_TOP_SHIFT = 6
EXECCTRL_WRAP_EN = 1 << 12
EXECCTRL_SIDE_BASE_SHIFT = 13
EXECCTRL_SIDE_COUNT_SHIFT = 17
EXECCTRL_SIDE_PINDIR = 1 << 19
EXECCTRL_SIDE_OPT = 1 << 20
EXECCTRL_RELEASE_ON_DISABLE = 1 << 21
MAX_SIDE_COUNT = 2                 # side_count 3 reserved (docs/isa.md section 3.9)

MAX_DELAY = 15
MAX_SET_VALUE = 31
MNEMONICS = ("jmp", "wait", "in", "out", "pull", "push", "set")

# Words that cannot be used as names (label / .define): for readability
RESERVED_NAMES = set(MNEMONICS) | set(JMP_COND) | set(WAIT_SRC) | set(IN_SRC) \
    | set(OUT_DEST) | set(BLOCKING) | {"side", "opt"}

_NAME = r"[A-Za-z_][A-Za-z0-9_]*"
_LABEL_RE = re.compile(rf"^({_NAME})\s*:\s*(.*)$")
_DELAY_RE = re.compile(r"^(.*?)\s*\[\s*([^\]]*?)\s*\]$")
_SIDE_RE = re.compile(r"^(.*?)\s+side\s+(\S+)$", re.IGNORECASE)
_NUMBER_RE = re.compile(r"^(0[xX][0-9a-fA-F]+|0[bB][01]+|[0-9]+)$")


class AsmError(Exception):
    """An error in the source. Message: 'file:line: description' and the faulty line below it."""

    def __init__(self, message, line=None, source=None, filename=None):
        self.message = message
        self.line = line
        self.source = source
        self.filename = filename
        super().__init__(self._format())

    def _format(self):
        where = self.filename or "<source>"
        if self.line is not None:
            where += f":{self.line}"
        text = f"{where}: {self.message}"
        if self.source is not None:
            text += f"\n    {self.source.strip()}"
        return text


@dataclass(frozen=True)
class SideSet:
    """.side_set setting (docs/isa.md section 3.9). Side bits come from the top of the delay
    field [11:8]: enable bit (opt) first, then count value bits; delay gets the low bits left."""
    count: int                      # number of side-set pins, 1..2
    opt: bool = False               # 1: the topmost bit is an enable per instruction
    pindirs: bool = False           # 1: side bits are written to pindirs

    @property
    def bits(self):
        return self.count + int(self.opt)

    @property
    def max_delay(self):
        return (1 << (4 - self.bits)) - 1

    @property
    def max_value(self):
        return (1 << self.count) - 1

    def field(self, value, delay):
        """[11:8] field. value None: no side (valid only with opt, en = 0)."""
        side = 0
        if value is not None:
            side = ((1 << self.count) | value) if self.opt else value
        return (side << (4 - self.bits)) | delay

    def split(self, field):
        """[11:8] -> (value or None, delay). With opt and en = 0 the value bits are
        not used; if they are not 0 the word is not one the assembler could produce:
        ValueError."""
        delay = field & self.max_delay
        side = field >> (4 - self.bits)
        if self.opt:
            if not side >> self.count:
                if side:
                    raise ValueError("side-set value bits set without the enable bit")
                return None, delay
            side &= self.max_value
        return side, delay

    def directive(self):
        return " ".join([".side_set", str(self.count)] + ["opt"] * self.opt
                        + ["pindirs"] * self.pindirs)


@dataclass
class Program:
    words: list                                     # 16 bit instructions
    base: int = 0                                   # imem address of the first word
    labels: dict = field(default_factory=dict)      # name -> absolute address
    defines: dict = field(default_factory=dict)     # name -> value
    listing: list = field(default_factory=list)     # (address, word, source line)
    wrap_bottom: int = None                         # None if no wrap (absolute address)
    wrap_top: int = None
    side_set: SideSet = None                        # None if no .side_set

    def __len__(self):
        return len(self.words)

    @property
    def execctrl(self):
        """SMn_EXECCTRL, with side_base = 0 and release_on_disable = 0. 0 without wrap and
        side-set (ISA v1 behavior)."""
        return self.execctrl_for()

    def execctrl_for(self, side_base=0, release_on_disable=False):
        """SMn_EXECCTRL. side_base is the pin placement (like the bases in PINCTRL),
        chosen on the host, not in the program."""
        if not 0 <= side_base <= 15:
            raise ValueError(f"side_base must be 0..15, got {side_base}")
        word = 0
        if self.wrap_top is not None:
            word |= EXECCTRL_WRAP_EN | (self.wrap_top << EXECCTRL_TOP_SHIFT) | self.wrap_bottom
        if self.side_set is not None:
            word |= (side_base << EXECCTRL_SIDE_BASE_SHIFT) \
                | (self.side_set.count << EXECCTRL_SIDE_COUNT_SHIFT)
            if self.side_set.pindirs:
                word |= EXECCTRL_SIDE_PINDIR
            if self.side_set.opt:
                word |= EXECCTRL_SIDE_OPT
        if release_on_disable:
            word |= EXECCTRL_RELEASE_ON_DISABLE
        return word

    def to_listing(self):
        lines = [f"{a:3d}: {w:04X}    {src}" for a, w, src in self.listing]
        lines.append(f"; {len(self.words)} words, addresses {self.base}..{self.base + len(self.words) - 1} "
                     f"(instruction memory: {IMEM_WORDS} words)")
        if self.wrap_top is not None:
            lines.append(f"; wrap: after {self.wrap_top} continue at {self.wrap_bottom}")
        if self.side_set is not None:
            lines.append(f"; side-set: {self.side_set.count} pin(s) from side_base"
                         f"{', optional' if self.side_set.opt else ''}"
                         f"{', pindirs' if self.side_set.pindirs else ''}")
        if self.execctrl:
            lines.append(f"; EXECCTRL = 0x{self.execctrl:08X}"
                         + (" (side_base 0: add side_base << 13)" if self.side_set else ""))
        return "\n".join(lines) + "\n"

    def to_hex(self):
        return "".join(f"{w:04X}\n" for w in self.words)

    def to_python(self):
        body = ", ".join(f"0x{w:04X}" for w in self.words)
        return f"[{body}]\n"

    def imem_frame(self):
        """The SPI frame that loads the program: 01 base hi lo hi lo ..."""
        out = bytearray([CMD_IMEM_WRITE, self.base])
        for w in self.words:
            out += bytes([w >> 8, w & 0xFF])
        return bytes(out)

    def to_module(self, name="program"):
        """Module text that can be imported directly on MicroPython."""
        labels = ", ".join(f'"{k}": {v}' for k, v in sorted(self.labels.items(), key=lambda kv: kv[1]))
        return (f"# {name}: generated by asm.py, do not edit\n"
                f"BASE = {self.base}\n"
                f"WORDS = {self.to_python().strip()}\n"
                f"LABELS = {{{labels}}}\n"
                f"EXECCTRL = 0x{self.execctrl:08X}\n"
                + (f"EXECCTRL_SIDE_BASE_SHIFT = {EXECCTRL_SIDE_BASE_SHIFT}\n" if self.side_set else ""))


# ======================================================================
# Parsing helpers
# ======================================================================
def _strip_comment(text):
    return text.split(";", 1)[0].rstrip()


def _is_name(tok):
    return re.fullmatch(_NAME, tok) is not None


class _Assembler:
    def __init__(self, source, base, filename, defines):
        self.source = source
        self.base = base
        self.filename = filename
        self.defines = dict(defines or {})
        self.labels = {}
        self.items = []        # (line no, source, mnemonic, operand text, delay, side) / .word
        self.side_set = None       # SideSet
        self.wrap_target = None    # (absolute address, line no, source)
        self.wrap = None

    def error(self, message, line=None, src=None):
        return AsmError(message, line, src, self.filename)

    # ------------------------------------------------------------------
    # Values
    # ------------------------------------------------------------------
    def value(self, tok, what, line, src):
        """A number (decimal, 0x, 0b) or a .define name."""
        tok = tok.strip()
        if not tok:
            raise self.error(f"missing {what}", line, src)
        if _NUMBER_RE.match(tok):
            return int(tok, 0) if not tok.isdigit() else int(tok, 10)
        if tok in self.defines:
            return self.defines[tok]
        if tok in self.labels:
            raise self.error(f"'{tok}' is a label; {what} must be a number or a .define name", line, src)
        raise self.error(f"invalid {what} '{tok}' (expected a number or a .define name)", line, src)

    def ranged(self, tok, what, lo, hi, line, src):
        v = self.value(tok, what, line, src)
        if not lo <= v <= hi:
            raise self.error(f"{what} must be {lo}..{hi}, got {v}", line, src)
        return v

    def check_new_name(self, name, line, src):
        if name.lower() in RESERVED_NAMES:
            raise self.error(f"'{name}' is a reserved word and cannot be used as a name", line, src)
        if name in self.labels or name in self.defines:
            raise self.error(f"'{name}' is already defined", line, src)

    # ------------------------------------------------------------------
    # pass 1
    # ------------------------------------------------------------------
    def pass1(self):
        for lineno, raw in enumerate(self.source.splitlines(), 1):
            text = _strip_comment(raw).strip()
            while text:
                m = _LABEL_RE.match(text)
                if not m:
                    break
                name, text = m.group(1), m.group(2).strip()
                self.check_new_name(name, lineno, raw)
                self.labels[name] = self.base + len(self.items)
            if not text:
                continue
            if text.startswith("."):
                self.directive(text, lineno, raw)
                continue
            delay = side = None
            m = _DELAY_RE.match(text)
            if m:
                text, delay = m.group(1).strip(), m.group(2)
            m = _SIDE_RE.match(text)
            if m:
                text, side = m.group(1).strip(), m.group(2)
            parts = text.split(None, 1)
            mnemonic = parts[0].lower()
            operands = parts[1].strip() if len(parts) > 1 else ""
            if mnemonic not in MNEMONICS:
                raise self.error(f"unknown instruction '{parts[0]}'", lineno, raw)
            self.items.append((lineno, raw, mnemonic, operands, delay, side))
            self.check_size(lineno, raw)

    def directive(self, text, line, src):
        parts = text.split()
        name = parts[0].lower()
        if name == ".define":
            if len(parts) != 3 or not _is_name(parts[1]):
                raise self.error("usage: .define NAME value", line, src)
            self.check_new_name(parts[1], line, src)
            self.defines[parts[1]] = self.value(parts[2], ".define value", line, src)
        elif name in (".wrap_target", ".wrap"):
            self.wrap_directive(name, parts, line, src)
        elif name == ".side_set":
            self.side_set_directive(parts, line, src)
        elif name == ".word":
            if len(parts) != 2:
                raise self.error("usage: .word value", line, src)
            self.items.append((line, src, ".word", parts[1], None, None))
            self.check_size(line, src)
        else:
            raise self.error(f"unknown directive '{parts[0]}'", line, src)

    def wrap_directive(self, name, parts, line, src):
        """.wrap_target: the next instruction becomes wrap_bottom.
        .wrap: the previous instruction becomes wrap_top (docs/isa.md section 3.8)."""
        if len(parts) != 1:
            raise self.error(f"usage: {name} (no operands)", line, src)
        attr = "wrap_target" if name == ".wrap_target" else "wrap"
        previous = getattr(self, attr)
        if previous is not None:
            raise self.error(f"{name} is already set on line {previous[1]}", line, src)
        if name == ".wrap" and not self.items:
            raise self.error(".wrap must follow an instruction", line, src)
        addr = self.base + len(self.items) - (1 if name == ".wrap" else 0)
        setattr(self, attr, (addr, line, src))

    def side_set_directive(self, parts, line, src):
        """.side_set count [opt] [pindirs]: once, before the first instruction
        (the delay field of every instruction is split accordingly, docs/isa.md section 3.9)."""
        usage = "usage: .side_set count [opt] [pindirs]"
        if self.side_set is not None:
            raise self.error(".side_set is already set", line, src)
        if self.items:
            raise self.error(".side_set must come before the first instruction", line, src)
        if len(parts) < 2:
            raise self.error(usage, line, src)
        count = self.ranged(parts[1], "side-set pin count", 1, MAX_SIDE_COUNT, line, src)
        flags = [p.lower() for p in parts[2:]]
        for f in flags:
            if f not in ("opt", "pindirs"):
                raise self.error(f"invalid .side_set option '{f}' (valid: opt, pindirs); {usage}",
                                 line, src)
        if len(set(flags)) != len(flags):
            raise self.error(f"repeated .side_set option; {usage}", line, src)
        self.side_set = SideSet(count, "opt" in flags, "pindirs" in flags)

    def side_field(self, side_text, delay_text, line, src):
        """[11:8] field: side value and delay (docs/isa.md section 3.9, 4.1)."""
        ss = self.side_set
        if ss is None:
            if side_text is not None:
                raise self.error("'side' needs a .side_set directive", line, src)
            return self.ranged(delay_text, "delay", 0, MAX_DELAY, line, src) if delay_text else 0
        value = None
        if side_text is not None:
            value = self.ranged(side_text, "side value", 0, ss.max_value, line, src)
        elif not ss.opt:
            raise self.error("missing 'side' value: every instruction needs one when "
                             ".side_set has no 'opt'", line, src)
        delay = 0
        if delay_text is not None:
            delay = self.value(delay_text, "delay", line, src)
            if not 0 <= delay <= ss.max_delay:
                raise self.error(f"delay must be 0..{ss.max_delay} with '{ss.directive()}' "
                                 f"(side-set uses the top {ss.bits} bit(s) of the delay field), "
                                 f"got {delay}", line, src)
        return ss.field(value, delay)

    def resolve_wrap(self):
        """Wrap point. If only one is written the other takes its default:
        the first instruction of the program without .wrap_target, the last without .wrap."""
        if self.wrap_target is None and self.wrap is None:
            return None, None
        last = self.base + len(self.items) - 1
        if self.wrap_target is not None and self.wrap_target[0] > last:
            _, line, src = self.wrap_target
            raise self.error(".wrap_target must be followed by an instruction", line, src)
        bottom = self.wrap_target[0] if self.wrap_target else self.base
        top = self.wrap[0] if self.wrap else last
        return bottom, top

    def check_size(self, line, src):
        end = self.base + len(self.items)
        if end > IMEM_WORDS:
            raise self.error(f"program does not fit in instruction memory: base {self.base} "
                             f"+ {len(self.items)} words > {IMEM_WORDS}", line, src)

    # ------------------------------------------------------------------
    # pass 2: encode
    # ------------------------------------------------------------------
    def pass2(self):
        words, listing = [], []
        for i, (line, src, mnemonic, operands, delay_text, side_text) in enumerate(self.items):
            if mnemonic == ".word":
                word = self.ranged(operands, ".word value", 0, 0xFFFF, line, src)
            else:
                op, operand = getattr(self, "enc_" + mnemonic)(operands, line, src)
                word = (op << 12) | (self.side_field(side_text, delay_text, line, src) << 8) | operand
            words.append(word)
            listing.append((self.base + i, word, _strip_comment(src).strip()))
        bottom, top = self.resolve_wrap()
        return Program(words, self.base, dict(self.labels), dict(self.defines), listing,
                       wrap_bottom=bottom, wrap_top=top, side_set=self.side_set)

    def split_args(self, operands, count, usage, line, src):
        args = [a.strip() for a in operands.split(",")] if operands else []
        if len(args) != count or not all(args):
            raise self.error(f"usage: {usage}", line, src)
        return args

    def keyword(self, tok, table, what, line, src):
        key = tok.strip().lower()
        if key not in table:
            choices = ", ".join(table)
            raise self.error(f"invalid {what} '{tok.strip()}' (valid: {choices})", line, src)
        return table[key]

    def bit_count(self, tok, line, src):
        n = self.ranged(tok, "bit count", 1, 32, line, src)
        return n & 0x1F                     # 32 -> 0 (docs/isa.md section 6.3)

    def target(self, tok, line, src):
        tok = tok.strip()
        if tok in self.labels:
            addr = self.labels[tok]
        elif _NUMBER_RE.match(tok) or tok in self.defines:
            addr = self.value(tok, "jump target", line, src)   # number: absolute address
        elif _is_name(tok):
            raise self.error(f"undefined label '{tok}'", line, src)
        else:
            raise self.error(f"invalid jump target '{tok}'", line, src)
        if not 0 <= addr < IMEM_WORDS:
            raise self.error(f"jump target must be 0..{IMEM_WORDS - 1}, got {addr}", line, src)
        return addr

    def enc_jmp(self, operands, line, src):
        args = [a.strip() for a in operands.split(",")] if operands else []
        if len(args) == 1 and args[0]:
            cond = 0b00
        elif len(args) == 2 and all(args):
            cond = self.keyword(args[0], JMP_COND, "jmp condition", line, src)
        else:
            raise self.error("usage: jmp [x-- | !x | pin,] target", line, src)
        return OP_JMP, (cond << 6) | self.target(args[-1], line, src)

    def enc_wait(self, operands, line, src):
        toks = operands.split()
        if len(toks) != 3:
            raise self.error("usage: wait 0|1 gpio|pin index", line, src)
        level = self.ranged(toks[0], "wait level", 0, 1, line, src)
        source = self.keyword(toks[1], WAIT_SRC, "wait source", line, src)
        idx = self.ranged(toks[2], "pin index", 0, 15, line, src)
        return OP_WAIT, (level << 7) | (source << 5) | idx

    def enc_in(self, operands, line, src):
        where, n = self.split_args(operands, 2, "in pins|x|null, n", line, src)
        source = self.keyword(where, IN_SRC, "in source", line, src)
        return OP_IN, (source << 5) | self.bit_count(n, line, src)

    def enc_out(self, operands, line, src):
        where, n = self.split_args(operands, 2, "out pins|x|pindirs, n", line, src)
        dest = self.keyword(where, OUT_DEST, "out destination", line, src)
        return OP_OUT, (dest << 5) | self.bit_count(n, line, src)

    def enc_set(self, operands, line, src):
        where, v = self.split_args(operands, 2, "set pins|x|pindirs, value", line, src)
        dest = self.keyword(where, SET_DEST, "set destination", line, src)
        return OP_SET, (dest << 5) | self.ranged(v, "set value", 0, MAX_SET_VALUE, line, src)

    def _pull_push(self, push, operands, line, src):
        name = "push" if push else "pull"
        toks = operands.split()
        if len(toks) > 1:
            raise self.error(f"usage: {name} [block | noblock]", line, src)
        block = self.keyword(toks[0], BLOCKING, f"{name} option", line, src) if toks else 1
        return OP_PULLPUSH, (int(push) << 7) | (block << 6)

    def enc_pull(self, operands, line, src):
        return self._pull_push(False, operands, line, src)

    def enc_push(self, operands, line, src):
        return self._pull_push(True, operands, line, src)


# ======================================================================
# Public functions
# ======================================================================
def assemble(source, base=0, filename=None, defines=None):
    """Converts source text to a Program. AsmError on an error.
    base: the first address of the program in imem. Labels become absolute addresses;
    targets written as numbers in jmp are already absolute and are not shifted."""
    if not 0 <= base < IMEM_WORDS:
        raise AsmError(f"base must be 0..{IMEM_WORDS - 1}, got {base}", filename=filename)
    a = _Assembler(source, base, filename, defines)
    a.pass1()
    return a.pass2()


def assemble_file(path, base=0, defines=None):
    with open(path, encoding="utf-8") as f:
        return assemble(f.read(), base, filename=str(path), defines=defines)


def _invert(table):
    return {v: k for k, v in table.items()}


_JMP_NAME, _WAIT_NAME = _invert(JMP_COND), _invert(WAIT_SRC)
_IN_NAME, _OUT_NAME, _SET_NAME = _invert(IN_SRC), _invert(OUT_DEST), _invert(SET_DEST)


def disassemble(word, side_set=None):
    """Converts a word to a source line. A word that is not a valid instruction
    (reserved opcode/field, 1 in unused bits) becomes '.word 0x....'.
    side_set (SideSet): the [11:8] field is read as side value + delay.
    Always: assemble(side_set.directive() + disassemble(w, side_set)).words == [w]."""
    if not 0 <= word <= 0xFFFF:
        raise ValueError(f"word must be 16 bits: {word}")
    op, delay, operand = word >> 12, (word >> 8) & 0xF, word & 0xFF
    raw = f".word 0x{word:04X}"
    a5, n = operand >> 5, operand & 0x1F
    nbits = 32 if n == 0 else n

    if op == OP_JMP:
        cond, addr = operand >> 6, operand & 0x3F
        text = f"jmp {addr}" if cond == 0 else f"jmp {_JMP_NAME[cond]}, {addr}"
    elif op == OP_WAIT:
        level, source, unused, idx = operand >> 7, (operand >> 5) & 0b11, (operand >> 4) & 1, operand & 0xF
        if source not in _WAIT_NAME or unused:
            return raw
        text = f"wait {level} {_WAIT_NAME[source]} {idx}"
    elif op == OP_IN:
        if a5 not in _IN_NAME:
            return raw
        text = f"in {_IN_NAME[a5]}, {nbits}"
    elif op == OP_OUT:
        if a5 not in _OUT_NAME:
            return raw
        text = f"out {_OUT_NAME[a5]}, {nbits}"
    elif op == OP_PULLPUSH:
        if operand & 0x3F:
            return raw
        name = "push" if operand & 0x80 else "pull"
        text = f"{name} {'block' if operand & 0x40 else 'noblock'}"
    elif op == OP_SET:
        if a5 not in _SET_NAME:
            return raw
        text = f"set {_SET_NAME[a5]}, {n}"
    else:
        return raw
    if side_set is not None:
        try:
            side, delay = side_set.split(delay)
        except ValueError:
            return raw                  # value bits are not used when en = 0
        if side is not None:
            text += f" side {side}"
    return text + (f" [{delay}]" if delay else "")


def disassemble_program(words, base=0, side_set=None):
    head = f"     {side_set.directive()}\n" if side_set else ""
    return head + "".join(f"{base + i:3d}: {w:04X}    {disassemble(w, side_set)}\n"
                          for i, w in enumerate(words))


def parse_side_set(text):
    """Converts text like '2 opt pindirs' to a SideSet (for the command line)."""
    a = _Assembler(f".side_set {text}", 0, "--side-set", None)
    a.pass1()
    return a.side_set


# ======================================================================
# Command line
# ======================================================================
FORMATS = ("list", "hex", "py", "frame", "module")


def main(argv=None):
    p = argparse.ArgumentParser(
        prog="asm.py",
        description="Protocol Emulator assembler (ISA v1 + wrap + side-set). Source files: .haay")
    p.add_argument("source", help=".haay source file (with --disasm: a hex file)")
    p.add_argument("-b", "--base", type=lambda s: int(s, 0), default=0,
                   help="instruction memory address of the first instruction (default 0)")
    p.add_argument("-f", "--format", choices=FORMATS, default="list",
                   help="output: list (address, code, source), hex (one word per line), "
                        "py (Python list), frame (IMEM_WRITE SPI frame, hex bytes), "
                        "module (MicroPython module)")
    p.add_argument("-o", "--output", help="write the output to this file (default: standard output)")
    p.add_argument("--disasm", action="store_true",
                   help="the source is a hex file (one word per line): disassemble it")
    p.add_argument("--side-set", metavar="SPEC",
                   help="with --disasm: the program's side-set setting, as in the directive "
                        "(for example \"1 opt pindirs\")")
    args = p.parse_args(argv)
    if args.side_set and not args.disasm:
        p.error("--side-set is only used with --disasm (sources use the .side_set directive)")

    if args.disasm:
        try:
            side_set = parse_side_set(args.side_set) if args.side_set else None
        except AsmError as e:
            print(e, file=sys.stderr)
            return 1
        with open(args.source, encoding="utf-8") as f:
            words = [int(t, 16) for t in f.read().split()]
        text = disassemble_program(words, args.base, side_set)
    else:
        try:
            prog = assemble_file(args.source, args.base)
        except AsmError as e:
            print(e, file=sys.stderr)
            return 1
        if args.format == "list":
            text = prog.to_listing()
        elif args.format == "hex":
            text = prog.to_hex()
        elif args.format == "py":
            text = prog.to_python()
        elif args.format == "frame":
            text = " ".join(f"{b:02X}" for b in prog.imem_frame()) + "\n"
        else:
            text = prog.to_module(re.sub(r"\W", "_", args.source.rsplit("/", 1)[-1].split(".")[0]))

    if args.output:
        with open(args.output, "w", encoding="utf-8") as f:
            f.write(text)
    else:
        sys.stdout.write(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
