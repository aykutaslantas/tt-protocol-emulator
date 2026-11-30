# Protocol Emulator: Instruction Set Architecture (ISA v2, draft)

This document specifies the programmable state machine (SM) of the Protocol Emulator: its
programmer-visible state, timing, instruction encoding and behaviour. It is the reference
against which the RTL, the assembler and the instruction set simulator are checked.

Each rule cites its source as `file:line` (for example `src/sm.v:216`). If the RTL and this
document disagree, the disagreement is a bug in one of them and must be resolved
explicitly, by changing either the RTL or this document.

**Revision status.** ISA v2 extends ISA v1 with side-set, wrap, a registered input path and
a way to release the pins of a disabled SM. A program written for ISA v1 runs unchanged
when the new configuration register is 0, with two documented exceptions (Section 11).
ISA v2 is implemented in steps; rules that are new in ISA v2 carry a status tag:

| Tag | Meaning | Citations refer to |
|-----|---------|--------------------|
| *(none)* | Unchanged from ISA v1. | `main` at `5241d45` (RTL identical to tag `v1-isa`) |
| **[step 1]** | Implemented: registered input path. | Branch `isa-v2-proto` at `67c0b3a`, written as `src/sm.v:138 @ 67c0b3a` |
| **[step 2]** | Specified, RTL pending: EXECCTRL, wrap, `release_on_disable`. | `docs/isa-v2-proposal.md` |
| **[step 3]** | Specified, RTL pending; final after the step 3 timing result: side-set. | `docs/isa-v2-proposal.md` |

Points that still need a decision are listed in Section 12.

**Conventions**

- Bit ranges are written `[msb:lsb]`; bit 0 is the least significant bit.
- Numbers prefixed with `0x` are hexadecimal, `0b` binary.
- *Clock* is the chip clock (`clk`, nominally 60 MHz). *Tick* is the SM time step
  produced by the SM's clock divider (Section 3.1).
- *Relative pin* is a pin number as seen by a program; *physical pin* is the SM pin index
  0..15 after PINCTRL mapping (Section 8).

---

## 1. Overview

The Protocol Emulator implements digital protocols in software. Instead of fixed UART,
SPI or I2C controllers, the chip contains four small, identical state machines that read
and drive pins under program control with cycle-exact timing.

```
                     +-------------------------------------------------+
  host (SPI) ------> | host_ctrl: program load, configuration, status   |
                     +-------------------------------------------------+
                         | imem write          | TX words      ^ RX words
                         v                     v               |
                     +--------------------+  +---------------------------+
                     | imem 64 x 16 bit   |  | per SM: TX FIFO, RX FIFO  |
                     | (shared, 4 read    |  | (4 x 32 bit each)         |
                     |  ports)            |  +---------------------------+
                     +--------------------+       |              ^
                         |  |  |  |               v              |
                     +------+------+------+------+
                     | SM 0 | SM 1 | SM 2 | SM 3 |  <---- pins_in[15:0]
                     +------+------+------+------+
                         |  pins / output enables
                         v
                     pin merge (registered) ----> pins_out[15:0], pins_driven[15:0]
```

Key properties:

- **Four independent SMs.** Each SM has its own registers, clock divider, TX FIFO and
  RX FIFO. SMs never wait for each other and share no execution resources except the
  read-only instruction memory, which has one read port per SM (`src/imem.v:39`).
- **Shared program memory.** One 64-word x 16-bit instruction memory holds the programs of
  all SMs. Each SM starts at its own configurable address (`start_addr`).
- **Deterministic timing.** Every instruction takes a fixed number of ticks, given by its
  encoding, plus any time spent waiting on an explicit condition (a pin level or a FIFO).
  There is no arbitration, cache or pipeline hazard. The same program with the same inputs
  produces the same waveform, tick for tick.
- **Relocatable programs.** Programs address pins relative to configurable base pins. The
  same machine code runs on any SM and any group of pins.
- **Data path to the host.** The host fills an SM's TX FIFO with 32-bit words; the SM moves
  them into its output shift register (OSR) and shifts bits out to pins. Bits sampled from
  pins are shifted into the input shift register (ISR) and pushed to the RX FIFO, which the
  host reads.

---

## 2. Programmer's model

### 2.1 Per-SM registers

| Register  | Width | Reset | Description | Source |
|-----------|-------|-------|-------------|--------|
| `pc`      | 6     | 0     | Program counter: address of the current instruction in imem. | `src/sm.v:114` |
| `x`       | 32    | 0     | General-purpose register: loop counter, scratch value, conditional-jump operand. | `src/sm.v:115` |
| `osr`     | 32    | 0     | Output shift register. Loaded from the TX FIFO by `PULL`, consumed by `OUT`. | `src/sm.v:116` |
| `isr`     | 32    | 0     | Input shift register. Filled by `IN`, sent to the RX FIFO and cleared by `PUSH`. | `src/sm.v:118` |
| `pins`    | 16    | 0     | Output value of each physical pin. | `src/sm.v:120` |
| `pindirs` | 16    | 0     | Output enable of each physical pin: 1 = drive, 0 = release. Pad behaviour: Section 8.1. | `src/sm.v:121` |
| delay counter | 4 | 0   | Remaining delay ticks of the current instruction (Section 3.3). Not directly accessible. | `src/sm.v:119` |

All of these registers are set to the reset value while `rst_n` is low (`src/sm.v:200-208`).
Because `pindirs` resets to 0, an SM drives no pin after reset.

An SM also contains a clock divider (Section 3.1) and a 6-bit OSR bit counter
(`src/sm.v:117`). The bit counter is updated by `PULL` and `OUT` but has no effect on
behaviour.

### 2.2 Per-SM configuration

Each SM is configured by three 32-bit host registers, CLKDIV, PINCTRL and EXECCTRL, and by
its enable bit in CTRL. The fields are listed in Section 9. A program cannot read or change
its own configuration.

| Field | Width | Meaning |
|-------|-------|---------|
| `clkdiv_int`, `clkdiv_frac` | 16, 8 | Tick period in clocks (Section 3.1). |
| `out_base`, `out_count` | 4, 5 | Pin group written by `OUT pins` / `OUT pindirs`. |
| `set_base`, `set_count` | 4, 3 | Pin group written by `SET pins` / `SET pindirs`. |
| `in_base` | 4 | Relative pin 0 for `IN pins` and relative `WAIT`. |
| `jmp_pin` | 4 | Physical pin tested by `JMP pin`. |
| `out_shiftdir`, `in_shiftdir` | 1, 1 | Shift directions of OSR and ISR (Section 6). |
| `start_addr` | 6 | Address the SM starts from when enabled. |
| `wrap_bottom`, `wrap_top`, `wrap_en` | 6, 6, 1 | Program wrap (Section 3.2). **[step 2]** |
| `side_base`, `side_count`, `side_pindir`, `side_opt` | 4, 2, 1, 1 | Side-set (Section 5.9). **[step 3]** |
| `release_on_disable` | 1 | Release the SM's pins while it is disabled (Section 3.6). **[step 2]** |
| `en` | 1 | Enable (CTRL register). |

