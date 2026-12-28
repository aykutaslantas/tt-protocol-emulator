# Protocol Emulator instruction set simulator

`tools/iss.py` is a clock-accurate model of one state machine (SM). It runs the same
machine code as the chip and produces, clock by clock, the same register values and pin
levels that the chip's SM must produce.

The model is written from the specification, [isa.md](isa.md), and not from the RTL. Its author
had written the first version of isa.md from the RTL, so this is a second implementation, not an
independent reading of the intent ([verification.md](verification.md)). When the RTL and the model are run side by side
on the same program and inputs, any difference is a bug in the RTL, in the model, or in
the specification. Each behaviour in the source carries a reference to the section of
isa.md it implements.

The simulator is a single Python file that needs only the Python standard library (the
command line also uses the assembler, `tools/asm.py`). It is tested with Python 3.11 and
3.12.

## Scope

| Modelled | isa.md |
|----------|--------|
| Registers `pc`, `x`, `osr`, `isr`, `pins`, `pindirs` and the delay counter | 2.1 |
| CLKDIV and PINCTRL fields, OUT and SET pin groups, output enable | 8.2, 8.3, 9.3, 9.4 |
| EXECCTRL fields and program wrap | 3.8, 9.6 |
| Side-set: issue-time write, enable bit, priority over OUT/SET, reserved settings | 3.9, 4.1 |
| `release_on_disable` | 3.6, 8.3 |
| Fractional clock divider | 3.1 |
| Execution, delay, stall, enable and disable | 3.2 - 3.6 |
| Instruction register (the SM's copy of the word at `pc`) and IMEM writes while the SM runs | 3.2 |
| All instructions, including reserved opcodes, sources and destinations | 4, 5 |
| IN source 010 (`in cnt`): the shared cycle counter, an input of `step()` | 5.3 |
| Shift directions and a bit count of 0 | 6 |
| TX and RX FIFOs, overflow flags | 7, 9.2 |
| Input synchronizer and output register latency | 3.7 |

Not modelled: the SPI host interface (the model is driven through Python calls), the
merging of several SMs on one pin, and the pad differences between pins (a test bench
models them, see `tools/tests/test_iss_programs.py`).

## Time model

One call of `step()` is one rising clock edge.

- Host calls made between two `step()` calls (`imem_write`, `set_clkdiv`, `set_pinctrl`,
  `set_execctrl`, `enable`, `tx_push`, `rx_pop`, `clear_tx_overflow`, `clear_rx_overflow`) act like a host register
  written before the edge, or a request sampled at the edge: the SM uses the new value on
  the next `step()`.
- The `pins` argument of `step()` is the value at the inputs at that edge.
- The `cycle_cnt` argument of `step()` is the value of the core's shared cycle counter in
  that clock, which `in cnt` reads (default 0). The counter is an input, like the pins: it
  is shared by the four SMs and also counts the clocks in which the model is not stepped,
  such as reset and program loading.
- `step()` returns the register values after the edge as a `State`.

The two latencies of isa.md Section 3.7 are parameters:

| Parameter | Default | Meaning |
|-----------|---------|---------|
| `input_latency` | 2 | `pins` is the value at the input pads; the SM sees it 2 edges later. Use 0 to give the SM's own input directly. |
| `output_latency` | 1 | `pad_out` and `pad_oe` follow the SM's `pins` and output enables one clock later. Use 0 to make them equal. |

With the defaults, the model reproduces the reaction time and minimum pulse width of
isa.md Section 3.7 exactly. The synchronizer stages start at 0; run a few clocks with the
SM disabled before enabling it, as the host does on the chip.

## Library use

```python
import sys
sys.path.insert(0, "tools")
import asm
from iss import Sm

prog = asm.assemble_file("tools/programs/uart_tx.haay")
sm = Sm()                                   # input_latency=2, output_latency=1
sm.imem_write(0, prog.words)
sm.set_clkdiv(1 << 16)                      # one tick per clock
sm.set_pinctrl((1 << 4) | (1 << 13) | (prog.labels["entry"] << 17))   # TX = pin 0
sm.set_execctrl(prog.execctrl)              # wrap from the program (0 here: no wrap)
sm.step(); sm.step()                        # disabled: inputs settle, pc = start_addr
sm.enable()
sm.tx_push(0x4B)
for _ in range(100):
    st = sm.step(pins=0)
    print(st.cycle, st.pc, st.pad_out & 1)
```

`State` fields:

| Field | Meaning |
|-------|---------|
| `cycle` | Number of clocks since the model was created or reset |
| `en`, `tick`, `executed`, `stalled` | Enable, and what happened at this edge |
| `pins_in` | The input vector the SM used at this edge (after the input latency) |
| `pc`, `x`, `osr`, `isr`, `pins`, `pindirs`, `delay` | SM registers after the edge |
| `oe` | Output enables: `pindirs & (out_mask \| set_mask \| side_mask)` |
| `pad_out`, `pad_oe` | Values at the pads (after the output latency); an undriven pin reads 0 |
| `tx_level`, `rx_level`, `tx_overflow`, `rx_overflow` | FIFO state |

Other methods: `run(cycles, pins)` (pins may be a function of the clock number),
`reset()` (everything except the instruction memory, isa.md 2.3), and the properties
`clkdiv`, `pinctrl` and `execctrl`, which return the decoded fields.

`set_execctrl` keeps only bits `[21:0]` (isa.md 9.6). Writing EXECCTRL while the SM is
enabled is undefined on the chip (isa.md 9.5), so the model raises `IssError` instead of
guessing a behaviour.

Executing an instruction memory address that was never written raises `IssError`: on
the chip its content would be undefined.

Like the chip, the model keeps a copy of the word at `pc` (isa.md 3.2). The copy is read
when the SM moves to an address and on every clock while the SM is disabled, and it sees
the memory as it was before the edge: a word written on the same clock is not in the copy.
So a write to the address the SM is at, or to the address it moves to on that clock, takes
effect only on the SM's next visit. `imem_write` updates `sm.imem` at once; only the copy
follows the edge. If the copy was taken before the address was ever written (the SM was
enabled on the clock right after the first load, which an SPI host cannot do), the model
reads the memory when the instruction executes; on the chip the result would be undefined.

## Command line

```
python tools/iss.py PROGRAM.haay [--clkdiv INT[:FRAC]] [--pinctrl VALUE] [--execctrl VALUE] [--start LABEL]
                                 [--tx WORD ...] [--pins VALUE] [--cycles N] [--all]
```

| Option | Meaning |
|--------|---------|
| `--clkdiv` | Tick period, `INT` or `INT:FRAC` with `FRAC` in 1/256 clock (default 1) |
| `--pinctrl` | SMn_PINCTRL value (default 0) |
| `--execctrl` | SMn_EXECCTRL value (default: from the program's `.wrap_target`, `.wrap` and `.side_set`, with `side_base` 0) |
| `--start` | Label to start from; replaces `start_addr` |
| `--tx` | Words for the TX FIFO, pushed while it is not full |
| `--pins` | Constant value of the 16 input pads (default 0) |
| `--cycles` | Number of clocks to run (default 100) |
| `--all` | Print every clock, not only clocks on which an instruction executes |

Example: the UART transmitter on pin 0, sending `0x4B`:

```
$ python tools/iss.py tools/programs/uart_tx.haay --start entry --pinctrl 0x2010 --tx 0x4B --cycles 30
 clock  pc  instruction                     x      osr      isr pins dirs  pad
     3   8  set pins, 1              00000000 00000000 00000000 0001 0000 0000
     4   9  set pindirs, 1           00000000 00000000 00000000 0001 0001 0000
     5  10  jmp 0                    00000000 00000000 00000000 0001 0001 0001
     6   0  set pins, 1              00000000 00000000 00000000 0001 0001 0001
     7   1  pull block               00000000 0000004B 00000000 0001 0001 0001
     8   2  set pins, 0 [6]          00000000 0000004B 00000000 0000 0001 0001
    15   3  set x, 7                 00000007 0000004B 00000000 0000 0001 0000
    16   4  out pins, 1 [6]          00000007 00000025 00000000 0001 0001 0000
    23   5  jmp x--, 4               00000006 00000025 00000000 0001 0001 0001
    ...
```

The `pad` column changes one clock after `pins` (output latency), and the start bit lasts
8 clocks: `set pins, 0 [6]` plus the following `set x, 7`.

## Tests

```
python -m pytest tools/tests
```

- `test_iss.py`: one test per rule of isa.md, with the section in each docstring: field
  decoding, clock divider, delay and stall, every instruction and its corner cases, FIFO
  interactions, input and output latency, the reaction time and minimum pulse width of
  Section 3.7, and every rule of program wrap (Section 3.8: jumps, delay and stall at the
  wrap point, `wrap_bottom` above `wrap_top`, one-instruction loops, EXECCTRL fields),
  side-set and `release_on_disable` (Sections 3.6 and 3.9: every row of the encoding
  table, the enable bit, `side_pindir`, the side-set write on a stalled `WAIT` and a
  stalled `PULL`, no write on delay ticks or while disabled, priority over `OUT` and `SET`,
  the reserved settings, pins above 15, release and pad timing), and
  IMEM writes while the SM runs (Section 3.2: the address the SM is at, the address it moves
  to on the same clock or one clock later, an unreached address, `start_addr` while
  disabled).
- `test_iss_programs.py`: the programs in `tools/programs/` run on the model at chip
  level against device models written from the program headers: a UART receiver and
  transmitter (including back-to-back frames with bits 4.5 % too short and 3.5 % too long, and a
  framing error), an SPI mode 0 target, and an I2C target with clock stretching. The UART tests
  also run the wrap versions of both programs. The SPI and I2C tests also run the side-set
  versions (`spi_master_v2.haay`, `i2c_master_v2.haay`) at CLKDIV 1, 8 and 60, and measure
  their timing: SCK and SCL high and low times per CLKDIV, the 100 kHz and 400 kHz settings
  of the I2C program, that the I2C master never changes SDA on the clock on which SCL
  changes, and the largest MISO output delay of the SPI target that both SPI programs
  still read correctly.
- `test_pulse_capture.py`: `pulse_capture.haay` against the pulse source of
  `test/common/models/pulse.py`, with the shared cycle counter given to `step()`: exact widths
  at CLKDIV 1, the constant time-stamp offset, pulses below the limits of the program header
  (the late edge shortens the next interval by the same amount), the resolution at other
  CLKDIV values, the counter wrap, a full RX FIFO and a line that is high at the start.
  RTL tests: `test/core/test_pulse_capture.py`.
- `test_uart_sniff.py`: `uart_sniff.haay` against the UART line of `test/common/models/uart.py`:
  bytes and time stamps, back-to-back frames at 115200 baud with bits 4 % too short to 3 % too long, two
  lines merged by time, a framing error, the counter wrap, and the same sampling clocks as
  `uart_rx_wrap.haay`. RTL tests: `test/core/test_uart_sniff.py`.
- `test_ws2812.py`: the WS2812 LED chain model in `test/common/models/` is tested on its
  own (every timing violation is reported), then `ws2812.haay` runs on the model at chip
  level: colours, exact bit timing across LED boundaries, latch when the host pauses, and
  detection of a host underrun. The RTL tests in `test/core/test_ws2812.py` use the same
  device model.
- `test_onewire.py`: the same for the 1-Wire target model (presence, ROM and scratchpad
  commands with CRC8, master timing checks) and `onewire.haay`, also with a worst-case
  target that holds a 0 bit for only 15 us. The program samples at 13 us; the shortest
  hold it still reads is 12.925 us, which gives the 2 us margin. RTL tests:
  `test/core/test_onewire.py` (with the 2-clock input synchronizer for the worst case).
- `test_cec.py`: the same for the HDMI-CEC follower model (message decoding, ACK for
  directly addressed and broadcast messages, initiator timing checks) and `cec.haay`,
  including a lost arbitration seen by the host. RTL tests: `test/core/test_cec.py`.

The tests were checked by mutation: each rule of the model was broken on purpose, one at
a time, and the tests failed for every change that alters observable behaviour.

## Lockstep with the RTL

`test/lockstep/` runs the RTL core (`src/core.v`: four SMs, the shared instruction memory,
the FIFOs and the registered pin outputs) and four instances of the model side by side.
Both get the same program, configuration, input pins and host traffic, and after every
clock edge the test compares, for each SM:

- the decisions before the edge: tick, execute and stall;
- the registers after the edge: `pc`, `x`, `osr`, `isr`, `pins`, `pindirs` and the delay
  counter;
- the FIFO levels and overflow flags, and the RX word the host reads;
- the shared cycle counter, against the test's own count of clock edges since reset; the
  same count is the `cycle_cnt` input of the four models;
- the core's registered `pins_out` and `pins_driven`, against the outputs of the four
  models merged by the rule of isa.md 8.4.

The model runs with `input_latency=0`, because the core receives synchronized inputs (the
synchronizer is in `src/project.v`), and with `output_latency=1`, which matches the core's
output register.

```
cd test/lockstep && make                  # random seed, printed at the start
LOCKSTEP_SEED=1234 make                   # repeat a run
LOCKSTEP_RUNS=50 LOCKSTEP_CYCLES=10000 make
```

| Test | Stimulus |
|------|----------|
| `test_random_programs` | 64 random instruction words (one in ten fully random, so reserved opcodes, sources and destinations occur), random CLKDIV, PINCTRL and EXECCTRL per SM (wrap, all side-set settings including the reserved ones, and `release_on_disable`), SMs disabled and reconfigured at random times, and IMEM writes while the SMs run, aimed at each SM's `pc`, `pc + 1` and `wrap_bottom` |
| `test_example_programs` | The programs in `tools/programs/`, dealt from a shuffled deck so that each runs at least once, several at a time at their own base addresses, with their entry points and EXECCTRL values (random `side_base` and `release_on_disable`) |

Both tests drive random input pins and switch the host traffic between phases: normal, no
TX words (blocking PULL waits, non-blocking PULL takes `x`), no RX reads (blocking PUSH
waits, non-blocking PUSH overflows) and flooding. Each test counts the situations that
occurred and fails if a required one never did, so a change to the stimulus cannot quietly
remove coverage. `test_random_programs` adds runs, up to three times the usual number, while a
required situation is still missing. On a difference the test stops and prints the seed, the clock, the field,
both values, the SM's configuration and the last 12 clocks with the instructions executed.

The lockstep was checked against the RTL by mutation: 16 changes to `src/sm.v`,
`src/fifo.v` and `src/core.v` (wrap, jump conditions, delay, shift directions, stalls,
non-blocking PULL, pin groups, relative WAIT pins, the fractional divider, the instruction
register, FIFO overflow and pin merging), each made in a copy of the RTL. Every one was
reported. It also reports the version of the model before the instruction register was
added, at the first IMEM write to an address an SM was waiting at.

The side-set RTL was checked the same way, with 9 more changes to `src/sm.v`: side-set at
execute instead of issue, the side-set pins missing from the pin mask, `release_on_disable`
ignored, the delay not masked, `side_count = 3` not treated as reserved, `side_opt` acting
without side-set pins, `side_pindir` inverted, the value bits taken from the wrong
position, and `OUT`/`SET` winning over side-set. The lockstep reported all 9.

Which test reports which fault, for the optional enable bit, `release_on_disable` and the
side-set pin rules. Each change was made alone in a copy of `src/sm.v`; the figures are
failing tests / tests run, with `COCOTB_RANDOM_SEED=1`.

| Change to `sm.v` | lockstep | `test/sm` | core, side-set programs | whole chip, host library |
|------------------|----------|-----------|-------------------------|--------------------------|
| none (baseline) | 0/2 | 0/30 | 0/11 | 0/7 |
| opt: enable bit ignored, side-set always applied | 2/2 | 1/30 | 6/11 | 1/7 |
| opt: enable bit not taken out of the delay field | 2/2 | 3/30 | 5/11 | 0/7 |
| opt: side value read one bit too high | 2/2 | 3/30 | 11/11 | 2/7 |
| opt: enable bit acts with `side_count` 0 or 3 | 1/2 | 1/30 | 0/11 | 0/7 |
| release: flag ignored | 1/2 | 1/30 | 1/11 | 0/7 |
| release: pins released while the SM is enabled | 2/2 | 1/30 | 5/11 | 1/7 |
| release: pins released on disable without the flag | 1/2 | 1/30 | 0/11 | 0/7 |
| side-set pins missing from the output enable | 2/2 | 4/30 | 5/11 | 1/7 |
| `OUT`/`SET` wins over side-set | 2/2 | 6/30 | 0/11 | 0/7 |
| side-set waits until a stall ends | 2/2 | 1/30 | 5/11 | 1/7 |
| `side_pindir` ignored | 2/2 | 3/30 | 5/11 | 1/7 |

Core is `test/core/test_sideset.py`, whole chip is `test/test_host_lib.py`. Lockstep and
`test/sm` report all 11. The tests with real programs miss the rules that no program
relies on: a reserved `side_count`, release without the flag, and `OUT`/`SET` on a side-set
pin. A single lockstep failure out of 2 is the random-program test: the example programs
do not use those settings.

Lockstep does not cover the input synchronizer, which is in `src/project.v`. A device
model on the core therefore has to delay the input pins by 2 clocks itself. Without this,
`jtag.haay` with the delay on `out pins, 2` removed still read the right IDCODE on the
core, while the model at chip level and the whole-chip test read it one bit late.
