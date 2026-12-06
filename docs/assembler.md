# Protocol Emulator assembler

`tools/asm.py` translates state machine programs from text into the 16-bit machine code
that the host loads with IMEM_WRITE. It also disassembles machine code back into text.

Source files use the extension **`.haay`**: they contain Protocol Emulator assembly. The
instruction set itself, including the exact behaviour and timing of every instruction, is
specified in [isa.md](isa.md); this document covers only the source format and the tool.

The assembler is a single Python file that needs only the Python standard library. It is
tested with Python 3.11 and 3.12.

## Usage

```
python tools/asm.py PROGRAM.haay [-b BASE] [-f FORMAT] [-o OUTPUT]
python tools/asm.py PROGRAM.hex --disasm [-b BASE]
```

| Option | Meaning |
|--------|---------|
| `-b`, `--base` | Address of the first instruction in instruction memory (default 0). Labels are placed relative to it. |
| `-f`, `--format` | Output format, see below (default `list`). |
| `-o`, `--output` | Write to a file instead of standard output. |
| `--disasm` | Read a hex file (one word per line) and print it as source text. |

Output formats:

| Format | Content | Use |
|--------|---------|-----|
| `list` | Address, machine word and source line for every instruction, then the size | Reading and reviewing a program |
| `hex` | One 4-digit hex word per line | Other tools, `--disasm` |
| `py` | A Python list of words | Test benches |
| `frame` | The complete IMEM_WRITE SPI frame as hex bytes: `01 BASE hi lo hi lo ...` | Sending the program from any SPI host |
| `module` | A Python module with `BASE`, `WORDS` and `LABELS` | Importing on the RP2350 (MicroPython) |

Example:

```
$ python tools/asm.py tools/programs/uart_rx.haay
  0: 1020    wait 0 pin RX
  1: 7F26    set x, 6 [15]
  2: 0603    jmp bitloop [6]
  ...
 12: 0603    jmp bitloop [6]
; 13 words, addresses 0..12 (instruction memory: 64 words)
```

As a library:

```python
from asm import assemble_file
prog = assemble_file("tools/programs/uart_tx.haay", base=0)
prog.words            # [0x7001, 0x4040, ...]
prog.labels["entry"]  # 8: the value for start_addr in PINCTRL
prog.imem_frame()     # bytes of the IMEM_WRITE frame
```

## Source format

One instruction per line. Everything after `;` is a comment. Blank lines are ignored.

```
; comment
.define NAME value          ; named constant
label:                      ; label on its own line
label: instruction          ; or before an instruction
        instruction [delay] ; optional delay, 0..15
```

- **Instruction names and keywords** (`jmp`, `pins`, `noblock`, ...) are case-insensitive.
  **Labels and constants** are case-sensitive.
- **Numbers** are decimal, hexadecimal (`0x1F`) or binary (`0b11`).
- **Names** start with a letter or `_` and contain letters, digits and `_`. Instruction names
  and keywords cannot be used as names.
- **Delay** is written in square brackets at the end of the line and may be a number or a
  constant: `set x, 6 [15]`.

### Instructions

The syntax follows Section 5 of [isa.md](isa.md):

| Instruction | Forms |
|-------------|-------|
| `jmp` | `jmp target`, `jmp x--, target`, `jmp !x, target`, `jmp pin, target` |
| `wait` | `wait 0\|1 pin index` (relative to `in_base`), `wait 0\|1 gpio index` (absolute pin) |
| `in` | `in pins, n`, `in x, n`, `in null, n` (n = 1..32) |
| `out` | `out pins, n`, `out x, n`, `out pindirs, n` (n = 1..32) |
| `pull` | `pull`, `pull block`, `pull noblock` |
| `push` | `push`, `push block`, `push noblock` |
| `set` | `set pins, v`, `set x, v`, `set pindirs, v` (v = 0..31) |

`pull` and `push` without an option are blocking. A bit count of 32 is encoded as 0.

### Jump targets

A `jmp` target is a label or a number. **Labels are relocated**: with `--base 20`, a label
on the first instruction has the address 20. **Numbers are absolute addresses** and are not
moved by `--base`. Use labels unless an absolute address is intended.

### Directives

| Directive | Meaning |
|-----------|---------|
| `.define NAME value` | Defines a constant. It can be used wherever a number is expected: values, bit counts, pin indices, delays. The value is a number or an earlier constant. |
| `.word value` | Emits a raw 16-bit word. The disassembler uses it for words that are not valid instructions. |

## Checks

The assembler stops at the first error and reports the file, the line number and the
line itself:

```
$ python tools/asm.py blink.haay
blink.haay:4: undefined label 'tpo'
    jmp tpo                 ; misspelled label
```

The exit status is 1 on an error, so the assembler can be used in scripts and builds.

It rejects, among others: unknown instructions, keywords and directives; undefined or
duplicate labels and constants; a delay above 15; a bit count outside 1..32; a `set` value
above 31; a pin index above 15; a jump target outside 0..63; and a program that does not
fit into the 64-word instruction memory at the given base.

## Disassembler

`disassemble(word)` returns the source text of one word. Words that are not valid
instructions (reserved opcodes, reserved source or destination codes, non-zero unused
bits) are returned as `.word 0x....`. As a result, every 16-bit word survives the round
trip `assemble(disassemble(word)) == word`, which the tests check for all 65536 words.

## Example programs

`tools/programs/` contains one program per protocol. Each file starts with the PINCTRL and
CLKDIV settings it needs and the format of the data the host exchanges with it.

| File | Protocol | Words |
|------|----------|-------|
| `uart_tx.haay` | UART transmitter, 8N1, 8 ticks per bit | 11 |
| `uart_rx.haay` | UART receiver, 8N1, 16x oversampling, back-to-back frames | 13 |
| `spi_master.haay` | SPI master, mode 0, MSB first, chip select per transfer | 17 |
| `i2c_master.haay` | I2C master: START, STOP, byte write and read, ACK, clock stretching | 26 |
| `ws2812.haay` | WS2812 LED chain driver, 889 kHz, 24 bits per LED | 14 |
| `onewire.haay` | 1-Wire master, standard speed: reset/presence, byte write and read | 25 |
| `cec.haay` | HDMI-CEC initiator: start bit, data blocks with EOM and ACK | 20 |

The UART, SPI and I2C programs produce exactly the machine code used by the RTL tests in
`test/`, so every one of them is verified in simulation. All programs also run on the
instruction set simulator against device models ([iss.md](iss.md)).

## Tests

```
python -m pytest tools/tests
```

The tests check that:

- every example program assembles to the words used by the RTL tests, also when relocated;
- the encoding example and the UART receiver table in [isa.md](isa.md) match the assembler;
- every instruction form produces the same word as the reference encoders in
  `test/common/protoemu.py`;
- all 65536 words round-trip through the disassembler, and the number of valid encodings
  equals the number derived from [isa.md](isa.md) (9792);
- every kind of error is reported with the right line and message;
- every output format, the command line and the disassembler work.
