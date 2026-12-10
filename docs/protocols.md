# Protocol support

This document lists the protocols the chip supports, how strong the evidence for each one
is, and which protocols are possible, planned or out of reach with the frozen hardware
(tag `rtl-freeze`). It is the plan for the remaining work and the source for the
write-up.

Hardware limits that decide most of what follows (details in `docs/isa.md`):

- 4 state machines (SMs), one shared instruction memory of **64 words**
- one scratch register (`x`) per SM, plus OSR and ISR
- TX and RX FIFO of **4 words** (32 bit) per SM
- system clock **40 MHz**, fractional clock divider per SM (16.8)
- 2-flop input synchronizer and registered outputs (isa.md 3.7)
- host access over SPI (`src/host_ctrl.v`)
- shared 24-bit cycle counter, read with `in cnt, n`

## 1. Evidence tiers

| Tier | Meaning | Required evidence |
|------|---------|-------------------|
| **1** | Shown to work | Program; ISS test against a device model; RTL core test against a device model; lockstep; system test (SPI host to pins) in `test/test.py`, which CI also runs on the gate-level netlist |
| **1-** | Shown to work in RTL | As tier 1, without the system/gate-level test |
| **2** | Written and modelled | Program and ISS test against a device model; no RTL evidence yet |
| **3** | Feasible on paper | No program; resource and timing analysis shows it fits |
| **X** | Out of reach | Analysis shows the hardware cannot do it; the reason is given |

A protocol moves up only when the missing evidence exists in the repository and passes
in CI.

## 2. Current status

| Protocol | Program | Tier | ISS + device | RTL core + device | Lockstep | System + GL |
|----------|---------|------|--------------|-------------------|----------|-------------|
| UART TX / RX 8N1 | `uart_tx`, `uart_rx` (+ `_wrap`) | **1** | `test_iss_programs.py` | `test_core.py`: single SM, two SMs concurrent, different speeds, loopback | `test_lockstep.py` | `test_uart_via_spi`, `test_uart_loopback_via_spi`, `test_uart_loopback_v2_via_spi` |
| SPI master, mode 0 | `spi_master` | **1** | `test_iss_programs.py` | `test_spi.py`: write/read, CS framing, max speed, CLKDIV 8 and 60 | `test_lockstep.py` | `test_spi_flash_via_spi`, `test_spi_max_speed_via_spi` |
| I2C master | `i2c_master` | **1** | `test_iss_programs.py` | `test_i2c.py`: write/read, NACK, clock stretching | `test_lockstep.py` | `test_i2c_eeprom_via_spi`, `test_i2c_stretch_nack_via_spi` |
| 1-Wire master | `onewire` | **1-** | `test_onewire.py` | `test_onewire.py`: Read ROM, scratchpad, no device, worst-case device, timing margins | `test_lockstep.py` | missing |
| WS2812 | `ws2812` | **1-** | `test_ws2812.py` | `test_ws2812.py`: chain, two chains concurrent, two updates | `test_lockstep.py` | missing |
| HDMI-CEC initiator | `cec` | **1-** | `test_cec.py` | `test_cec.py`: directed frame, polling, broadcast with two followers | `test_lockstep.py` | missing |

Lockstep (`test/lockstep/`) runs every program in `tools/programs/` against the
ISS with random pins and host traffic, without device models. It checks that RTL and
ISS agree; the device-model tests check that the waveform is correct.

## 3. Resources and speed

Instruction counts are words of the shared 64-word memory. Speeds are for the 40 MHz
system clock.

| Program | Words | Pins | Ticks per bit | Speed | Notes |
|---------|-------|------|---------------|-------|-------|
| `uart_tx` / `uart_tx_wrap` | 11 / 10 | 1 | 8 | 115200 baud with fractional CLKDIV; 5 Mbaud at CLKDIV 1 (not tested) | |
| `uart_rx` / `uart_rx_wrap` | 13 / 10 | 1 | 16 | 2.5 Mbaud at CLKDIV 1 (not tested) | back-to-back frames, framing error drops the byte |
| `spi_master` | 17 | 4 | 6 | 6.67 MHz SCK (tested in core, system and gate-level simulation) | mode 0 only; CS on a uio pin with pull-up |
| `i2c_master` | 26 | 2 | 10 | 100 kHz (tested); 400 kHz expected at CLKDIV 10 (not tested) | open drain, clock stretching, repeated START |
| `onewire` | 25 | 1 | 1 us tick | standard speed | reset/presence, byte read/write |
| `ws2812` | 14 | 1 | 15 | 889 kHz | bit timing exact across LED boundaries |
| `cec` | 20 | 1 | 50 us tick | CEC timing (2.4 ms bit) | arbitration loss visible to the host |
| `spi_master_v2` | 13 | 4 | 5 | 8 MHz SCK at CLKDIV 1 (tested in ISS and core) | mode 0; side-set drives SCK and CS |
| `i2c_master_v2` | 19 | 2 | 9 | 100 kHz and 400 kHz settings (tested in ISS); CLKDIV 1, 8, 60 in core | side-set drives SCL (open drain), wrap, `release_on_disable` releases the bus |
| `uart_sniff` | 11 | 1 | 16 | as `uart_rx_wrap` | time stamp per byte; no pin driven |
| `pulse_capture` | 9 | 1 | - | 25 ns resolution at CLKDIV 1 | time stamp per edge; the host must read faster than edges arrive (4-word RX FIFO) |

