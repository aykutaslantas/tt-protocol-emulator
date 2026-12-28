# Flexibility trial, round 2

Round 1 ([flexibility_trial.md](flexibility_trial.md)) drew three protocols; all three were
written for the frozen chip within 72 hours. Round 2 draws six more, from a new list of
twelve: six of the seven candidates round 1 did not draw, and six new ones. Three of the
candidates make the chip receive (SSI, NES controller, the Microwire read), which round 1
did not test.

Every candidate has a decoder in the sigrok release we run (sigrok-cli 0.7.2,
libsigrokdecode 0.5.3, checked with `sigrok-cli -L` before this commit). SAE J1850 VPW, a
round-1 candidate, is left out for that reason: its decoder is newer than that release.

This file is committed before the draw. Its git history and GitHub's push record show
that the list and the rules did not change after the random number was known.

## 1. Rules

The rules of round 1 apply (section 1 of [flexibility_trial.md](flexibility_trial.md)):
frozen chip (nothing under `src/` or in `info.yaml` changes), only programs, host code,
device models, tests and documentation are added, the assembler and the ISS may only get
listed bug fixes, device models are written from the protocol's specification, and every
drawn protocol is published with its result.

- **Window.** From the draw (round time, 24 Dec 2026 12:00 UTC) to 29 Dec 2026 12:00 UTC
  (5 days). Work after the window is reported as LATE.
- **Scope.** Each candidate has a minimum scope in section 2, fixed now. Anything less is
  PARTIAL.
- **Pass criteria** as in round 1 (section 4 there): program fits the 64-word memory alone;
  ISS test and RTL core test against the device model; whole-chip system test through SPI
  in CI; the system test's waveform decoded by the sigrok decoder named below with the
  expected values and no decoder warnings (log committed); the system test passes at gate
  level in the next GDS run on main.

## 2. Candidates

Index | Protocol | Minimum scope | Independent decoder (sigrok)
------|----------|---------------|------------------------------
0 | RC-5 infrared remote | Transmit RC-5 frames (Manchester, toggle bit) with the 36 kHz carrier | `ir_rc5` (on the demodulated envelope)
1 | DMX512 | Transmit a packet: break, mark-after-break, start code and at least 32 slots at 250 kbit/s | `dmx512`
2 | LIN 2.x master | Send a header (break, sync 0x55, protected ID with parity) and read a slave response with the enhanced checksum; the host computes and checks the checksum | `lin`
3 | Wiegand 26-bit | Transmit 26-bit card frames on D0/D1 with parity bits | `wiegand`
4 | DALI | Send a forward frame (16 bits, Manchester, 1200 bit/s) and receive a backward frame (8 bits) | `dali`
5 | MDIO, clause 22 | Write and read a PHY register: preamble, start, opcode, addresses, turnaround with the bus released, 16 data bits | `mdio`
6 | RC-6 infrared remote, mode 0 | Transmit mode-0 frames (leader, start bit, three mode bits, double-length trailer bit, 8-bit address, 8-bit command) with the 36 kHz carrier | `ir_rc6` (on the demodulated envelope)
7 | TDM audio | Transmit frames of 8 slots of 16 bits with a frame sync pulse, at least 4 frames without a gap | `tdm_audio`
8 | EM4100 RFID tag | Transmit a tag's 64-bit code (9 header ones, 10 rows of 4 data bits with row parity, 4 column parity bits, a stop bit), Manchester coded at 125 kHz / 64, at least 3 repetitions | `em4100`
9 | Microwire EEPROM (93C46 type) | Write a 16-bit word to an EEPROM model and read it back: start bit, opcode, address, data; at least 2 addresses | `microwire`
10 | SSI absolute encoder, 32-bit | Read a 32-bit position from an encoder model: clock burst, data sampled on the clock, monoflop pause; at least 4 reads with different positions | `ssi32`
11 | NES controller | Latch and read the 8 buttons of a controller model, at least 4 reads with different button states | `nes_gamepad`

## 3. Draw

- Source: the drand League of Entropy mainnet, default chain
  (chain hash `8990e7a9aaed2ffed73dbd7092123d6f289930540d7651336225dc172e51b2ce`,
  period 30 s, genesis 1595431050), as in round 1.
- Round **6756086**, emitted at 2026-12-24 12:00:00 UTC.
- Its `randomness` field goes into `tools/trial_draw_2.py`, which picks six distinct
  indices from section 2, 8 hex characters per pick, modulo the candidates left. Anyone can
  rerun it with the published value from `https://api.drand.sh/public/6756086`.

## 4. Results

### Draw (24 Dec 2026, 12:00 UTC)

