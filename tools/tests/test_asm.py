# SPDX-License-Identifier: Apache-2.0
"""
Assembler tests (pytest): python -m pytest tools/tests

  1. Acceptance: tools/programs/*.haay produce exactly the same programs as the hand-encoded
     ones in protoemu.py (the words used in the RTL tests).
  2. Documentation: the encoding example and the UART RX table in docs/isa.md match the assembler.
  3. Every instruction form gives the same word as the encoder in protoemu.py.
  4. Round-trip: assemble(disassemble(w)) == w for all 65536 words.
  5. Errors: every kind of error gives the right line and the right message.
  6. Outputs: listing, hex, Python list, IMEM_WRITE frame, MicroPython module.
  7. Wrap: .wrap_target / .wrap -> EXECCTRL (docs/isa.md section 3.8, 9.6).
  8. Side-set: .side_set / side -> [11:8] field and EXECCTRL (docs/isa.md section 3.9, 9.6).
"""

import pathlib
import re
import sys

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools"))
sys.path.insert(0, str(ROOT / "test" / "common"))

import asm                       # noqa: E402
import protoemu as pe            # noqa: E402

PROGRAMS = ROOT / "tools" / "programs"


def words(source, **kw):
    return asm.assemble(source, **kw).words


# ======================================================================
# 1. Acceptance: example programs
# ======================================================================
@pytest.mark.parametrize("name, expected", [
    ("uart_tx", pe.uart_tx_with_oe(0)[0]),
    ("uart_rx", pe.UART_RX_PROG),
    ("spi_master", pe.SPI_PROG),
    ("i2c_master", pe.I2C_PROG),
])
def test_program_matches_hand_encoding(name, expected):
    prog = asm.assemble_file(PROGRAMS / f"{name}.haay")
    assert prog.words == expected, "\n" + asm.disassemble_program(prog.words)


def test_uart_tx_entry_and_main_loop():
    prog = asm.assemble_file(PROGRAMS / "uart_tx.haay")
    _, start_addr = pe.uart_tx_with_oe(0)
    assert prog.labels["entry"] == start_addr
    assert prog.words[:len(pe.UART_PROG)] == pe.UART_PROG


@pytest.mark.parametrize("base", [0, 1, 20, 64 - len(pe.UART_RX_PROG)])
def test_relocation(base):
    """Labels shift by base; the result is the same as protoemu.relocate()."""
    prog = asm.assemble_file(PROGRAMS / "uart_rx.haay", base=base)
    assert prog.words == pe.relocate(pe.UART_RX_PROG, base)
    assert prog.labels["bitloop"] == base + 3
    assert prog.base == base


def test_uart_tx_relocated_entry():
    for base in (0, 5, 30):
        prog = asm.assemble_file(PROGRAMS / "uart_tx.haay", base=base)
        expected, start_addr = pe.uart_tx_with_oe(base)
        assert prog.words == expected
        assert prog.labels["entry"] == start_addr


def test_all_programs_fit_together():
    """Sizes of the example programs (same as the table in docs/assembler.md)."""
    sizes = {p.stem: len(asm.assemble_file(p)) for p in sorted(PROGRAMS.glob("*.haay"))}
    assert sizes == {"can_tx": 7, "cec": 20, "i2c_master": 26, "i2c_master_fast": 26, "i2c_master_v2": 19,
                     "onewire": 25, "ps2_host": 23, "i2s_tx": 24, "nes_pad": 11, "tdm_tx": 9, "jtag": 12, "pulse_capture": 9, "spdif_tx": 9, "spi_master": 17, "spi_master_v2": 13,
                     "swd": 11, "spi_mode1": 17, "spi_mode2": 17, "spi_mode3": 17, "uart_sniff": 11,
                     "uart_rx": 13, "uart_rx_wrap": 10, "uart_tx": 11, "uart_tx_wrap": 10,
                     "ws2812": 14, "nec_tx": 9}


# ======================================================================
# 2. Consistency with the documentation (docs/isa.md)
# ======================================================================
def test_isa_encoding_example():
    """docs/isa.md section 4.3: set x, 7 [10] = 0x7A27."""
    assert words("set x, 7 [10]") == [0x7A27]


