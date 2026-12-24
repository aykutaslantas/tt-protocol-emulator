# Protocol emulator for Tiny Tapeout: write-up

Aykut İsmet Aslantaş, Hayrunisa İçlek

> Marker to remove before submission: **[CI]** a count from the final CI run.

## Highlights

- **Four programmable state machines in 8x4 tiles of IHP sg13cmos5l.** A protocol is a
  program of 7 to 26 instructions, loaded over SPI. 24 programs cover 13 protocols, plus
  pulse measurement and a time-stamped bus sniffer.
- **Protocols added after the hardware was frozen.** On 9 December we stopped changing the
  RTL. SPI modes 1-3, I2C Fast-mode, PS/2, JTAG, SWD and CAN TX were all written after
  that, as programs only.
- **A random draw after the freeze.** A public random number picked three protocols the chip
  had never run, from a list we committed in advance: NEC infrared, I2S and S/PDIF. All
  three were written for the frozen chip within the 72-hour window, and sigrok's own
  decoders read every value back from the simulated pins.
- **Run against real devices.** On an FPGA, the unchanged RTL read five I2C sensors of a
  third-party board and ran I2C, SPI, UART TX and UART RX on four state machines at once.
- **Checked in layers.** An independent instruction-set simulator in lockstep with the RTL,
  device models that enforce each protocol's specification, unbounded formal proofs of
  five blocks, an equivalence check of the routed netlist, and mutation tests that show
  each check can fail.
- **Timing with margin at the slow corner.** 40 MHz with +7.32 ns setup slack at the slow
  corner; DRC, LVS and antenna clean.

---

## 1. What it is

A programmable I/O engine. Four small state machines (SMs) share one 64-word instruction
memory. Each SM drives and reads the chip's pins cycle by cycle, so the time of every edge
is set by the program. The host (the RP2350 on the Tiny Tapeout board, or any SPI master)
loads programs, configures the SMs and moves data through their FIFOs. A new protocol is a
new program; the silicon does not change.

| | |
|---|---|
| Process, area | IHP sg13cmos5l, 8x4 tiles, 41 134 standard cells, 3455 flip-flops, 50.6 % utilization |
| Clock | 40 MHz. Setup slack slow / typical / fast: +7.323 / +13.807 / +14.453 ns; hold +0.071 ns |
| Sign-off | DRC, LVS and antenna clean; LibreLane 3.1.0 |
| Power | 11.34 mW (typical corner, from the flow) |
| Programs | 24 in `tools/programs/`, 7 to 26 instructions each |
| Tests | [CI] tests in CI: assembler and ISS, RTL unit and core, lockstep, whole-chip system tests (also on the gate-level netlist) |

Documents: [ISA](isa.md), [ISS](iss.md), [assembler](assembler.md),
[host interface](host.md), [protocols and evidence](protocols.md), [formal](formal.md),
[FPGA](fpga.md), [flexibility trial](flexibility_trial.md).

---

## 2. Flexibility

The question that matters is whether the chip can learn protocols after fabrication. We
answer it in three ways.

**1. Protocols written after the freeze.** The RTL was frozen on 9 December (tag
`rtl-freeze`). Since then only programs, host code, tests and documentation changed. The
one change under `src/` translated the comments to English; a script checks that the code
is identical with the comments stripped, and the GDS results did not change. In that time
we added:

| Protocol | Program | Words | What the host does |
|---|---|---|---|
| SPI modes 1, 2, 3 | `spi_mode1/2/3` | 17 each | same host words as mode 0 |
| I2C Fast-mode (400 kHz) | `i2c_master_fast` | 26 | same as Standard-mode |
| PS/2 host, both directions | `ps2_host` | 23 | builds the frame and parity |
| JTAG master | `jtag` | 12 | TMS and TDI for 16 TCK cycles per word |
| SWD host | `swd` | 11 | builds the request and parity, checks the ACK |
| CAN 2.0A transmitter | `can_tx` | 7 | computes the CRC-15 and the stuff bits |
| Pulse measurement, time-stamped sniffer | `pulse_capture`, `uart_sniff` | 9, 11 | reads time stamps from `in cnt` |
| Side-set versions of SPI and I2C | `spi_master_v2`, `i2c_master_v2` | 13, 19 | same as the originals |

