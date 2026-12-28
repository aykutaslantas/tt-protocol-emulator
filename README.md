![](../../workflows/gds/badge.svg) ![](../../workflows/docs/badge.svg) ![](../../workflows/test/badge.svg)

# Protocol emulator

A programmable chip for serial protocols. A protocol is a short program, loaded over SPI. We have
written 19 so far, from UART, SPI and I2C to CAN transmit, JTAG and digital audio, and the next one
needs a new program, not a new chip.

We tested that. We froze the RTL on 9 December, and a public random number then picked nine
protocols from lists we had committed before the draw. All nine run on the frozen chip:

<p>
<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/img/weave-dark.svg">
  <img src="docs/img/weave-light.svg" width="100%" alt="The nine drawn protocols as bands, filled where the pin is high. NEC and RC-6 remotes share one program of 9 instructions, S/PDIF audio and an RFID tag share another. LIN reuses the CAN program and the Ethernet PHY interface the SWD program. New programs: NES controller 11 instructions, TDM audio 9, I2S audio 24.">
</picture>
</p>

A band is filled where the pin is high, and bands of one colour come from one program. For the two
remotes it shows the bursts, not the carrier of 38 or 36 kHz inside them. The signals come from our instruction-set simulator. The same programs pass on the RTL of the whole chip and
on the netlist of the finished layout, and sigrok's decoders, which we did not write, read the
results. The nine have been simulated, not yet connected to real devices. Rules, draws and limits:
[round 1](docs/flexibility_trial.md), [round 2](docs/flexibility_trial_2.md).

## What sets it apart

- **It took protocols picked by lot.** A public random number chose nine of our 16 candidates after
  the RTL was frozen. Four of them needed no new instruction.