### 2.3 Shared resources

| Resource | Size | Reset | Source |
|----------|------|-------|--------|
| Instruction memory | 64 x 16 bit | Not reset: contents are undefined until loaded by the host. | `src/imem.v`, `src/core.v:69` |
| TX FIFO, one per SM | 4 x 32 bit | Pointers and overflow flag reset (empty); stored data not reset. | `src/fifo.v`, `src/core.v:102` |
| RX FIFO, one per SM | 4 x 32 bit | As TX FIFO. | `src/fifo.v`, `src/core.v:119` |

After reset all SMs are disabled and all configuration registers are 0
(`src/host_ctrl.v:170-172`). The host must load a program and configure an SM before
enabling it.

---

## 3. Timing

### 3.1 Tick generation

Each SM has a fractional clock divider that produces a one-clock `tick` pulse. The SM
advances only on ticks; between ticks its state does not change.

The tick period is

```
period = clkdiv_int + clkdiv_frac / 256   clocks   (clkdiv_int >= 1)
```

Implementation (`src/sm.v:74-94`):

- A counter starts at 1 and increments every clock. A tick occurs when the counter reaches
  the current limit, and the counter returns to 1.
- The limit is `clkdiv_int`, or `clkdiv_int + 1` when the previous fractional accumulation
  overflowed.
- On every tick `clkdiv_frac` is added to an 8-bit accumulator; a carry out of the
  accumulator makes the next period one clock longer.

So with `clkdiv_frac = 0` every period is exactly `clkdiv_int` clocks. With a fractional
part, periods of `clkdiv_int` and `clkdiv_int + 1` clocks are interleaved so that the average
over 256 ticks is exact. The longest deviation of a single tick edge from the ideal position is
less than one clock.

Special values:

| `clkdiv_int` | `clkdiv_frac` | Result |
|--------------|---------------|--------|
| 0 or 1 | 0 | One tick every clock. |
| 0 | any | One tick every clock; the fractional part has no effect. |
| 1 | f > 0 | Average period 1 + f/256 clocks. |

While the SM is disabled, or during reset, the divider is held in its initial state
(`src/sm.v:83-86`). After the SM is enabled, the first tick occurs in the
`clkdiv_int`-th clock (the first clock for `clkdiv_int` = 0 or 1).

Example: at 60 MHz, `clkdiv_int = 60`, `clkdiv_frac = 0` gives 1 tick per microsecond.

### 3.2 Instruction execution

The instruction memory is read combinationally (`src/imem.v:39`): the instruction at `pc`
is always available. An instruction **executes** on a tick when all of the following hold
(`src/sm.v:140`):

1. the SM is enabled,
2. the delay counter is 0, and
3. the instruction is not stalled (Section 3.4).

When an instruction executes, all its effects (register writes, FIFO pop or push, `pc`
update) take place together at the end of that tick's clock (`src/sm.v:215-259`). The
next instruction is the one at the updated `pc`; a taken jump has no extra cost.

**Next `pc`.** When an instruction executes, the new `pc` is **[step 2]**:

```
pc = jmp_taken                     ? jmp_addr
   : (wrap_en && pc == wrap_top)   ? wrap_bottom
   :                                 pc + 1          (modulo 64)
```

The wrap applies when the instruction at `wrap_top` executes and does not jump, including
a `JMP` whose condition is false; the side effect of `jmp x--` still happens. The wrap
costs no tick: it replaces the closing `jmp` of a program loop. A stalled instruction does
not move `pc`, so the wrap happens only when the instruction at `wrap_top` finally
executes. With `wrap_en = 0` the rule is the ISA v1 rule (`pc + 1` unless a jump is taken).

### 3.3 Delay

Every instruction has a 4-bit delay field `D` (0..15). When the instruction executes, the
delay counter is loaded with `D` (`src/sm.v:216`). On each following tick the counter
decrements by 1 and nothing else happens (`src/sm.v:213-214`). The next instruction can
execute only when the counter has returned to 0.

The delay therefore starts **after** the instruction executes, never during a stall. Pin
values written by the instruction remain stable for at least `1 + D` ticks.

### 3.4 Stall

Three instructions can stall: `WAIT` (until a pin has the requested level), blocking `PULL`
(until the TX FIFO is not empty) and blocking `PUSH` (until the RX FIFO is not full)
(`src/sm.v:137-139`). The exact conditions are given with each instruction in Section 5.

The stall condition is evaluated on every tick on which the delay counter is 0. While the
instruction is stalled, no state changes: `pc` stays, the delay counter is not loaded and no
FIFO is accessed (`src/sm.v:261`). On the first tick on which the condition is no longer
true, the instruction executes normally.

The one exception is side-set **[step 3]**: it is applied on every tick on which the
instruction is *issued* (delay counter 0), whether or not the instruction stalls
(Section 5.9). A stalled instruction therefore writes the same side-set value again on each
retry, which has no further effect.

Because the condition is checked only on ticks, an SM reacts to a pin change or a FIFO
change within at most one tick.

### 3.5 Instruction duration

An instruction that stalls for `S` ticks and has delay `D` occupies

```
S + 1 + D   ticks
```

from the first tick on which it is the current instruction with a zero delay counter to the
first tick on which the next instruction can execute. For instructions that cannot stall,
`S = 0` and the duration is exactly `1 + D` ticks.

Example: `wait 1 pin 1 [4]` while the pin stays low for 50 ticks takes 50 + 1 + 4 = 55
ticks, and the 4 delay ticks always follow the tick on which the pin was seen high.

### 3.6 Enable and disable

While `en` is 0 (`src/sm.v:209-211`):

- `pc` is loaded with `start_addr` on every clock, and the delay counter is cleared;
- `x`, `osr`, `isr`, `pins` and `pindirs` keep their values;
- the clock divider is held in its initial state.

When `en` becomes 1, the SM starts executing at `start_addr` on its first tick
(Section 3.1).

With `release_on_disable = 0`, disabling an SM does **not** release its pins: the output
enables in `pindirs` stay active (`src/sm.v:268`), as in ISA v1. With
`release_on_disable = 1` the SM drives no pin while `en` is 0 **[step 2]**:

```
pins_oe = (release_on_disable && !en) ? 0 : pindirs & (out_mask | set_mask | side_mask)
```