Programs that fit together in the 64 words, one per SM:

- UART TX + UART RX + SPI + I2C (wrap versions): 10 + 10 + 17 + 26 = **63** words.
  All three required protocols run at the same time.
- UART TX + UART RX + WS2812 + 1-Wire: 10 + 10 + 14 + 25 = 59 words.

## 4. Planned and analysed protocols

### 4.1 Completing the required protocols

| Protocol | Tier now | Work |
|----------|----------|------|
| SPI master, system test | 1 | Done: `test_spi_flash_via_spi`, `test_spi_max_speed_via_spi` (RTL and gate level) |
| I2C master, system test | 1 | Done: `test_i2c_eeprom_via_spi`, `test_i2c_stretch_nack_via_spi` (RTL and gate level) |
| SPI modes 1, 2, 3 | - | Program variants: SCK idle level and the order of the shift and sample phases change. Same structure as `spi_master` |
| I2C 400 kHz | 1- (100 kHz) | Test the existing program at CLKDIV 10. The program needs CLKDIV >= 4 (header of `i2c_master.haay`) |

### 4.2 Protocols named in the challenge

| Protocol | Target tier | Analysis |
|----------|-------------|----------|
| **PS/2** (device to host, host to device) | 2 | The device drives the clock (10-16.7 kHz): `wait 0 pin CLK`, `in pins, 1`, about 6 words for receive. Host-to-device requests pull CLK low (inhibit) and then DATA, both open drain through `pindirs` as in `i2c_master` |
| **JTAG** | 2 | Like `spi_master` with a TMS output: TCK, TMS, TDI out, TDO in (4 pins). TMS and TDI come from the host word. Estimate 15-20 words, TCK up to 6.67 MHz |
| **SWD** | 3 | SWDCLK out, SWDIO bidirectional with a turnaround cycle; direction through `pindirs` as in `i2c_master`. The host builds the request and checks ACK and parity |
| **USB low speed, TX** | 3 | 1.5 Mbit/s = 26.67 clocks per bit (fractional CLKDIV). Bit stuffing needs a run counter that the SM does not have next to its bit counter (one `x` register), so the host encodes NRZI and stuffing and sends D+/D- pairs; the SM runs `out pins, 2`. Open question: whether the SPI host link sustains 3 Mbit/s of pin data |
| **USB low speed, RX / enumeration** | X | A device must answer a host packet within a few bit times (USB 2.0, 7.1.18). Decoding, checking and answering through the SPI host cannot meet that |
| **CAN 2.0A, TX** | 3 | 500 kbit/s = 80 clocks per bit. The host inserts the stuff bits. Arbitration (reading back each bit while sending) fits the `out pindirs` / `in pins` pattern of `cec` |
| **CAN, RX** | 3 / X | Bit resynchronisation on edges and destuffing in one SM with one register is not shown to fit. Possible form: raw bit sampling with `cnt` time stamps, decoded by the host. Needs analysis |
| **10BASE-T Ethernet** | X | Manchester code at 10 Mbit/s is 20 Mbaud: 2 clocks per half bit at 40 MHz. The shortest frame is 512 bits plus 64 bits of preamble; the TX FIFO holds 128 half bits (64 data bits), and the SPI host link cannot supply 20 Mbit/s. Only link pulses (NLP) are possible |

### 4.3 What the architecture adds

| Feature | Target tier | Description |
|---------|-------------|-------------|
| Required protocols concurrently | 1 | UART TX, UART RX, SPI and I2C on four SMs at once (63 of 64 words), as a system test |
| Pulse and frequency measurement | 1- | `pulse_capture.haay` (9 words): `in cnt` at both edges of one input; the differences are the high time, low time and period in clocks (25 ns), modulo 2^24. Exact at CLKDIV 1 for pulses of at least 4 clocks high and 3 low. ISS: `test_pulse_capture.py`; RTL core: `test_pulse_capture.py`, including two SMs on one time axis and the counter wrap; lockstep |
| Time-stamped protocol sniffer | 1- | `uart_sniff.haay` (11 words): one word per UART byte, `[31:24]` the byte and `[23:0]` the cycle counter one tick after the start bit, with the bit timing of `uart_rx_wrap.haay`. Several SMs listen to several lines and the host merges their words by time; start bits more than one tick apart are always in order. ISS: `test_uart_sniff.py`; RTL core: `test_uart_sniff.py` (both directions of a link, merged across the counter wrap); lockstep |
| Reprogramming while running | 1 | IMEM writes while other SMs run (isa.md 3.2); covered by lockstep |

## 5. Order of work

1. System tests for SPI and I2C in `test/test.py` (done: the required protocols are
   tier 1, with gate-level evidence), then 1-Wire, WS2812 and CEC.
2. SPI modes 1-3 and I2C at 400 kHz.
3. PS/2 and JTAG.
4. Concurrent system test (UART TX + RX + SPI + I2C) and the `cnt` measurement demo.
5. FPGA run of the required protocols against real devices.
6. Analysis for SWD, USB low-speed TX and CAN; programs where the analysis shows they fit.

The RTL is frozen. A protocol that turns out to need a hardware change is documented
here with the reason; a change is considered only for a required protocol and only
until 20 December 2026.