**2. A random draw.** We could have picked the protocols that fit. So on 21 December we
committed a list of ten protocols the chip had never run, the scope of each, and the pass
rules ([flexibility_trial.md](flexibility_trial.md)). Five and a half hours later, drand
round 6747446 picked three of them, and we had 72 hours.

| Protocol | Words | Merged after the draw | Result | What was hard |
|---|---|---|---|---|
| NEC infrared remote | 9 | 1 h 29 min | PASS | Nothing in the chip; a real-time frame is 2.7 million clocks, so the gate-level run uses a faster divider |
| I2S transmitter | 24 | 65 h 28 min | PASS | Three lines in step; a mutation showed the model did not check the sampling edge (section 6) |
| S/PDIF transmitter | 9 | 65 h 28 min | PASS | One register cannot do biphase-mark coding, so the host encodes every half-cell and must send a word every 7.8 us (section 5) |

Every protocol passed at the ISS, RTL core, whole-chip and gate level within the window,
and its whole-chip waveform was decoded by sigrok (`ir_nec`, `i2s`, `spdif`) with the
expected values and no warning.
Nothing under `src/` changed, and the assembler and the ISS needed no fix.

**3. Where the limits are.** Some protocols do not fit, and we say why with numbers
(section 5): USB low-speed RX needs an answer within a few bit times, which the SPI host
cannot give; 10BASE-T needs 2 clocks per half bit and more FIFO than we have.

---

## 3. Architecture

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

---

## 4. What we changed from PIO

The challenge names the RP2040 PIO as inspiration. We kept its core idea: small state
machines with shift registers and FIFOs, exact timing, and the host doing the heavy work.
We changed what does not fit a few tiles behind an SPI link.

| | RP2040 PIO | This design | Why |
|---|---|---|---|
| Instruction memory | 32 words per block, shared by 4 SMs | 64 words shared by 4 SMs | The required protocols (UART TX and RX, SPI, I2C) fit at once |
| Scratch registers | X, Y, and `mov` | `x` only | Area and timing. Programs count with `x` and take the rest from the host word |
| Autopush / autopull | yes | no | Explicit `push` / `pull`: fewer modes to verify. The 4-word FIFOs and the SPI poll rate are the real limit |
| Time stamps | no shared counter | 24-bit cycle counter, read with `in cnt`, the same for all SMs | Pulse widths, frequency, and a sniffer whose words from several SMs can be merged by time |
| Side-set | up to 5 bits | up to 2 pins, optional per instruction, also to pin directions; applied when the instruction issues, also while it stalls | `wait 1 pin SCL side 0` releases SCL and waits for it in one instruction |
| Stopping an SM | stops execution | optional `release_on_disable` frees the SM's pins | Stopping an SM in the middle of a transfer frees an open-drain bus |
| Writing programs while running | through the system bus | a defined rule: a running SM keeps a copy of its current word; other writes take effect at once | Loading a program for one SM while the others keep running. Covered by the lockstep test |
| Host | system bus and DMA | SPI from the RP2350 | The Tiny Tapeout board. It limits streaming protocols (section 5) |

---

## 5. Protocols

Evidence tiers ([protocols.md](protocols.md)): **1** = program, ISS test against a device
model, RTL core test against the same model, lockstep, whole-chip system test also at gate
level. **X** = shown infeasible.