`pins` and `pindirs` keep their values, so the pins the SM drove are driven again as soon
as it is re-enabled.

### 3.7 Pin timing at the chip boundary

- **Outputs.** The pin values and output enables of all SMs are merged and registered once
  more before they reach the pads (`src/core.v:187-193`). A pin written by an instruction
  changes at the pad one clock after the SM's own `pins` or `pindirs` register changes.
- **Inputs [step 1].** SM inputs pass through a two-flip-flop synchronizer at the top level
  (`src/project.v:51-57`) and then through one more register inside each SM, which also
  rotates the inputs by `in_base` (`src/sm.v:136-143 @ 67c0b3a`). All input reads (`IN pins`,
  `WAIT`, `JMP pin`) use these registered copies and have the same latency.

The input latency is part of the ISA: programs may rely on it (the SPI master of
`docs/isa-v2-proposal.md` Section 8.4 does). It is defined in clock edges. Let `E` be the
first rising clock edge at which the first synchronizer stage captures a new pad level:

| Edge | Event |
|------|-------|
| `E` | First synchronizer stage captures the pad level. |
| `E+1` | Second synchronizer stage (`pins_in`). |
| `E+2` | SM input registers (`pins_abs`, `pins_rel`). |
| `E+3` | The earliest instruction that can see the new level executes (if `E+3` is a tick). |
| `E+3` | An output written by that instruction changes in the SM's `pins` / `pindirs`. |
| `E+4` | The merged output register changes; the pad follows after the pad delay. |

So an instruction executing at edge `T` sees the pads as they were sampled at `T-3`, and
the reaction time from a pad input change to a pad output change is at most **5 clocks**
(83 ns at 60 MHz), plus the pad and board delays and, when `clkdiv_int > 1`, the wait for
the next tick.

These latencies are fixed and identical for every SM.

In ISA v1 the input latency was 2 clocks (no SM input register); this is one of the two
differences between ISA v1 and ISA v2 with EXECCTRL = 0 (Section 11).

---

## 4. Instruction format

### 4.1 Encoding

Every instruction is 16 bits wide (`src/sm.v:99-109`):

```
 15        12 11         8 7                         0
+------------+------------+---------------------------+
|   opcode   |   delay    |          operand          |
+------------+------------+---------------------------+
```

| Field   | Bits    | Meaning |
|---------|---------|---------|
| opcode  | `[15:12]` | Instruction (table below). |
| delay / side-set | `[11:8]`  | Extra ticks after execution, 0..15 (Section 3.3), or shared with side-set (below). |
| operand | `[7:0]`   | Instruction-specific, see Section 4.2. |

**Side-set in the delay field [step 3].** When side-set is configured (EXECCTRL,
Section 9.5), its bits are taken from the top of `[11:8]` and the delay keeps the remaining
low bits. `s0` drives pin `side_base`, `s1` drives `side_base + 1`, `en` is the per-instruction
side-set enable:

| `side_count` | `side_opt` | `[11]` | `[10]` | `[9]` | `[8]` | Delay range |
|---|---|---|---|---|---|---|
| 0 | 0 | d3 | d2 | d1 | d0 | 0-15 (ISA v1) |
| 1 | 0 | s0 | d2 | d1 | d0 | 0-7 |
| 2 | 0 | s1 | s0 | d1 | d0 | 0-3 |
| 1 | 1 | en | s0 | d1 | d0 | 0-3 |
| 2 | 1 | en | s1 | s0 | d0 | 0-1 |

`side_count = 3` and `side_opt = 1` with `side_count = 0` are reserved; see Section 12 for
their proposed behaviour.

### 4.2 Opcodes and operand layouts

| Opcode | Mnemonic | Operand `[7:0]` |
|--------|----------|-----------------|
| `0x0`  | `JMP`    | `[7:6]` condition, `[5:0]` target address |
| `0x1`  | `WAIT`   | `[7]` level, `[6:5]` source, `[4]` unused, `[3:0]` pin index |
| `0x2`  | `IN`     | `[7:5]` source, `[4:0]` bit count (0 = 32) |
| `0x3`  | `OUT`    | `[7:5]` destination, `[4:0]` bit count (0 = 32) |
| `0x4`  | `PULL`   | `[7]` = 0, `[6]` block, `[5:0]` unused |
| `0x4`  | `PUSH`   | `[7]` = 1, `[6]` block, `[5:0]` unused |
| `0x7`  | `SET`    | `[7:5]` destination, `[4:0]` value |
| `0x5`, `0x6`, `0x8`-`0xF` | reserved | Executes as a no-operation (Section 5.8). |

Field diagrams:

```
JMP     15..12=0x0 | delay | cond[7:6] | addr[5:0]
WAIT    15..12=0x1 | delay | lvl[7] | src[6:5] | -[4] | idx[3:0]
IN      15..12=0x2 | delay | src[7:5]  | count[4:0]
OUT     15..12=0x3 | delay | dest[7:5] | count[4:0]
PULL    15..12=0x4 | delay | 0[7] | blk[6] | -[5:0]
PUSH    15..12=0x4 | delay | 1[7] | blk[6] | -[5:0]
SET     15..12=0x7 | delay | dest[7:5] | value[4:0]
```

Unused operand bits should be written as 0. The RTL ignores them.

### 4.3 Encoding example

`set x, 7 [10]`: opcode `0x7`, delay 10 = `0xA`, destination `x` = `0b001`, value 7.

```
operand = (0b001 << 5) | 7 = 0x27
word    = 0x7 << 12 | 0xA << 8 | 0x27 = 0x7A27
```

---

## 5. Instructions

Each instruction is described by its encoding, its assembly syntax, its operation and its
stall condition. Operations are written in pseudocode; all assignments of one instruction
take effect together at the end of the executing tick (Section 3.2). Unless stated
otherwise, an instruction sets `pc` to the next address of Section 3.2 (`pc + 1`, or
`wrap_bottom` at `wrap_top`) and loads the delay counter with its delay field
(`src/sm.v:216-217`).

Notation: `n` is the bit count of `IN`/`OUT` after mapping 0 to 32. `mask(n)` is a 32-bit
value with the low `n` bits set. Inputs are read from two registered 16-bit copies of the
synchronized pins, both with the latency of Section 3.7 **[step 1]**:

- `pins_abs`: physical pin `i` at bit `i` (`src/sm.v:142 @ 67c0b3a`);
- `pins_rel`: rotated by `in_base`, so bit `i` is physical pin `(in_base + i) mod 16`
  (`src/sm.v:138-141 @ 67c0b3a`).

### 5.1 JMP: conditional jump

```
JMP   0x0 | delay | cond[7:6] | addr[5:0]
```

