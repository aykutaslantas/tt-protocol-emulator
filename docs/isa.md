# Protocol Emulator: Instruction Set Architecture (ISA v1 + wrap + side-set + cycle counter)

This document specifies the programmable state machine (SM) of the Protocol Emulator: its
programmer-visible state, timing, instruction encoding and behaviour. It is the reference
against which the RTL, the assembler and the instruction set simulator are checked.

The description matches the RTL at commit `bdef100`. That RTL implements ISA v1 and the
first ISA v2 features: program wrap (Section 3.8), side-set (Section 3.9), the release
of a disabled SM's pins (Section 3.6) and the shared cycle counter (Sections 2.3, 5.3). Candidates for a next version are listed in
Section 11. Each rule cites its source as `file:line` (for example `src/sm.v:352`). If the
RTL and this document disagree, the disagreement is a bug in one of them and must be
resolved explicitly, by changing either the RTL or this document.

**Conventions**

- Bit ranges are written `[msb:lsb]`; bit 0 is the least significant bit.
- Numbers prefixed with `0x` are hexadecimal, `0b` binary.
- *Clock* is the chip clock (`clk`, nominally 40 MHz). *Tick* is the SM time step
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
| `pc`      | 6     | 0     | Program counter: address of the current instruction in imem. | `src/sm.v:175` |
| `x`       | 32    | 0     | General-purpose register: loop counter, scratch value, conditional-jump operand. | `src/sm.v:176` |
| `osr`     | 32    | 0     | Output shift register. Loaded from the TX FIFO by `PULL`, consumed by `OUT`. | `src/sm.v:177` |
| `isr`     | 32    | 0     | Input shift register. Filled by `IN`, sent to the RX FIFO and cleared by `PUSH`. | `src/sm.v:179` |
| `pins`    | 16    | 0     | Output value of each physical pin. | `src/sm.v:181` |
| `pindirs` | 16    | 0     | Output enable of each physical pin: 1 = drive, 0 = release. Pad behaviour: Section 8.1. | `src/sm.v:182` |
| delay counter | 4 | 0   | Remaining delay ticks of the current instruction (Section 3.3). Not directly accessible. | `src/sm.v:180` |

All of these registers are set to the reset value while `rst_n` is low (`src/sm.v:288-289`,
`src/sm.v:327-329`, `src/sm.v:340-345`).
Because `pindirs` resets to 0, an SM drives no pin after reset.

An SM also contains a clock divider (Section 3.1), a 6-bit OSR bit counter
(`src/sm.v:178`) and an instruction register that holds a copy of the instruction at `pc`
(Section 3.2). The bit counter is updated by `PULL` and `OUT` but has no effect on
behaviour in ISA v1. The instruction register is not reset; it is loaded while the SM is
disabled.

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
| `wrap_en`, `wrap_top`, `wrap_bottom` | 1, 6, 6 | Program wrap (Section 3.8). |
| `side_base`, `side_count`, `side_opt`, `side_pindir` | 4, 2, 1, 1 | Side-set (Section 3.9). |
| `release_on_disable` | 1 | Pins of a disabled SM (Section 3.6). |
| `en` | 1 | Enable (CTRL register). |

### 2.3 Shared resources

| Resource | Size | Reset | Source |
|----------|------|-------|--------|
| Instruction memory | 64 x 16 bit | Not reset: contents are undefined until loaded by the host. | `src/imem.v`, `src/core.v:83` |
| TX FIFO, one per SM | 4 x 32 bit | Pointers and overflow flag reset (empty); stored data not reset. | `src/fifo.v`, `src/core.v:121` |
| Cycle counter, shared by the four SMs | 24 bit | Reset to 0. | `src/core.v:73-77` |
| RX FIFO, one per SM | 4 x 32 bit | As TX FIFO. | `src/fifo.v`, `src/core.v:138` |

The cycle counter counts system clocks: it is 0 while reset is applied, increases by 1 on
every clock edge after reset and wraps from `0xFFFFFF` to 0 (every 2^24 clocks, 0.42 s at
40 MHz). It does not depend on the clock dividers or on `sm_en`. Programs read it with
`in cnt` (Section 5.3).

After reset all SMs are disabled and all configuration registers are 0
(`src/host_ctrl.v:210-212`). The host must load a program and configure an SM before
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

Implementation (`src/sm.v:119-139`):

- A counter starts at 1 and increments every clock. A tick occurs on every clock on which
  the counter is greater than or equal to the current limit, and the counter returns to 1.
  Because the counter starts at 1, a limit of 0 or 1 gives a tick on every clock. If
  `clkdiv_int` is lowered while the SM runs and the counter is already above the new
  limit, the tick occurs on that clock (Section 9.5 advises against such changes).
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
(`src/sm.v:128-131`). After the SM is enabled, the first tick occurs in the
`clkdiv_int`-th clock (the first clock for `clkdiv_int` = 0 or 1).

Example: at 40 MHz, `clkdiv_int = 40`, `clkdiv_frac = 0` gives 1 tick per microsecond.

### 3.2 Instruction execution

