# Protocol support

This document lists the protocols the chip supports, how strong the evidence for each one
is, and which protocols are possible or out of reach with the frozen hardware (tag
`rtl-freeze`). It is the source for the [write-up](writeup.md).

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
| SPI master, modes 0-3 | `spi_master` (mode 0), `spi_mode1`, `spi_mode2`, `spi_mode3` | **1** | `test_iss_programs.py`: all four modes at CLKDIV 1, 2, 8 against a mode-aware slave that also checks the master; wrong-mode pairs fail; slave output delay tolerance | `test_spi.py`: write/read, CS framing, max speed, CLKDIV 8 and 60; modes 1-3 at CLKDIV 1 and 8 | `test_lockstep.py` | `test_spi_flash_via_spi`, `test_spi_max_speed_via_spi`, `test_spi_mode1_via_spi`, `test_spi_mode2_via_spi`, `test_spi_mode3_via_spi` |
| I2C master, Standard-mode and Fast-mode | `i2c_master` (100 kHz), `i2c_master_fast` (400 kHz) | **1** | `test_iss_programs.py`: write/read, NACK, clock stretching; bus timing against UM10204 Table 10 (`tools/i2c_timing.py`) | `test_i2c.py`: write/read, NACK, clock stretching; `test_i2c_fast_mode_400k` with Fast-mode timing | `test_lockstep.py` | `test_i2c_eeprom_via_spi`, `test_i2c_stretch_nack_via_spi`, `test_i2c_fast_mode_via_spi` (timing measured at the pads) |
| 1-Wire master | `onewire` | **1** | `test_onewire.py` | `test_onewire.py`: Read ROM, scratchpad, no device, worst-case device, timing margins | `test_lockstep.py` | `test_onewire_via_spi` (worst-case device, fast tick) |
| WS2812 | `ws2812` | **1** | `test_ws2812.py` | `test_ws2812.py`: chain, two chains concurrent, two updates | `test_lockstep.py` | `test_ws2812_via_spi` |
| HDMI-CEC initiator | `cec` | **1** | `test_cec.py` | `test_cec.py`: directed frame, polling, broadcast with two followers | `test_lockstep.py` | `test_cec_via_spi` (fast tick) |
| PS/2 host (device to host, host to device) | `ps2_host` | **1** | `test_ps2.py`: devices at 10 and 16.7 kHz, DATA changing 5 us after the edge, CLKDIV 40 and 400; parity error and RX overflow visible; commands with ACK and 0xFA answer; no ACK; inhibit >= 100 us; interrupted frame resent | `test_ps2.py`: receive at 16.7 kHz with worst-case DATA timing and a parity error; command with ACK and answer, inhibit measured (128 us); no ACK; interrupted frame resent | `test_lockstep.py` | `test_ps2_via_spi`, `test_ps2_interrupt_via_spi` (fast tick) |
| JTAG master (IEEE 1149.1) | `jtag` | **1** | `test_jtag.py`: IDCODE at CLKDIV 1, 2, 8; IR capture and BYPASS; USER register write/read; chain of two TAPs; ten IDCODE reads in one stream; padding in Test-Logic-Reset; TCK timing; TMS/TDI setup and hold measured; TDO output delay tolerance | `test_jtag.py`: IDCODE with TCK timing and setup/hold, USER register at CLKDIV 8, chain of two TAPs | `test_lockstep.py` | `test_jtag_chain_via_spi` (CLKDIV 1, TCK 6.67 MHz) |
| SWD host (Arm Serial Wire Debug) | `swd` | **1** | `test_swd.py`: line reset, JTAG-to-SWD switch, DPIDR at CLKDIV 1, 2, 8; DP write/read, posted AP access, WAIT, FAULT, parity; SWCLK timing; target output delay tolerance | `test_swd.py`: DPIDR with SWCLK timing at CLKDIV 1, DP/AP access with WAIT at CLKDIV 8 | `test_lockstep.py` | `test_swd_via_spi` (CLKDIV 1, SWCLK 5 MHz) |
| CAN 2.0A transmitter (host-encoded) | `can_tx` | **1** | `test_can.py`: frames with 0-8 data bytes, two frames back to back, bit rate, a stuff bit right after the CRC; CRC-15 against its published check value | `test_can.py`: frames at 500 kbit/s | `test_lockstep.py` | `test_can_tx_via_spi` |
| NEC infrared remote (flexibility trial) | `nec_tx` | **1** | `test_nec.py`: frames and repeat codes; 38 kHz carrier period and duty; word and program mutations | `test_nec.py`: frame and repeat code (CLKDIV 10) | `test_lockstep.py` | `test_nec_ir_via_spi` (real 38 kHz in RTL, CLKDIV 10 at gate level); [sigrok `ir_nec`](trial/nec_sigrok.log) |
| I2S transmitter (flexibility trial) | `i2s_tx` | **1** | `test_i2s.py`: eight stereo frames without a gap, 48 kHz, LRCLK one BCLK before the MSB, program mutations | `test_i2s.py`: eight frames | `test_lockstep.py` | `test_i2s_via_spi`; [sigrok `i2s`](trial/i2s_sigrok.log) |
| S/PDIF transmitter (flexibility trial) | `spdif_tx` | **1** | `test_spdif.py`: 16 subframes, preambles B/M/W, parity, channel status, 32 kHz measured on the pin, word and program mutations | `test_spdif.py`: subframes | `test_lockstep.py` | `test_spdif_via_spi` (host writes by the clock); [sigrok `spdif`](trial/spdif_sigrok.log) |
| MDIO, clause 22 (flexibility trial 2) | `swd`, unchanged | **1** (GL pending) | `test_mdio.py`: PHY ID read, write and read back, no PHY at the address; MDC width at the pin; word and program mutations | `test_mdio.py`: read, write, absent PHY | `test_lockstep.py` | `test_mdio_via_spi` (1.67 MHz); [sigrok `mdio`](trial/mdio_sigrok.log) |
| LIN 2.x master (flexibility trial 2) | `can_tx` and `uart_rx_wrap`, unchanged | **1** (GL pending) | `test_lin.py`: 1-8 data bytes, enhanced and classic checksum, slave 2 % off, no response; 19200 bit/s measured on the pin; word and program mutations | `test_lin.py`: two frames (6.5 times faster) | `test_lockstep.py` | `test_lin_master_via_spi` (19200 bit/s in RTL, 6.5 times faster at gate level); [sigrok `lin`](trial/lin_sigrok.log) |
| NES controller (flexibility trial 2) | `nes_pad` | **1** (GL pending) | `test_nes.py`: each button alone and seven combinations; program mutations | `test_nes.py`: five reads | `test_lockstep.py` | `test_nes_via_spi`; [sigrok `nes_gamepad`](trial/nes_sigrok.log) |
| RC-6 infrared remote, mode 0 (flexibility trial 2) | `nec_tx`, unchanged | **1** (GL pending) | `test_rc6.py`: frames, toggle bit; 36 kHz carrier period and duty; word and program mutations | `test_rc6.py`: two frames (CLKDIV 10) | `test_lockstep.py` | `test_rc6_ir_via_spi` (real 36 kHz in RTL, CLKDIV 10 at gate level); [sigrok `ir_rc6`](trial/rc6_sigrok.log), on the envelope |
| EM4100 RFID tag (flexibility trial 2) | `spdif_tx`, unchanged | **1** (GL pending) | `test_em4100.py`: three repetitions without a gap, all parity bits; 512 us per bit measured on the pin; word and program mutations | `test_em4100.py`: three repetitions (256 times faster) | `test_lockstep.py` | `test_em4100_tag_via_spi` (real rate in RTL, 256 times faster at gate level); [sigrok `em4100`](trial/em4100_sigrok.log) |
| TDM audio transmitter (flexibility trial 2) | `tdm_tx` | **1** (GL pending) | `test_tdm.py`: four frames of 8 slots without a gap, 8 kHz measured on the pin, underrun; word and program mutations | `test_tdm.py`: four frames | `test_lockstep.py` | `test_tdm_via_spi`; [sigrok `tdm_audio`](trial/tdm_sigrok.log) |