| `cond` | Syntax | Jump taken when | Side effect | Source |
|--------|--------|-----------------|-------------|--------|
| `00` | `jmp label` | always | none | `src/sm.v:189` |
| `01` | `jmp x--, label` | `x != 0` | `x = x - 1`, **always** | `src/sm.v:190`, `src/sm.v:254` |
| `10` | `jmp !x, label` | `x == 0` | none | `src/sm.v:191` |
| `11` | `jmp pin, label` | `pins_abs[jmp_pin] == 1` | none | `src/sm.v:213 @ 67c0b3a` **[step 1]** |

Operation:

```
if taken: pc = addr  else: pc = next address (Section 3.2: pc + 1, or wrap)
if cond == 01: x = x - 1           (32-bit, wraps from 0 to 0xFFFFFFFF)
```

Stall: never.

Notes:

- For `x--` the condition uses the value of `x` before the decrement. The decrement is
  performed even when `x` is 0, so `x` becomes `0xFFFFFFFF` after a not-taken `jmp x--`.
- A loop of the form `set x, N` ... `jmp x--, top` runs its body `N + 1` times.
- `jmp_pin` is a **physical** pin index (0..15), not relative to `in_base`.

### 5.2 WAIT: wait for a pin level

```
WAIT  0x1 | delay | level[7] | src[6:5] | -[4] | idx[3:0]
```

| `src` | Syntax | Pin tested | Source |
|-------|--------|------------|--------|
| `00` | `wait <level> gpio <idx>` | physical pin `idx`: `pins_abs[idx]` | `src/sm.v:148 @ 67c0b3a` **[step 1]** |
| `01` | `wait <level> pin <idx>` | physical pin `(in_base + idx) mod 16`: `pins_rel[idx]` | `src/sm.v:148 @ 67c0b3a` **[step 1]** |
| `1x` | reserved | none: the instruction never stalls | `src/sm.v:128` |

Operation: none (only `pc` and the delay counter are updated).

Stall: while the tested pin is not equal to `level` (`src/sm.v:139`).

Notes:

- `WAIT` tests a **level**, not an edge. To wait for a falling edge, wait for 1 and then
  for 0.
- The relative pin index wraps modulo 16, as `IN pins` does (Section 5.3).
- The delay starts after the level has been seen (Section 3.3), so the delay can be used to
  move to a fixed position after the event, for example the middle of a bit.

### 5.3 IN: shift bits into the ISR

```
IN    0x2 | delay | src[7:5] | count[4:0]
```

| `src` | Syntax | Source value | Source |
|-------|--------|--------------|--------|
| `000` | `in pins, n` | `pins_rel`: pins rotated by `in_base` (zero-extended to 32 bits) | `src/sm.v:194 @ 67c0b3a` **[step 1]** |
| `001` | `in x, n` | `x` | `src/sm.v:174` |
| `011` | `in null, n` | 0 | `src/sm.v:175` |
| other | reserved | 0 | `src/sm.v:175` |

Operation (`src/sm.v:178-181`, `src/sm.v:241`):

```
bits = source & mask(n)
if in_shiftdir == 1:  isr = (isr << n) | bits               (new bits enter at bit 0)
else:                 isr = (isr >> n) | (bits << (32 - n))  (new bits enter at bit 31)
```

Stall: never.

Notes:

- The `n` bits taken are always the **low** `n` bits of the source; for `in pins`, bit 0 is
  pin `in_base`, bit 1 is pin `in_base + 1`, and so on.
- `in pins` wraps from pin 15 to pin 0 **[step 1]**, like a relative `WAIT`
  (Section 5.2). Example: with `in_base = 14`, `in pins, 4` reads pins 14, 15, 0, 1. In
  ISA v1 the pins above 15 read as 0 (Section 11).
- `in pins` takes at most 16 meaningful bits; with `n > 16` the upper bits are 0.
- With `n = 32` the ISR is replaced by the source value in both directions.
- The ISR has no bit counter and is never pushed automatically; use `PUSH`.

### 5.4 OUT: shift bits out of the OSR

```
OUT   0x3 | delay | dest[7:5] | count[4:0]
```

| `dest` | Syntax | Destination | Source |
|--------|--------|-------------|--------|
| `000` | `out pins, n` | `pins`, within the OUT group | `src/sm.v:233` |
| `001` | `out x, n` | `x` | `src/sm.v:234` |
| `100` | `out pindirs, n` | `pindirs`, within the OUT group | `src/sm.v:235` |
| other | reserved | none (the OSR still shifts) | `src/sm.v:236` |

Operation (`src/sm.v:164-167`, `src/sm.v:230-237`):

```
if out_shiftdir == 0:  data = osr & mask(n)          osr = osr >> n     (LSB first)
else:                  data = osr >> (32 - n)        osr = osr << n     (MSB first)

pins:     pins    = (pins    & ~out_mask) | ((data[15:0] << out_base) & out_mask)
pindirs:  pindirs = (pindirs & ~out_mask) | ((data[15:0] << out_base) & out_mask)
x:        x = data
```

`out_mask` covers physical pins `out_base` .. `out_base + out_count - 1`
(Section 8).

Stall: never.

Notes:

- Bit 0 of `data` goes to pin `out_base`, bit 1 to `out_base + 1`, and so on. Bits of
  `data` beyond `out_count`, and pins above 15, are discarded. Pins outside the OUT group
  are unchanged.
- Zeros are shifted into the OSR. Shifting more than 32 bits after a `PULL` produces zeros;
  there is no automatic refill.
- With `n = 32`, `data` is the whole OSR and the OSR becomes 0.

### 5.5 PULL: load the OSR from the TX FIFO

```
PULL  0x4 | delay | 0[7] | block[6] | -[5:0]
```

| `block` | Syntax | TX FIFO not empty | TX FIFO empty | Source |
|---------|--------|-------------------|---------------|--------|
| 1 | `pull` (or `pull block`) | `osr = word`, pop | stall | `src/sm.v:137`, `src/sm.v:246` |
| 0 | `pull noblock` | `osr = word`, pop | `osr = x`, no pop | `src/sm.v:142`, `src/sm.v:246` |

`word` is the oldest entry of the TX FIFO (first-word fall-through, `src/fifo.v:40`). The
whole OSR is replaced.

Stall: blocking form only, while the TX FIFO is empty.

Note: the non-blocking form lets a program repeat a default value kept in `x`, for example
an idle level, when the host has not supplied data.

### 5.6 PUSH: send the ISR to the RX FIFO

```
PUSH  0x4 | delay | 1[7] | block[6] | -[5:0]
```

