![](../../workflows/gds/badge.svg) ![](../../workflows/docs/badge.svg) ![](../../workflows/test/badge.svg) ![](../../workflows/fpga/badge.svg)

# Protocol Emulator

A programmable I/O chip for Tiny Tapeout (IHP sg13cmos5l, 8x4 tiles, 40 MHz). Four small
state machines share a 64-word instruction memory and drive the pins cycle by cycle. A
host loads programs over SPI; a new protocol is a new program, not a new chip.

**Start here: [the write-up](docs/writeup.md)** (about 15 minutes). It covers the design,
the evidence for each protocol, verification, the FPGA run and the limits.

## At a glance

- **Protocols:** UART, SPI (modes 0-3), I2C (100 and 400 kHz), 1-Wire, WS2812, HDMI-CEC,
  PS/2, JTAG, SWD, CAN TX, NEC and RC-6 infrared, I2S, S/PDIF, TDM audio, MDIO, LIN master,
  NES controller and EM4100, plus pulse measurement and a time-stamped bus sniffer.
  19 protocols, 26 programs, 7 to 26 instructions each.
- **Flexible after the freeze:** the RTL was frozen on 9 December; SPI modes 1-3, I2C
  Fast-mode, PS/2, JTAG, SWD and CAN TX were added afterwards as programs only.
- **Nine protocols drawn by lot:** a public random number picked them from lists committed in
  advance, in two rounds ([round 1](docs/flexibility_trial.md),
  [round 2](docs/flexibility_trial_2.md)). All nine run on the frozen chip in simulation, and
  sigrok's own decoders read them. Four of the six in round 2 needed no new program.
- **Verified in layers:** an independent ISS in lockstep with the RTL, device models that
  check each protocol's specification, whole-chip tests at RTL and gate level, unbounded
  formal proofs ([formal.md](docs/formal.md)), netlist equivalence, mutation tests.
- **Run on real devices:** on a Zybo Z7-20, the unchanged RTL read five I2C sensors and
  ran four protocols on four state machines at once ([fpga.md](docs/fpga.md)).
- **Sign-off:** setup slack +7.32 ns at the slow corner, DRC / LVS / antenna clean,
  41 134 cells, 11.3 mW.

## Documents

| Document | Contents |
|---|---|
| [writeup.md](docs/writeup.md) | The submission write-up |
| [info.md](docs/info.md) | Datasheet: pinout, how to test |
| [isa.md](docs/isa.md) | Instruction set and timing contract |
| [host.md](docs/host.md) | SPI host interface and the MicroPython library |
| [assembler.md](docs/assembler.md) | Assembler and the example programs |
| [iss.md](docs/iss.md) | Instruction-set simulator |
| [protocols.md](docs/protocols.md) | Every protocol, its evidence tier and the analysis of the ones out of reach |
| [formal.md](docs/formal.md) | Formal proofs and netlist equivalence |
| [fpga.md](docs/fpga.md) | FPGA prototype, measurements and captures |
| [flexibility_trial.md](docs/flexibility_trial.md) | Rules, draw and results of the random protocol trial, round 1 |
| [flexibility_trial_2.md](docs/flexibility_trial_2.md) | Round 2: six more protocols |

## Try it

```sh
pip install -r test/requirements.txt              # cocotb; Icarus Verilog must be installed
python -m pytest tools/tests host/tests           # assembler, ISS, programs
make -C test                                      # whole chip through its SPI interface
make -C formal                                    # formal proofs (OSS CAD Suite in PATH)
python tools/asm.py -f module tools/programs/uart_tx.haay -o uart_tx.py   # assemble a program
```

On hardware, the library in [host/](host) runs on the RP2350 of the Tiny Tapeout board;
[host.md](docs/host.md) shows how to load a program and move data.

## Repository

| Folder | Contents |
|---|---|
| `src/` | RTL (Verilog), top module `tt_um_aykutaslantas_protoemu` |
| `tools/` | Assembler, ISS, example programs (`tools/programs/*.haay`) and their tests |
| `host/` | MicroPython host library and its tests |
| `test/` | cocotb tests: unit, core, lockstep, whole chip |
| `formal/` | SymbiYosys proofs and the eqy netlist equivalence check |
| `fpga/` | Zybo Z7-20 wrapper, build script, bare-metal SPI bridge, demos |

## Team

Aykut İsmet Aslantaş and Hayrunisa İçlek, for the Jane Street × Tiny Tapeout Protocol
Emulator competition. Licensed under Apache 2.0.
