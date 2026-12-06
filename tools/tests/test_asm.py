# SPDX-License-Identifier: Apache-2.0
"""
Assembler testleri (pytest): python -m pytest tools/tests

  1. Kabul: tools/programs/*.haay, protoemu.py'deki elle encode edilmis
     programlarin birebir aynisini uretir (RTL testlerinde kullanilan kelimeler).
  2. Dokuman: docs/isa.md'deki encoding ornegi ve UART RX tablosu assembler ile ayni.
  3. Her instruction bicimi protoemu.py'deki encoder ile ayni kelimeyi verir.
  4. Round-trip: 65536 kelimenin hepsi icin assemble(disassemble(w)) == w.
  5. Hatalar: her hata turu dogru satiri ve dogru mesaji verir.
  6. Ciktilar: listing, hex, Python listesi, IMEM_WRITE frame'i, MicroPython modulu.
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
# 1. Kabul: ornek programlar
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
    """Label'lar base kadar kayar; sonuc protoemu.relocate() ile ayni."""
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
    """Ornek programlarin boyutlari (docs/assembler.md tablosuyla ayni)."""
    sizes = {p.stem: len(asm.assemble_file(p)) for p in sorted(PROGRAMS.glob("*.haay"))}
    assert sizes == {"cec": 20, "i2c_master": 26, "onewire": 25, "spi_master": 17,
                     "uart_rx": 13, "uart_tx": 11, "ws2812": 14}


# ======================================================================
# 2. Dokumanla tutarlilik (docs/isa.md)
# ======================================================================
def test_isa_encoding_example():
    """docs/isa.md bolum 4.3: set x, 7 [10] = 0x7A27."""
    assert words("set x, 7 [10]") == [0x7A27]


def test_isa_uart_rx_table():
    """docs/isa.md bolum 10.2: tablodaki assembly kolonu, kod kolonunu uretir."""
    text = (ROOT / "docs" / "isa.md").read_text(encoding="utf-8")
    section = text.split("### 10.2", 1)[1].split("### 10.3", 1)[0]
    rows = re.findall(r"^\| *(\d+) *\| *`0x([0-9A-F]{4})` *\| *`([^`]*)`", section, re.M)
    assert len(rows) == 13
    assert [int(a) for a, _, _ in rows] == list(range(13))
    source = "\n".join(src for _, _, src in rows)
    assert words(source) == [int(code, 16) for _, code, _ in rows]


# ======================================================================
# 3. Her instruction bicimi, protoemu.py'deki encoder'a karsi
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
    ("SET X, 0x1F", pe.SET_X(31)),                 # buyuk harf, hex
    ("Jmp X--, 3", pe.JMP(3, pe.COND_XDEC)),
    ("  set   x ,   7   [ 10 ]  ; yorum", 0x7A27),  # bosluklar ve yorum
    ("loop: jmp loop", pe.JMP(0)),                 # label ve instruction ayni satirda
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
    """Sayi olarak yazilan hedef base ile kaymaz, label kayar."""
    src = "top: jmp top\njmp 0"
    assert words(src, base=10) == [pe.JMP(10), pe.JMP(0)]


def test_defines_from_caller():
    assert words("set x, N", defines={"N": 5}) == [pe.SET_X(5)]


# ======================================================================
# 4. Disassembler ve round-trip
# ======================================================================
def test_every_word_round_trips():
    """Her 16 bitlik kelime: disassemble -> assemble ayni kelimeyi verir."""
    bad = [w for w in range(1 << 16) if words(asm.disassemble(w)) != [w]]
    assert not bad, f"{len(bad)} kelime: ilk {bad[0]:#06x} -> {asm.disassemble(bad[0])}"


def test_valid_encoding_count():
    """Gecerli kelime sayisi, docs/isa.md'deki alanlardan hesaplanan sayiya esit:
    JMP 4*64, WAIT 2*2*16, IN/OUT/SET 3*32, PULL/PUSH 4; hepsi 16 delay ile."""
    expected = 16 * (4 * 64 + 2 * 2 * 16 + 3 * 32 * 3 + 4)
    valid = sum(1 for w in range(1 << 16) if not asm.disassemble(w).startswith(".word"))
    assert valid == expected == 9792


@pytest.mark.parametrize("word, text", [
    (0x7A27, "set x, 7 [10]"),
    (0x0E43, "jmp x--, 3 [14]"),
    (0x1020, "wait 0 pin 0"),
    (0x2000, "in pins, 32"),
    (0x4080, "push noblock"),
    (0x4040, "pull block"),
    (0x5000, ".word 0x5000"),       # rezerve opcode
    (0x1040, ".word 0x1040"),       # WAIT kaynak 1x: rezerve
    (0x1010, ".word 0x1010"),       # WAIT bit 4 kullanilmiyor
    (0x2040, ".word 0x2040"),       # IN kaynak 010: rezerve
    (0x4001, ".word 0x4001"),       # PULL [5:0] kullanilmiyor
])
def test_disassemble_text(word, text):
    assert asm.disassemble(word) == text


# ======================================================================
# 5. Hatalar: mesaj ve satir numarasi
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
# 6. Ciktilar ve komut satiri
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


def test_cli_frame_matches_info_example(capsys):
    """docs/info.md'deki UART ornegi: IMEM_WRITE frame'i."""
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
