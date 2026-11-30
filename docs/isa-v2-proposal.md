# ISA v2 proposal (draft)

Status: draft for discussion. Decision target ~4 Dec 2026, freeze ~15 Dec 2026.
Baseline: ISA v1 (`docs/isa.md`, tag `v1-isa`), 60 MHz, worst setup slack +0.33 ns.

## 1. Goal and scope

ISA v1 runs UART TX/RX, I2C and SPI, but the four programs fill imem (64/64 words),
clocked protocols spend whole instructions toggling the clock pin, and every loop pays
one tick for its closing `jmp`. v2 adds:

| Feature | Fixes | In scope |
|---|---|---|
| Side-set (with optional enable) | clock pin toggling costs instructions | yes |
| Wrap | closing `jmp` of the main loop | yes |
| Registered input path | timing headroom; `in pins` does not wrap | yes (prerequisite) |
| `release_on_disable`, comment fixes | review findings | yes |
| MOV | SPI init word | optional, only if slack remains |
| Y register | - | no (JMP condition field is full) |

Instruction width stays 16 bits. Opcodes, operands and PINCTRL are unchanged.

## 2. Compatibility

All new configuration lives in a new register, SMn_EXECCTRL, which resets to 0.
With EXECCTRL = 0 (`side_count = 0`, `wrap_en = 0`) a v1 program behaves as in v1,
with two documented exceptions caused by the input path change (section 6):

1. Input latency is 3 clocks instead of 2.
2. `in pins, n` wraps from pin 15 to pin 0 (v1 shifted in zeros).

The v1 regression suite (60 tests) must pass unchanged. Any test that asserts an exact
input-to-action cycle count is updated by exactly one clock, and the change is listed in
the PR.

## 3. SMn_EXECCTRL (address 0x18 + n)

| Bits | Field | Meaning |
|---|---|---|
| [5:0]   | `wrap_bottom` | PC after wrapping |
| [11:6]  | `wrap_top` | wrap happens after the instruction at this address |
| [12]    | `wrap_en` | 0: no wrap (v1) |
| [16:13] | `side_base` | first side-set pin |
| [18:17] | `side_count` | side-set pins, 0..2 (3: reserved) |
| [19]    | `side_pindir` | 0: side-set writes pin values, 1: writes pindirs |
| [20]    | `side_opt` | 1: top side-set bit is a per-instruction enable |
| [21]    | `release_on_disable` | 1: SM drives no pin while its CTRL enable is 0 |
| [31:22] | - | reserved, write 0 |

Written atomically by REG_WRITE like CLKDIV and PINCTRL, and only while the SM is
stopped.

## 4. Side-set

### 4.1 Encoding

The side-set bits are taken from the top of the delay field `[11:8]`. `s0` drives
`side_base`, `s1` drives `side_base + 1`, `en` is the enable bit.

| `side_count` | `side_opt` | [11] | [10] | [9] | [8] | Delay range |
|---|---|---|---|---|---|---|
| 0 | 0 | d3 | d2 | d1 | d0 | 0-15 (v1) |
| 1 | 0 | s0 | d2 | d1 | d0 | 0-7 |
| 2 | 0 | s1 | s0 | d1 | d0 | 0-3 |
| 1 | 1 | en | s0 | d1 | d0 | 0-3 |
| 2 | 1 | en | s1 | s0 | d0 | 0-1 |

`side_opt = 1` with `side_count = 0` is reserved (treated as no side-set).

### 4.2 Semantics

- **When.** Side-set is applied when the instruction is *issued*: on a tick where
  `en && delay_cnt == 0`, whether or not the instruction stalls. A stalled instruction
  re-applies the same value on every retry, which has no effect. Consequence:
  `wait 1 pin SCL side 0` releases SCL and then waits for it to go high.
- **Enable.** With `side_opt = 1`, an instruction with `en = 0` leaves the side-set pins
  unchanged. The assembler sets `en = 1` only when the instruction has a `side` suffix.
  Without `side_opt`, every instruction must carry a `side` suffix (assembler error
  otherwise).
- **Priority.** If the instruction itself writes a side-set pin (OUT/SET to pins or
  pindirs), side-set wins.
- **Ownership.** Side-set pins are added to the SM's pin mask, so the pin merge in
  `core.v` treats them like OUT/SET pins.

