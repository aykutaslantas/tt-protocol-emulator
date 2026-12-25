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
| Tests | 858 in CI, all passing; sigrok's decoders read all nine drawn protocols |
| Hardware | the same RTL on an FPGA read five I2C sensors and ran four programs at once |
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
  <source media="(prefers-color-scheme: dark)" srcset="img/nine-dark.svg">
  <img src="img/nine-light.svg" width="100%" alt="Pin waveforms of the nine protocols drawn by lot. New instructions needed: NEC 9, S/PDIF 9, I2S 24, EM4100 0, RC-6 0, NES controller 11, TDM audio 9, LIN 0, MDIO 0.">
</picture>
</p>

The zeros are the result we did not plan. `swd`, written for ARM debugging, turned out to be a
program that drives or releases a line for a given number of clocks, and that is also what an
Ethernet PHY's management bus needs. `can_tx` sends any sequence of bits, so it can send LIN's
break, which a UART transmitter cannot. The programs describe shapes on a wire; the host gives
the shapes a meaning.

Each drawn protocol has to pass a test on the instruction-set simulator, one on the RTL of the
core and one on the whole chip through its SPI pins, and sigrok has to decode the recorded
waveform with the right values and no warning. Round 1 also passes on the gate-level netlist.
Round 2 follows with the next layout run. Rules, results and what each protocol leaves out:
[round 1](flexibility_trial.md), [round 2](flexibility_trial_2.md).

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
| Time | no shared counter | a 24-bit cycle counter every program can read | Pulse widths to 25 ns, and a sniffer whose time stamps from several lines can be merged |
| Stopping a program | stops execution | can also release its pins | A stopped transfer does not block an open-drain bus |

[design.md](design.md) has the full comparison and the reasons.

## 3. Verification

Most of our time went here. Each layer catches something the others cannot; the details are in
[verification.md](verification.md).

- **Two readings of one specification.** One of us wrote the RTL, the other wrote the
  instruction-set simulator from the specification. A lockstep test runs both on random programs
  and compares their state on every clock.
- **Device models with rules.** The other side of each protocol is a model that checks the
  protocol's timing, not only that data arrived. For I2C, that is every interval in the timing
  table of the standard.
- **Proofs.** The FIFO, the SPI input, the host commands, side-set and the instruction semantics
  are proved with SymbiYosys for any number of clocks. An equivalence check of the RTL against
  the routed netlist proves 551 of 553 partitions; the other two are open.
- **Tests that are tested.** For almost every change we broke the design, a program or its data
  on purpose and checked that a test fails.
- **Someone else's opinion.** Our models and our programs come from the same two people, so a
  shared misreading would pass. sigrok's decoders were written by others.

The checks paid off most when they caught our own tests. One mutation moved the I2S word select onto the
clock edge where a receiver samples it, and our model did not notice; it does now. A test that
claimed to measure the S/PDIF rate computed it from a constant. In a review, a sweep of 10 240
CAN frames showed that our model rejected 165 valid ones. Each time the chip was right and the
test was not.

## 4. Real devices

The unchanged RTL runs on a Zybo Z7-20 FPGA board at 40 MHz ([fpga.md](fpga.md)).

| Test | Result |
|---|---|
| UART loopback on two state machines | 52 bytes without an error, 115 211 baud measured for a setting of 115 201 |
| I2C with an ST sensor board | all five sensors found; the accelerometer reads 1.0 g, the temperature 22 °C |
| Four programs at once | I2C to a sensor, SPI, UART transmit and receive; the logic analyzer shows I2C traffic during 12 of 13 UART bursts |

![Logic analyzer capture: one state machine sends "4 SM" over UART while another reads a sensor over I2C; an SPI transfer follows](fpga/concurrent_uart_i2c_spi.png)

The bench also showed what simulation had not. A receiver started together with its transmitter
took the line's low level after reset for a start bit. Three sensors had no power and held the
bus down. One sensor returns impossible values over a bus that carries them correctly.

The nine drawn protocols have not met a real device yet.

## 5. Limits

- **The host link is the bottleneck, not the state machines.** S/PDIF needs a 32-bit word every
  7.8 µs. Our simulated host keeps up; the MicroPython library on the Tiny Tapeout board cannot,
  it would need its SPI fed by DMA. In the capture above, I2C pauses with the clock held low
  while it waits for the host.
- **USB device.** It has to answer within a few bit times. Through an SPI host that is not
  possible.
- **10BASE-T Ethernet.** Half a bit lasts two clocks, and the shortest frame needs more FIFO and
  bandwidth than we have.
- **CAN is transmit only.** Receiving needs resynchronization and bit unstuffing at once, which
  we have not shown to fit in a state machine with one register.
- **Fast round trips.** Inputs arrive two clocks late. SPI at its highest rate, 6.67 MHz, needs a
  device that answers within 25 ns.

[protocols.md](protocols.md) has the numbers, and the evidence for every protocol.

## 6. Timing

| Corner | Setup slack at 40 MHz |
|---|---|
| slow | +7.32 ns |
| typical | +13.81 ns |
| fast | +14.45 ns |

Hold slack is +0.07 ns at the fast corner, power 11.3 mW, 41 134 cells. The flow reports 56 MHz
at the slow corner. We claim 40 MHz, because routing limits this design and small changes moved
the slack by several nanoseconds: registering the inputs, a textbook improvement, cost 6.5 ns.
We measured such ideas in the full flow and reverted the ones that lost
([design.md](design.md)).
On 9 December, with 7 ns to spare, we stopped adding hardware and spent the rest of the time on
programs and tests.

## 7. How we used AI

We used an AI assistant (Claude) for drafts of the specification, RTL changes, programs, device
models, tests, figures and documents. Our rule was to believe measurements only: every change
ran on our machines or in CI before the merge, and a timing claim counted once the flow had
confirmed it. It was wrong often enough to make the rule worthwhile:

| The assistant said | What we measured |
|---|---|
| The critical path is the input shifter; register it | −6.5 ns. The real path ran from the program counter through the memory to the stall logic |
| I2C at 400 kHz needs only another clock divider | The clock was low for 1.25 µs, below the 1.3 µs minimum; a new program was needed |
| A mutation run passed | The text substitution had not matched, so nothing had been broken. Every mutation now has to prove that it applies |

The other cases are in [verification.md](verification.md).

## 8. Try it

`make -C test` simulates the whole chip, `python -m pytest tools/tests` runs every program on the
instruction-set simulator. On the Tiny Tapeout board, the MicroPython library in `host/` loads a
program and moves data; [host.md](host.md) starts with an example.

## Team

Aykut İsmet Aslantaş: instruction set and RTL, timing closure, formal proofs and netlist
equivalence, FPGA prototype. Hayrunisa İçlek: assembler, instruction-set simulator, most protocol
programs, lockstep test. Both wrote tests and reviewed each other's pull requests.