def test_isa_uart_rx_table():
    """docs/isa.md section 10.2: the assembly column in the table produces the code column."""
    text = (ROOT / "docs" / "isa.md").read_text(encoding="utf-8")
    section = text.split("### 10.2", 1)[1].split("### 10.3", 1)[0]
    rows = re.findall(r"^\| *(\d+) *\| *`0x([0-9A-F]{4})` *\| *`([^`]*)`", section, re.M)
    assert len(rows) == 13
    assert [int(a) for a, _, _ in rows] == list(range(13))
    source = "\n".join(src for _, _, src in rows)
    assert words(source) == [int(code, 16) for _, code, _ in rows]


# ======================================================================
# 3. Every instruction form, against the encoder in protoemu.py
# ======================================================================
@pytest.mark.parametrize("source, expected", [
    ("jmp 5", pe.JMP(5)),
    ("jmp x--, 63 [15]", pe.JMP(63, pe.COND_XDEC, d=15)),
    ("jmp !x, 0", pe.JMP(0, pe.COND_NOTX)),
    ("jmp pin, 9", pe.JMP(9, pe.COND_PIN)),
    ("wait 0 pin 0", pe.WAIT(0, 0)),
    ("wait 1 gpio 15 [3]", pe.WAIT(1, 15, pe.WAIT_GPIO, d=3)),
    ("in pins, 1", pe.IN_PINS(1)),
    ("in x, 32", pe.IN_X(0)),
    ("in null, 7 [2]", pe.IN_NULL(7, d=2)),
    ("in cnt, 24", 0x2000 | (0b010 << 5) | 24),     # there is no encoder in protoemu.py
    ("in cnt, 32 [1]", 0x2140),
    ("out pins, 8", pe.OUT_PINS(8)),
    ("out x, 1", pe.OUT_X(1)),
    ("out pindirs, 32 [9]", pe.OUT_PINDIRS(0, d=9)),
    ("pull", pe.PULL()),
    ("pull block", pe.PULL(block=1)),
    ("pull noblock [1]", pe.PULL(d=1, block=0)),
    ("push", pe.PUSH(block=1)),
    ("push noblock", pe.PUSH(block=0)),
    ("set pins, 31", pe.SET_PINS(31)),
    ("set x, 0", pe.SET_X(0)),
    ("set pindirs, 0b11 [7]", pe.SET_PINDIRS(3, d=7)),
])
def test_instruction_forms(source, expected):
    assert words(source) == [expected]


@pytest.mark.parametrize("source, expected", [
    ("SET X, 0x1F", pe.SET_X(31)),                 # upper case, hex
    ("Jmp X--, 3", pe.JMP(3, pe.COND_XDEC)),
    ("  set   x ,   7   [ 10 ]  ; yorum", 0x7A27),  # spaces and comment
    ("loop: jmp loop", pe.JMP(0)),                 # label and instruction on the same line
    (".word 0xF000", 0xF000),
])
def test_syntax_variants(source, expected):
    assert words(source) == [expected]


def test_define_and_forward_label():
    src = """
    .define LED 2
    .define WAIT_TICKS 15
        jmp later               ; ileri label
        set pins, LED [WAIT_TICKS]
    later:
        jmp later
    """
    assert words(src) == [pe.JMP(2), pe.SET_PINS(2, d=15), pe.JMP(2)]


def test_numeric_jump_target_is_absolute():
    """A target written as a number does not shift with base, a label does."""
    src = "top: jmp top\njmp 0"
    assert words(src, base=10) == [pe.JMP(10), pe.JMP(0)]


def test_defines_from_caller():
    assert words("set x, N", defines={"N": 5}) == [pe.SET_X(5)]


# ======================================================================
# 4. Disassembler and round-trip
# ======================================================================
def test_every_word_round_trips():
    """Every 16-bit word: disassemble -> assemble gives the same word."""
    bad = [w for w in range(1 << 16) if words(asm.disassemble(w)) != [w]]
    assert not bad, f"{len(bad)} words: first {bad[0]:#06x} -> {asm.disassemble(bad[0])}"