| `block` | Syntax | RX FIFO not full | RX FIFO full | Source |
|---------|--------|------------------|--------------|--------|
| 1 | `push` (or `push block`) | push `isr`, `isr = 0` | stall | `src/sm.v:138`, `src/sm.v:143` |
| 0 | `push noblock` | push `isr`, `isr = 0` | word dropped, RX overflow flag set, `isr = 0` | `src/sm.v:143`, `src/fifo.v:42`, `src/fifo.v:72-73` |

The pushed value is the ISR before it is cleared (`src/sm.v:144`, `src/sm.v:249`).

Stall: blocking form only, while the RX FIFO is full.

Note: the RX overflow flag is visible to the host in STATUS and is cleared by writing 1 to
it (Section 9.2).

### 5.7 SET: write an immediate value

```
SET   0x7 | delay | dest[7:5] | value[4:0]
```

| `dest` | Syntax | Destination | Source |
|--------|--------|-------------|--------|
| `000` | `set pins, v` | `pins`, within the SET group | `src/sm.v:222` |
| `001` | `set x, v` | `x = v` (zero-extended) | `src/sm.v:223` |
| `100` | `set pindirs, v` | `pindirs`, within the SET group | `src/sm.v:224` |
| other | reserved | none | `src/sm.v:225` |

Operation (`src/sm.v:152-156`):

```
pins:     pins    = (pins    & ~set_mask) | ((v << set_base) & set_mask)
pindirs:  pindirs = (pindirs & ~set_mask) | ((v << set_base) & set_mask)
x:        x = v                                  (0..31)
```

`set_mask` covers physical pins `set_base` .. `set_base + set_count - 1`.

Stall: never.

Notes:

- Bit `i` of `v` goes to pin `set_base + i`. Because `v` has 5 bits, the pins at offsets
  5 and 6 of a SET group of 6 or 7 pins are always written with 0.
- `SET` is the usual way to load a loop counter (`set x, 7`) and to change individual
  control pins without touching the data pins of the OUT group.

### 5.8 Reserved opcodes

Opcodes `0x5`, `0x6` and `0x8`-`0xF` execute as a no-operation: no register other than
`pc` and the delay counter changes, and they never stall (`src/sm.v:258`). Their delay
field is honoured, so for example `0xF000` is a one-tick no-operation and `0xFF00` waits
16 ticks.

Software should not rely on this: future revisions may assign these opcodes.

### 5.9 Side-set **[step 3]**

Side-set lets any instruction also drive up to two pins, typically a clock or a chip
select, without spending an instruction on it. It is configured in EXECCTRL (Section 9.5)
and encoded in the top bits of the delay field (Section 4.1).

| Field | Meaning |
|-------|---------|
| `side_base` | First side-set pin (physical). `s1` drives `side_base + 1`. |
| `side_count` | Number of side-set pins, 0..2. 0: no side-set (ISA v1). |
| `side_pindir` | 0: side-set writes `pins`; 1: side-set writes `pindirs` (open-drain lines). |
| `side_opt` | 1: the top bit of the field is a per-instruction enable `en`. |

Assembly syntax: a `side v` suffix before the delay, for example `jmp x--, bitloop side 1 [1]`.

Operation, on every tick on which the SM is enabled and its delay counter is 0 (the
instruction is *issued*), whether or not the instruction stalls:

```
if side_count > 0 and (side_opt == 0 or en_bit == 1):
    target = pindirs if side_pindir else pins
    target = (target & ~side_mask) | ((side_value << side_base) & side_mask)
```

`side_mask` covers physical pins `side_base` .. `side_base + side_count - 1`.

Rules:

- **Issue time.** Side-set is applied when the instruction is issued, not when it executes.
  A `WAIT` with side-set changes the pin and then waits; for example `wait 1 pin SCL side 0`
  releases SCL and waits until it is high (clock stretching) in a single instruction. The
  issue condition does not depend on the stall condition.
- **Enable.** With `side_opt = 1`, an instruction whose `en` bit is 0 leaves the side-set
  pins unchanged. The assembler sets `en = 1` exactly when the instruction has a `side`
  suffix. With `side_opt = 0` every instruction drives the side-set pins, and the assembler
  requires a `side` suffix on every instruction.
- **Priority.** If the same instruction also writes a side-set pin in the same register
  (`OUT`/`SET` to `pins` when `side_pindir = 0`, to `pindirs` when `side_pindir = 1`), the
  side-set value wins for that pin.
- **Ownership.** The side-set pins belong to the SM's output groups: `side_mask` is part of
  the pin mask and of `pins_oe` (Section 8.3), so the pin merge treats them like OUT and SET
  pins (Section 8.4).
- **Delay.** The side-set value is written on the issue tick and stays during the delay,
  like any pin written by the instruction.

---

## 6. Shift directions

The OSR and the ISR each have a configurable shift direction (PINCTRL bits 16 and 31).
The direction decides which end of the register is consumed or filled first, and therefore
the bit order on the wire.

### 6.1 OSR (`out_shiftdir`)

| `out_shiftdir` | `OUT` takes | Bit order on the wire | TX_BYTES places a byte at | Typical use |
|----------------|-------------|-----------------------|---------------------------|-------------|
| 0 (right) | the low `n` bits | LSB first | `[7:0]` | UART |
| 1 (left)  | the high `n` bits | MSB first | `[31:24]` | SPI, I2C |

Sources: `src/sm.v:164-166` (SM), `src/host_ctrl.v:151`, `src/host_ctrl.v:278` (host).

The host command TX_BYTES aligns each byte to the end of the word that the SM consumes
first, so eight `out pins, 1` instructions after a `PULL` always send the byte in the
order expected by the configured direction. TX_WORDS stores whole 32-bit words without
alignment.

Example (`out_shiftdir = 0`, byte `0x4B` = `0b0100_1011` sent with TX_BYTES): successive
`out pins, 1` instructions drive 1, 1, 0, 1, 0, 0, 1, 0.

### 6.2 ISR (`in_shiftdir`)

| `in_shiftdir` | New bits enter at | After 8 x `in pins, 1` the byte is in | First bit received ends up at | Typical use |
|---------------|-------------------|----------------------------------------|-------------------------------|-------------|
| 0 (right) | bit 31 | `isr[31:24]` | bit 24 (LSB of the byte) | UART (LSB first) |
| 1 (left)  | bit 0  | `isr[7:0]`   | bit 7 (MSB of the byte) | SPI, I2C (MSB first) |

Source: `src/sm.v:179-181`.

In both cases the received byte has its natural bit order inside the word; only its
position differs. The host extracts it with `word >> 24` (right) or `word & 0xFF` (left).

### 6.3 Bit count 0

A bit count of 0 in `IN` or `OUT` means 32 bits (`src/sm.v:159`). `OUT` with 32 bits moves
the whole OSR and leaves it 0; `IN` with 32 bits replaces the whole ISR.

