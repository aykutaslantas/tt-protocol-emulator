# SPDX-License-Identifier: Apache-2.0
"""
asm.py - Protocol Emulator assembler ve disassembler (ISA v1 + wrap, docs/isa.md).

Kaynak dosyalar .haay uzantilidir. Sozdizimi docs/assembler.md'de, her
instruction'in encoding'i ve davranisi docs/isa.md'de.

Kutuphane olarak:
    from asm import assemble, assemble_file, disassemble
    prog = assemble_file("tools/programs/uart_rx.haay", base=0)
    prog.words      # 16 bit instruction listesi
    prog.labels     # {"top": 0, "bitloop": 3, ...}  (mutlak adres)
    prog.execctrl   # SMn_EXECCTRL degeri (.wrap_target / .wrap; wrap yoksa 0)

Komut satirindan:
    python tools/asm.py tools/programs/uart_rx.haay              # listing
    python tools/asm.py tools/programs/uart_rx.haay -f frame     # IMEM_WRITE frame'i
    python tools/asm.py --disasm program.hex                     # hex -> kaynak

Iki gecis:
    1. gecis: satirlar ayristirilir, her instruction'a adres verilir, label'lar toplanir.
    2. gecis: instruction'lar encode edilir (ileri label'lar artik biliniyor).
"""

import argparse
import re
import sys
from dataclasses import dataclass, field

IMEM_WORDS = 64          # instruction memory boyu (6 bit adres)
CMD_IMEM_WRITE = 0x01    # host SPI komutu: 01 addr hi lo hi lo ...

# ======================================================================
# ISA v1 tablosu (docs/isa.md bolum 4.2 ve 5). Assembler ve disassembler
# encoding'i sadece buradan okur.
# ======================================================================
OP_JMP, OP_WAIT, OP_IN, OP_OUT, OP_PULLPUSH, OP_SET = 0x0, 0x1, 0x2, 0x3, 0x4, 0x7

JMP_COND = {"x--": 0b01, "!x": 0b10, "pin": 0b11}        # 00: kosulsuz (anahtar kelime yok)
WAIT_SRC = {"gpio": 0b00, "pin": 0b01}                    # 1x: rezerve
IN_SRC = {"pins": 0b000, "x": 0b001, "null": 0b011}       # digerleri rezerve
OUT_DEST = {"pins": 0b000, "x": 0b001, "pindirs": 0b100}  # digerleri rezerve
SET_DEST = OUT_DEST
BLOCKING = {"block": 1, "noblock": 0}

# SMn_EXECCTRL (docs/isa.md bolum 9.6): [5:0] wrap_bottom, [11:6] wrap_top, [12] wrap_en
EXECCTRL_TOP_SHIFT = 6
EXECCTRL_WRAP_EN = 1 << 12

MAX_DELAY = 15
MAX_SET_VALUE = 31
MNEMONICS = ("jmp", "wait", "in", "out", "pull", "push", "set")

# Isim olarak kullanilamayan kelimeler (label / .define): okunurluk icin
RESERVED_NAMES = set(MNEMONICS) | set(JMP_COND) | set(WAIT_SRC) | set(IN_SRC) \
    | set(OUT_DEST) | set(BLOCKING)

_NAME = r"[A-Za-z_][A-Za-z0-9_]*"
_LABEL_RE = re.compile(rf"^({_NAME})\s*:\s*(.*)$")
_DELAY_RE = re.compile(r"^(.*?)\s*\[\s*([^\]]*?)\s*\]$")
_NUMBER_RE = re.compile(r"^(0[xX][0-9a-fA-F]+|0[bB][01]+|[0-9]+)$")


class AsmError(Exception):
    """Kaynakta hata. Mesaj: 'dosya:satir: aciklama' ve altinda hatali satir."""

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


@dataclass
class Program:
    words: list                                     # 16 bit instruction'lar
    base: int = 0                                   # ilk kelimenin imem adresi
    labels: dict = field(default_factory=dict)      # isim -> mutlak adres
    defines: dict = field(default_factory=dict)     # isim -> deger
    listing: list = field(default_factory=list)     # (adres, kelime, kaynak satir)
    wrap_bottom: int = None                         # wrap yoksa None (mutlak adres)
    wrap_top: int = None

    def __len__(self):
        return len(self.words)

    @property
    def execctrl(self):
        """SMn_EXECCTRL: wrap varsa wrap_en = 1, yoksa 0 (ISA v1 davranisi)."""
        if self.wrap_top is None:
            return 0
        return EXECCTRL_WRAP_EN | (self.wrap_top << EXECCTRL_TOP_SHIFT) | self.wrap_bottom

    def to_listing(self):
        lines = [f"{a:3d}: {w:04X}    {src}" for a, w, src in self.listing]
        lines.append(f"; {len(self.words)} words, addresses {self.base}..{self.base + len(self.words) - 1} "
                     f"(instruction memory: {IMEM_WORDS} words)")
        if self.wrap_top is not None:
            lines.append(f"; wrap: after {self.wrap_top} continue at {self.wrap_bottom}, "
                         f"EXECCTRL = 0x{self.execctrl:08X}")
        return "\n".join(lines) + "\n"

    def to_hex(self):
        return "".join(f"{w:04X}\n" for w in self.words)

    def to_python(self):
        body = ", ".join(f"0x{w:04X}" for w in self.words)
        return f"[{body}]\n"

    def imem_frame(self):
        """Programi yukleyen SPI frame'i: 01 base hi lo hi lo ..."""
        out = bytearray([CMD_IMEM_WRITE, self.base])
        for w in self.words:
            out += bytes([w >> 8, w & 0xFF])
        return bytes(out)

    def to_module(self, name="program"):
        """MicroPython'da dogrudan import edilebilen modul metni."""
        labels = ", ".join(f'"{k}": {v}' for k, v in sorted(self.labels.items(), key=lambda kv: kv[1]))
        return (f"# {name}: generated by asm.py, do not edit\n"
                f"BASE = {self.base}\n"
                f"WORDS = {self.to_python().strip()}\n"
                f"LABELS = {{{labels}}}\n"
                f"EXECCTRL = 0x{self.execctrl:08X}\n")


