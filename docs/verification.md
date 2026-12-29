# Verification

How the design is checked, layer by layer, and what each layer found. The short version is in
the [write-up](writeup.md).

CI runs 879 tests: 704 for the assembler, the instruction-set simulator, the programs and the host
library, 134 on the RTL of the blocks and the core (including lockstep), and 41 on the whole chip.

## Layers

**1. A written specification.** `isa.md` defines every instruction, corner case and latency. The
order is worth stating: for the first instruction set the RTL came first (28 November), and the
team member who had not written it wrote the specification from it the next day, with a source line
for each rule. The author of the RTL had designed that instruction set together with it. The
additions of version 2 were designed by both of us, and for wrap and side-set a draft came before
the RTL (30 November, pull request 9).
Reviewing the text found a gap: what happens when a program is written while a state machine (SM)
runs.

**2. An instruction-set simulator (ISS).** `tools/iss.py` was written from the specification by the
same team member, not by the author of the RTL. For side-set and the cycle counter, it was extended
after its author had seen the RTL change. It models the input synchronizer and the output
register. It is a second implementation, but not an independent reading of the protocols or of the
intent: see "What remains open".

**3. Device models that enforce the specification.** Each protocol is tested against a
model of the other side that checks the protocol's rules, not only that data arrived:
eight minimum times of UM10204 Table 10 for I2C (not the data hold and data valid times), SPI edge rules per mode, WS2812 timing windows,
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
Tiny Tapeout pins, as the RP2350 will. The same tests run on the gate-level netlist.
In the [GDS run of 28 December](https://github.com/aykutaslantas/tt-protocol-emulator/actions/runs/52233625261)
(commit `8f71a76`) all 41 passed, among them the nine protocols of the flexibility trial.

**6. Formal proofs** ([formal.md](formal.md)). SymbiYosys, unbounded, on the RTL as it is.
Each wrapper writes its expected values independently of the RTL.

| Block | Property | Result |
|---|---|---|
| FIFO | equals a reference queue | proven (PDR, 2.2 s) |
| SPI target | every byte at the pads is delivered, under the host timing rules | proven (1.4 s) |
| SPI target + host controller | `TX_BYTES` and `TX_WORDS` decode | proven (67 s) |
| the other host commands, the MISO path | | not proven; covered by the tests |
| SM side-set | side-set rules | proven (k-induction) |
| SM instructions | next state equals the ISA model | proven (~3 min), 12 covers reached |

**7. Netlist equivalence.** Yosys `eqy` compares the RTL with the routed netlist: 551 of
553 partitions proven, on an earlier layout of the same RTL and not on the final one. The first run failed in 430 partitions because synthesis had
recoded the host FSM to one-hot; adding the same FSM pass to the reference fixed that. The
last two (one bit each of the MISO read path) need the one-hot invariant; we report them
as open.

**8. An independent decoder.** Our device models and our programs come from the same
people, so a shared misreading of a protocol would pass both. sigrok's protocol decoders
were written by others from the same specifications. They decoded the logic-analyser
captures of the FPGA run ([fpga.md](fpga.md)) and the whole-chip waveforms of the nine
protocols of the flexibility trial, with the expected values in each case ([logs](trial/)).
For RC-6 the evidence is weaker: that decoder needs the envelope of the infrared carrier, and
our own model makes it.

## Mutation tests

For almost every change we broke the design or a program on purpose and checked that a test
failed. A selection:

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
| MDIO: clock high for 3 ticks shortened to 1 | the PHY model (clock high time) |
| LIN: 7 ticks per bit in the header; receiver samples one bit early | the bus model (break length); the host (wrong echo) |
| NES: latch pulse, clock low time and clock count shortened | the controller model |
| TDM: clock high time, clock polarity, bit counter | the TDM model |

## What failures taught us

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
- The real-time test of the EM4100 tag, 131 ms of signal, pushed the whole-chip job over its time
  limit on slower CI machines after it had passed once. In the same run the lockstep test failed
  because its random programs had missed one required situation; RTL and simulator did not differ.
  The limit is higher now, and the lockstep test adds runs until the situation occurs.

## What remains open

- The specification of the first instruction set was written from the RTL, and the ISS from the
  specification. A misunderstanding in all three would pass lockstep. The device models, written
  from protocol specifications, the sigrok decoders and the FPGA run against real devices cover
  that side.
- Two eqy partitions are open, both in the MISO read path, which no formal proof covers either.
  Every register read and every received word in the gate-level tests uses it.
- The host library has not run on the RP2350.
- 205 pins of the layout exceed the library's slew limit at the slow corner
  ([design.md](design.md#timing-experiments)).

## Where the AI assistant was wrong

We used an AI assistant (Claude) throughout. Our rules: every change ran on our machines or in CI
before the merge, every timing claim was measured before we wrote it down, and we broke
the design or a program on purpose to see that the tests can fail. Cases worth recording:

| The assistant said | The measurement showed |
|---|---|
| The critical path is the input shifter; register it | Slack +0.33 → −6.49 ns at 60 MHz. The real path was PC → memory → decode → stall |
| Synthesis removes the 19 unused bits of each `EXECCTRL` | The read-back mux kept all 128 flops instead of 52; slack +0.68 → −4.37 ns at 60 MHz |
| I2C at 400 kHz needs only CLKDIV 10 | t_LOW 1.25 µs < 1.3 µs; a new program was needed |
| The PS/2 system test hangs because SPI writes are slow | The device sent its frame before the SM was enabled |
| The JTAG mismatch is in the ISS harness | The core testbench lacked the input synchronizer (found by a team member) |
| The faulty sensor's values are shifted by a byte | A register dump showed the bytes were right and the values wrong |
| The four SMs overlap on the analyzer | The first capture showed no overlap; the cause was USB-serial latency |
| A mutation run passed | The text substitution had not matched, so the mutation never ran. Every mutation is now confirmed to apply |