Timing note: the issue condition does not depend on `stall` (FIFO state, WAIT
condition), so the side-set path is shorter than an execute-time version would be.

## 5. Wrap

```
next_pc = jmp_taken                     ? jmp_addr
        : (wrap_en && pc == wrap_top)   ? wrap_bottom
        :                                 pc + 1
```

Wrap applies when the instruction at `wrap_top` executes and does not jump, including
a JMP whose condition fails. It costs no tick. The assembler takes `.wrap_target` /
`.wrap` directives and emits the EXECCTRL fields.

## 6. Registered input path

The current critical path is the IN path: `pins_in >> in_base`, then the ISR shifter.
v2 moves the first shifter into a register stage:

```
core:    pins_abs <= pins_in                          // shared, 16 flops
each SM: pins_rel <= rotate_right(pins_in, in_base)   // 16 flops per SM
IN pins, WAIT (relative) -> pins_rel
WAIT (absolute), JMP PIN -> pins_abs
```

Both copies are 3 clocks behind the package pins, so all input reads keep one common
latency. The rotate also makes `in pins` wrap, which removes the IN/WAIT inconsistency
noted in `docs/isa.md`. Cost: 80 flops.

Round-trip rule used by the programs below: a pin change issued by an instruction at
clock T reaches the package pin at T+1; an IN or WAIT sees package pins as they were 3
clocks earlier. So an instruction sees the effect of its own output change no earlier
than T+4 (plus external delays).

## 7. Small fixes

- `release_on_disable`: `pins_oe = (release_on_disable && !en) ? 0 : pindirs & mask`.
  State is kept, so re-enabling restores the pins.
- `set_count` comment in `sm.v` and `docs/isa.md`: field is 3 bits, the SET immediate
  is 5 bits, useful range 0-5.

## 8. Programs in v2

### 8.1 UART TX (8N1, 8 ticks/bit)
```
    set  pins, 1                  ; idle high first,
    set  pindirs, 1               ; then drive (no glitch)
.wrap_target
    pull block
    set  pins, 0       [6]        ; start bit
    set  x, 7
bitloop:
    out  pins, 1       [6]        ; data bit
    jmp  x--, bitloop
    set  pins, 1       [7]        ; stop bit (8 ticks + pull)
.wrap
```

### 8.2 UART RX (8N1, 16 ticks/bit, back-to-back frames)
```
.wrap_target
top:
    wait 0 pin 0                  ; start bit falling edge
    set  x, 6          [15]
    jmp  bitloop       [6]        ; to the middle of bit 0
bitloop:
    in   pins, 1
    jmp  x--, bitloop  [14]
    in   pins, 1       [13]       ; bit 7
    jmp  pin, good                ; stop bit high?
    wait 1 pin 0                  ; framing error: wait for idle
    jmp  top
good:
    push noblock
.wrap
```
Same timeline as `docs/isa.md` section 10. The wrap replaces the copied addresses 10-12.

### 8.3 I2C master (100 kHz: clkdiv 66.67, 9 ticks/bit)
SDA = `out_base` = `in_base`, SCL = SDA + 1 = `side_base`. Open drain: pin values stay 0,
pindirs drive (`side 1` pulls SCL low, `side 0` releases it).
```
.side_set 1 opt pindirs
.wrap_target
top:
    pull block                    ; SCL untouched while waiting
    out  x, 1                     ; op[31]
    jmp  !x, byte                 ; 0 -> BYTE
    out  x, 1                     ; op[30]
    jmp  !x, start                ; 10 -> START, 11 -> STOP
    out  pindirs, 1     [3]       ; STOP: pull SDA (SCL low)
    wait 1 pin 1   side 0 [3]     ; release SCL, wait until high
    out  pindirs, 1     [3]       ; release SDA -> STOP
    jmp  top
start:
    out  pindirs, 1     [3]       ; release SDA
    wait 1 pin 1   side 0 [3]     ; release SCL, wait until high
    out  pindirs, 1     [3]       ; pull SDA -> START
    jmp  top       side 1 [3]     ; pull SCL
byte:
    set  x, 8                     ; 9 bits (8 data + ACK)
bitloop:
    out  pindirs, 1  side 1 [2]   ; SCL low, SDA <- bit
    wait 1 pin 1     side 0       ; release SCL, clock stretching
    in   pins, 1            [1]   ; sample SDA
    jmp  x--, bitloop side 1 [1]  ; SCL low
    push block
.wrap
```
Host format change: BYTE uses one op bit, so data moves to `[30:22]`
(`i2c_write_v2(b) = ((~b & 0xFF) << 1) << 22`). START/STOP are unchanged.
Low phase 5 ticks (5.6 us), high phase 4 ticks (4.4 us) at clkdiv >= 5.