Each SM keeps a copy of the instruction at `pc` in an internal instruction register
(`src/sm.v:145`). The copy is read from the instruction memory one clock ahead: on the
clock on which an instruction executes, the SM computes the next `pc` (the jump target,
`wrap_bottom` at the wrap point of Section 3.8, or `pc + 1`) and reads the word at that
address together with updating `pc` (`src/sm.v:277-293`). While the SM is disabled, it
reads the word at `start_addr` on every clock. The instruction register is not visible to
programs, and this read-ahead does not change any timing: the instruction at the updated
`pc` is ready on the next tick.

An instruction **executes** on a tick when all of the following hold (`src/sm.v:203-204`):

1. the SM is enabled,
2. the delay counter is 0, and
3. the instruction is not stalled (Section 3.4).

A tick on which conditions 1 and 2 hold, stalled or not, is an **issue** tick of the
instruction (`src/sm.v:203`). Side-set (Section 3.9) acts on issue ticks; everything else
an instruction does happens on the tick on which it executes.

When an instruction executes, all its effects (register writes, FIFO pop or push, `pc`
update) take place together at the end of that tick's clock (`src/sm.v:282-293`,
`src/sm.v:351-384`). The next instruction is the one at the updated `pc`; a taken jump has
no extra cost.

#### Writing the instruction memory while SMs run

The host writes the instruction memory with IMEM_WRITE (Section 9.5); a write takes effect
at the end of its clock (`src/imem.v:30-33`). Because an SM reads a word only when it moves
to its address, a write affects a running SM as follows:

- A write to an address the SM does not reach has no effect on it. Loading a program for
  one SM while other SMs run is therefore safe, as long as the programs do not share
  addresses.
- A write to the address the SM is at does not change the instruction it is executing,
  including a stalled one. The new word is used the next time the SM moves to that address.
- A write on the same clock on which the SM moves to that address also leaves the SM with
  the old word, because the SM reads the word before the write takes effect.

While an SM is disabled, a write to `start_addr` is read on the next clock, so an SM that
is enabled by a later SPI frame always starts with the new word.

Recommended practice: change only addresses that no running SM can reach, and disable an SM
before rewriting its own program.

### 3.3 Delay

Every instruction has a delay field `D`: 4 bits (0..15), or fewer when side-set takes the
top bits of the field (Section 3.9). When the instruction executes, the
delay counter is loaded with `D` (`src/sm.v:352`). On each following tick the counter
decrements by 1 and nothing else happens (`src/sm.v:349-350`). The next instruction can
execute only when the counter has returned to 0.

The delay therefore starts **after** the instruction executes, never during a stall. Pin
values written by the instruction remain stable for at least `1 + D` ticks.

### 3.4 Stall

Three instructions can stall: `WAIT` (until a pin has the requested level), blocking `PULL`
(until the TX FIFO is not empty) and blocking `PUSH` (until the RX FIFO is not full)
(`src/sm.v:200-202`). The exact conditions are given with each instruction in Section 5.

The stall condition is evaluated on every tick on which the delay counter is 0. While the
instruction is stalled, no state changes: `pc` stays, the delay counter is not loaded and no
FIFO is accessed (`src/sm.v:386`). The only exception is side-set, which is applied on every
issue tick, stalled or not (Section 3.9). On the first tick on which the condition is no longer
true, the instruction executes normally.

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

While `en` is 0 (`src/sm.v:283-284`, `src/sm.v:290-291`, `src/sm.v:346-347`):

- `pc` is loaded with `start_addr` on every clock and the word at `start_addr` is read
  (Section 3.2), and the delay counter is cleared;
- `x`, `osr`, `isr`, `pins` and `pindirs` keep their values;
- the clock divider is held in its initial state.

When `en` becomes 1, the SM starts executing at `start_addr` on its first tick
(Section 3.1).

What a disabled SM does with its pins depends on `release_on_disable` (EXECCTRL bit 21,
`src/sm.v:393`):

| `release_on_disable` | Pins while `en` is 0 |
|----------------------|----------------------|
| 0 (reset value) | Still driven: the output enables in `pindirs` stay active (ISA v1 behaviour). |
| 1 | Not driven: the SM's output enables are all 0. |

In both cases `pindirs` itself keeps its value, so with `release_on_disable = 1` the pins
are driven again as soon as the SM is enabled. The release follows CTRL directly, not an
SM register: the pads change on the clock after the CTRL write, through the output register
of Section 3.7. A protocol on shared lines, such as I2C, can set the bit so that stopping
the SM releases the bus.

The FIFOs do not depend on `en`: words that a stopped program did not take stay in the TX FIFO,
and the next program on that SM takes them first. The host can read the RX FIFO empty, but no
command clears a TX FIFO, and a reset of the chip clears everything. To empty one TX FIFO, let
the SM run the single instruction `pull block`, wrapped to itself, until STATUS shows
`tx_empty`, then disable it. While it runs, `release_on_disable` has no effect and the pins in
its groups are driven again as `pindirs` says; on a shared line, configure it without OUT, SET
and side-set groups. The host library does this in `flush_tx()` ([host.md](host.md)).

### 3.7 Pin timing at the chip boundary

The latencies in this section are part of the ISA: they are fixed, identical for every SM
and every pin, and programs may rely on them. A change to them is a change of the ISA.