GL pending: the whole-chip test passes on the RTL; the gate-level run follows with the next
GDS run on `main`.

Lockstep (`test/lockstep/`) runs every program in `tools/programs/` against the
ISS with random pins and host traffic, without device models. It checks that RTL and
ISS agree; the device-model tests check that the waveform is correct.

Fast tick: the 1-Wire, CEC and PS/2 programs depend only on the tick, and a message takes
milliseconds. Their system tests run at a smaller CLKDIV (4 instead of 40 for 1-Wire,
50 instead of 2000 for CEC, 4 instead of 40 for PS/2) and the device model sees time scaled by the same factor, so
the gate-level run stays short. The real CLKDIV values run in the RTL core tests.
The NEC system test runs the real 38 kHz carrier in RTL (one frame is 2.7 million clocks)
and CLKDIV 10 at gate level, with the same program and words. LIN, RC-6 and EM4100 are done
the same way.

## 3. Resources and speed

Instruction counts are words of the shared 64-word memory. Speeds are for the 40 MHz
system clock.

| Program | Words | Pins | Ticks per bit | Speed | Notes |
|---------|-------|------|---------------|-------|-------|
| `uart_tx` / `uart_tx_wrap` | 11 / 10 | 1 | 8 | 115200 baud with fractional CLKDIV; 5 Mbaud at CLKDIV 1 (not tested) | |
| `uart_rx` / `uart_rx_wrap` | 13 / 10 | 1 | 16 | 2.5 Mbaud at CLKDIV 1 (not tested) | back-to-back frames, framing error drops the byte |
| `spi_master` | 17 | 4 | 6 | 6.67 MHz SCK (tested in core, system and gate-level simulation) | mode 0; CS on a uio pin with pull-up |
| `spi_mode1` / `spi_mode3` | 17 | 4 | 7 | 5.71 MHz SCK at CLKDIV 1 (tested in core, system and gate-level simulation) | CPHA 1: one tick more than mode 0, because MISO changes on the leading edge and reaches the SM 3 clocks later; mode 3 needs SCK on a uio pin with pull-up |
| `spi_mode2` | 17 | 4 | 6 | 6.67 MHz SCK at CLKDIV 1 (tested in core, system and gate-level simulation) | mode 0 with the SCK levels swapped; SCK on a uio pin with pull-up |
| `i2c_master` | 26 | 2 | 10 | 100 kHz at CLKDIV 40: meets Standard-mode (t_LOW 5.0 us, t_HIGH 5.0 us) | open drain, clock stretching, repeated START. At 400 kHz t_LOW is 1.25 us, below the Fast-mode minimum of 1.3 us: use `i2c_master_fast` |
| `i2c_master_fast` | 26 | 2 | 10 | 400 kHz at CLKDIV 10: meets Fast-mode (t_LOW 1.5 us, t_HIGH 1.0 us; measured in ISS, core and at the chip pads) | `i2c_master` with SCL 6 ticks low and 4 high in the bit loop |
| `onewire` | 25 | 1 | 1 us tick | standard speed | reset/presence, byte read/write |
| `ws2812` | 14 | 1 | 15 | 889 kHz | bit timing exact across LED boundaries |
| `cec` | 20 | 1 | 50 us tick | CEC timing (2.4 ms bit) | arbitration loss visible to the host |
| `spi_master_v2` | 13 | 4 | 5 | 8 MHz SCK at CLKDIV 1 (tested in ISS and core) | mode 0; side-set drives SCK and CS |
| `i2c_master_v2` | 19 | 2 | 9 | 100 kHz and 400 kHz settings (tested in ISS); CLKDIV 1, 8, 60 in core | side-set drives SCL (open drain), wrap, `release_on_disable` releases the bus; BYTE data in host word bits [30:22] (v1 programs: [29:21]) |
| `uart_sniff` | 11 | 1 | 16 | as `uart_rx_wrap` | time stamp per byte; no pin driven |
| `pulse_capture` | 9 | 1 | - | 25 ns resolution at CLKDIV 1 | time stamp per edge; the host must read faster than edges arrive (4-word RX FIFO) |
| `ps2_host` | 23 | 2 | - | device clock 10-16.7 kHz, CLKDIV 40 (1 us tick) | open drain; entry points `rx` and `tx`; the host checks start, stop and parity; after a command one word: 0x7FFFFFFF ACK, 0xFFFFFFFF no ACK |
| `jtag` | 12 | 4 | 6 | TCK 6.67 MHz at CLKDIV 1 (tested in ISS, core and system simulation) | 16 TCK cycles per host word, TDO bits in the RX word; the target must change TDO within 25 ns of the falling edge at CLKDIV 1 (150 ns at CLKDIV 2, 900 ns at CLKDIV 8) |
| `swd` | 11 | 2 | 8 | SWCLK 5 MHz at CLKDIV 1 (tested in ISS, core and system simulation) | 1..32 SWCLK cycles per host word, samples in the RX word; the target must drive SWDIO within 75 ns of the rising edge at CLKDIV 1 (250 ns at CLKDIV 2, 1300 ns at CLKDIV 8) |
| `can_tx` | 7 | 1 | 8 | 500 kbit/s at CLKDIV 10 | the host computes CRC-15 and the stuff bits and writes 2..27 bits per word |
| `nec_tx` | 9 | 1 | - | 38 kHz carrier, 1/3 duty, at CLKDIV 350 + 225/256 | one host word per (mark, space) pair; any pulse-distance IR protocol |
| `i2s_tx` | 24 | 3 | 6 | BCLK 1.536 MHz, 48 kHz stereo at CLKDIV 4 + 87/256 | one host word per 16-bit stereo frame |
| `spdif_tx` | 9 | 1 | 2 per half-cell | 32 kHz exactly (4.096 MHz half-cells) at CLKDIV 4 + 226/256 | the host writes biphase-mark half-cells, 32 per word; it must supply a word every 7.8 us |
| `nes_pad` | 11 | 3 | 12 us | 83 kHz clock, one read in 0.12 ms, at CLKDIV 40 | one host word per read, the eight buttons in one RX word |
| `tdm_tx` | 9 | 3 | 4 | bit clock 1.024 MHz, 8 slots of 16 bits at 8 kHz, at CLKDIV 9 + 196/256 | side-set drives the clock; the host word holds the sync and data level of each bit; it must supply a word every 15.6 us |