| Protocol | Words | Tier | Notes |
|---|---|---|---|
| UART 8N1, TX and RX | 10-13 | 1 | −4.5 / +3.5 % baud error tolerated; back-to-back frames |
| SPI master, modes 0-3 | 13-17 | 1 | 6.67 MHz (8 MHz with side-set). Tolerated slave output delay: 25 ns at CLKDIV 1, 125 ns at 2, 875 ns at 8 |
| I2C master, 100 and 400 kHz | 19-26 | 1 | Clock stretching, repeated START, NACK; every interval of UM10204 Table 10 checked |
| 1-Wire | 25 | 1 | Worst-case device timing |
| WS2812 | 14 | 1 | 45 clocks per bit, exact at the pad |
| HDMI-CEC | 20 | 1 | Arbitration, ACK, broadcast |
| PS/2 host | 23 | 1 | Device-clocked receive; send with inhibit, request-to-send and ACK |
| JTAG master | 12 | 1 | 6.67 MHz TCK; IDCODE, IR/DR scans, two TAPs in a chain |
| SWD host | 11 | 1 | Line reset, JTAG-to-SWD, DP and AP reads and writes |
| CAN 2.0A, transmit | 7 | 1 | 500 kbit/s; host-encoded (CRC-15, bit stuffing); no arbitration or ACK sampling |
| Pulse and frequency measurement | 9 | 1 | Widths exact to 25 ns |
| Time-stamped sniffer | 11 | 1 | Two UART lines merged by time |
| NEC infrared remote | 9 | 1 | 38 kHz carrier, 1/3 duty; frames and repeat codes; any pulse-distance IR protocol with other host words |
| I2S transmitter | 24 | 1 | 48 kHz, 16-bit stereo; LRCLK one BCLK before the MSB; no gap between frames |
| S/PDIF transmitter | 9 | 1 | 32 kHz exactly; the host does the biphase-mark coding, preambles and parity |

**Out of reach, with the reason:**
- **USB low speed, receive and enumeration.** A device must answer a host packet within a
  few bit times; through the SPI host that is impossible.
- **USB low speed, transmit.** 26.67 clocks per bit fits, but bit stuffing needs a run
  counter next to the bit counter and an SM has one register. The host would have to
  encode NRZI and stuffing; not built.
- **10BASE-T.** 2 clocks per half bit, and the shortest frame needs more FIFO and host
  bandwidth than we have.

**Other limits.** 64 words shared by all SMs. Inputs are seen 2 clocks late and outputs
change 1 clock late, so fast round trips need a slower clock or a fast target (SPI at
CLKDIV 1 needs a slave that answers within 25 ns). Every FIFO step costs a STATUS read over
SPI, which limits continuous streams. S/PDIF shows the edge: the chip shifts out 4.096
million half-cells per second, so the host must deliver a 32-bit word every 7.8 us. In
simulation the host writes by the clock and keeps up; the MicroPython library on the RP2350
cannot, it would need its SPI fed by DMA.

---

## 6. Verification

Most of our time went here. Each layer checks something the others cannot.

**1. Specification first.** `isa.md` defines every instruction, corner case and latency.
Reviewing the text found bugs before RTL existed (the rule for writing a program while
SMs run came from such a review).

**2. An independent ISS.** `tools/iss.py` was written from the specification, not from
the RTL, by the team member who did not write the RTL; the specification was the only
link between the two. It models the input synchronizer and the output register.

**3. Device models that enforce the specification.** Each protocol is tested against a
model of the other side that checks the protocol's rules, not only that data arrived:
every I2C interval in UM10204 Table 10, SPI edge rules per mode, WS2812 timing windows,
PS/2 inhibit time and when DATA may change, JTAG setup and hold, CAN stuffing, CRC and bit
boundaries. The same model file is used at the ISS, RTL core and whole-chip levels.

**4. Lockstep.** The RTL and four ISS instances run together and are compared every clock:
tick and stall decisions, pc, `x`, both shift registers, pins and directions, FIFO levels
and flags. Stimulus: random programs (10 % fully random words, reserved encodings
included), random configuration, SMs reconfigured and memory rewritten while running,
host traffic that fills and overflows the FIFOs. A coverage check fails the test if
required cases never happened (side-set during a stall, `release_on_disable`, wrap,
overflow and others).

**5. Whole chip and gate level.** System tests go through the SPI host interface at the
Tiny Tapeout pins, as the RP2350 will. The same tests run on the gate-level netlist:
all 34 pass.

**6. Formal proofs** ([formal.md](formal.md)). SymbiYosys, unbounded, on the RTL as it is.
Each wrapper writes its expected values independently of the RTL.

| Block | Property | Result |
|---|---|---|
| FIFO | equals a reference queue | proven (PDR, 2.2 s) |
| SPI target | every byte at the pads is delivered, under the host timing rules | proven (1.4 s) |
| SPI target + host controller | `TX_BYTES` and `TX_WORDS` decode | proven (67 s) |
| SM side-set | side-set rules | proven (k-induction) |
| SM instructions | next state equals the ISA model | proven (~3 min), 12 covers reached |

