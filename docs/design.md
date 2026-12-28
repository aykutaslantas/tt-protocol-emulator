# Design notes

The structure of the chip, what differs from the RP2040's PIO and why, and the physical design
experiments. The short version is in the [write-up](writeup.md); the exact behaviour of every
instruction is in [isa.md](isa.md).

## Architecture

```
            RP2350 (TT board)
                 │ SPI mode 0 (CS, SCK, MOSI, MISO)
        ┌────────▼─────────┐
        │ spi_slave +      │  IMEM_WRITE, REG_WRITE/READ,
        │ host_ctrl        │  TX_BYTES/WORDS, RX_READ
        └──┬─────────┬─────┘
           │ imem    │ config, FIFOs
   ┌───────▼───┐  ┌──▼────────────────────────────────┐
   │ 64 x 16   │  │ SM0  SM1  SM2  SM3                │
   │ shared    ├──► each: pc, x, OSR, ISR, CLKDIV,    │
   │ imem      │  │ TX FIFO 4x32, RX FIFO 4x32        │
   └───────────┘  └──┬───────────────────────┬────────┘
       24-bit cycle  │ pins out / pindirs    │ pins in
       counter ──────┘ (merged, registered)  │ (2-flop sync)
                         uo_out, uio      ui_in, uio
```

**State machine.** A program counter, one 32-bit scratch register `x`, an output shift
register fed from the TX FIFO, an input shift register that goes to the RX FIFO, and a
fractional clock divider (16.8). One instruction per tick, plus up to 15 delay ticks.

**ISA (16-bit).**

| Instruction | What it does |
|---|---|
| `jmp [cond,] target` | always, `x--`, `!x`, `pin` |
| `wait 0/1 pin n` | stall until an input pin has a level |
| `in src, n` | shift n bits into the ISR from pins, `x`, zeros or the cycle counter (`cnt`) |
| `out dest, n` | shift n bits out of the OSR to pins, `x` or pin directions |
| `push` / `pull` | to the RX FIFO / from the TX FIFO, blocking or not |
| `set dest, value` | pins, `x` or pin directions, 5-bit value |
| `[delay]`, `side value` | delay ticks; side-set of up to 2 pins in the same field |

Wrap (`EXECCTRL`) closes a loop with no `jmp` and no tick.

**Pins.** Every input has a 2-flop synchronizer; its 2-clock latency is part of the ISA
and modelled in the ISS. Outputs are registered, so they do not glitch. When several SMs
drive one pin, the highest-numbered SM that writes it wins. Open-drain buses (I2C, 1-Wire,
CEC, PS/2) drive 0 and switch the direction.

**Host interface.** SPI mode 0 with five commands. 32-bit register writes are atomic;
STATUS clears with write-1-to-clear. A MicroPython library (`host/`) wraps it and is
tested against the whole simulated chip.

## What we changed from PIO

The challenge names the RP2040 PIO as inspiration. We kept its core idea: small state
machines with shift registers and FIFOs, exact timing, and the host doing the heavy work.
We changed what does not fit a few tiles behind an SPI link.

| | RP2040 PIO | This design | Why |
|---|---|---|---|
| Instruction memory | 32 words per block, shared by 4 SMs | 64 words shared by 4 SMs | The required protocols (UART TX and RX, SPI, I2C) fit at once |
| Scratch registers | X, Y, and `mov` | `x` only | Area and timing. Programs count with `x` and take the rest from the host word |
| Autopush / autopull | yes | no | Explicit `push` / `pull`: fewer modes to verify. The 4-word FIFOs and the SPI poll rate are the real limit |
| Time stamps | no counter a program can read | 24-bit cycle counter, read with `in cnt`, the same for all SMs | Pulse widths, frequency, and a sniffer whose words from several SMs can be merged by time |
| Side-set | up to 5 bits | up to 2 pins, with the same options: optional per instruction, to pins or pin directions, applied also while the instruction stalls | Area. A subset of the PIO's. `wait 1 pin SCL side 0` releases SCL and waits for it in one instruction |
| Stopping an SM | stops execution | optional `release_on_disable` frees the SM's pins | Stopping an SM in the middle of a transfer frees an open-drain bus |
| Writing programs while running | through the system bus | a defined rule: a running SM keeps a copy of its current word; other writes take effect at once | Loading a program for one SM while the others keep running. Covered by the lockstep test |
| Host | system bus and DMA | SPI from the RP2350 | The Tiny Tapeout board. It limits streaming protocols ([protocols.md](protocols.md)) |

## Timing experiments

| Corner | Setup slack at 40 MHz | fmax reported by the flow |
|---|---|---|
| slow | +7.323 ns | 56.57 MHz |
| typical | +13.807 ns | 89.34 MHz |
| fast | +14.453 ns | 135.42 MHz |

Hold: +0.071 ns at the fast corner, with LibreLane 3.1.0. With 3.1.0rc1 the same netlist gave
+7.354 ns at the slow corner, so tool versions move these numbers by tens of picoseconds. The
layout has 41 134 standard cells and 3455 flip-flops at 50.6 % utilization, and the flow reports
11.34 mW at the typical corner. 40 MHz is the RP2350's 120 MHz divided by 3.

**What is not clean.** Some nets are longer or drive more than the cell library's limits allow. The
flow reports them and does not fail on them:

| Limit | Beyond it, slow corner | Worst value |
|---|---|---|
| Slew (rise or fall time) | 205 pins on 49 nets | 5.46 ns, limit 2.51 ns |
| Load capacitance | 72 outputs (80 at the fast corner) | 0.48 pF, limit 0.30 pF |
| Fanout | 17 outputs | 13 inputs, limit 8 |

No clock net is among them. The timing analysis includes these slow edges, and the slack above is
with them. But beyond its limits the library's delay model is less certain, and the slowest edge is on
the critical path: one gate there takes 4.3 ns. That is one more reason to claim 40 MHz and
keep the 7 ns. We found this after the RTL freeze and left it. The reports are in
[`evidence/`](../evidence).

**Tried and reverted.** These runs were made at 60 MHz, our target until 6 December. Setup slack at
the slow corner:

| Change | Before | After |
|---|---|---|
| Registered input path | +0.33 ns | −6.49 ns, 620 violations |
| 32-bit `EXECCTRL` storage | +0.68 ns | −4.37 ns, 47 violations |
| Placement density 55 % instead of 60 % | −4.07 ns | −7.89 ns, 29 violations |
| One rotator shared by OUT and IN | placement overflow 12.8 % | 15.1 % |

The −4.07 ns in the third row is the reason for 40 MHz: a newer version of the flow no longer
closed 60 MHz, with or without the changes above.

## Tolerances

| Protocol | Measured in simulation |
|---|---|
| UART receive | works with bits from 4.5 % too short to 3.5 % too long, also with back-to-back frames |
| SPI | the slave may change its output up to 25 ns after the clock edge at CLKDIV 1, 125 ns at 2, 875 ns at 8 |
| WS2812 | 45 clocks per bit, exact at the pad |
