<!---

This file is used to generate your project datasheet. Please fill in the information below and delete any unused
sections.

You can also include images in this folder and reference them in the markdown. Each image must be less than
512 kb in size, and the combined size of all images must be less than 1 MB.
-->

## How it works

The Protocol Emulator implements digital protocols in software. Instead of fixed UART, SPI
or I2C controllers, the chip contains four small programmable state machines (SMs) that read
and drive pins with cycle-exact timing. A protocol is a short program that the host loads
over SPI at run time, so the same silicon can be reprogrammed for protocols that were not
anticipated when it was designed.

```
                 +-----------------------+       +-------------------------------+
  host  --SPI--> | spi_slave + host_ctrl | ----> | instruction memory 64 x 16    |
  (RP2350)       | commands, registers,  |       | (shared by all SMs)           |
                 | status                | <---> | SM 0 | SM 1 | SM 2 | SM 3     |
                 +-----------------------+       | TX + RX FIFO per SM (4 x 32)  |
                                                 +-------------------------------+
                                                       | registered pin merge
                                                       v
                                            uo_out[6:0], uio[7:0] (SM pins)
```

Key properties:

- **Four independent SMs.** Each SM has its own clock divider, registers and FIFOs. SMs do
  not share execution resources, so the timing of one SM never depends on what the others
  are doing.
- **Deterministic timing.** Every instruction takes one tick plus a programmable delay of
  0-15 ticks, and waits only on explicit conditions (a pin level or a FIFO). The same
  program with the same inputs produces the same waveform, tick for tick.
- **Fractional clock divider.** Each SM advances on its own tick, `clkdiv_int +
  clkdiv_frac/256` clocks long (40 MHz system clock). For example, 115200 baud is reached
  with an average error of 0.001 %.
- **Relocatable programs.** Programs address pins relative to base pins set in a
  configuration register, so the same machine code runs on any SM and any pins.

### Instruction set

Instructions are 16 bits: `[15:12]` opcode, `[11:8]` delay, `[7:0]` operand. Each SM has a
32-bit scratch register `x`, an output shift register (OSR) and an input shift register
(ISR).

| Instruction | Function |
|-------------|----------|
| `JMP`  | Jump always, if `x != 0` (with post-decrement), if `x == 0`, or if a pin is high |
| `WAIT` | Stall until a pin reaches a given level |
| `IN`   | Shift 1-32 bits from pins, `x`, zeros or the cycle counter into the ISR |
| `OUT`  | Shift 1-32 bits from the OSR to pins, pin directions or `x` |
| `PULL` | Load the OSR from the TX FIFO (blocking or non-blocking) |
| `PUSH` | Send the ISR to the RX FIFO (blocking or non-blocking) |
| `SET`  | Write a 5-bit immediate to pins, pin directions or `x` |