**7. Netlist equivalence.** Yosys `eqy` compares the RTL with the routed netlist: 551 of
553 partitions proven. The first run failed in 430 partitions because synthesis had
recoded the host FSM to one-hot; adding the same FSM pass to the reference fixed that. The
last two (one bit each of the MISO read path) need the one-hot invariant; we report them
as open.

**8. An independent decoder.** Our device models and our programs come from the same
people, so a shared misreading of a protocol would pass both. sigrok's protocol decoders
were written by others from the same specifications. They decoded the logic-analyser
captures of the FPGA run (section 7), and the whole-chip waveforms of the three trial
protocols, with the expected values in each case ([logs](trial/)).

**9. Mutation tests.** For almost every change we broke the design or a program on purpose
and checked that a test failed.

| Mutation | Caught by |
|---|---|
| uio inputs rotated by one bit | every system test that reads a uio input |
| cycle counter off by one | lockstep, at the exact clock |
| I2C Fast-mode split back to 5/5 ticks | the I2C timing checker |
| PS/2 inhibit shortened from 128 to 78 µs | the PS/2 device model |
| JTAG output width reduced | the setup checker |
| FIFO push without the full check | formal: `full` differs from the reference |
| SPI target bit counter end changed | formal |
| side-set and instruction semantics (5 mutations) | formal |
| NEC: carrier low time and space loop lengthened by one tick | the NEC model (carrier period, space length) |
| I2S: LRCLK moved to the BCLK rising edge; BCLK high time shortened | the I2S model (after the fix below) |
| S/PDIF: 31 half-cells per word; 3-tick half-cells | the S/PDIF model (cell grid, coding) |

**What failures taught us.**
- A PS/2 mutation (sampling DATA on the wrong clock edge) first passed: the model changed
  DATA in the middle of the clock phase, where both edges read the same value. The model
  now plays the worst legal timing.
- The JTAG core test once disagreed with the ISS. We blamed the ISS harness; the real cause
  was that the core testbench had no input synchronizer. The review by the other team
  member found it.
- In review, a sweep of 10 240 CAN frames showed the line model rejecting 165 valid ones
  (a stuff bit right after the CRC). The program was right; the model was fixed and the
  case added to the tests.
- An I2S program mutation first passed: it moved the LRCLK change onto the BCLK rising
  edge, where a receiver samples it, and the line model only checked changes while BCLK
  was high. The model now reports any change at the sampling edge.
- The S/PDIF test that should have shown 32 kHz computed the rate from a constant, so it
  would have passed with a wrong divider. It now measures the time between the first and
  the last edge on the pin.

**What remains open.** The ISS and the RTL come from one specification; a misunderstanding
in both would pass lockstep. The device models (written from protocol specifications), the
independent decoders and the FPGA run against real devices cover that side. Two eqy
partitions are open.

---

## 7. Real devices

We ran the unchanged RTL on a Zybo Z7-20 ([fpga.md](fpga.md)). The board's ARM core is the
SPI host; a PC sends it frames over USB. 40 MHz clock, setup slack +11.5 ns in Vivado.

| Test | Result |
|---|---|
| UART loopback, two SMs | 52 bytes, no error; measured 115 211 baud for a setting of 115 201 |
| I2C, ST X-NUCLEO-IKS01A2 | all five sensors found, every WHO_AM_I correct; accelerometer reads 1.0 g, temperature 22 °C |
| Four SMs at once | I2C (sensor), SPI, UART TX and UART RX from one 52-word image; the logic analyzer shows I2C traffic during 12 of 13 UART bursts |

The captures were decoded by PulseView (sigrok), which shares no code with this project.

![The setup: Zybo Z7-20 (right), ST X-NUCLEO-IKS01A2 sensor board and breadboard with the loopback wires (left), logic analyzer (front)](fpga/zybo_setup.jpg)