- **Input latency: 2 clocks.** SM inputs pass through a two-flip-flop synchronizer at the
  top level (`src/project.v:51-57`). A level that is present at the pad before rising edge
  `e1` is captured by the first stage at `e1` and is seen by the SMs from `e2` on. The first
  tick that can act on it is the one at `e3` (`src/sm.v:204`), or later if the SM's next
  tick comes later.
- **Output latency: 1 clock.** The pin values and output enables of all SMs are merged and
  registered once more before they reach the pads (`src/core.v:219-225`). An instruction
  that writes `pins` or `pindirs` on the tick at edge `e` changes the pad at edge `e + 1`.

The figures count clock edges inside the chip. Pad and board delays come on top of them
and are not part of the ISA.

#### Reaction time

The reaction time is the time from a change at an input pad to the resulting change at an
output pad. In ISA v1 a pin can only be written by an instruction that executes after the
input was seen, so the shortest reaction is a `WAIT` followed by an instruction that writes
the pin:

```
    wait 1 pin 0 [D]     ; stalled until relative input pin 0 is high
    set  pins, 1         ; the reaction
```

Timeline with a tick on every clock (`P = 1`, `D = 0`):

| Edge | Event | Source |
|------|-------|--------|
| (pad) | Input pin goes high, `a` clocks before `e1` (`0 < a <= 1`) | |
| `e1` | First synchronizer stage captures the new level | `src/project.v:54` |
| `e2` | Second stage: the SMs see the new level | `src/project.v:55` |
| `e3` | `wait` executes (stall condition false) | `src/sm.v:204` |
| `e4` | `set pins, 1` executes: the SM's `pins` register changes | `src/sm.v:204` |
| `e5` | Output register: the output pad changes | `src/core.v:224` |

For a tick period of `P` clocks and a delay `D` on the `WAIT`, with the `WAIT` already
stalled when the input changes:

```
t_react = a + 1 + w + (1 + D) * P + 1    clocks,    0 < a <= 1,    1 <= w <= P
```

- `a + 1`: synchronizer (input pad to `e2`);
- `w`: wait from `e2` for the next tick, on which the `WAIT` executes;
- `(1 + D) * P`: the `WAIT` and its delay, until the next instruction executes;
- `1`: output register.

The same result counted in clock edges: numbering `e1` as edge 1, the output pad changes
on edge `k = P + 3 + w + D * P`. The two forms are related by `t_react = (k - 1) + a`.

With `D = 0` the output pad changes on edge `P + 4` to `2P + 3`, and the reaction time is
more than `P + 3` clocks and at most `2P + 3` clocks. The lower bound `P + 3` itself is
never reached, because `a > 0`. With a fractional divider (Section 3.1) use
`P = clkdiv_int + 1` for the upper bound. At 40 MHz:

| `clkdiv_int` (`P`) | Output changes on edge | Reaction time, clocks | Reaction time at 40 MHz |
|--------------------|------------------------|-----------------------|-------------------------|
| 0 or 1 (1) | `e5` | more than 4, at most 5 | more than 100, at most 125 ns |
| 4 | `e8` to `e11` | more than 7, at most 11 | more than 175, at most 275 ns |
| 7 | `e11` to `e17` | more than 10, at most 17 | more than 250, at most 425 ns |

The edge counts are what a simulation measures; they match the full-chip RTL simulation and
the ISS (`tools/tests/test_iss.py`).

Notes:

- **Polling.** A `jmp pin` loop samples the input only when the `jmp pin` executes. The wait
  `w` then ranges up to the length of the loop in clocks instead of `P`.
- **Busy SM.** If the input changes while the SM is still before the `WAIT` (in an earlier
  instruction or its delay), the reaction starts when the `WAIT` becomes current.
- **Minimum pulse width.** An input level held for at least `P` clocks spans `P` rising
  edges, so it is in the synchronizer output on at least one tick and a stalled `WAIT` sees
  it. A shorter pulse may be missed. With a fractional divider use `P = clkdiv_int + 1`.

#### Host SPI interface

The host SPI pins (CS_n, SCK, MOSI) are sampled by the system clock through their own
two-flip-flop synchronizers (`src/spi_slave.v:41-50`); SCK edges are detected one stage later
(`src/spi_slave.v:53`). All SPI timing is therefore counted in system clocks. The host must
meet these rules (mode 0, `clk` = system clock):

| Rule | Minimum | At 40 MHz | Reason |
|------|---------|-----------|--------|
| SCK high time, SCK low time | 2 clocks each (SCK <= clk/4) | 50 ns (10 MHz) | Each level must be sampled at least once (`src/spi_slave.v:47`) |
| SCK period, frames that read MISO (REG_READ, RX_READ) | 5 clocks plus the MISO path delay (SCK <= clk/5) | 125 ns (8 MHz) | See below |
| CS_n low to the first SCK rising edge | 2 clocks | 50 ns | CS_n and SCK pass synchronizers of the same depth (`src/spi_slave.v:53-54`). Simulation passes with less, but if CS_n is captured one clock late, the first SCK rising edge is not seen inside the frame; 2 clocks keep a margin. Mode 0 with SCK <= clk/4 meets this already. |
| Last SCK falling edge to CS_n high | none | none | A last byte that completes in the clock in which CS_n rises is still processed (`src/host_ctrl.v:222`, `src/host_ctrl.v:306`) |
| CS_n high between frames | 2 clocks | 50 ns | The decoder must see CS_n high for at least one clock to return to the command state (`src/host_ctrl.v:306`). Simulation passes with 1 clock but does not model metastability; 2 clocks keep a margin. |

