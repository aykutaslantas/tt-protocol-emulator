# FPGA prototype on a Zybo Z7-20

The chip's RTL (`src/*.v`, unchanged) runs on a Digilent Zybo Z7-20 at 40 MHz, talks to
real devices on the board's Pmod connectors and is driven by the same host library
(`host/`) that runs against the cocotb models. Everything below was measured on the board
on 18 December 2026; raw logic analyzer captures are in `docs/fpga/`.

<p>
<picture>
  <source media="(prefers-color-scheme: dark)" srcset="img/board-dark.svg">
  <img src="img/board-light.svg" width="100%" alt="A PC sends SPI frames over USB to the ARM core of the Zybo board, which passes them to the chip's RTL. Four programs run: an I2C master with the ST sensor board, an SPI master with its output wired to its input, and a UART transmitter wired to a UART receiver. A logic analyzer records the pins.">
</picture>
</p>

This is the setup of the last demo below, with four programs at once.

![The setup: Zybo Z7-20, X-NUCLEO-IKS01A2 sensor board, breadboard with the loopback wires, logic analyzer](fpga/zybo_setup.jpg)

![I2C demo passing on the board](fpga/zybo_setup_laptop.jpg)

## Setup

| Part | What it does |
|---|---|
| `fpga/zybo/zybo_top.v` | Board wrapper: MMCM 125 MHz x 8 / 25 = 40 MHz, the chip (`tt_um_aykutaslantas_protoemu`), one `IOBUF` per uio pin (`T = ~uio_oe`), status LEDs, a copy of the host SPI on Pmod JB |
| `fpga/zybo/zybo.xdc` | Pins (from Digilent's master XDC), pull-ups on JC and JE, false paths and `ASYNC_REG` on the chip's 2-flop synchronizers |
| `fpga/zybo/build.tcl` | Vivado project mode: Zynq PS block design (5 EMIO GPIO), synthesis, implementation, reports, bitstream, XSA |
| `fpga/zybo/bridge/main.c` | Bare-metal program on the Cortex-A9: receives frames over the board's USB-UART and bit-bangs them on the chip's host SPI through EMIO GPIO |
| `fpga/host/zybo_bridge.py` | PC transport with the same interface as `BitBangSpi`: `xfer(data) -> bytes` |
| `fpga/host/demo_*.py` | Bring-up and protocol demos (below) |

```
PC: host/protoemu_host.py + protoemu_protocols.py (unchanged)
      |  fpga/host/zybo_bridge.py, USB-UART 115200
Zynq PS: fpga/zybo/bridge/main.c
      |  EMIO GPIO 54..58: CS_n, SCK, MOSI, MISO, rst_n (SPI mode 0, MSB first)
PL: zybo_top -> chip ui_in[6:4], uo_out[7]  -> SM pins on Pmod JC, JD, JE
```

The PC only changes the transport: the host library is the one written for the Tiny
Tapeout demo board.

### Pins

| Pmod | Chip pins | SM pins |
|---|---|---|
| JC1..4, JC7..10 | `uio[7:0]`, bidirectional, pull-up | 8..15 |
| JD1..4, JD7..9 | `uo_out[6:0]` | 0..6 (outputs) |
| JE1..4, JE7 | `ui_in[3:0]`, `ui_in[7]`, pull-up | 0..3, 7 (inputs) |
| JB1..4, JB7 | host SPI copy: CS_n, SCK, MOSI, MISO, rst_n | logic analyzer only |

LEDs: LD0 MMCM locked, LD1 chip out of reset, LD2 host frame active, LD3 1.2 Hz.

### Bridge protocol (PC <-> PS, 115200 8N1)

| PC sends | PS answers | |
|---|---|---|
| `01 nH nL d[n]` | `01 nH nL miso[n]` | one CS_n-low SPI frame, n = 1..4096 |
| `02` | `02` | chip reset: rst_n low 1 ms |
| `03` | `03 'P' 'E'` | ping |

The PS does not interpret the frames. On Windows set the FTDI latency timer of the
board's COM port to 1 ms (Device Manager, Port Settings, Advanced): with the default
16 ms every bridge round trip waits for the timer, and the demos run about 5 times
slower.

### Build and run

```
# Vivado Tcl console
set argv [list C:/Users/<user>/zybo_build]
source <repo>/fpga/zybo/build.tcl
```

Vitis: platform from `zybo_top.xsa` (standalone, `ps7_cortexa9_0`), application with
`fpga/zybo/bridge/main.c`, Run (programs the bitstream, runs `ps7_init` and
`ps7_post_config`). Then on the PC, with the programs assembled as Python modules
(`tools/asm.py -f module`, see each demo's header):

```
python fpga/host/zybo_bringup.py COM7
python fpga/host/demo_uart_loopback.py COM7
python fpga/host/demo_i2c_iks01a2.py COM7
python fpga/host/demo_concurrent.py COM7
```

## Implementation

| | |
|---|---|
| Part | xc7z020clg400-1, Vivado 2025.2 |
| Clock | 40 MHz (25 ns) |
| Setup WNS / hold WHS | +11.507 ns / +0.046 ns |
| Chip (`u_chip`) | 5355 LUT (264 as distributed RAM), 1413 FF, 8 F7 mux |

The ASIC netlist has 3455 flip-flops; on the FPGA the instruction memory and the FIFO
storage map to distributed RAM, so the register count is lower.

## Results

### Bring-up

```
bridge ping: ok
chip reset: ok
REG_READ STATUS raw MISO: 00 00 00 00 f0 f0
STATUS = 0x0000F0F0 (expected 0x0000F0F0)
check_link: ok
```

### UART loopback (two SMs)

SM0 `uart_tx` on pin 0 (JD1), SM1 `uart_rx` on pin 1 (JE2), jumper JD1-JE2, 115200 baud.
52 bytes sent and received unchanged, STATUS 0x0000F0F0 at the end. From
`fpga/uart_loopback.sr` (8 MHz sampling):

| Measurement | Value |
|---|---|
| UART baud, least-squares fit over 52 characters | 115 211 baud (CLKDIV 43 + 103/256 gives 115 201; difference 0.01 %) |
| Host SCK (bridge) | 1.5 us period, about 670 kHz |
| Last MOSI bit of a TX_BYTES byte to the UART start bit | 1.4 to 2.3 us (13 frames): one to two SM ticks of 1.085 us |

The UART start bit of a byte begins while the rest of the same SPI frame is still
arriving: TX_BYTES feeds the SM byte by byte.

![TX_BYTES frame and UART start bit](fpga/uart_txbytes_frame.png)

### I2C: five sensors on an ST X-NUCLEO-IKS01A2

SM0 `i2c_master_v2`, SDA pin 8 (JC1), SCL pin 9 (JC2), 100 kHz. The board's sensors are
found by a bus scan and identified by their WHO_AM_I registers; the LSM6DSL then
measures gravity and temperature.

```
scan (7.2 s): 0x19 0x1E 0x5D 0x5F 0x6B
  LSM303AGR accel  0x19  WHO_AM_I = 0x33 (expected 0x33)  ok
  LSM303AGR mag    0x1E  WHO_AM_I = 0x40 (expected 0x40)  ok
  LPS22HB          0x5D  WHO_AM_I = 0xB1 (expected 0xB1)  ok
  HTS221           0x5F  WHO_AM_I = 0xBC (expected 0xBC)  ok
  LSM6DSL          0x6B  WHO_AM_I = 0x6A (expected 0x6A)  ok
  LSM6DSL accel: x -0.292 g, y -0.007 g, z +1.011 g, |a| = 1.052 g
  LSM6DSL temperature: 22.0 C
I2C demo: PASS
```

The scan time is from a run with the 16 ms FTDI latency timer. Decoding `fpga/i2c_lsm6dsl.sr`
independently of the host library gives the same bytes on the wire (SCL period 10.0 us):

```
D6+ 10+ 40+ P                                    CTRL1_XL = 0x40 (104 Hz, +-2 g)
D6+ 20+ Sr D7+ EB FC 00 00 00 00 00 00 52 ED 8B FF BA 40- P
```

`EB FC` is the temperature (-789 / 256 + 25 = 21.9 C), `52 ED 8B FF BA 40` the
acceleration (-0.292, -0.007, +1.011 g).

### Four state machines at once

| SM | Program | imem | Pins | Peer |
|---|---|---|---|---|
| SM0 | `i2c_master_v2` | 0..18 | SDA 8, SCL 9 | IKS01A2, LSM6DSL |
| SM1 | `spi_master_v2` | 19..31 | SCK 10, CS 11, MOSI 12, MISO 13 | loopback MOSI-MISO |
| SM2 | `uart_tx_wrap` | 32..41 | TX 0 | -> SM3 |
| SM3 | `uart_rx_wrap` | 42..51 | RX 1 | <- SM2 |

Four programs share 52 of the 64 instruction words. Each round the host sends 4 UART
bytes (2400 baud, 16.8 ms on the wire), reads the accelerometer over I2C, runs an 8-byte
SPI transfer and reads the 4 UART bytes back.

```
4.48 s, 13 rounds, STATUS = 0x0000F0F0
  UART (SM2 -> SM3, 2400 baud): b'4 SMs, 3 protocols, 1 imem: I2C+SPI+UART at once!'  ok
  SPI  (SM1 loopback, 1 MHz):     13/13 transfers equal  ok
  I2C  (SM0, LSM6DSL, 13 reads): x -0.193 y +0.087 z +1.032 g, |a| = 1.053 g  ok
concurrent demo: PASS
```

With the 1 ms latency timer, 12 of the 13 UART bursts in `fpga/concurrent.sr` have I2C
traffic inside them (0 of 13 with the 16 ms default, where the host was too slow for
the transfers to overlap). The SPI transfers fall between the bursts, because the host starts each
one after the I2C read; in simulation all of them overlap
(`test_four_protocols_concurrently_via_spi`):

<p>
<picture>
  <source media="(prefers-color-scheme: dark)" srcset="img/lab-dark.svg">
  <img src="img/lab-light.svg" width="100%" alt="Logic analyzer capture from the board: one state machine sends 4 SM over UART while another reads a sensor over I2C; an SPI transfer follows.">
</picture>
</p>

One I2C read spreads over 18 ms: between bytes SM0 waits for the next host word and holds
SCL low, which I2C allows. SM2 keeps sending UART bits without a pause.

## Found on real hardware

1. **A receiver started on a line that is not idle.** After reset an output pin is 0
   until its program drives it; `uart_tx` sets the idle level in its prologue. Starting
   `uart_tx` and `uart_rx` in the same clock made the receiver take the low line for a
   start bit, push one 0xFF and overflow its 4-word FIFO. Not an RTL fault; the demos
   start the transmitter first (noted in [host.md](host.md)).
2. **Unpowered devices on the I2C bus.** On the board we used, three sensor power
   jumpers were open. Only one sensor answered, and only sometimes, at 100 kHz and at
   20 kHz alike; the capture showed a clean SCL, the right address and no ACK. An
   unpowered device clamps SDA and SCL through its input diodes. With the jumpers closed
   all five sensors answer.
3. **A faulty sensor.** The LPS22HB returns its WHO_AM_I and sets its data-ready flags,
   and single-byte and burst reads agree, but its pressure (about 2636 hPa) and
   temperature (162 C) registers are outside the sensor's range. The bus carries the
   values correctly; the physical measurement in the demos comes from the LSM6DSL.
4. **Host latency.** The 16 ms default FTDI latency timer dominated every bridge round
   trip (336 ms per round of the concurrent demo, 62 ms at 1 ms).

## Limits

- An FPGA is not the ASIC: timing (+11.5 ns slack at 40 MHz here, +7.3 ns in the
  slow corner of the ASIC), pads and the reset and clock paths differ. The test checks
  the logic and its interaction with real devices, not the silicon.
- Host bandwidth: every frame crosses USB-UART and the PS, so the host refills the
  4-word FIFOs only every few milliseconds. The demos keep the protocols within that
  rate (4-byte chunks, 2400 baud in the concurrent demo).
- SPI was tested in loopback only (no SPI device with pins was available), SWD not on
  hardware.
- The bridge bit-bangs the host SPI at about 670 kHz, well below the chip's limit of
  5 MHz for firmware hosts ([isa.md](isa.md), Section 3.7).

## Captures

PulseView files (sigrok), FX2-based 8-channel analyzer:

| File | Channels | Rate |
|---|---|---|
| `fpga/uart_loopback.sr` | D0 CS_n, D1 SCK, D2 MOSI, D3 MISO (host SPI), D4 rst_n, D5 UART | 8 MHz |
| `fpga/i2c_lsm6dsl.sr` | D0..D4 host SPI and rst_n, D5 SDA, D6 SCL | 4 MHz |
| `fpga/concurrent.sr` | D0 SPI SCK, D1 SPI CS, D3 UART, D4 rst_n, D5 SDA, D6 SCL | 4 MHz |