Programs that run a second protocol with other host words, unchanged:

| Program | Also runs | Setting |
|---------|-----------|---------|
| `swd` | MDIO clause 22 | CLKDIV 3: MDC 1.67 MHz, high 225 ns, low 375 ns (CLKDIV 2 would give 150 ns high, below the 160 ns minimum) |
| `can_tx` + `uart_rx_wrap` | LIN 2.x master | 19200 bit/s at CLKDIV 260 + 107/256 and 130 + 53/256; the header is a bit sequence, the response is received as UART bytes |
| `nec_tx` | RC-6 mode 0 | 36 kHz carrier at CLKDIV 370 + 95/256; the host merges the Manchester halves into (mark, space) pairs |
| `spdif_tx` | EM4100 | 256 us per half bit at CLKDIV 5120; the host writes the Manchester levels, four words per tag code |

Programs that fit together in the 64 words, one per SM:

- UART TX + UART RX + SPI + I2C (wrap versions): 10 + 10 + 17 + 26 = **63** words.
  All three required protocols run at the same time.
- The same with the side-set programs: 10 + 10 + 13 (`spi_master_v2`) + 19
  (`i2c_master_v2`) = 52 words.
- UART TX + UART RX + WS2812 + 1-Wire: 10 + 10 + 14 + 25 = 59 words.