def test_valid_encoding_count():
    """The number of valid words equals the number computed from the fields in docs/isa.md:
    JMP 4*64, WAIT 2*2*16, IN 4*32, OUT/SET 3*32, PULL/PUSH 4; all with 16 delays."""
    expected = 16 * (4 * 64 + 2 * 2 * 16 + 4 * 32 + 3 * 32 * 2 + 4)
    valid = sum(1 for w in range(1 << 16) if not asm.disassemble(w).startswith(".word"))
    assert valid == expected == 10304


@pytest.mark.parametrize("word, text", [
    (0x7A27, "set x, 7 [10]"),
    (0x0E43, "jmp x--, 3 [14]"),
    (0x1020, "wait 0 pin 0"),
    (0x2000, "in pins, 32"),
    (0x4080, "push noblock"),
    (0x4040, "pull block"),
    (0x5000, ".word 0x5000"),       # reserved opcode
    (0x1040, ".word 0x1040"),       # WAIT source 1x: reserved
    (0x1010, ".word 0x1010"),       # WAIT bit 4 is unused
    (0x2040, "in cnt, 32"),
    (0x2080, ".word 0x2080"),       # IN source 100: reserved
    (0x4001, ".word 0x4001"),       # PULL [5:0] unused
])
def test_disassemble_text(word, text):
    assert asm.disassemble(word) == text


# ======================================================================
# 5. Errors: message and line number
# ======================================================================
@pytest.mark.parametrize("source, line, message", [
    ("set x, 1 [16]", 1, "delay must be 0..15, got 16"),
    ("set x, 32", 1, "set value must be 0..31"),
    ("in pins, 0", 1, "bit count must be 1..32"),
    ("out pins, 33", 1, "bit count must be 1..32"),
    ("jmp 64", 1, "jump target must be 0..63"),
    ("wait 2 pin 0", 1, "wait level must be 0..1"),
    ("wait 1 pin 16", 1, "pin index must be 0..15"),
    ("wait 1 pins 0", 1, "invalid wait source 'pins' (valid: gpio, pin)"),
    ("in pindirs, 1", 1, "invalid in source"),
    ("out null, 1", 1, "invalid out destination"),
    ("set y, 1", 1, "invalid set destination"),
    ("jmp x++, 0", 1, "invalid jmp condition"),
    ("pull always", 1, "invalid pull option"),
    ("nop", 1, "unknown instruction 'nop'"),
    (".org 5", 1, "unknown directive '.org'"),
    ("\n\njmp nowhere", 3, "undefined label 'nowhere'"),
    ("a:\na:", 2, "'a' is already defined"),
    (".define N 1\nN: jmp N", 2, "'N' is already defined"),
    ("pin: jmp 0", 1, "reserved word"),
    ("set x, banana", 1, "invalid set value 'banana'"),
    ("lbl: set x, lbl", 1, "'lbl' is a label"),
    ("set x", 1, "usage: set"),
    ("wait 1 pin", 1, "usage: wait"),
    ("jmp", 1, "usage: jmp"),
    (".define N", 1, "usage: .define"),
    ("\n".join(["set x, 0"] * 65), 65, "does not fit in instruction memory"),
    (".wrap\nset x, 0", 1, ".wrap must follow an instruction"),
    ("set x, 0\n.wrap_target", 2, ".wrap_target must be followed by an instruction"),
    (".wrap_target\nset x, 0\n.wrap_target\nset x, 1", 3, ".wrap_target is already set on line 1"),
    ("set x, 0\n.wrap\nset x, 1\n.wrap", 4, ".wrap is already set on line 2"),
    ("set x, 0\n.wrap top", 2, "usage: .wrap (no operands)"),
])
def test_errors(source, line, message):
    with pytest.raises(asm.AsmError) as e:
        asm.assemble(source, filename="t.haay")
    assert e.value.line == line
    assert message in e.value.message
    assert str(e.value).startswith(f"t.haay:{line}: ")