---

## 7. FIFOs

### 7.1 Structure

Each SM has a TX FIFO (host to SM) and an RX FIFO (SM to host), each 4 words of 32 bits
(`src/core.v:102`, `src/core.v:119`). Both are first-word fall-through: the oldest word is
always presented at the output, and `PULL` takes it in the same tick
(`src/fifo.v:40`).

| Event | Effect | Source |
|-------|--------|--------|
| Write to a full FIFO | Word discarded, overflow flag set. | `src/fifo.v:42`, `src/fifo.v:72-73` |
| Read from an empty FIFO | Ignored. | `src/fifo.v:43` |
| Simultaneous write and read | Both performed; a write to a full FIFO is still rejected. | `src/fifo.v:42`, `src/fifo.v:66-70` |

### 7.2 SM side

| Instruction | FIFO | Blocking form | Non-blocking form |
|-------------|------|---------------|-------------------|
| `PULL` | TX | stalls while empty | empty: `osr = x`, nothing popped |
| `PUSH` | RX | stalls while full | full: word dropped, RX overflow set |

See Sections 5.5 and 5.6.

### 7.3 Host side

| Host command | FIFO | Effect | Source |
|--------------|------|--------|--------|
| TX_BYTES (`0x1n`) | TX of SM n | Each data byte becomes one word, aligned by `out_shiftdir` (Section 6.1). | `src/host_ctrl.v:278` |
| TX_WORDS (`0x2n`) | TX of SM n | Every 4 data bytes, MSB first, become one word. | `src/host_ctrl.v:276` |
| RX_READ (`0x3n`) | RX of SM n | Returns words MSB first. An empty FIFO returns 0 and is not popped. A word is popped only after its last byte has been sent. | `src/host_ctrl.v:10-13`, `src/host_ctrl.v:133` |

FIFO state is reported in STATUS (Section 9.2). The overflow flags stay set until the host
writes 1 to the corresponding STATUS bit.

A host writing to a full TX FIFO loses data, so a host that streams more than 4 words
should check `tx_full`, or rely on the SM consuming words faster than they arrive.

---

## 8. Pins

### 8.1 Physical pins

An SM addresses 16 physical pins, 0..15. They map to the chip as follows
(`src/project.v:9-16`, `src/project.v:51`, `src/project.v:171-176`):

| SM pin | Output | Input | Notes |
|--------|--------|-------|-------|
| 0-3   | `uo_out[0..3]` | `ui_in[0..3]` | Output always enabled (dedicated output). |
| 4-6   | `uo_out[4..6]` | none, reads 0 | `ui_in[4..6]` are used by the SPI host interface. |
| 7     | none | `ui_in[7]` | `uo_out[7]` is the SPI MISO line. |
| 8-15  | `uio_out[0..7]` | `uio_in[0..7]` | Bidirectional; output enabled only while an SM drives the pin. |

On pins 0..6 the pad is always an output. When no SM drives such a pin, it outputs 0.
Pins 8..15 are high impedance during reset and whenever no SM drives them.

All SMs see the same `pins_in` vector. An SM can read any pin, including a pin driven by
another SM (pins 8..15 are read back from the pad).

### 8.2 Pin groups

Each SM has two output groups, defined by PINCTRL (`src/sm.v:149-153`):

| Group | Used by | Pins | Size |
|-------|---------|------|------|
| OUT | `OUT pins`, `OUT pindirs` | `out_base` .. `out_base + out_count - 1` | `out_count` 0..16 (values above 16 act as 16) |
| SET | `SET pins`, `SET pindirs` | `set_base` .. `set_base + set_count - 1` | `set_count` 0..7 |
| SIDE **[step 3]** | side-set (Section 5.9) | `side_base` .. `side_base + side_count - 1` | `side_count` 0..2 |

Groups do not wrap: pins that would lie above 15 are not part of the group. The groups
may overlap; the instruction that executes last determines the value, and within one
instruction side-set has priority (Section 5.9).

Inputs are addressed relative to `in_base` (`IN pins`, `WAIT ... pin`) and wrap modulo 16;
`JMP pin` and `WAIT ... gpio` use physical pin numbers.

### 8.3 Output enable

An SM drives a pin when its `pindirs` bit is 1 **and** the pin belongs to one of its output
groups (`src/sm.v:268`), unless it is disabled with `release_on_disable = 1`:

```
pins_oe = (release_on_disable && !en) ? 0                                  [step 2]
        : pindirs & (out_mask | set_mask | side_mask)                      [side_mask: step 3]
```

With EXECCTRL = 0 this is the ISA v1 rule `pins_oe = pindirs & (out_mask | set_mask)`.

Because `pindirs` resets to 0, a program must enable its outputs, typically with
`set pindirs, ...` or `out pindirs, ...` at the start.

### 8.4 Several SMs on one pin

The pin values of all SMs are merged (`src/core.v:170-181`):

- If one or more SMs drive a pin, the **highest-numbered** of them sets its value.
- If no SM drives a pin, its value is 0 and it is not driven.

The merged values and enables are registered before they reach the pads
(`src/core.v:187-193`; Section 3.7).

### 8.5 Open-drain operation

Buses such as I2C need lines that are pulled low or released, never driven high. This is
done by keeping the pin value 0 and switching only the output enable:

| Line state | `pins` bit | `pindirs` bit |
|------------|-----------|---------------|
| pulled low | 0 | 1 |
| released (pulled up externally) | 0 | 0 |

Since `pins` resets to 0 and is never written, the program only uses `set pindirs` and
`out pindirs`. Open-drain lines must be on pins 8..15, the only pins with a controllable
output enable at the chip boundary.

The I2C master program in `test/common/protoemu.py` (`I2C_PROG`) uses this scheme, with
SDA on the OUT group and SCL on the SET group.

### 8.6 Relocation

A program refers to pins only through its groups and `in_base`. Moving a program to other
pins, or to another SM, requires only a different PINCTRL value; the machine code is
unchanged.

---

## 9. Configuration

### 9.1 Register map

The host accesses these registers with REG_WRITE and REG_READ (`src/host_ctrl.v:16-21`):

| Address | Name | Access | Content |
|---------|------|--------|---------|
| `0x00` | CTRL | R/W | `[3:0]` `sm_en`: enable of SM 3..0 |
| `0x01` | STATUS | R, W1C | FIFO flags (Section 9.2) |
| `0x10 + 2n` | SMn_CLKDIV | R/W | Section 9.3 |
| `0x11 + 2n` | SMn_PINCTRL | R/W | Section 9.4 |
| `0x18 + n` | SMn_EXECCTRL | R/W | Section 9.5 **[step 2]** |