Host word formats differ between program families: the I2C BYTE command carries its 9
bits in [29:21] for `i2c_master` and `i2c_master_fast`, and in [30:22] for
`i2c_master_v2`. The host software selects the format with the program it loads.

### 3.1 SPI: slave output delay

How long after its driving SCK edge the slave may change MISO and still be read
correctly (ISS, chip-level latencies; `test_spi_output_delay_tolerance`). The same for all
four modes:

| CLKDIV | SCK (mode 0/2, mode 1/3) | Slave output delay t_V |
|--------|--------------------------|------------------------|
| 1 | 6.67 / 5.71 MHz | < 1 clock (25 ns); typical SPI flash: 6-8 ns |
| 2 | 3.33 / 2.86 MHz | up to 125 ns |
| 8 | 833 / 714 kHz | up to 875 ns |

### 3.2 I2C: bus timing

`tools/i2c_timing.py` measures t_LOW, t_HIGH, t_HD;STA, t_SU;STA, t_SU;STO, t_BUF, t_SU;DAT
and the SCL period against the minimums of UM10204 Table 10. The lines in the model have
ideal edges; the margins (`i2c_master_fast` at 400 kHz: t_LOW +200 ns, t_HIGH +400 ns) are
what is left for the rise time of a real bus (up to 300 ns in Fast-mode).

