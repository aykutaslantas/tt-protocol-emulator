# Protocol emulator: write-up

Aykut İsmet Aslantaş, Hayrunisa İçlek

## In short

This chip runs serial protocols as small programs. Four state machines share a 64-word
instruction memory and set the time of every edge on the pins; a host loads the programs over
SPI. The whole design is 1 377 lines of Verilog.

What we want to show is that a design this small stays flexible after the hardware is finished.
So we froze the RTL, committed lists of protocols the chip had never run, and let a public
random number choose. It chose nine, in two rounds. All nine run on the frozen chip in
simulation, and in the second round four of the six needed no new program.

| | |
|---|---|
| Protocols | 19, with 26 programs of 7 to 26 instructions |
| Drawn by lot after the freeze | 9 of 9 run; the last six within 20 hours of the draw |
| Tests | 879 in CI, all passing; sigrok's decoders read all nine drawn protocols |
| Hardware | the same RTL on an FPGA found five I2C sensors, measured with one of them, and ran four programs on its four state machines |
| Layout | 8x4 tiles of IHP sg13cmos5l, 40 MHz with +7.32 ns setup slack at the slow corner; DRC, LVS and antenna clean |

## 1. Flexibility

**After the freeze.** We stopped changing the RTL on 9 December (tag `rtl-freeze`). Since then
only the comments under `src/` changed, translated to English; a script confirmed that the code is
otherwise identical. SPI modes 1 to 3, I2C at 400 kHz, PS/2, JTAG, SWD and CAN transmit were all
written after that day.

**By lot.** Protocols we choose ourselves prove little, because we would choose the ones that
fit. For each round we committed the candidates, the scope of each and the pass rules, and then
waited for a round of the drand random beacon to be published.

<p>
<picture>
  <source media="(prefers-color-scheme: dark)" srcset="img/weave-dark.svg">
  <img src="img/weave-light.svg" width="100%" alt="The nine drawn protocols as bands, filled where the pin is high. NEC and RC-6 remotes share one program of 9 instructions, S/PDIF audio and an RFID tag share another. LIN reuses the CAN program and the Ethernet PHY interface the SWD program. New programs: NES controller 11 instructions, TDM audio 9, I2S audio 24.">
</picture>
</p>

A band is filled where the pin is high, and bands of one colour come from one program. For the two
remotes it shows the bursts, not the carrier inside them.

Four of the nine needed no new instruction, and that is the result we did not plan. `swd`,
written for ARM debugging, turned out to be a program that drives or releases a line for a given number of clocks, and that is also what an
Ethernet PHY's management bus needs. `can_tx` sends any sequence of bits, so it can send LIN's
break, which a UART transmitter cannot. The programs describe shapes on a wire; the host gives
the shapes a meaning.

Each drawn protocol has to pass a test on the instruction-set simulator, one on the RTL of the
core and one on the whole chip through its SPI pins, and sigrok has to decode the recorded
waveform with the right values and no warning. The last step is the whole-chip test on the
gate-level netlist of the layout. All nine pass every step. For RC-6 the sigrok evidence is weaker:
that decoder needs the envelope of the infrared carrier, and our own model makes it.

What this does not show: we wrote the lists, and left out protocols we already knew to be out of
reach (section 5). For several of the nine the host computes every bit of a frame, and what the
chip contributes is the timing. Rules, results, where we departed from our own rules, and what
each protocol leaves out: [round 1](flexibility_trial.md), [round 2](flexibility_trial_2.md).

## 2. The chip

<p>
<picture>
  <source media="(prefers-color-scheme: dark)" srcset="img/chip-dark.svg">
  <img src="img/chip-light.svg" width="100%" alt="UART transmit, UART receive, SPI master and I2C master fill 63 of the 64 words of instruction memory. Each runs on its own state machine, and their pins are active at the same time.">
</picture>
</p>

On the left is the instruction memory with real machine code, on the right the pins, recorded
from the simulation of the layout's netlist. UART in both directions, SPI and I2C, the protocols
the competition requires, fit together and run at the same time.