# ======================================================================
# Ayristirma yardimcilari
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
        self.items = []        # (satir no, kaynak, mnemonic, operand metni, delay metni) / .word
        self.wrap_target = None    # (mutlak adres, satir no, kaynak)
        self.wrap = None

    def error(self, message, line=None, src=None):
        return AsmError(message, line, src, self.filename)

    # ------------------------------------------------------------------
    # Degerler
    # ------------------------------------------------------------------
    def value(self, tok, what, line, src):
        """Sayi (10'luk, 0x, 0b) ya da .define ismi."""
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
    # 1. gecis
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
            delay = None
            m = _DELAY_RE.match(text)
            if m:
                text, delay = m.group(1).strip(), m.group(2)
            parts = text.split(None, 1)
            mnemonic = parts[0].lower()
            operands = parts[1].strip() if len(parts) > 1 else ""
            if mnemonic not in MNEMONICS:
                raise self.error(f"unknown instruction '{parts[0]}'", lineno, raw)
            self.items.append((lineno, raw, mnemonic, operands, delay))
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
        elif name == ".word":
            if len(parts) != 2:
                raise self.error("usage: .word value", line, src)
            self.items.append((line, src, ".word", parts[1], None))
            self.check_size(line, src)
        else:
            raise self.error(f"unknown directive '{parts[0]}'", line, src)

    def wrap_directive(self, name, parts, line, src):
        """.wrap_target: siradaki instruction wrap_bottom olur.
        .wrap: bir onceki instruction wrap_top olur (docs/isa.md bolum 3.8)."""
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

    def resolve_wrap(self):
        """Wrap noktasi. Sadece biri yazildiysa digeri varsayilan degeri alir:
        .wrap_target yoksa programin ilk instruction'i, .wrap yoksa son instruction'i."""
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
    # 2. gecis: encode
    # ------------------------------------------------------------------
    def pass2(self):
        words, listing = [], []
        for i, (line, src, mnemonic, operands, delay_text) in enumerate(self.items):
            if mnemonic == ".word":
                word = self.ranged(operands, ".word value", 0, 0xFFFF, line, src)
            else:
                delay = 0
                if delay_text is not None:
                    delay = self.ranged(delay_text, "delay", 0, MAX_DELAY, line, src)
                op, operand = getattr(self, "enc_" + mnemonic)(operands, line, src)
                word = (op << 12) | (delay << 8) | operand
            words.append(word)
            listing.append((self.base + i, word, _strip_comment(src).strip()))
        bottom, top = self.resolve_wrap()
        return Program(words, self.base, dict(self.labels), dict(self.defines), listing,
                       wrap_bottom=bottom, wrap_top=top)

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
        return n & 0x1F                     # 32 -> 0 (docs/isa.md bolum 6.3)

    def target(self, tok, line, src):
        tok = tok.strip()
        if tok in self.labels:
            addr = self.labels[tok]
        elif _NUMBER_RE.match(tok) or tok in self.defines:
            addr = self.value(tok, "jump target", line, src)   # sayi: mutlak adres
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
# Disari acik fonksiyonlar
# ======================================================================
def assemble(source, base=0, filename=None, defines=None):
    """Kaynak metni Program'a cevirir. Hata varsa AsmError.
    base: programin imem'deki ilk adresi. Label'lar mutlak adrese cevrilir;
    jmp'de sayi olarak yazilan hedefler zaten mutlaktir ve kaydirilmaz."""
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


def disassemble(word):
    """Bir kelimeyi kaynak satirina cevirir. Gecerli bir instruction olmayan
    kelime (rezerve opcode/alan, kullanilmayan bitlerde 1) '.word 0x....' olur.
    Her zaman: assemble(disassemble(w)).words == [w]."""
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
    return text + (f" [{delay}]" if delay else "")


def disassemble_program(words, base=0):
    return "".join(f"{base + i:3d}: {w:04X}    {disassemble(w)}\n" for i, w in enumerate(words))


# ======================================================================
# Komut satiri
# ======================================================================
FORMATS = ("list", "hex", "py", "frame", "module")


def main(argv=None):
    p = argparse.ArgumentParser(
        prog="asm.py",
        description="Protocol Emulator assembler (ISA v1 + wrap). Source files: .haay")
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
    args = p.parse_args(argv)

    if args.disasm:
        with open(args.source, encoding="utf-8") as f:
            words = [int(t, 16) for t in f.read().split()]
        text = disassemble_program(words, args.base)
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