## 4. Planned and analysed protocols

### 4.1 Completing the required protocols

| Protocol | Tier now | Work |
|----------|----------|------|
| SPI master, system test | 1 | Done: `test_spi_flash_via_spi`, `test_spi_max_speed_via_spi` (RTL and gate level) |
| I2C master, system test | 1 | Done: `test_i2c_eeprom_via_spi`, `test_i2c_stretch_nack_via_spi` (RTL and gate level) |
| SPI modes 1, 2, 3 | 1 | Done: `spi_mode1/2/3.haay`, same host words as `spi_master` (ISS, core, system and gate level) |
| I2C 400 kHz | 1 | Done: `i2c_master_fast.haay` meets Fast-mode timing (ISS, core, system and gate level); `i2c_master` at 400 kHz does not (t_LOW) |

### 4.2 Protocols named in the challenge

| Protocol | Target tier | Analysis |
|----------|-------------|----------|
| **PS/2** (device to host, host to device) | 1 | Done: `ps2_host.haay` (23 words), see section 2. Receive is 6 words; sending pulls CLK low for 128 us (inhibit), then DATA (request to send), both open drain through `pindirs` |
| **JTAG** | 1 | Done: `jtag.haay` (12 words), see section 2. TDI and TMS come from the host word (2 bits per TCK cycle), TCK from `set`, TDO goes into the RX word. The host builds the TMS/TDI sequence (`JtagSeq`, `pack_words` in `test/common/models/jtag.py`) |
| **SWD** | 1 | Done: `swd.haay` (11 words), see section 2. One host word drives or releases SWDIO for 1..32 SWCLK cycles, so the host checks the ACK before the data phase and builds the request and parity (helpers in `test/common/models/swd.py`). Not tried against a real target |
| **USB low speed, TX** | 3 | 1.5 Mbit/s = 26.67 clocks per bit (fractional CLKDIV). Bit stuffing needs a run counter that the SM does not have next to its bit counter (one `x` register), so the host encodes NRZI and stuffing and sends D+/D- pairs; the SM runs `out pins, 2`. Open question: whether the SPI host link sustains 3 Mbit/s of pin data |
| **USB low speed, RX / enumeration** | X | A device must answer a host packet within a few bit times (USB 2.0, 7.1.18). Decoding, checking and answering through the SPI host cannot meet that |
| **CAN 2.0A, TX** | 1 | Done: `can_tx.haay` (7 words); the host computes CRC-15 and bit stuffing (`test/common/models/can.py`) and writes the finished bit sequence, 2..27 bits per word; 500 kbit/s at CLKDIV 10 with a constant bit period across word boundaries. Tests: ISS (`test_can.py`), RTL core (`test_can.py`), system (`test_can_tx_via_spi`); the model decodes the pin waveform and checks stuffing, CRC, fixed-form bits, EOF and bit boundaries. No arbitration or ACK sampling |
| **CAN, RX** | 3 / X | Bit resynchronisation on edges and destuffing in one SM with one register is not shown to fit. Possible form: raw bit sampling with `cnt` time stamps, decoded by the host. Needs analysis |
| **10BASE-T Ethernet** | X | Manchester code at 10 Mbit/s is 20 Mbaud: 2 clocks per half bit at 40 MHz. The shortest frame is 512 bits plus 64 bits of preamble; the TX FIFO holds 128 half bits (64 data bits), and the SPI host link cannot supply 20 Mbit/s. Only link pulses (NLP) are possible |