A state machine has a program counter, one 32-bit scratch register, two shift registers, a
fractional clock divider and a 4-word FIFO in each direction. It executes one 16-bit instruction
per tick: move bits between a shift register and the pins, set pins, wait for an input, jump,
exchange a word with a FIFO. Any instruction can add delay ticks or change up to two extra pins
in the same tick. Inputs pass a 2-flop synchronizer, and its latency is part of the instruction
set's definition ([isa.md](isa.md)), so a program's timing can be worked out on paper.

The idea comes from the PIO of the RP2040, which the competition names as inspiration. The main
differences follow from the small area and the SPI link:

| | RP2040 PIO | This chip | Why |
|---|---|---|---|
| Instruction memory | 32 words for 4 state machines | 64 words | The required protocols fit at once |
| Scratch registers | two, and `mov` | one | Area. Programs count with it and take everything else from the host |
| Time | no counter a program can read | one 24-bit cycle counter, read by every state machine | Measure pulses, and put several lines on one time axis |
| Stopping a program | stops execution | can also release its pins | A stopped transfer does not block an open-drain bus |

Side-set goes the other way: ours reaches two pins, the PIO's up to five.
[design.md](design.md) has the full comparison.

The counter is what we would point to as new compared with the PIO. A program can put the time
into its data word, and because all four state machines read the same counter, the words of
different lines sort into one list:

<p>
<picture>
  <source media="(prefers-color-scheme: dark)" srcset="img/sniff-dark.svg">
  <img src="img/sniff-light.svg" width="100%" alt="Two state machines record the two directions of a UART link. Their time stamps come from one counter, so eight bytes from two lines sort into one list, also when two start bits are only 750 ns apart.">
</picture>
</p>

Two state machines run the same 11-instruction program on the two directions of a UART link. The
bytes on line B started at any moment, and the host needs no logic of its own to put them in
order. The waveforms and the time stamps come from the simulation of the layout's netlist.

## 3. Verification

Most of our time went here. Each layer catches something the others cannot; the details are in
[verification.md](verification.md).

- **A second implementation.** One of us wrote the RTL. The other wrote the specification of the
  first instruction set from that RTL, and then the instruction-set simulator from the
  specification. A lockstep test runs both on random programs and compares their state on every
  clock. It finds slips in either one, not a misunderstanding they share.
- **Device models with rules.** The other side of each protocol is a model that checks the
  protocol's timing, not only that data arrived. For I2C, those are eight minimum times from the
  timing table of the standard, for example how long the clock stays low.
- **Proofs.** The FIFO, the path of a byte from the SPI pins, the commands that fill the transmit
  FIFOs, side-set and the instruction semantics are proved with SymbiYosys for any number of
  clocks. Register access, program loading and the read path are covered by tests only. An
  equivalence check of the RTL against the routed netlist proves 551 of 553 partitions; the other
  two are open. It ran on an earlier layout of the same RTL, not on the final one.
- **Tests that are tested.** For almost every change we broke the design, a program or its data
  on purpose and checked that a test fails.
- **Someone else's opinion.** Our models and our programs come from the same two people, so a
  shared misreading would pass. sigrok's decoders were written by others.

The checks paid off most when they caught our own tests. One mutation moved the I2S word select
onto the clock edge where a receiver samples it, and our model did not notice; it does now. A test that
claimed to measure the S/PDIF rate computed it from a constant. In a review, a sweep of 10 240
CAN frames showed that our model rejected 165 valid ones. Each time the chip was right and the
test was not.

## 4. Real devices

The unchanged RTL runs on a Zybo Z7-20 FPGA board at 40 MHz ([fpga.md](fpga.md)).

| Test | Result |
|---|---|
| UART loopback on two state machines | 52 bytes without an error, 115 211 baud measured for a setting of 115 201 |
| I2C with an ST sensor board | all five sensors found and identified; one of them measures 1.0 g and 22 °C |
| Four programs at once | I2C to a sensor, SPI, UART transmit and receive at 2400 baud; the logic analyzer shows I2C traffic during 12 of 13 UART bursts; the SPI transfers came between the bursts |