The full specification, with timing rules, encodings and a worked example, is in
[docs/isa.md](https://github.com/aykutaslantas/tt-protocol-emulator/blob/main/docs/isa.md).

### Pins

The SMs address 16 pins, 0-15:

| SM pin | Output | Input | Notes |
|--------|--------|-------|-------|
| 0-3  | `uo[0..3]`  | `ui[0..3]`  | Output always enabled; outputs 0 when no SM drives it |
| 4-6  | `uo[4..6]`  | none (reads 0) | `ui[4..6]` are the host SPI pins |
| 7    | none        | `ui[7]`     | `uo[7]` is the host SPI MISO |
| 8-15 | `uio[0..7]` | `uio[0..7]` | Bidirectional; high impedance unless an SM drives it |

Note that SM pins 0-3 use different pads for input and output. Open-drain lines such as
I2C must use pins 8-15, the only pins whose output enable is controlled by the SMs. All
inputs pass through a two-flip-flop synchronizer. During reset, all `uio` pins are high
impedance.

### Host interface

The host talks to the chip over SPI mode 0, MSB first: CS_n on `ui[4]`, SCK on `ui[5]`, MOSI
on `ui[6]`, MISO on `uo[7]`. At 40 MHz, SCK may run at up to 10 MHz (clk/4) for frames that
only write and 8 MHz (clk/5) for frames that read MISO. Until the pad delays of the real chip
are measured, use 5 MHz (clk/8) as the default; the system tests use 8 MHz. The full timing
rules, including reset, are in Section 3.7 of
[docs/isa.md](https://github.com/aykutaslantas/tt-protocol-emulator/blob/main/docs/isa.md). One frame is one CS_n-low
period, and its first byte is the command; raising CS_n ends the frame and resets the
command decoder.

| Command | Frame | Function |
|---------|-------|----------|
| `0x01` IMEM_WRITE | `01 addr hi lo hi lo ...` | Write 16-bit instructions from `addr`, auto-increment |
| `0x02` REG_WRITE  | `02 reg b3 b2 b1 b0` | Write a 32-bit register, applied atomically on the last byte |
| `0x03` REG_READ   | `03 reg xx xx xx xx` | Read a register; MISO returns `b3..b0` during the last 4 bytes |
| `0x1n` TX_BYTES   | `1n d d d ...` | Each byte becomes one word in SM n's TX FIFO |
| `0x2n` TX_WORDS   | `2n w3 w2 w1 w0 ...` | Every 4 bytes become one word in SM n's TX FIFO |
| `0x3n` RX_READ    | `3n xx xx xx xx ...` | Read words from SM n's RX FIFO, MSB first, always 4 bytes per word; an empty FIFO returns 0 |

For TX_BYTES, the byte is placed at the end of the word that the SM shifts out first: bits
`[7:0]` when the SM shifts right (LSB first), bits `[31:24]` when it shifts left (MSB first).

| Address | Register | Content |
|---------|----------|---------|
| `0x00` | CTRL | `[3:0]` enable of SM 3..0 |
| `0x01` | STATUS | Per SM: `[3:0]` TX full, `[7:4]` TX empty, `[11:8]` TX overflow, `[15:12]` RX empty, `[19:16]` RX full, `[23:20]` RX overflow. Write 1 to clear an overflow flag |
| `0x10 + 2n` | SMn_CLKDIV | `[31:16]` integer and `[15:8]` fractional part of the tick period |
| `0x11 + 2n` | SMn_PINCTRL | Pin groups, shift directions, start address, input base pin, jump pin |
| `0x18 + n` | SMn_EXECCTRL | Program wrap: `[5:0]` wrap bottom, `[11:6]` wrap top, `[12]` enable. Side-set: `[16:13]` base, `[18:17]` count, `[19]` pindirs, `[20]` optional. `[21]` release pins while the SM is stopped |

CTRL, CLKDIV, PINCTRL and EXECCTRL reset to 0, so all SMs are stopped after reset and wrap
and side-set are off.

## How to test

The RP2350 on the demo board acts as the SPI host. The bring-up sequence for any protocol
is:

1. Reset the chip.
2. Load the program with IMEM_WRITE.
3. Write SMn_CLKDIV, SMn_PINCTRL and, if the program uses wrap or side-set, SMn_EXECCTRL while
   the SM is disabled.
4. Enable the SM in CTRL.
5. Send data with TX_BYTES / TX_WORDS; read results with RX_READ and check STATUS for flow
   control.

**Check the host link.** After reset, read STATUS: send `03 01 00 00 00 00`. The last four
MISO bytes must be `00 00 F0 F0` (all TX and RX FIFOs empty).

**Example: UART transmitter, 115200 baud 8N1 on `uo[0]`.** Connect a 3.3 V USB-UART
adapter's RX input to `uo[0]` and open a terminal at 115200 baud, 8N1. Then send these
frames:

| Step | Frame (hex) | Meaning |
|------|-------------|---------|
| Program  | `01 00 70 01 40 40 76 00 70 27 36 01 00 44 77 01 00 01 70 01 70 81 00 00` | 11 instructions from address 0 |
| CLKDIV   | `02 10 00 2B 67 00` | SM 0 tick = 43 + 103/256 clocks = 8 ticks per bit |
| PINCTRL  | `02 11 00 10 20 10` | OUT and SET group = pin 0, start address 8 |
| Enable   | `02 00 00 00 00 01` | Start SM 0 |
| Send     | `10 48 69` | Transmit "Hi" |

The program:

| Addr | Code | Assembly | Purpose |
|------|------|----------|---------|
| 0  | `7001` | `set pins, 1`       | Line idle high |
| 1  | `4040` | `pull block`        | Wait for the next byte |
| 2  | `7600` | `set pins, 0 [6]`   | Start bit |
| 3  | `7027` | `set x, 7`          | 8 data bits |
| 4  | `3601` | `out pins, 1 [6]`   | One data bit, LSB first |
| 5  | `0044` | `jmp x--, 4`        | Next bit |
| 6  | `7701` | `set pins, 1 [7]`   | Stop bit |
| 7  | `0001` | `jmp 1`             | Next byte |
| 8  | `7001` | `set pins, 1`       | Entry: set the line high first, |
| 9  | `7081` | `set pindirs, 1`    | then enable the output (no glitch) |
| 10 | `0000` | `jmp 0`             | Start the main loop |

This is the same sequence that the system test `test_uart_via_spi` (`test/test.py`) runs on
the RTL and on the gate-level netlist.

**More programs.** `tools/programs/` holds 26 programs (UART, SPI modes 0-3, I2C at 100
and 400 kHz, 1-Wire, WS2812, HDMI-CEC, PS/2, JTAG, SWD, CAN TX, NEC infrared, I2S, S/PDIF,
TDM audio, NES controller, pulse measurement, a time-stamped sniffer). Some of them also run
MDIO, LIN, RC-6 and EM4100 with other host words. Each header gives the PINCTRL and CLKDIV
settings and the host word format; `docs/protocols.md` lists them with their evidence.
Assemble one with `python tools/asm.py tools/programs/<name>.haay`. The MicroPython library
in `host/` wraps the frames above.

**Without the demo board.** Any SPI master can be the host. We used the Zynq processor of
a Zybo Z7-20 FPGA board, with the chip's RTL in the FPGA, and a PC script that sends the
same frames over USB (`fpga/host/zybo_bridge.py`, [fpga.md](fpga.md)).

## External hardware

None required: the demo board's RP2350 loads programs and exchanges data. Optional, depending
on the protocol:

- a 3.3 V USB-UART adapter for the UART examples;
- SPI or I2C target devices on the `uio` pins;
- pull-up resistors on I2C lines (the chip drives them open-drain and has no internal
  pull-ups).
