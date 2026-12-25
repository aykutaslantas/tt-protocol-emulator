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
| `--side-set SPEC` | With `--disasm`: the program's side-set setting, written as in the directive (`--side-set "1 opt pindirs"`). |

Output formats:

| Format | Content | Use |
|--------|---------|-----|
| `list` | Address, machine word and source line for every instruction, then the size and, if the program uses wrap or side-set, the EXECCTRL value | Reading and reviewing a program |
| `hex` | One 4-digit hex word per line | Other tools, `--disasm` |
| `py` | A Python list of words | Test benches |
| `frame` | The complete IMEM_WRITE SPI frame as hex bytes: `01 BASE hi lo hi lo ...` | Sending the program from any SPI host |
| `module` | A Python module with `BASE`, `WORDS`, `LABELS` and `EXECCTRL` (with side-set also `EXECCTRL_SIDE_BASE_SHIFT`) | Importing on the RP2350 (MicroPython) |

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
prog.execctrl         # the value for SMn_EXECCTRL (0: no wrap, no side-set)
prog.execctrl_for(side_base=9, release_on_disable=True)   # with the host's choices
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
        instruction side v [delay]  ; with .side_set: side-set value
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
| `in` | `in pins, n`, `in x, n`, `in cnt, n`, `in null, n` (n = 1..32) |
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
| `.wrap_target` | The next instruction is `wrap_bottom`, the address the SM continues from after the wrap point. |
| `.wrap` | The previous instruction is `wrap_top`, the wrap point. |
| `.side_set count [opt] [pindirs]` | Side-set with `count` pins (1 or 2); `opt` makes the `side` suffix optional; `pindirs` makes side-set write the pin directions. Must come before the first instruction. |

### Wrap

`.wrap_target` and `.wrap` set the program wrap of [isa.md](isa.md) Section 3.8: after the
instruction before `.wrap` executes without a taken jump, the SM continues at the
instruction after `.wrap_target`, without spending a tick. The directives emit no words;
the assembler turns them into the value of SMn_EXECCTRL (`prog.execctrl`, Section 9.6),
which the host writes while the SM is disabled.

```
.wrap_target
loop:   pull block
        out pins, 8
        set pins, 0 [3]     ; wrap point: continue at 'loop'
.wrap
```

- If only `.wrap` is given, `wrap_bottom` is the first instruction of the program. If only
  `.wrap_target` is given, `wrap_top` is the last instruction.
- Each directive may appear once. Like labels, the addresses move with `--base`.
- `.wrap_target` may come after `.wrap` (`wrap_bottom` greater than `wrap_top`), and both
  may enclose a single instruction (a one-instruction loop).
- A program without the directives has `prog.execctrl == 0`: wrap disabled, as in ISA v1.

### Side-set

`.side_set` configures the side-set of [isa.md](isa.md) Section 3.9, and a `side v` suffix
gives an instruction's side-set value. The suffix comes after the operands and before the
delay:

```
.side_set 1 opt pindirs             ; one pin, optional, open drain
        wait 1 pin 1   side 0 [3]   ; release the line, then wait for it
        out  pindirs, 1 side 1 [2]  ; data bit and pull the line low
        pull block                  ; no suffix: the side-set pin is unchanged
```

- `v` is 0..1 with one pin and 0..3 with two pins; bit 0 drives `side_base`, bit 1
  `side_base + 1`.
- Without `opt`, every instruction needs a `side` suffix; a missing one is an error. With
  `opt`, an instruction without it leaves the side-set pins unchanged.
- Side-set takes the top `count` bits of the delay field, plus one with `opt`, so the delay
  range shrinks: 0..7 with `.side_set 1`, 0..3 with `.side_set 2` or `.side_set 1 opt`, 0..1
  with `.side_set 2 opt`. A larger delay is an error.
- The directive emits no words. The assembler puts `side_count`, `side_opt` and
  `side_pindir` into `prog.execctrl`. `side_base` is a pin placement, like the bases in
  PINCTRL, so it is chosen by the host: `prog.execctrl_for(side_base=...)` adds it, and
  `release_on_disable` ([isa.md](isa.md) Section 3.6) with it.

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
fit into the 64-word instruction memory at the given base. For wrap it rejects a `.wrap`
before the first instruction, a `.wrap_target` after the last one, and a directive that
appears twice. For side-set it rejects a `side` suffix without `.side_set`, a missing
suffix without `opt`, a value or delay that does not fit, a pin count other than 1 or 2,
and a `.side_set` after the first instruction or given twice.

## Disassembler

`disassemble(word)` returns the source text of one word. Words that are not valid
instructions (reserved opcodes, reserved source or destination codes, non-zero unused
bits) are returned as `.word 0x....`. As a result, every 16-bit word survives the round
trip `assemble(disassemble(word)) == word`, which the tests check for all 65536 words.

The meaning of the delay field depends on the side-set setting, so
`disassemble(word, side_set)` takes it as an argument (`SideSet(count, opt, pindirs)`), and
the command line takes it with `--side-set`. With side-set, the round trip holds for all
65536 words under each of the four settings; with `opt`, a word whose enable bit is 0 but
whose side-set value bits are not is returned as `.word`.

## Example programs

`tools/programs/` contains one program per protocol. Each file starts with the PINCTRL and
CLKDIV settings it needs and the format of the data the host exchanges with it.