- **It compares lines in time.** All four state machines read one cycle counter, so events on
  different pins sort into [one list](#one-clock-for-every-line).
- **It runs the required protocols together.** UART, SPI and I2C run at once from 63 of the 64
  instruction words, on the netlist of the final layout.
- **It has met real sensors.** The same RTL ran on an FPGA with four programs loaded:

<p><img src="docs/img/bench.jpg" width="100%" alt="Zybo Z7-20 FPGA board wired to an ST sensor board on a breadboard, with a logic analyzer in front."></p>

The Zybo Z7-20 board on the right holds the chip's RTL. It found the five I2C sensors on the ST
board on the left and measured gravity and temperature with one of them. With I2C, SPI, UART
transmit and UART receive on the four state machines, it read the sensor while UART bytes were on
the wire; the SPI transfers came between them. [fpga.md](docs/fpga.md) has
the measurements, the logic analyzer captures and four problems that only showed up on hardware.

## The chip

Four small state machines share one 64-word instruction memory. A host loads programs over
SPI and then only moves data; the state machines time every edge on the pins. A new protocol
is a new program. In all, 26 programs of 7 to 26 instructions cover 19 protocols.

<p>
<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/img/chip-dark.svg">
  <img src="docs/img/chip-light.svg" width="100%" alt="UART transmit, UART receive, SPI master and I2C master fill 63 of the 64 words of instruction memory. Each runs on its own state machine, and their pins are active at the same time.">
</picture>
</p>

The squares are the real machine code, one row per instruction, filled for a 1. The waveforms
come from the simulation of the finished layout's netlist, with the three protocols the
competition requires running at the same time.

The design targets IHP's 130 nm process through Tiny Tapeout: 8x4 tiles, 1 377 lines of Verilog.
It meets timing at 40 MHz with 7.3 ns of the 25 ns clock period to spare, in the slow corner at
1.08 V and 125 °C. This is the finished layout, 1.7 mm wide:

<p>
<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/img/layout-dark.svg">
  <img src="docs/img/layout-light.svg" width="100%" alt="The layout of the chip with its 3455 flip-flops at their real positions, coloured by block. The instruction memory is a ring on the left, the host interface is in the middle, the FIFOs of the four state machines are on the right.">
</picture>
</p>

The instruction memory forms a ring around the gates that read it. Six of ten flip-flops hold
instructions or FIFO words.

## One clock for every line

The idea comes from the PIO of the Raspberry Pi RP2040. What our state machines add is a sense of
time: they all read one cycle counter, so a program can stamp what it sees, and the stamps of
different lines can be compared.

<p>
<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/img/sniff-dark.svg">
  <img src="docs/img/sniff-light.svg" width="100%" alt="Two state machines record the two directions of a UART link. Their time stamps come from one counter, so eight bytes from two lines sort into one list, also when two start bits are only 750 ns apart.">
</picture>
</p>

Two state machines run the same 11-instruction program on the two directions of a UART link. The
host sorts their words by time and has the conversation in order. The waveforms and the stamps come
from the simulation of the layout's netlist.

## One program, two protocols

Many protocols differ in their data, not in their program. Each of these two programs is shown
complete, with two protocols it runs:

<p>
<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/img/reuse-dark.svg">
  <img src="docs/img/reuse-light.svg" width="100%" alt="Two complete programs of nine instructions. The first sends NEC and RC-6 remote control frames, the second S/PDIF audio and the code of an EM4100 RFID tag.">
</picture>
</p>

The host changes the words it sends and the clock divider. The instructions stay the same.

## A protocol in five instructions

This is the whole loop that sends eight channels of TDM audio:

```
bit:
    out pins, 2   side 0 [1]    ; sync and data change, clock low
    jmp x--, bit  side 1 [1]    ; clock high, next bit
    out pins, 2   side 0 [1]    ; last bit of the channel
    set x, 14     side 1        ; clock high, reload the bit counter
    pull block    side 1        ; fetch the next channel from the host
```

`side` sets the clock pin in the same tick as the instruction, and `[1]` waits one tick more.
Every bit therefore takes four ticks, also across the reload:

<p>
<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/img/loop-dark.svg">
  <img src="docs/img/loop-light.svg" width="100%" alt="Timeline of the loop: out keeps the clock low for two ticks, jmp or set and pull keep it high for two ticks.">
</picture>
</p>

## Check it yourself

| Claim | Evidence |
|---|---|
| The nine protocols were drawn at random | Lists and rules were committed before the draw; [round 1](docs/flexibility_trial.md) and [round 2](docs/flexibility_trial_2.md) name the public random numbers, and [`tools/trial_draw_2.py`](tools/trial_draw_2.py) repeats the second draw |
| Someone else's decoders read them | Logs of sigrok's decoders in [`docs/trial/`](docs/trial) |
| RTL and simulator agree on every clock | [`test/lockstep/`](test/lockstep) compares them on random programs |
| The tests catch mistakes | Broken designs and programs must make a test fail: [the list](docs/verification.md#mutation-tests), and what we learned when one did not |
| FIFOs, the SPI receive path and instruction behaviour are proved | [formal.md](docs/formal.md), with what the proofs leave out |
| It works after layout | All 41 whole-chip tests pass on the gate-level netlist, the nine drawn protocols among them ([results](docs/verification.md)) |
| The layout meets timing | Setup slack +7.32 ns at the slow corner; DRC, LVS, antenna and Tiny Tapeout's precheck are clean. Reports in [`evidence/`](evidence), and what is not clean in [design.md](docs/design.md#timing-experiments) |
| What it cannot do | USB device, 10BASE-T and CAN receive, with the reasons, in [protocols.md](docs/protocols.md); SPI and I2C are controllers only |

## Protocols

UART, SPI modes 0 to 3, I2C at 100 and 400 kHz, 1-Wire, WS2812, HDMI-CEC, PS/2, JTAG, SWD, CAN
transmit, NEC and RC-6 infrared, I2S, S/PDIF, TDM audio, MDIO, LIN master, NES controller and
EM4100. Two more programs measure pulses and time-stamp the bytes on a UART line.
[protocols.md](docs/protocols.md) lists the evidence for each.

## Run it

```sh
pip install -r test/requirements.txt      # cocotb; Icarus Verilog must be installed
python -m pytest tools/tests host/tests   # assembler, simulator, programs
make -C test                              # the whole chip through its SPI interface
make -C formal                            # proofs (OSS CAD Suite in PATH)
```

The Python library in [`host/`](host) loads programs and moves data ([host.md](docs/host.md)). It is
written for MicroPython on the Tiny Tapeout board; so far it has run on a PC.

## Read more

[The write-up](docs/writeup.md) is the place to start: design, evidence and limits in one
document. Behind it are [verification](docs/verification.md), [design notes](docs/design.md),
the [instruction set](docs/isa.md), the
[assembler and example programs](docs/assembler.md), the [simulator](docs/iss.md), the
[host interface](docs/host.md) and the [datasheet page](docs/info.md).

Made by Aykut İsmet Aslantaş and Hayrunisa İçlek for the Jane Street and Tiny Tapeout Protocol
Emulator competition. Apache 2.0.