- Round 6756086, randomness
  `1cbf7b5cdf191277999863f5773a6bd60d350ad2535c7c432b6093167bdd8e24`
  (equal to SHA-256 of the round's signature, as the default chain defines it).
- `python3 tools/trial_draw_2.py <randomness>` picks, in this order: **EM4100 RFID tag**,
  **RC-6 infrared remote (mode 0)**, **NES controller**, **TDM audio**,
  **LIN 2.x master**, **MDIO clause 22**.
- Window: until 29 Dec 2026, 12:00 UTC.

### Outcome

All six protocols **passed**, with every criterion met, within 23 hours of the draw, the
gate-level run included. **Four of the six needed
no new program**: the host writes other words to programs that were written for other
protocols. Nothing under `src/` or in `info.yaml` changed, and the assembler and the ISS got no
fix.

| Protocol | Program | New words | Merged after the draw | ISS | RTL core | System (SPI) | sigrok | Gate level | Class |
|---|---|---|---|---|---|---|---|---|---|
| MDIO clause 22 | `swd.haay` | 0 | 25 min | pass | pass | pass | [`mdio`](trial/mdio_sigrok.log) | pass | **PASS** |
| LIN 2.x master | `can_tx.haay`, `uart_rx_wrap.haay` | 0 | 59 min | pass | pass | pass | [`lin`](trial/lin_sigrok.log) | pass | **PASS** |
| NES controller | `nes_pad.haay` | 11 | 17 h 9 min | pass | pass | pass | [`nes_gamepad`](trial/nes_sigrok.log) | pass | **PASS** |
| RC-6, mode 0 | `nec_tx.haay` | 0 | 17 h 45 min | pass | pass | pass | [`ir_rc6`](trial/rc6_sigrok.log) | pass | **PASS** |
| EM4100 RFID tag | `spdif_tx.haay` | 0 | 18 h 21 min | pass | pass | pass | [`em4100`](trial/em4100_sigrok.log) | pass | **PASS** |
| TDM audio | `tdm_tx.haay` | 9 | 19 h 14 min | pass | pass | pass | [`tdm_audio`](trial/tdm_sigrok.log) | pass | **PASS** |

<p>
<picture>
  <source media="(prefers-color-scheme: dark)" srcset="img/nine-dark.svg">
  <img src="img/nine-light.svg" width="100%" alt="Pin waveforms of the nine protocols drawn by lot. New instructions needed: NEC 9, S/PDIF 9, I2S 24, EM4100 0, RC-6 0, NES controller 11, TDM audio 9, LIN 0, MDIO 0.">
</picture>
</p>

All nine protocols of both rounds, with their fields and the new instructions each one needed.

Merge commits on `main`: MDIO `34ee39a`, LIN `c0d5cd0`, NES `ba27628`, RC-6 `2cf103b`, EM4100
`4838f43`, TDM `d04ec59`. Gate level: GDS run
[51747728084](https://github.com/aykutaslantas/tt-protocol-emulator/actions/runs/51747728084) on
`d04ec59`, 40 of 40 whole-chip tests passing on the netlist, the six trial tests among them.

**How MDIO took 25 minutes.** The candidates and their scopes were ours and known before the draw,
and the rules do not forbid thinking about them. The files for MDIO were written after the draw. It
needed no program, and an AI assistant wrote the PHY model and the tests, which we then ran.

**Departures from the rules.** Working hours were not recorded (rule 7 of round 1); the table gives
the time from the draw to the merge. The models of LIN and RC-6 name their source
without a section number, and the button order and timing of the NES model are commonly published
values, not taken from a specification (rule 4 of round 1).

### Limits of these results

- **Simulation only.** None of the six has met a real device.
- **RC-6.** sigrok's decoder reads the envelope of the carrier, not the carrier. Our line model
  makes that envelope from the pin (it also checks the carrier's period and duty), so this
  decode is less independent than the others.
- **EM4100.** The pin carries the digital code. The coil and its load switch, which a real tag
  needs, are not part of the chip.
- **LIN and NES logs.** Both decoders are stacked on another one (UART, SPI). The logs hold the
  output of the upper decoder only, so messages of the lower one were not checked.
- **LIN.** Master only: header out, response in. The slave in the tests is our model. The TX
  pin is low, which is dominant on the bus, until its state machine is enabled; the host has to
  enable it before the receiver.
- **TDM.** The host has to supply a word every 15.6 us. As for S/PDIF in round 1, the
  simulation host can do that; we do not expect the MicroPython library to.
- **Speed.** LIN, RC-6 and EM4100 run at their real rate in the RTL whole-chip test and faster
  at gate level (6.5, 37 and 256 times), with the same programs and words.

### What we learned

- **Programs describe line shapes, not protocols.** `swd` drives or releases a line for a number
  of clocks, `can_tx` sends any bit sequence, `nec_tx` sends (mark, space) pairs and `spdif_tx`
  sends levels at a fixed rate. That is why they fit protocols nobody had in mind for them.
- **LIN with a CAN program.** A UART transmitter cannot send LIN's break, 13 dominant bits. A
  program that sends an arbitrary bit sequence can. The receiver hears its own header: it drops
  the break as a framing error and returns the sync byte and the ID as an echo, which the host
  checks.
- **TDM in 9 words, I2S in 24.** In `i2s_tx` the program makes the word select. In `tdm_tx` the
  host supplies the frame sync next to each data bit and side-set makes the clock, so the
  number of slots and the place of the sync are choices of the host.
- **The decoder has limits too.** With 14 units of silence between RC-6 frames, sigrok's decoder
  missed some second frames that our model read; the tests use 16 (the format asks for at least
  6). The EM4100 decoder finishes a code only when the next one starts, so the test sends four
  codes for three decoded ones.
- **The tests outgrew the CI job.** With the EM4100 test, which simulates 131 ms at the real
  rate, the whole-chip job passed its 15-minute limit on slower runners. The limit is now 30
  minutes. In the same CI run the random lockstep test failed because one situation it requires
  never came up in its random programs; RTL and ISS did not differ. It now adds runs until every
  required situation has occurred.