### 8.4 SPI master, mode 0 (5 ticks/bit, 12 MHz at clkdiv 1)
MOSI = `out_base`, MISO = `in_base`, SCK = `side_base`, CS = `side_base + 1`
(SET group = SCK, CS for the prologue). Side value bits: `[1]` CS, `[0]` SCK.
```
.side_set 2 opt
    set  pindirs, 0b11  side 0b10   ; CS=1, SCK=0, both outputs, same clock
    pull block
    out  pindirs, 1                 ; init word: MOSI output
top:
    pull block                      ; CS keeps its state while waiting
    set  x, 7           side 0b00   ; CS low (no change inside a frame)
bitloop:
    in   pins, 1        side 0b00   ; SCK fall; samples MISO of the ending bit
    out  pins, 1        side 0b00 [1] ; MOSI <- bit
    jmp  x--, bitloop   side 0b01 [1] ; SCK rise
    in   pins, 1        side 0b00   ; last sample, SCK fall
    push block
    out  x, 1                       ; last flag
    jmp  !x, top                    ; last = 0: CS stays low
    jmp  top            side 0b10   ; last = 1: CS high
```
Sampling: the IN that issues the SCK fall at clock T sees MISO as it was at T-3, before
the fall reaches the slave (T+1). So it reads the bit that is ending, at any clkdiv.
This requires a bit period of at least 4 clocks plus the slave's output delay; 5 clocks
leaves 16.7 ns at clkdiv 1. The first IN of a byte reads a dummy bit, which ends up in
ISR bit 8: the host masks the RX word with `0xFF`.

## 9. Summary

| Program | v1 words | v2 words | Per bit v1 | Per bit v2 |
|---|---|---|---|---|
| UART TX | 8 (+3 OE prologue) | 8 (OE included) | 2 instr / 8 ticks | same |
| UART RX | 13 | 10 | - | - |
| I2C | 26 | 19 | 6 instr / 10 ticks | 4 instr / 9 ticks |
| SPI | 17 | 13 | 5 instr / 6 ticks | 3 instr / 5 ticks |
| **Total** | **64** | **50** | | |

14 words remain free (target: JTAG). Estimated area: about +200 flops (EXECCTRL 88,
input path 80, side-set and wrap logic).

SPI speed is now limited by the 4-clock I/O round trip, not by the instruction count.

## 10. Plan and acceptance

Each step is a separate branch, measured with GDS before the next one:

| Step | Change | Accept if |
|---|---|---|
| 1 | Registered input path | 60 v1 tests pass (latency updates listed), slack improves |
| 2 | + wrap, EXECCTRL | UART TX/RX v2 pass existing UART tests |
| 3 | + side-set | I2C and SPI v2 pass existing tests at clkdiv 1, 8, 60 |
| 4 | Decision meeting | setup slack >= +0.2 ns at 60 MHz, slow corner |

Fallback order if step 3 misses the slack target:
1. Execute-time side-set. This costs I2C +3 words, because `wait ... side 0` would
   deadlock and needs a separate release instruction.
2. Instruction fetch register.
3. 50 MHz clock.

New tests: EXECCTRL readback; wrap (no extra tick, JMP not taken at `wrap_top`);
side-set on a stalled instruction; `side_opt` enable; side-set priority over OUT/SET;
3-clock input latency; `in pins` wrap at pin 15; `release_on_disable`.

## 11. Open questions

- UART RX back to 8 ticks/bit now that the wrap saves the closing tick?
- SPI duty cycle is 60/40 (3 ticks low, 2 high). Acceptable, or 6 ticks/bit at 50/50?
- MOV: worth it only to remove the SPI init word (1 word + 1 host word)?