**MISO.** During the command byte MISO is 0 (`src/host_ctrl.v:181`). MISO is valid at most 3 clocks after the last SCK rising edge inside a byte, and at
most 4 clocks after it at a byte boundary: the chip shifts MISO on the synchronized SCK edge, and
the first bit of the next byte is loaded one clock after the received byte is decoded
(`src/spi_slave.v:79-80`). The host samples MISO on the next rising edge, so the SCK period must
be longer than 4 clocks plus the delay from the chip's MISO flip-flop to the host's input (output
pad, board, host setup time). At SCK = clk/5 this leaves one clock, 25 ns at 40 MHz; full-chip
simulation reads registers correctly at clk/5 with a 10 ns MISO delay and fails at clk/4. Frames
that only write (IMEM_WRITE, REG_WRITE, TX_BYTES, TX_WORDS) ignore MISO and may use SCK = clk/4.

**Recommended host speed.** The pad and board delays of the real chip are not known yet, so host
firmware should default to SCK <= clk/8 (5 MHz at 40 MHz) for all frames. A host that uses a
single speed for every frame can simply run at 5 MHz.

#### Reset

`rst_n` passes a two-flip-flop synchronizer (`src/project.v:38-43`), and every reset in the
chip is synchronous, so the clock must run while `rst_n` is low.

- Hold `rst_n` low for at least **3 clocks** (75 ns at 40 MHz).
- The `uio` output enables are switched off as soon as `rst_n` goes low, without waiting for
  a clock edge (`src/project.v:179`).
- The chip leaves reset on the third rising edge after `rst_n` goes high. Start the first SPI
  frame (CS_n low) at least 3 clocks after `rst_n` rises.

### 3.8 Program wrap

Each SM has a wrap point, set in its EXECCTRL register (Section 9.6): `wrap_en`,
`wrap_top` and `wrap_bottom`. When `wrap_en` is 1 and the instruction at `wrap_top`
executes without a taken jump, the next `pc` is `wrap_bottom` instead of `pc + 1`
(`src/sm.v:277-279`). A loop therefore needs no closing `jmp`, and the return costs no
tick: a loop of `N` instructions without delay or stall takes `N` ticks per iteration.

- **Jumps.** A taken `JMP` at `wrap_top` goes to its target. A `JMP` at `wrap_top` whose
  condition is false continues at `wrap_bottom`; a `jmp x--` decrements `x` in both cases
  (Section 5.1).
- **Delay and stall.** The wrap point changes only the address of the next instruction. An
  instruction at `wrap_top` stalls and delays as usual (Sections 3.3 and 3.4), and `pc`
  changes to `wrap_bottom` when it executes, as it would for a taken jump.
- **Addresses.** Any two addresses can be used. `wrap_bottom` may be greater than
  `wrap_top`, and `wrap_top = wrap_bottom` gives a one-instruction loop. Instructions after
  `wrap_top` are reached only by a jump.
- **Disabled wrap.** With `wrap_en = 0`, the reset value, `pc` advances as in ISA v1 and
  `wrap_top` and `wrap_bottom` have no effect.
- **Instruction memory.** The read-ahead of Section 3.2 uses the same next address, so the
  rules for writing the instruction memory apply unchanged.

The rules are covered by the `test_wrap_*` tests in `test/sm/test_sm_isa1.py`.

### 3.9 Side-set

Side-set lets an instruction change one or two pins in addition to its own operation, on the
same tick. A clock or select line can then change together with the data instruction,
without a separate `SET`. Side-set is configured in EXECCTRL (Section 9.6):

| Field | Meaning |
|-------|---------|
| `side_count` | Number of side-set pins: 1 or 2. 0 disables side-set; 3 is reserved and also disables it. |
| `side_base` | Physical pin of side-set bit `s0`; `s1` drives `side_base + 1`. |
| `side_opt` | 1: the top side-set bit is a per-instruction enable `en`. |
| `side_pindir` | 0: side-set writes `pins`; 1: it writes `pindirs` (open drain, Section 8.5). |

**Encoding.** The side-set bits are the top `side_count + side_opt` bits of the delay field
`[11:8]`; the delay is the remaining low bits (`src/sm.v:160-170`):

| `side_count` | `side_opt` | `[11]` | `[10]` | `[9]` | `[8]` | Delay range |
|--------------|------------|--------|--------|-------|-------|-------------|
| 0 or 3 | any | d3 | d2 | d1 | d0 | 0..15 (no side-set) |
| 1 | 0 | s0 | d2 | d1 | d0 | 0..7 |
| 2 | 0 | s1 | s0 | d1 | d0 | 0..3 |
| 1 | 1 | en | s0 | d1 | d0 | 0..3 |
| 2 | 1 | en | s1 | s0 | d0 | 0..1 |

`side_opt = 1` with `side_count` 0 or 3 has no effect: there is no side-set and the delay
has 4 bits. The same machine code therefore means different delays under different
side-set settings; the assembler checks each delay against the program's `.side_set`
directive ([assembler.md](assembler.md)).