def test_error_shows_source_line():
    with pytest.raises(asm.AsmError) as e:
        asm.assemble("set x, 1\n  jmp x--, missing   ; yorum", filename="p.haay")
    assert str(e.value) == "p.haay:2: undefined label 'missing'\n    jmp x--, missing   ; yorum"


def test_base_limits():
    with pytest.raises(asm.AsmError, match="base must be 0..63, got 64"):
        asm.assemble("jmp 0", base=64)
    with pytest.raises(asm.AsmError, match="does not fit in instruction memory"):
        asm.assemble_file(PROGRAMS / "i2c_master.haay", base=64 - 25)
    assert len(asm.assemble_file(PROGRAMS / "i2c_master.haay", base=64 - 26)) == 26


# ======================================================================
# 6. Outputs and command line
# ======================================================================
def test_outputs():
    prog = asm.assemble("top: set x, 7 [10]\njmp top", base=2)
    assert prog.to_hex() == "7A27\n0002\n"
    assert prog.to_python() == "[0x7A27, 0x0002]\n"
    assert prog.imem_frame() == bytes([0x01, 0x02, 0x7A, 0x27, 0x00, 0x02])
    assert prog.to_listing().splitlines()[0] == "  2: 7A27    top: set x, 7 [10]"


def test_module_output_is_importable():
    prog = asm.assemble_file(PROGRAMS / "uart_rx.haay", base=4)
    ns = {}
    exec(prog.to_module("uart_rx"), ns)
    assert ns["WORDS"] == prog.words
    assert ns["BASE"] == 4
    assert ns["LABELS"] == {"top": 4, "bitloop": 7, "good": 13}
    assert ns["EXECCTRL"] == 0                      # no wrap


def test_module_and_listing_with_wrap():
    prog = asm.assemble_file(PROGRAMS / "uart_rx_wrap.haay", base=4)
    ns = {}
    exec(prog.to_module("uart_rx_wrap"), ns)
    assert ns["EXECCTRL"] == prog.execctrl == pe.uart_rx_v2(4)[1]
    assert prog.to_listing().splitlines()[-2:] == [
        "; wrap: after 13 continue at 4", f"; EXECCTRL = 0x{prog.execctrl:08X}"]


def test_cli_frame_matches_info_example(capsys):
    """The UART example in docs/info.md: the IMEM_WRITE frame."""
    assert asm.main([str(PROGRAMS / "uart_tx.haay"), "-f", "frame"]) == 0
    assert capsys.readouterr().out == (
        "01 00 70 01 40 40 76 00 70 27 36 01 00 44 77 01 00 01 70 01 70 81 00 00\n")


def test_cli_error_exit_code(tmp_path, capsys):
    bad = tmp_path / "bad.haay"
    bad.write_text("set x, 99\n")
    assert asm.main([str(bad)]) == 1
    assert "bad.haay:1: set value must be 0..31, got 99" in capsys.readouterr().err


def test_cli_disasm_round_trip(tmp_path, capsys):
    hexfile = tmp_path / "p.hex"
    asm.main([str(PROGRAMS / "spi_master.haay"), "-f", "hex", "-o", str(hexfile)])
    assert asm.main([str(hexfile), "--disasm"]) == 0
    lines = capsys.readouterr().out.splitlines()
    source = "\n".join(line.split(None, 2)[2] for line in lines)
    assert words(source) == pe.SPI_PROG


# ======================================================================
# 7. Wrap (docs/isa.md section 3.8, 9.6)
# ======================================================================
def execctrl(bottom, top):
    """The expected EXECCTRL, from the hand-written packer in protoemu.py."""
    return pe.pack_execctrl(bottom, top)


@pytest.mark.parametrize("base", [0, 5, 64 - 10])
def test_uart_tx_wrap_matches_hand_encoding(base):
    """uart_tx_wrap.haay = protoemu.uart_tx_v2_with_oe: words, entry address, EXECCTRL."""
    prog = asm.assemble_file(PROGRAMS / "uart_tx_wrap.haay", base=base)
    expected, start_addr, ctrl = pe.uart_tx_v2_with_oe(base)
    assert prog.words == expected
    assert prog.labels["entry"] == start_addr
    assert prog.execctrl == ctrl
    assert (prog.wrap_bottom, prog.wrap_top) == (base + 1, base + 6)