All registers reset to 0, except STATUS, whose value reflects the FIFO state: it reads
`0x0000F0F0` after reset (all TX and RX FIFOs empty; checked by `test/test.py:84`). A
REG_WRITE takes effect atomically when its fourth data byte arrives
(`src/host_ctrl.v:224-238`).

### 9.2 STATUS

Bit `n` of each field belongs to SM n (`src/host_ctrl.v:106-111`).

| Bits | Field | Meaning |
|------|-------|---------|
| `[3:0]`   | `tx_full`     | TX FIFO full |
| `[7:4]`   | `tx_empty`    | TX FIFO empty |
| `[11:8]`  | `tx_overflow` | Host wrote to a full TX FIFO. Write 1 to clear. |
| `[15:12]` | `rx_empty`    | RX FIFO empty |
| `[19:16]` | `rx_full`     | RX FIFO full |
| `[23:20]` | `rx_overflow` | Non-blocking `PUSH` to a full RX FIFO. Write 1 to clear. |
| `[31:24]` | reserved      | Read as 0. |

Writing STATUS affects only the overflow flags: a 1 clears the flag, a 0 leaves it
(`src/host_ctrl.v:229-232`). If a new overflow occurs in the same clock as the clear, the
flag stays set (`src/fifo.v:72-75`).

### 9.3 SMn_CLKDIV

| Bits | Field | Meaning |
|------|-------|---------|
| `[31:16]` | `clkdiv_int`  | Integer part of the tick period, in clocks |
| `[15:8]`  | `clkdiv_frac` | Fractional part, in 1/256 clock |
| `[7:0]`   | reserved      | Ignored |

Source: `src/core.v:138-139`. Behaviour: Section 3.1.

### 9.4 SMn_PINCTRL

| Bits | Field | Meaning |
|------|-------|---------|
| `[3:0]`   | `out_base`     | First pin of the OUT group |
| `[8:4]`   | `out_count`    | Number of pins in the OUT group, 0..16 |
| `[12:9]`  | `set_base`     | First pin of the SET group |
| `[15:13]` | `set_count`    | Number of pins in the SET group, 0..7 |
| `[16]`    | `out_shiftdir` | 0: OSR shifts right (LSB first); 1: left (MSB first) |
| `[22:17]` | `start_addr`   | Start address of the program |
| `[26:23]` | `in_base`      | Relative pin 0 for `IN pins` and `WAIT ... pin` |
| `[30:27]` | `jmp_pin`      | Physical pin tested by `JMP pin` |
| `[31]`    | `in_shiftdir`  | 0: ISR shifts right (new bits at bit 31); 1: left (new bits at bit 0) |

Source: `src/core.v:138-148`.

### 9.5 SMn_EXECCTRL **[step 2]**

| Bits | Field | Meaning |
|------|-------|---------|
| `[5:0]`   | `wrap_bottom` | `pc` after the wrap (Section 3.2) |
| `[11:6]`  | `wrap_top` | The wrap happens after the instruction at this address |
| `[12]`    | `wrap_en` | 0: no wrap (ISA v1) |
| `[16:13]` | `side_base` | First side-set pin **[step 3]** |
| `[18:17]` | `side_count` | Side-set pins, 0..2; 3 is reserved **[step 3]** |
| `[19]`    | `side_pindir` | 0: side-set writes `pins`; 1: writes `pindirs` **[step 3]** |
| `[20]`    | `side_opt` | 1: the top side-set bit is a per-instruction enable **[step 3]** |
| `[21]`    | `release_on_disable` | 1: the SM drives no pin while its CTRL enable is 0 (Section 3.6) |
| `[31:22]` | reserved | Write 0 (read value: Section 12) |

EXECCTRL resets to 0, which selects ISA v1 behaviour (Section 11). Source:
`docs/isa-v2-proposal.md` Section 3.

### 9.6 Changing configuration

Configuration fields are used directly by the SM, so a change takes effect on the next
clock, even while the SM runs. `start_addr` is used only while the SM is disabled
(Section 3.6). To keep behaviour predictable, change CLKDIV and PINCTRL only while the SM
is disabled. Writing EXECCTRL while the SM is enabled is **undefined** **[step 2]**; write
it only while the SM is disabled.

Typical bring-up sequence:

1. Reset the chip.
2. Load the program with IMEM_WRITE.
3. Write SMn_CLKDIV, SMn_PINCTRL and, if needed, SMn_EXECCTRL while the SM is disabled.
4. Set the SM's bit in CTRL.
5. Exchange data with TX_BYTES / TX_WORDS and RX_READ; poll STATUS for flow control.

Several SMs can be started in the same clock by setting their CTRL bits in one write; they
then run in lockstep if their clock dividers are equal.

---

## 10. Worked example: UART receiver

This section follows the UART receive program `UART_RX_PROG` (`test/common/protoemu.py`)
tick by tick. It receives 8N1 frames (one start bit, 8 data bits LSB first, one stop bit)
with 16 ticks per bit, and tolerates frames sent back to back with no idle time between
them.

### 10.1 Configuration

| Setting | Value | Reason |
|---------|-------|--------|
| CLKDIV | `clk / (16 x baud)` | 16 ticks per bit. For 115200 baud at 60 MHz: 32.5521, so `clkdiv_int = 32`, `clkdiv_frac = 141` (32.5508, error +0.004 %). |
| `in_base` | RX pin | `in pins, 1` and `wait ... pin 0` read the RX line. |
| `jmp_pin` | RX pin | `jmp pin` tests the stop bit. |
| `in_shiftdir` | 0 | Data arrives LSB first; the byte ends up in `isr[31:24]` (Section 6.2). |
| OUT / SET groups | unused | The receiver drives no pin. |

### 10.2 Program

| Addr | Code | Assembly | Purpose |
|------|------|----------|---------|
| 0  | `0x1020` | `wait 0 pin 0`        | Wait for the falling edge of the start bit. |
| 1  | `0x7F26` | `set x, 6 [15]`       | Loop counter: 7 iterations (bits 0..6). |
| 2  | `0x0603` | `jmp bitloop [6]`     | Padding to reach the middle of bit 0. |
| 3  | `0x2001` | `bitloop: in pins, 1` | Sample one data bit. |
| 4  | `0x0E43` | `jmp x--, bitloop [14]` | One iteration = 16 ticks = 1 bit. |
| 5  | `0x2D01` | `in pins, 1 [13]`     | Sample bit 7 (outside the loop). |
| 6  | `0x00C9` | `jmp pin, good`       | Stop bit high: frame valid. |
| 7  | `0x10A0` | `wait 1 pin 0`        | Framing error: wait until the line is idle, |
| 8  | `0x0000` | `jmp 0`               | then drop the byte and start over. |
| 9  | `0x4080` | `good: push noblock`  | Byte to the RX FIFO, ISR cleared. |
| 10 | `0x1020` | `wait 0 pin 0`        | Wait for the next start bit. |
| 11 | `0x7F26` | `set x, 6 [15]`       | Same as addresses 1-2, |
| 12 | `0x0603` | `jmp bitloop [6]`     | so the next frame is sampled identically. |

