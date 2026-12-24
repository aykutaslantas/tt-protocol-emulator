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

To be filled after the window.