@pytest.mark.parametrize("base", [0, 7, 64 - 10])
def test_uart_rx_wrap_matches_hand_encoding(base):
    prog = asm.assemble_file(PROGRAMS / "uart_rx_wrap.haay", base=base)
    expected, ctrl = pe.uart_rx_v2(base)
    assert prog.words == expected
    assert prog.execctrl == ctrl


def test_isa_wrap_example():
    """docs/isa.md section 10.5: addresses 0-9 of section 10.2 + the EXECCTRL in the table."""
    text = (ROOT / "docs" / "isa.md").read_text(encoding="utf-8")
    section = text.split("### 10.5", 1)[1].split("\n## ", 1)[0]
    m = re.search(r"`wrap_bottom = (\d+)`, `wrap_top = (\d+)`, `wrap_en = 1`", section)
    prog = asm.assemble_file(PROGRAMS / "uart_rx_wrap.haay")
    assert (prog.wrap_bottom, prog.wrap_top) == (int(m.group(1)), int(m.group(2)))
    assert prog.words == asm.assemble_file(PROGRAMS / "uart_rx.haay").words[:10]


def test_no_wrap_is_execctrl_zero():
    prog = asm.assemble("top: set x, 1\njmp top")
    assert prog.execctrl == 0
    assert prog.wrap_bottom is None and prog.wrap_top is None
    assert "wrap" not in prog.to_listing()


@pytest.mark.parametrize("source, bottom, top", [
    ("set x, 0\n.wrap_target\nset x, 1\nset x, 2\n.wrap\nset x, 3", 1, 2),
    ("set x, 0\nset x, 1\n.wrap\nset x, 2", 0, 1),            # no .wrap_target: first instruction
    ("set x, 0\n.wrap_target\nset x, 1\nset x, 2", 1, 2),     # no .wrap: last instruction
    (".wrap_target\nset x, 0\n.wrap", 0, 0),                   # one-instruction loop
    ("set x, 0\n.wrap\n.wrap_target\nset x, 1", 1, 0),        # wrap_bottom > wrap_top is possible
    ("set x, 0\nloop: .wrap_target\nset x, 1\n.wrap", 1, 1),  # label on the same line
    (".word 0x7001\n.wrap_target\n.word 0x7002\n.wrap", 1, 1),
    ("; yorum\n.WRAP_TARGET ; yorum\nset x, 0\n.Wrap", 0, 0),  # upper/lower case, comment
])
def test_wrap_directives(source, bottom, top):
    prog = asm.assemble(source)
    assert (prog.wrap_bottom, prog.wrap_top) == (bottom, top)
    assert prog.execctrl == execctrl(bottom, top)


def test_wrap_follows_base():
    prog = asm.assemble("set x, 0\n.wrap_target\nset x, 1\n.wrap\nset x, 2", base=40)
    assert (prog.wrap_bottom, prog.wrap_top) == (41, 41)
    assert prog.execctrl == execctrl(41, 41)


def test_wrap_does_not_change_the_words():
    """Directives produce no words: the same source without directives gives the same words."""
    with_wrap = asm.assemble_file(PROGRAMS / "uart_rx_wrap.haay")
    plain = (PROGRAMS / "uart_rx_wrap.haay").read_text(encoding="utf-8")
    plain = "\n".join(l for l in plain.splitlines() if not l.strip().startswith(".wrap"))
    assert asm.assemble(plain).words == with_wrap.words


# ======================================================================
# 8. Side-set (docs/isa.md section 3.9, 4.1, 9.6)
# ======================================================================
SIDE_CONFIGS = [(1, False), (2, False), (1, True), (2, True)]


def side_field(count, opt, value, delay):
    """Builds the [11:8] field bit by bit from the table in docs/isa.md 4.1 (independent of the
    assembler): en (opt) at the top, then s(count-1)..s0, delay at the bottom."""
    bits = []
    if opt:
        bits.append(0 if value is None else 1)
    for k in reversed(range(count)):
        bits.append(0 if value is None else (value >> k) & 1)
    dbits = 4 - len(bits)
    bits += [(delay >> k) & 1 for k in reversed(range(dbits))]
    assert len(bits) == 4 and delay < (1 << dbits)
    return int("".join(map(str, bits)), 2)