### 4.3 What the architecture adds

| Feature | Target tier | Description |
|---------|-------------|-------------|
| Required protocols concurrently | 1 | UART TX, UART RX (115200 baud), SPI (6.67 MHz) and I2C (400 kHz) on four SMs at once, 63 of 64 words, each against its own device. Data correct and timing as when running alone: SCK period exactly 6 clocks inside every SPI byte, UART TX edges on the bit grid (within the fractional divider's clock), I2C within Fast-mode limits at the pads. System: `test_four_protocols_concurrently_via_spi` (RTL and gate level) |
| Pulse and frequency measurement | 1 | `pulse_capture.haay` (9 words): `in cnt` at both edges of one input; the differences are the high time, low time and period in clocks (25 ns), modulo 2^24. Exact at CLKDIV 1 for pulses of at least 4 clocks high and 3 low. ISS: `test_pulse_capture.py`; RTL core: `test_pulse_capture.py`, including two SMs on one time axis and the counter wrap; lockstep; system: `test_pulse_capture_via_spi` (shortest pulses, input on a uio pin) |
| Time-stamped protocol sniffer | 1 | `uart_sniff.haay` (11 words): one word per UART byte, `[31:24]` the byte and `[23:0]` the cycle counter one tick after the start bit, with the bit timing of `uart_rx_wrap.haay`. Several SMs listen to several lines and the host merges their words by time; start bits more than one tick apart are always in order. ISS: `test_uart_sniff.py`; RTL core: `test_uart_sniff.py` (both directions of a link, merged across the counter wrap); lockstep; system: `test_uart_sniff_via_spi` (both directions of a link at 115200 baud, two start bits 30 clocks apart stay in order) |
| Reprogramming while running | 1 | IMEM writes while other SMs run (isa.md 3.2); covered by lockstep |
| Real devices | 1 | On a Zybo Z7-20 FPGA, the unchanged RTL read five I2C sensors and ran I2C, SPI, UART TX and UART RX on four SMs at once ([fpga.md](fpga.md)) |
| Protocols drawn at random after the freeze | 1 | A public random number picked NEC infrared, I2S and S/PDIF from a list committed in advance; all three were written for the frozen chip within 72 hours ([flexibility_trial.md](flexibility_trial.md)). Round 2 drew six more (MDIO, LIN master, NES controller, RC-6, EM4100, TDM audio); four of them run with existing programs ([flexibility_trial_2.md](flexibility_trial_2.md)) |

## 5. Order of work

1. Done before the freeze (9 December): UART, SPI and I2C at tier 1 with gate-level
   evidence; the concurrent system test of the required protocols.
2. Done after the freeze, as programs only: SPI modes 1-3; I2C Fast-mode with measured bus
   timing; side-set programs; pulse measurement and the time-stamped sniffer; system tests
   for 1-Wire, WS2812, CEC; PS/2, JTAG, SWD and CAN TX.
3. Done: formal proofs with SymbiYosys and netlist equivalence with eqy
   ([formal.md](formal.md)).
4. Done: FPGA run against real devices ([fpga.md](fpga.md)).
5. Done: the flexibility trial, three protocols drawn at random
   ([flexibility_trial.md](flexibility_trial.md)).
6. Round 2 of the trial, six more protocols: all run on the RTL, gate level pending
   ([flexibility_trial_2.md](flexibility_trial_2.md)).

The RTL is frozen. A protocol that would need a hardware change is documented here with
the reason.