![Four state machines at once, from the logic analyzer capture: SM2 sends "4 SM" over UART to SM3 while SM0 reads the LSM6DSL over I2C; SM1's SPI transfer follows](fpga/concurrent_uart_i2c_spi.png)

In the second figure one I2C read is spread over 18 ms: between bytes, SM0 holds SCL low
while it waits for the next word from the host. That is legal I2C (the clock may be held
low) and shows where the limit is: the SPI host link, not the state machines.

**Found on the bench, not in simulation:**
1. A UART receiver started together with its transmitter took the line's post-reset low
   level for a start bit. Start the transmitter first (now in `host.md`).
2. Three sensors had their power jumpers open; an unpowered device clamps the bus.
3. One sensor (LPS22HB) returns impossible pressure and temperature values while the bus
   carries them correctly: a faulty part.
4. The 16 ms default latency of the USB-serial chip made the host link five times slower.

---

## 8. Timing and the decisions behind it

| Corner | Setup slack at 40 MHz | fmax reported by the flow |
|---|---|---|
| slow | +7.323 ns | 56.57 MHz |
| typical | +13.807 ns | 89.34 MHz |
| fast | +14.453 ns | 135.42 MHz |

Hold: +0.071 ns at the fast corner (LibreLane 3.1.0; with 3.1.0rc1 the same netlist gave
+7.354 ns slow, so tool versions move these numbers by tens of picoseconds). We claim 40 MHz, not the fmax: in this routing-limited
design small netlist changes moved slack by several nanoseconds. 40 MHz is also the
RP2350's 120 MHz divided by 3.

**Tried and reverted (each measured):**

| Change | Effect |
|---|---|
| Registered input path | −6.5 ns, 620 violations |
| 32-bit `EXECCTRL` storage | −4.4 ns, routing congestion |
| Placement density 55 % | −7.9 ns |
| Shared shifter | more congestion |
| 60 MHz on the same flow | fails timing |

On 9 December, with +7 ns of slack, we froze the RTL instead of adding features.
Verification and software were the real bottleneck.

---

## 9. How we used AI, and how we checked it

We used an AI assistant (Claude) for specification drafts, RTL changes, programs, device
models, tests and flow analysis. Our rules: every change ran on our machines or in CI
before merge; every timing claim was measured before we wrote it down; every test was
mutated to show it could fail. It was wrong often, in ways worth recording:

| The assistant said | The measurement showed |
|---|---|
| The critical path is the input shifter; register it | −6.5 ns. The real path was PC → memory → decode → stall |
| Synthesis removes 13 unused `EXECCTRL` bits | 128 flops kept by the read-back mux; −4.4 ns |
| I2C at 400 kHz needs only CLKDIV 10 | t_LOW 1.25 µs < 1.3 µs; a new program was needed |
| The PS/2 system test hangs because SPI writes are slow | The device sent its frame before the SM was enabled |
| The JTAG mismatch is in the ISS harness | The core testbench lacked the input synchronizer (found by a team member) |
| The faulty sensor's values are shifted by a byte | A register dump showed the bytes were right and the values wrong |
| The four SMs overlap on the analyzer | The first capture showed no overlap; the cause was USB-serial latency |
| A mutation run passed | The text substitution had not matched, so the mutation never ran. Every mutation is now confirmed to apply |

---

## 10. Try it

With the MicroPython library in `host/` on the RP2350, or on a PC through any SPI bridge:

```python
from protoemu_host import ProtoEmu
from protoemu_protocols import UartTx, UartRx
import uart_tx, uart_rx           # python tools/asm.py -f module ... (see assembler.md)

emu = ProtoEmu(spi)               # spi: an object with xfer(bytes) -> bytes
emu.load(uart_tx); emu.load(uart_rx)
tx = UartTx(emu, 0, uart_tx, pin=0, baud=115200)
rx = UartRx(emu, 1, uart_rx, pin=1, baud=115200)
emu.start(0); emu.start(1)        # transmitter first: it sets the idle level
tx.write(b"hi"); print(rx.read(2))
```

Pinout and register map: [info.md](info.md). Without hardware: `make -C test` runs the
whole chip in simulation; `python -m pytest tools/tests` runs the ISS tests in about two minutes.

---

## 11. Team

Aykut İsmet Aslantaş: ISA and RTL, timing closure, formal proofs and netlist equivalence,
FPGA prototype. Hayrunisa İçlek: assembler, ISS, most protocol programs, RTL-vs-ISS
lockstep test. Both wrote tests and reviewed each other's pull requests.