### 10.3 Timeline

Let `t` be the tick on which `wait 0 pin 0` sees the start bit low. Because the stall is
checked on every tick, `t` lies at most one tick (1/16 bit) after the falling edge.
Durations follow from Section 3.5: an instruction with delay `D` takes `1 + D` ticks.

| Tick | Addr | Instruction | Position in the frame (bits after `t`) |
|------|------|-------------|----------------------------------------|
| `t`       | 0 | `wait 0 pin 0` executes | 0: start bit detected |
| `t+1`     | 1 | `set x, 6 [15]` | |
| `t+17`    | 2 | `jmp bitloop [6]` | |
| `t+24`    | 3 | `in pins, 1`: bit 0 | 1.5: middle of bit 0 |
| `t+25`    | 4 | `jmp x--` (x: 6 to 5, taken) | |
| `t+40`    | 3 | `in pins, 1`: bit 1 | 2.5 |
| ... | | (loop continues, one bit every 16 ticks) | |
| `t+120`   | 3 | `in pins, 1`: bit 6 | 7.5 |
| `t+121`   | 4 | `jmp x--` (x = 0, not taken) | |
| `t+136`   | 5 | `in pins, 1 [13]`: bit 7 | 8.5 |
| `t+150`   | 6 | `jmp pin, good`: stop bit | 9.375 |
| `t+151`   | 9 | `push noblock` | |
| `t+152`   | 10 | `wait 0 pin 0` ready | 9.5 |

The loop body (addresses 3-4) takes `1 + (1 + 14) = 16` ticks, exactly one bit. Each data
bit is sampled in its middle, 8 ticks after its start.

The timeline is relative to `t`, so it is the same in ISA v1 and ISA v2. With the input
latency of ISA v2 (Section 3.7), `t` itself comes one clock later after the edge at the pad,
which is negligible at 16 ticks per bit.

### 10.4 Design notes

- **Back-to-back frames.** A frame lasts 10 bits. The program checks the stop bit at 9.375
  bits and is waiting for the next start bit at 9.5 bits, half a bit before the next frame
  can begin. Addresses 10-12 repeat addresses 0-2 instead of jumping back to 0, which saves
  the tick of a `jmp`.
- **Why bit 7 is outside the loop.** Sampling bit 7 with its own instruction lets its delay
  (13 instead of 14) move the stop-bit check slightly earlier, which provides the margin
  above.
- **Received data.** After eight `in pins, 1` with `in_shiftdir = 0`, the byte is in
  `isr[31:24]` with its natural bit order. The host reads it with RX_READ and takes
  `word >> 24`.
- **Framing errors.** If the stop bit is low, nothing is pushed. The program waits for the
  line to return high, so a break condition (line held low) produces no data. The ISR is
  not cleared on this path; the next frame's eight bits fill `isr[31:24]`, so only these
  bits of a pushed word are meaningful.
- **Clock tolerance.** In simulation with frames sent back to back, the program receives
  correctly with the transmitter up to 5 % fast and 4 % slow. The regression test
  `test_uart_rx_back_to_back` (`test/sm/test_sm_isa1.py`) covers 3 % in both directions.

### 10.5 The same receiver with wrap **[step 2]**

With wrap, the copy of addresses 0-2 at 10-12 is no longer needed: the wrap returns from
`push` to the `wait` without a `jmp` and without a tick. EXECCTRL: `wrap_en = 1`,
`wrap_bottom = 0` (`top`), `wrap_top = 9` (`good`).

```
.wrap_target
top:
    wait 0 pin 0              ; 0
    set  x, 6          [15]   ; 1
    jmp  bitloop       [6]    ; 2
bitloop:
    in   pins, 1              ; 3
    jmp  x--, bitloop  [14]   ; 4
    in   pins, 1       [13]   ; 5
    jmp  pin, good            ; 6
    wait 1 pin 0              ; 7
    jmp  top                  ; 8
good:
    push noblock              ; 9
.wrap
```

The program is 10 words instead of 13; its machine code is identical to addresses 0-9 of
Section 10.2, only EXECCTRL differs. The timeline of Section 10.3 is unchanged:
`push noblock` executes at `t+151` and the wrap makes `wait 0 pin 0` current at `t+152`.
Source: `docs/isa-v2-proposal.md` Section 8.2.

---

## 11. Compatibility with ISA v1

The instruction encoding, the opcodes and PINCTRL are unchanged. All new configuration is
in SMn_EXECCTRL, which resets to 0. With EXECCTRL = 0 (no wrap, no side-set, pins kept
while disabled) an ISA v1 program behaves as in ISA v1, with two exceptions caused by the
registered input path **[step 1]**:

| Area | ISA v1 | ISA v2 |
|------|--------|--------|
| Input latency (Section 3.7) | 2 clocks | 3 clocks |
| `IN pins` above pin 15 (Section 5.3) | Read as 0 | Wrap to pin 0 |

A program is affected only if it depends on the exact number of clocks between a pad
change and its reaction, or reads pins across pin 15 with `IN pins`.

## 12. Open points

These points are not fixed by `docs/isa-v2-proposal.md`. The proposed behaviour is the one
this document assumes; it must be confirmed against the RTL of steps 2 and 3.

| # | Point | Proposed behaviour |
|---|-------|--------------------|
| 1 | `side_count = 3` (reserved) | Behaves as `side_count = 0`: no side-set, the delay field has 4 bits. |
| 2 | `side_opt = 1` with `side_count = 0` (reserved) | Behaves as `side_opt = 0`, `side_count = 0` (ISA v1). |
| 3 | Read value of EXECCTRL `[31:22]` | Reads as 0. |
| 4 | `wrap_top < wrap_bottom` | Allowed: the rule of Section 3.2 applies unchanged, so the wrap jumps backwards or forwards. |
| 5 | Side-set writes `pins` while the same instruction writes `pindirs` of the same pin (or the reverse) | No conflict: the two registers are written independently; the priority rule of Section 5.9 applies only within the same register. |
| 6 | Issue-time side-set | Kept if step 3 meets the timing target; otherwise side-set is applied at execute time (fallback 1 in `docs/isa-v2-proposal.md` Section 10), and Sections 3.4 and 5.9 change accordingly. |