| File | Protocol | Words |
|------|----------|-------|
| `uart_tx.haay` | UART transmitter, 8N1, 8 ticks per bit | 11 |
| `uart_rx.haay` | UART receiver, 8N1, 16x oversampling, back-to-back frames | 13 |
| `spi_master.haay` | SPI master, mode 0, MSB first, chip select per transfer | 17 |
| `spi_mode1.haay` | SPI master, mode 1 (CPOL 0, CPHA 1), 7 ticks per bit | 17 |
| `spi_mode2.haay` | SPI master, mode 2 (CPOL 1, CPHA 0), 6 ticks per bit | 17 |
| `spi_mode3.haay` | SPI master, mode 3 (CPOL 1, CPHA 1), 7 ticks per bit | 17 |
| `i2c_master.haay` | I2C master: START, STOP, byte write and read, ACK, clock stretching | 26 |
| `i2c_master_fast.haay` | `i2c_master.haay` for Fast-mode (400 kHz): SCL 6 ticks low and 4 high per bit | 26 |
| `ws2812.haay` | WS2812 LED chain driver, 889 kHz, 24 bits per LED | 14 |
| `onewire.haay` | 1-Wire master, standard speed: reset/presence, byte write and read | 25 |
| `can_tx.haay` | CAN 2.0A transmit: the host writes the finished bit sequence (CRC-15, stuffing); the program sets the bit rate (500 kbit/s at CLKDIV 10). Also sends the header of a LIN master | 7 |
| `i2s_tx.haay` | I2S transmitter: one host word per 16-bit stereo frame; BCLK, LRCLK and SD in standard I2S (48 kHz at CLKDIV 4 + 87/256) | 24 |
| `spdif_tx.haay` | S/PDIF transmitter: a fixed-rate half-cell stream, 32 per host word; the host builds the biphase-mark subframes (32 kHz at CLKDIV 4 + 226/256). Also sends the Manchester code of an EM4100 RFID tag (CLKDIV 5120) | 9 |
| `tdm_tx.haay` | TDM audio transmitter: one host word per 16-bit slot with the frame sync and data levels of each bit; bit clock by side-set (8 slots at 8 kHz at CLKDIV 9 + 196/256) | 9 |
| `nes_pad.haay` | NES controller host: latch pulse and eight clocks, the eight buttons in one RX word (83 kHz at CLKDIV 40) | 11 |
| `nec_tx.haay` | Infrared remote transmit: one host word per (mark, space) pair; 38 kHz carrier with 1/3 duty at CLKDIV 350 + 225/256 (flexibility trial). Also sends RC-6 (36 kHz at CLKDIV 370 + 95/256) | 9 |
| `cec.haay` | HDMI-CEC initiator: start bit, data blocks with EOM and ACK | 20 |
| `uart_tx_wrap.haay` | `uart_tx.haay` with wrap instead of the closing `jmp` (one tick less per byte) | 10 |
| `uart_rx_wrap.haay` | `uart_rx.haay` with wrap instead of the copied loop start ([isa.md](isa.md) Section 10.5). Also reads the LIN bus | 10 |
| `spi_master_v2.haay` | `spi_master.haay` with side-set for SCK and CS: 5 ticks per bit | 13 |
| `i2c_master_v2.haay` | `i2c_master.haay` with side-set for SCL (open drain) and wrap: 9 ticks per bit | 19 |
| `pulse_capture.haay` | Time stamps of both edges of one input (`in cnt`): pulse width, period, duty | 9 |
| `ps2_host.haay` | PS/2 host: frames from the device, command bytes to it with inhibit, request to send and ACK | 23 |
| `swd.haay` | SWD host: one command word drives or releases SWDIO for 1..32 SWCLK cycles; request, ACK, data and parity are sequences of commands. Also runs MDIO clause 22 with other command words (CLKDIV 3) | 11 |
| `jtag.haay` | JTAG master: 16 TCK cycles per host word (TDI, TMS), TDO into the RX word; IDCODE, IR and DR scans, daisy chains | 12 |
| `uart_sniff.haay` | UART sniffer: `uart_rx_wrap.haay` with a time stamp (`in cnt`) in each byte's word | 11 |

The UART, SPI and I2C programs produce exactly the machine code used by the RTL tests in
`test/`, so every one of them is verified in simulation; the two wrap programs produce the
words and EXECCTRL values of the UART v2 programs in `test/common/protoemu.py`, and the two
side-set programs run in the RTL tests of `test/core/test_sideset.py`. All programs also
run on the instruction set simulator against device models ([iss.md](iss.md)).
`i2c_master_fast.haay` is loaded by the RTL tests through the assembler, and its bus timing is
measured against the I2C Fast-mode limits (`tools/i2c_timing.py`).

## Tests

```
python -m pytest tools/tests
```

The tests check that:

- every example program assembles to the words used by the RTL tests, also when relocated;
- `.wrap_target` and `.wrap` give the right EXECCTRL value, including the defaults, `--base`
  and the error cases, and do not change the machine code;
- `side` values and delays are encoded as in the table of [isa.md](isa.md) Section 4.1 for
  every side-set setting, `.side_set` gives the right EXECCTRL fields, and every side-set
  error is reported;
- the encoding example, the UART receiver table and its wrap version in [isa.md](isa.md)
  match the assembler;
- every instruction form produces the same word as the reference encoders in
  `test/common/protoemu.py`;
- all 65536 words round-trip through the disassembler, without side-set and under each
  side-set setting, and the number of valid encodings
  equals the number derived from [isa.md](isa.md) (9792);
- every kind of error is reported with the right line and message;
- every output format, the command line and the disassembler work.