def directive(count, opt, pindirs=False):
    return f".side_set {count}" + (" opt" if opt else "") + (" pindirs" if pindirs else "")


@pytest.mark.parametrize("count, opt", SIDE_CONFIGS)
def test_side_field_matches_table(count, opt):
    """For every side value and every delay the [11:8] field is as in the table; the operand bits do
    not change."""
    max_delay = (1 << (4 - count - opt)) - 1
    for value in range(1 << count):
        for delay in range(max_delay + 1):
            w = words(f"{directive(count, opt)}\nset x, 5 side {value} [{delay}]")[0]
            assert w == 0x7025 | (side_field(count, opt, value, delay) << 8), (value, delay, hex(w))


@pytest.mark.parametrize("count, opt", [(1, True), (2, True)])
def test_side_optional(count, opt):
    """opt: an instruction without side gets en = 0, delay is still limited."""
    max_delay = (1 << (4 - count - opt)) - 1
    w = words(f"{directive(count, opt)}\njmp 3 [{max_delay}]")[0]
    assert w == (side_field(count, opt, None, max_delay) << 8) | 3
    assert (w >> 11) & 1 == 0


@pytest.mark.parametrize("source, word", [
    # examples in docs/isa.md 3.9: I2C (1 opt pindirs) and SPI (2 opt)
    (".side_set 1 opt pindirs\nwait 1 pin 1 side 0 [3]", 0x1BA1),
    (".side_set 1 opt pindirs\nout pindirs, 1 side 1 [2]", 0x3E81),
    (".side_set 1 opt pindirs\npull block", 0x4040),
    (".side_set 2 opt\nset pindirs, 3 side 2", 0x7C83),
    (".side_set 2 opt\njmp x--, 0 side 1 [1]", 0x0B40),
    (".side_set 2\npull side 3", 0x4C40),            # instruction without operand
    (".SIDE_SET 1\nset x, 0 SIDE 1 [7]", 0x7F20),      # upper/lower case
    (".side_set 1\nl: set x, 0 side 1\njmp l side 0", None),
])
def test_side_examples(source, word):
    w = words(source)
    if word is not None:
        assert w[0] == word, hex(w[0])
    else:
        assert w == [0x7820, 0x0000]


@pytest.mark.parametrize("source, line, message", [
    ("set x, 0 side 1", 1, "'side' needs a .side_set directive"),
    (".side_set 1\nset x, 0", 2, "missing 'side' value"),
    (".side_set 1\nset x, 0 side 2", 2, "side value must be 0..1, got 2"),
    (".side_set 2\nset x, 0 side 4", 2, "side value must be 0..3, got 4"),
    (".side_set 1\nset x, 0 side 0 [8]", 2, "delay must be 0..7 with '.side_set 1'"),
    (".side_set 2\nset x, 0 side 0 [4]", 2, "delay must be 0..3 with '.side_set 2'"),
    (".side_set 1 opt\nset x, 0 [4]", 2, "delay must be 0..3 with '.side_set 1 opt'"),
    (".side_set 2 opt pindirs\nset x, 0 [2]", 2, "delay must be 0..1"),
    (".side_set 0", 1, "side-set pin count must be 1..2, got 0"),
    (".side_set 3", 1, "side-set pin count must be 1..2, got 3"),
    (".side_set", 1, "usage: .side_set count [opt] [pindirs]"),
    (".side_set 1 optional", 1, "invalid .side_set option 'optional'"),
    (".side_set 1 opt opt", 1, "repeated .side_set option"),
    ("set x, 0\n.side_set 1", 2, ".side_set must come before the first instruction"),
    (".side_set 1\n.side_set 1", 2, ".side_set is already set"),
    (".side_set 1\nside: set x, 0 side 0", 2, "reserved word"),
    (".side_set 1\nset x, 0 side", 2, "invalid set value"),
])
def test_side_errors(source, line, message):
    with pytest.raises(asm.AsmError) as e:
        asm.assemble(source, filename="t.haay")
    assert e.value.line == line
    assert message in e.value.message