<p>
<picture>
  <source media="(prefers-color-scheme: dark)" srcset="img/lab-dark.svg">
  <img src="img/lab-light.svg" width="100%" alt="Logic analyzer capture from the board: one state machine sends 4 SM over UART while another reads a sensor over I2C; an SPI transfer follows.">
</picture>
</p>

The bench also showed what simulation had not. A receiver started together with its transmitter
took the line's low level after reset for a start bit. Three sensors had no power and held the
bus down. One sensor returns impossible values over a bus that carries them correctly.

The nine drawn protocols have not met a real device yet.

## 5. Limits

- **The host link is the bottleneck, not the state machines.** S/PDIF needs a 32-bit word every
  7.8 µs. Our simulated host keeps up; we expect that MicroPython on the Tiny Tapeout board
  cannot, and that it needs an SPI fed by DMA. In the capture above, I2C pauses with the clock held low
  while it waits for the host.
- **Controller side only for SPI and I2C.** Our programs are the controller. We have not written or
  analysed target programs, so we do not claim that the chip can stand in for an SPI or I2C device.
- **USB device.** It has to answer within a few bit times. Through an SPI host that is not
  possible.
- **10BASE-T Ethernet.** Half a bit lasts two clocks, and the shortest frame needs more FIFO and
  bandwidth than we have.
- **CAN is transmit only.** Receiving needs resynchronization and bit unstuffing at once, which
  we have not shown to fit in a state machine with one register.
- **Fast round trips.** Inputs arrive two clocks late. At 6.67 MHz, the fastest SPI in our
  whole-chip tests, the device has to answer within 25 ns.

[protocols.md](protocols.md) has the numbers, and the evidence for every protocol.

## 6. Timing

| Corner | Setup slack at 40 MHz |
|---|---|
| slow | +7.32 ns |
| typical | +13.81 ns |
| fast | +14.45 ns |

Hold slack is +0.07 ns at the fast corner, power 11.3 mW, 41 134 cells. The flow reports 56 MHz
at the slow corner. We claim 40 MHz, because routing limits this design and small changes moved
the slack by several nanoseconds. Registering the inputs, a textbook improvement, took it from
+0.33 to −6.49 ns at the 60 MHz we aimed for then. We measured such ideas in the full flow and
reverted the ones that lost ([design.md](design.md)).

Not everything is clean: at the slow corner 205 pins have edges slower than the library's limit, one
of them on the critical path. The slack includes them, but the delay model is less certain
there, so we keep the margin. Some outputs also drive more than the library allows: up to 80 by
capacitance and 17 by fanout. [design.md](design.md#timing-experiments) has the details, and
[`evidence/`](../evidence) the reports of the run.

On 9 December, with 7 ns to spare, we stopped adding hardware and spent the rest of the time on
programs and tests.

## 7. How we used AI

We used an AI assistant (Claude) for drafts of the specification, RTL changes, programs, device
models, tests, figures and documents. Our rule was to believe measurements only: every change
ran on our machines or in CI before the merge, and a timing claim counted once the flow had
confirmed it. It was wrong often enough to make the rule worthwhile:

| The assistant said | What we measured |
|---|---|
| The critical path is the input shifter; register it | Slack fell from +0.33 to −6.49 ns. The real path ran from the program counter through the memory to the stall logic |
| I2C at 400 kHz needs only another clock divider | The clock was low for 1.25 µs, below the 1.3 µs minimum; a new program was needed |
| A mutation run passed | The text substitution had not matched, so nothing had been broken. Every mutation now has to prove that it applies |

The other cases are in [verification.md](verification.md).

## 8. Try it

`make -C test` simulates the whole chip, `python -m pytest tools/tests` runs every program on the
instruction-set simulator. `host/` has a library in plain Python, written to run under MicroPython
on the Tiny Tapeout board, that loads programs and moves data ([host.md](host.md)). It is tested
against the simulated chip and ran the FPGA demos from a PC; it has not run on the board yet.

## Team

Aykut İsmet Aslantaş: instruction set and RTL, timing closure, formal proofs and netlist
equivalence, FPGA prototype. Hayrunisa İçlek: written instruction-set specification, assembler,
instruction-set simulator, host library, lockstep test. Both wrote protocol programs, 13 each, and
tests, and reviewed each other's pull requests.