**Enable.** Without `side_opt`, every instruction writes the side-set pins. With
`side_opt = 1`, an instruction with `en = 0` leaves them unchanged and its `s` bits are
ignored (`src/sm.v:170`).

**Timing.** Side-set is applied on the instruction's issue tick (Section 3.2), whether the
instruction executes or stalls (`src/sm.v:320-323`). A stalled instruction writes the same
value again on every following issue tick, which changes nothing. Side-set is not applied
on delay ticks, on clocks without a tick, or while the SM is disabled. Consequence:
`wait 1 pin SCL side 0` with `side_pindir = 1` releases SCL on its first tick and then waits
for the line to go high, which is the clock stretching of I2C. If side-set waited for the
instruction to execute, SCL would stay pulled low and the `WAIT` would never end.

**Priority.** If the instruction itself writes a side-set pin (`OUT` or `SET` to `pins` or
`pindirs`, Sections 5.4 and 5.7), side-set wins on that pin (`src/sm.v:302-323`). The rule
applies to `pins` and `pindirs` separately: with `side_pindir = 0`, a `SET pindirs` to a
side-set pin still changes its direction. Pins of the `OUT` or `SET` group that are not
side-set pins take the instruction's value as usual.

**Pins.** The side-set pins are added to the SM's pin mask, like the OUT and SET groups
(Sections 8.2 and 8.3). Like those groups, they do not wrap: with `side_base = 15` and
`side_count = 2`, only pin 15 is a side-set pin (`src/sm.v:218-221`).

The rules are covered by the `test_sideset_*` tests in `test/sm/test_sm_isa1.py`. The
example programs `i2c_master_v2.haay` (SCL by side-set with `side_pindir = 1`) and
`spi_master_v2.haay` (SCK and CS) in `tools/programs/` use side-set
([assembler.md](assembler.md)).

---

## 4. Instruction format

### 4.1 Encoding

Every instruction is 16 bits wide (`src/sm.v:147-156`):

```
 15        12 11         8 7                         0
+------------+------------+---------------------------+
|   opcode   |   delay    |          operand          |
+------------+------------+---------------------------+
```

| Field   | Bits    | Meaning |
|---------|---------|---------|
| opcode  | `[15:12]` | Instruction (table below). |
| delay   | `[11:8]`  | Extra ticks after execution, 0..15 (Section 3.3). With side-set, the top bits hold the side-set value (Section 3.9). |
| operand | `[7:0]`   | Instruction-specific, see Section 4.2. |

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
otherwise, an instruction sets `pc = pc + 1` (modulo 64), or `pc = wrap_bottom` at the wrap
point (Section 3.8), and loads the delay counter with its delay field (`src/sm.v:278-279`,
`src/sm.v:352`).

Notation: `n` is the bit count of `IN`/`OUT` after mapping 0 to 32. `mask(n)` is a 32-bit
value with the low `n` bits set. `pins_in` is the synchronized 16-bit input vector.

### 5.1 JMP: conditional jump

```
JMP   0x0 | delay | cond[7:6] | addr[5:0]
```

| `cond` | Syntax | Jump taken when | Side effect | Source |
|--------|--------|-----------------|-------------|--------|
| `00` | `jmp label` | always | none | `src/sm.v:258` |
| `01` | `jmp x--, label` | `x != 0` | `x = x - 1`, **always** | `src/sm.v:259`, `src/sm.v:380` |
| `10` | `jmp !x, label` | `x == 0` | none | `src/sm.v:260` |
| `11` | `jmp pin, label` | `pins_in[jmp_pin] == 1` | none | `src/sm.v:261` |

Operation:

```
if taken: pc = addr  else: pc = pc + 1   (wrap_bottom at the wrap point, Section 3.8)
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
| `00` | `wait <level> gpio <idx>` | physical pin `idx` | `src/sm.v:188` |
| `01` | `wait <level> pin <idx>` | physical pin `(in_base + idx) mod 16` | `src/sm.v:187-188` |
| `1x` | reserved | none: the instruction never stalls | `src/sm.v:189` |

Operation: none (only `pc` and the delay counter are updated).

Stall: while the tested pin is not equal to `level` (`src/sm.v:202`).

Notes:

- `WAIT` tests a **level**, not an edge. To wait for a falling edge, wait for 1 and then
  for 0.
- The relative pin index wraps modulo 16 (4-bit addition).
- The delay starts after the level has been seen (Section 3.3), so the delay can be used to
  move to a fixed position after the event, for example the middle of a bit.

### 5.3 IN: shift bits into the ISR

```
IN    0x2 | delay | src[7:5] | count[4:0]
```

| `src` | Syntax | Source value | Source |
|-------|--------|--------------|--------|
| `000` | `in pins, n` | `pins_in >> in_base` (zero-extended to 32 bits) | `src/sm.v:241` |
| `001` | `in x, n` | `x` | `src/sm.v:242` |
| `010` | `in cnt, n` | Cycle counter (Section 2.3), zero-extended to 32 bits | `src/sm.v:243` |
| `011` | `in null, n` | 0 | `src/sm.v:244` |
| other | reserved | 0 | `src/sm.v:244` |

Operation (`src/sm.v:247-250`, `src/sm.v:367`):

```
bits = source & mask(n)
if in_shiftdir == 1:  isr = (isr << n) | bits               (new bits enter at bit 0)
else:                 isr = (isr >> n) | (bits << (32 - n))  (new bits enter at bit 31)
```

Stall: never.

Notes:

- `in cnt` reads the counter value of the clock in which the IN executes, that is, of the
  clock edge at which the ISR changes. All SMs see the same counter, so values read by
  different SMs are on one time axis. The time between two reads is their difference
  modulo 2^24, in clocks; it is exact if the reads are less than 2^24 clocks apart.
  `in cnt, 32` gives 0 in bits `[31:24]`.
- The `n` bits taken are always the **low** `n` bits of the source; for `in pins`, bit 0 is
  pin `in_base`, bit 1 is pin `in_base + 1`, and so on.
- `in pins` does **not** wrap: pins above 15 read as 0. A relative `WAIT`, in contrast,
  wraps modulo 16 (Section 5.2). Making `in pins` wrap as well is a
  candidate for a next version (Section 11).
- With `n = 32` the ISR is replaced by the source value in both directions.
- The ISR has no bit counter and is never pushed automatically; use `PUSH`.

### 5.4 OUT: shift bits out of the OSR

```
OUT   0x3 | delay | dest[7:5] | count[4:0]
```

| `dest` | Syntax | Destination | Source |
|--------|--------|-------------|--------|
| `000` | `out pins, n` | `pins`, within the OUT group | `src/sm.v:313` |
| `001` | `out x, n` | `x` | `src/sm.v:363` |
| `100` | `out pindirs, n` | `pindirs`, within the OUT group | `src/sm.v:314` |
| other | reserved | none (the OSR still shifts) | `src/sm.v:312-315` |

Operation (`src/sm.v:232-235`, `src/sm.v:312-315`, `src/sm.v:360-364`):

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
| 1 | `pull` (or `pull block`) | `osr = word`, pop | stall | `src/sm.v:200`, `src/sm.v:372` |
| 0 | `pull noblock` | `osr = word`, pop | `osr = x`, no pop | `src/sm.v:206`, `src/sm.v:372` |

`word` is the oldest entry of the TX FIFO (first-word fall-through, `src/fifo.v:43`). The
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
| 1 | `push` (or `push block`) | push `isr`, `isr = 0` | stall | `src/sm.v:201`, `src/sm.v:207` |
| 0 | `push noblock` | push `isr`, `isr = 0` | word dropped, RX overflow flag set, `isr = 0` | `src/sm.v:207`, `src/fifo.v:45`, `src/fifo.v:75-76` |

The pushed value is the ISR before it is cleared (`src/sm.v:208`, `src/sm.v:375`).

Stall: blocking form only, while the RX FIFO is full.

Note: the RX overflow flag is visible to the host in STATUS and is cleared by writing 1 to
it (Section 9.2).

### 5.7 SET: write an immediate value

```
SET   0x7 | delay | dest[7:5] | value[4:0]
```

| `dest` | Syntax | Destination | Source |
|--------|--------|-------------|--------|
| `000` | `set pins, v` | `pins`, within the SET group | `src/sm.v:309` |
| `001` | `set x, v` | `x = v` (zero-extended) | `src/sm.v:357` |
| `100` | `set pindirs, v` | `pindirs`, within the SET group | `src/sm.v:310` |
| other | reserved | none | `src/sm.v:308-311` |

Operation (`src/sm.v:216-224`):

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
`pc` and the delay counter changes, and they never stall (`src/sm.v:383`). Their delay
field is honoured, so for example `0xF000` is a one-tick no-operation and `0xFF00` waits
16 ticks.

Software should not rely on this: future revisions may assign these opcodes.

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

Sources: `src/sm.v:232-234` (SM), `src/host_ctrl.v:191`, `src/host_ctrl.v:326` (host).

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

Source: `src/sm.v:248-250`.

In both cases the received byte has its natural bit order inside the word; only its
position differs. The host extracts it with `word >> 24` (right) or `word & 0xFF` (left).

### 6.3 Bit count 0

A bit count of 0 in `IN` or `OUT` means 32 bits (`src/sm.v:227`). `OUT` with 32 bits moves
the whole OSR and leaves it 0; `IN` with 32 bits replaces the whole ISR.

---

## 7. FIFOs

### 7.1 Structure

Each SM has a TX FIFO (host to SM) and an RX FIFO (SM to host), each 4 words of 32 bits
(`src/core.v:121`, `src/core.v:138`). Both are first-word fall-through: the oldest word is
always presented at the output, and `PULL` takes it in the same tick
(`src/fifo.v:43`).

| Event | Effect | Source |
|-------|--------|--------|
| Write to a full FIFO | Word discarded, overflow flag set. | `src/fifo.v:45`, `src/fifo.v:75-76` |
| Read from an empty FIFO | Ignored. | `src/fifo.v:46` |
| Simultaneous write and read | Both performed; a write to a full FIFO is still rejected. | `src/fifo.v:45`, `src/fifo.v:69-73` |

### 7.2 SM side

| Instruction | FIFO | Blocking form | Non-blocking form |
|-------------|------|---------------|-------------------|
| `PULL` | TX | stalls while empty | empty: `osr = x`, nothing popped |
| `PUSH` | RX | stalls while full | full: word dropped, RX overflow set |

See Sections 5.5 and 5.6.

### 7.3 Host side

| Host command | FIFO | Effect | Source |
|--------------|------|--------|--------|
| TX_BYTES (`0x1n`) | TX of SM n | Each data byte becomes one word, aligned by `out_shiftdir` (Section 6.1). | `src/host_ctrl.v:326` |
| TX_WORDS (`0x2n`) | TX of SM n | Every 4 data bytes, MSB first, become one word. | `src/host_ctrl.v:324` |
| RX_READ (`0x3n`) | RX of SM n | Returns words MSB first, starting with the byte after the command. An empty FIFO returns 0 and is not popped. A word is popped when its last byte is loaded for sending, during the third byte of the word, so the host must always read whole words: the command and then 4n bytes. A frame that ends one byte early loses that word's last byte. | `src/host_ctrl.v:170-171`, `src/host_ctrl.v:292-296` |

FIFO state is reported in STATUS (Section 9.2). The overflow flags stay set until the host
writes 1 to the corresponding STATUS bit.

A host writing to a full TX FIFO loses data, so a host that streams more than 4 words
should check `tx_full`, or rely on the SM consuming words faster than they arrive.

---

## 8. Pins

### 8.1 Physical pins

An SM addresses 16 physical pins, 0..15. They map to the chip as follows
(`src/project.v:9-16`, `src/project.v:51`, `src/project.v:174-179`):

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

Each SM has three output groups. OUT and SET are defined by PINCTRL (`src/sm.v:213-217`),
side-set by EXECCTRL:

| Group | Used by | Pins | Size |
|-------|---------|------|------|
| OUT | `OUT pins`, `OUT pindirs` | `out_base` .. `out_base + out_count - 1` | `out_count` 0..16 (values above 16 act as 16) |
| SET | `SET pins`, `SET pindirs` | `set_base` .. `set_base + set_count - 1` | `set_count` 0..7 |
| side-set | side-set bits (Section 3.9) | `side_base` .. `side_base + side_count - 1` | `side_count` 0..2 (EXECCTRL) |

Groups do not wrap: pins that would lie above 15 are not part of the group. The groups may
overlap; the instruction that executes last determines the value, and within one
instruction side-set wins (Section 3.9).

Inputs are addressed relative to `in_base` (`IN pins`, `WAIT ... pin`); `JMP pin` and
`WAIT ... gpio` use physical pin numbers.

### 8.3 Output enable

An SM drives a pin when its `pindirs` bit is 1 **and** the pin belongs to its OUT, SET or
side-set group, unless it is disabled with `release_on_disable = 1` (Section 3.6,
`src/sm.v:392-393`):

```
pins_oe = (release_on_disable && !en) ? 0 : pindirs & (out_mask | set_mask | side_mask)
```

Because `pindirs` resets to 0, a program must enable its outputs, typically with
`set pindirs, ...` or `out pindirs, ...` at the start.

### 8.4 Several SMs on one pin

The pin values of all SMs are merged (`src/core.v:202-213`):

- If one or more SMs drive a pin, the **highest-numbered** of them sets its value.
- If no SM drives a pin, its value is 0 and it is not driven.

The merged values and enables are registered before they reach the pads
(`src/core.v:219-225`; Section 3.7).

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
SDA on the OUT group and SCL on the SET group. With side-set, `side_pindir = 1` drives a
line the same way: `side 1` pulls it low and `side 0` releases it.

### 8.6 Relocation

A program refers to pins only through its groups and `in_base`. Moving a program to other
pins, or to another SM, requires only a different PINCTRL value; the machine code is
unchanged.

---

## 9. Configuration

### 9.1 Register map

The host accesses these registers with REG_WRITE and REG_READ (`src/host_ctrl.v:23-33`):

| Address | Name | Access | Content |
|---------|------|--------|---------|
| `0x00` | CTRL | R/W | `[3:0]` `sm_en`: enable of SM 3..0 |
| `0x01` | STATUS | R, W1C | FIFO flags (Section 9.2) |
| `0x10 + 2n` | SMn_CLKDIV | R/W | Section 9.3 |
| `0x11 + 2n` | SMn_PINCTRL | R/W | Section 9.4 |
| `0x18 + n` | SMn_EXECCTRL | R/W | Section 9.6 |

All registers reset to 0, except STATUS: it shows the FIFO flags and reads `0x0000F0F0`
after reset, because all FIFOs are empty. A REG_WRITE takes effect atomically when its
fourth data byte arrives (`src/host_ctrl.v:261-277`).

### 9.2 STATUS

Bit `n` of each field belongs to SM n (`src/host_ctrl.v:138-143`).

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
(`src/host_ctrl.v:266-269`). If a new overflow occurs in the same clock as the clear, the
flag stays set (`src/fifo.v:75-78`).

### 9.3 SMn_CLKDIV

| Bits | Field | Meaning |
|------|-------|---------|
| `[31:16]` | `clkdiv_int`  | Integer part of the tick period, in clocks |
| `[15:8]`  | `clkdiv_frac` | Fractional part, in 1/256 clock |
| `[7:0]`   | reserved      | Ignored |

Source: `src/core.v:159-160`. Behaviour: Section 3.1.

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

Source: `src/core.v:159-169`.

### 9.5 Changing configuration

Configuration fields are used directly by the SM, so a change takes effect on the next
clock, even while the SM runs. `start_addr` is used only while the SM is disabled (Section
3.6). To keep behaviour predictable, change CLKDIV and PINCTRL only while the SM is
disabled. Write EXECCTRL only while the SM is disabled; the effect of writing it while the
SM runs is undefined. The effect of IMEM_WRITE on running SMs is given in Section 3.2.

Typical bring-up sequence:

1. Reset the chip.
2. Load the program with IMEM_WRITE.
3. Write SMn_CLKDIV, SMn_PINCTRL and, if the program uses wrap, side-set or
   `release_on_disable`, SMn_EXECCTRL while the SM is disabled.
4. Set the SM's bit in CTRL.
5. Exchange data with TX_BYTES / TX_WORDS and RX_READ; poll STATUS for flow control.

Several SMs can be started in the same clock by setting their CTRL bits in one write; they
then run in lockstep if their clock dividers are equal.

### 9.6 SMn_EXECCTRL

Address `0x18 + n` (`src/host_ctrl.v:149-151`).

| Bits | Field | Meaning |
|------|-------|---------|
| `[5:0]`   | `wrap_bottom` | Address the SM continues from after `wrap_top` (Section 3.8) |
| `[11:6]`  | `wrap_top`    | Address of the last instruction of the wrapped loop |
| `[12]`    | `wrap_en`     | 1: wrap enabled; 0: ISA v1 behaviour |
| `[16:13]` | `side_base`   | Physical pin of side-set bit `s0` (Section 3.9) |
| `[18:17]` | `side_count`  | Side-set pins, 0..2; 3 is reserved and acts as 0 |
| `[19]`    | `side_pindir` | 1: side-set writes `pindirs`; 0: `pins` |
| `[20]`    | `side_opt`    | 1: the top side-set bit is a per-instruction enable |
| `[21]`    | `release_on_disable` | 1: a disabled SM drives no pin (Section 3.6) |
| `[31:22]` | reserved      | Writes are ignored, reads return 0 |

The reset value 0 gives ISA v1 behaviour: no wrap, no side-set, and a disabled SM keeps
driving its pins. Only bits `[21:0]` are stored (`src/host_ctrl.v:82`,
`src/host_ctrl.v:276`); a read returns them with the reserved bits as 0 (`src/host_ctrl.v:164`). Source: `src/core.v:170-177`.

---

## 10. Worked example: UART receiver

This section follows the UART receive program `UART_RX_PROG` (`test/common/protoemu.py`)
tick by tick. It receives 8N1 frames (one start bit, 8 data bits LSB first, one stop bit)
with 16 ticks per bit, and tolerates frames sent back to back with no idle time between
them.

### 10.1 Configuration

| Setting | Value | Reason |
|---------|-------|--------|
| CLKDIV | `clk / (16 x baud)` | 16 ticks per bit. For 115200 baud at 40 MHz: 21.7014, so `clkdiv_int = 21`, `clkdiv_frac = 180` (21.7031, error -0.008 %). |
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

### 10.4 Design notes

- **Back-to-back frames.** A frame lasts 10 bits. The program checks the stop bit at 9.375
  bits and is waiting for the next start bit at 9.5 bits, half a bit before the next frame
  can begin. Addresses 10-12 repeat addresses 0-2 instead of jumping back to 0, which saves
  the tick of a `jmp`. With wrap the copy is not needed (Section 10.5).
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

### 10.5 The same receiver with wrap

With wrap (Section 3.8) the copy at addresses 10-12 is not needed. The program is
addresses 0-9 of Section 10.2, 10 words instead of 13, with the configuration of
Section 10.1 and

| Setting | Value |
|---------|-------|
| EXECCTRL | `wrap_bottom = 0`, `wrap_top = 9`, `wrap_en = 1` |

After `push noblock` at address 9 the SM continues at address 0 with no tick in between, on
the same tick on which address 10 executes in Section 10.2. The timing and the clock
tolerance are therefore unchanged. The framing-error path (addresses 7-8) leaves through
`jmp 0` and never reaches the wrap point.

The test `test_uart_rx_v2` (`test/sm/test_sm_isa1.py`) receives back-to-back frames with
the transmitter 4.5 % and 3 % fast, exact, and 3 % and 3.5 % slow, and checks the
framing-error path.

---

## 11. Not in this chip: candidates for a next version

Program wrap (Section 3.8), side-set (Section 3.9), `release_on_disable` (Section 3.6) and
the shared cycle counter (Section 5.3) are the first ISA v2 changes. The RTL and the tools
implement them: the assembler's `.wrap_target`, `.wrap` and `.side_set` directives give the
EXECCTRL value and `in cnt` reads the counter ([assembler.md](assembler.md)), and the
instruction set simulator models all four ([iss.md](iss.md)).

The changes below are not in this chip: the RTL was frozen on 9 December (tag
`rtl-freeze`) and the RTL, the tools and all programs follow the rest of this document. They
are kept as candidates for a next version.

| Area | Behaviour in this chip | Candidate for a next version |
|------|------------------|--------------------|
| `IN pins` (Section 5.3) | Pins above 15 read as 0. | Pins wrap modulo 16 (the source is rotated by `in_base`), consistent with a relative `WAIT`. |