@pytest.mark.parametrize("pindirs", [False, True])
@pytest.mark.parametrize("count, opt", SIDE_CONFIGS)
def test_side_execctrl(count, opt, pindirs):
    """EXECCTRL: [18:17] side_count, [19] side_pindir, [20] side_opt (docs/isa.md 9.6).
    side_base and release_on_disable are the host's choice: execctrl_for()."""
    prog = asm.assemble(f"{directive(count, opt, pindirs)}\nset x, 0 side 0")
    assert prog.execctrl == (count << 17) | (pindirs << 19) | (opt << 20)
    assert prog.execctrl_for(side_base=9) == prog.execctrl | (9 << 13)
    assert prog.execctrl_for(side_base=15, release_on_disable=True) == \
        prog.execctrl | (15 << 13) | (1 << 21)
    with pytest.raises(ValueError):
        prog.execctrl_for(side_base=16)


def test_side_and_wrap_execctrl():
    prog = asm.assemble(".side_set 1 opt\n.wrap_target\nset x, 0\nset x, 1 side 1\n.wrap", base=5)
    assert prog.execctrl == (1 << 20) | (1 << 17) | (1 << 12) | (6 << 6) | 5
    assert asm.assemble("set x, 0").execctrl_for(release_on_disable=True) == 1 << 21


@pytest.mark.parametrize("count, opt", SIDE_CONFIGS)
def test_side_round_trip(count, opt):
    """Every word: with the side-set setting, disassemble -> assemble gives the same word."""
    ss = asm.SideSet(count, opt)
    head = ss.directive() + "\n"
    bad = [w for w in range(1 << 16) if words(head + asm.disassemble(w, ss)) != [w]]
    assert not bad, f"{len(bad)} words: first {bad[0]:#06x} -> {asm.disassemble(bad[0], ss)}"


@pytest.mark.parametrize("word, side_set, text", [
    (0x1BA1, asm.SideSet(1, True, True), "wait 1 pin 1 side 0 [3]"),
    (0x4040, asm.SideSet(1, True, True), "pull block"),
    (0x0B40, asm.SideSet(2, True), "jmp x--, 0 side 1 [1]"),
    (0x7F20, asm.SideSet(1), "set x, 0 side 1 [7]"),
    (0x7020, asm.SideSet(2), "set x, 0 side 0"),
    (0x7420, asm.SideSet(1, True), ".word 0x7420"),   # en = 0 but s0 = 1: unused bit
])
def test_side_disassemble_text(word, side_set, text):
    assert asm.disassemble(word, side_set) == text


def test_side_outputs(tmp_path, capsys):
    """Listing, MicroPython module and --disasm --side-set."""
    src = tmp_path / "s.haay"
    src.write_text(".side_set 2 opt\nset pindirs, 3 side 2\nout pins, 1 [1]\njmp 0 side 1 [1]\n")
    prog = asm.assemble_file(src)
    tail = prog.to_listing().splitlines()[-2:]
    assert tail == ["; side-set: 2 pin(s) from side_base, optional",
                    f"; EXECCTRL = 0x{prog.execctrl:08X} (side_base 0: add side_base << 13)"]
    ns = {}
    exec(prog.to_module("s"), ns)
    assert ns["EXECCTRL"] == prog.execctrl and ns["EXECCTRL_SIDE_BASE_SHIFT"] == 13

    hexfile = tmp_path / "s.hex"
    asm.main([str(src), "-f", "hex", "-o", str(hexfile)])
    assert asm.main([str(hexfile), "--disasm", "--side-set", "2 opt"]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert lines[0].strip() == ".side_set 2 opt"
    source = "\n".join([lines[0]] + [line.split(None, 2)[2] for line in lines[1:]])
    assert words(source) == prog.words
    assert asm.main([str(hexfile), "--disasm", "--side-set", "3"]) == 1
    assert "side-set pin count must be 1..2" in capsys.readouterr().err
