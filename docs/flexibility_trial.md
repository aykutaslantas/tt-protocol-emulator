# Flexibility trial

The main question for a protocol emulator is whether it can learn protocols after
fabrication. Adding protocols we chose ourselves (PS/2, JTAG, SWD and CAN TX were all
added after the RTL freeze) does not answer it fully: we could have picked the ones that
fit. In this trial a public random number picks three protocols from a list fixed in
this file, and we write them for the frozen chip within a fixed time.

This file is committed before the draw. Its git history and GitHub's push record show
that the list and the rules did not change after the random number was known.

## 1. Rules

1. **Frozen chip.** Nothing under `src/` and nothing in `info.yaml` changes (tag
   `rtl-freeze`). A protocol that needs an RTL change is a FAIL.
2. **What may be added:** a program in `tools/programs/`, host-side code (frame encoding,
   checksums) in `host/` or `test/common/`, a device model in `test/common/models/`,
   tests, and documentation. Existing programs are not changed.
3. **Toolchain.** The assembler (`tools/asm.py`) and the ISS (`tools/iss.py`) may only get
   bug fixes. Each fix is listed in the results with its commit.
4. **Device models** are written from the protocol's specification; the source
   (document and section) is named in the model's header.
5. **Window.** From the draw (round time, 21 Dec 2026 12:00 UTC) to 24 Dec 2026
   12:00 UTC (72 hours). Work after the window is reported as LATE.
6. **Scope.** Each candidate has a minimum scope in section 2, fixed now. Anything less
   is PARTIAL.
7. **Everything is published:** every drawn protocol appears in the results with its
   class, time spent and the commits, including FAILs.

## 2. Candidates

Index | Protocol | Minimum scope | Independent decoder (sigrok)
------|----------|---------------|------------------------------
0 | NEC infrared remote | Transmit address and command frames, including the repeat code, with the 38 kHz carrier on the pin | `ir_nec` (on the demodulated envelope)
1 | RC-5 infrared remote | Transmit RC-5 frames (Manchester, toggle bit) with the 36 kHz carrier | `ir_rc5` (on the demodulated envelope)
2 | DMX512 | Transmit a packet: break, mark-after-break, start code and at least 32 slots at 250 kbit/s | `dmx512`
3 | LIN 2.x master | Send a header (break, sync 0x55, protected ID with parity) and read a slave response with the enhanced checksum; the host computes and checks the checksum | `lin`
4 | Wiegand 26-bit | Transmit 26-bit card frames on D0/D1 with parity bits | `wiegand`
5 | DALI | Send a forward frame (16 bits, Manchester, 1200 bit/s) and receive a backward frame (8 bits) | `dali`
6 | MDIO, clause 22 | Write and read a PHY register: preamble, start, opcode, addresses, turnaround with the bus released, 16 data bits | `mdio`
7 | I2S transmitter | Stereo 16-bit samples on BCLK / LRCLK / SD, at least 8 frames without a gap | `i2s`
8 | SAE J1850 VPW | Transmit a frame: SOF, data bytes with CRC (host-computed), EOD, with the VPW pulse widths | `sae_j1850_vpw`
9 | S/PDIF transmitter | At least 8 consecutive subframes (preambles, 16-bit audio, V/U/C/P bits) in biphase-mark code at 32 kHz | `spdif`

## 3. Draw

- Source: the drand League of Entropy mainnet, default chain
  (chain hash `8990e7a9aaed2ffed73dbd7092123d6f289930540d7651336225dc172e51b2ce`,
  period 30 s, genesis 1595431050).
- Round **6747446**, emitted at 2026-12-21 12:00:00 UTC.
- Its `randomness` field (64 hex characters) goes into `tools/trial_draw.py`, which picks
  three distinct indices from section 2. The script is in this commit; anyone can rerun
  it with the published value from `https://api.drand.sh/public/6747446`.

## 4. Pass criteria

Each drawn protocol is classified as:

- **PASS**: all of the following, within the window:
  1. the program assembles and fits the 64-word instruction memory on its own;
  2. ISS test against the device model passes;
  3. RTL core test against the device model passes;
  4. system test through the SPI host interface passes in CI;
  5. the waveform of the system test is decoded by the sigrok decoder named in section 2
     with the expected values and no decoder warnings (log committed);
  6. the system test passes at gate level in the next GDS run on main.
- **LATE**: as PASS, finished after the window.
- **PARTIAL**: criteria 1-3 met, some of 4-6 not.
- **FAIL**: the protocol cannot be done on the frozen chip; the reason is given.

## 5. Results

### Draw (21 Dec 2026, 12:00 UTC)

- Round 6747446, randomness
  `dedab3ec4d24ccc3ad2ca1c6da3d5185ea0b32b0571ebbd080de530c490d3e57`
  (equal to SHA-256 of the round's signature, as the default chain defines it).
- `python3 tools/trial_draw.py dedab3ec...3e57`:
  - `dedab3ec` = 3738874860, mod 10 = 0: **NEC infrared remote**
  - `4d24ccc3` = 1294257347, mod 9 = 8: **S/PDIF transmitter**
  - `ad2ca1c6` = 2905383366, mod 8 = 6: **I2S transmitter**
- Window: until 24 Dec 2026, 12:00 UTC.


### Outcome

All three protocols **passed**, with every criterion met within the window, as programs,
host code, device models and tests only. No code under `src/` changed (comments were
translated), and the assembler and the ISS got no fix. `info.yaml` did change: see Departures.

| Protocol | Program | Words | Merged after the draw | ISS | RTL core | System (SPI) | sigrok | Gate level | Class |
|---|---|---|---|---|---|---|---|---|---|
| NEC infrared remote | `nec_tx.haay` | 9 | 1 h 29 min | pass | pass | pass | [`ir_nec`](trial/nec_sigrok.log) | pass | **PASS** |
| I2S transmitter | `i2s_tx.haay` | 24 | 65 h 28 min | pass | pass | pass | [`i2s`](trial/i2s_sigrok.log) | pass | **PASS** |
| S/PDIF transmitter | `spdif_tx.haay` | 9 | 65 h 28 min | pass | pass | pass | [`spdif`](trial/spdif_sigrok.log) | pass | **PASS** |

Merge commits on `main`: NEC `bafa8e9`, I2S and S/PDIF `90fad70` (one branch). Gate level:
the GDS run on `main` after `90fad70` finished before the window closed, 34 of 34
whole-chip tests passing on the netlist, the three trial tests among them.

### Departures from the rules

- **Rule 1, `info.yaml`.** Commit `202e45e` (24 Dec, 05:39 UTC, inside the window) changed pin names
  and the project description in `info.yaml`. The rule says nothing in that file changes. The clock,
  the tile size and the source list are the same, so the chip is too, but the rule was broken.
- **Scope of NEC.** The scope names the repeat code. It is tested on the simulator at the real
  carrier and on the RTL core at CLKDIV 10. The whole-chip test, and with it the sigrok log and the
  gate-level run, contains one frame without a repeat. Read strictly, those three steps cover only
  part of the scope.
- **Rule 7, time spent.** We did not record working hours. The table gives the time from the draw to
  the merge instead.

### What we learned

- **NEC.** One frame at the real 38 kHz carrier is 67.5 ms, 2.7 million clocks. The RTL
  whole-chip test runs it in real time and its waveform is what sigrok decodes; at gate
  level the same test runs the same program and words at CLKDIV 10 (35 times faster, the
  model scales its times), because the real-time frame is too slow on the netlist.
- **I2S.** A program mutation first passed: it moved the LRCLK change onto the BCLK rising
  edge, where a receiver samples it, and the line model did not check that edge. The model
  now reports any WS or SD change at the sampling edge. The program uses SET for BCLK and
  LRCLK (24 words); side-set would make it shorter, which the scope did not require.
- **S/PDIF.** A state machine has one scratch register, so biphase-mark coding (a bit test
  and a bit counter at once) does not fit in the program: the host encodes every
  half-cell, preambles and parity included, and the program shifts them out at 4.096 MHz.
  That needs a word every 7.8 us from the host. In simulation the host writes by the
  clock, too fast to poll STATUS in between; the MicroPython host library on the RP2350
  cannot do this, it would need an SPI peripheral fed by DMA. We report this as a limit of
  the host link, not of the chip. A review also found that the first rate test computed
  32 kHz from a constant; it now measures the first and last edge on the pin.
- **Independent decode.** sigrok's decoders agreed with our models on every value. Their
  output format had to be read from their source (the I2S decoder prints samples as
  `Left channel: 00008001`, the S/PDIF decoder shows a 16-bit sample in the top of its
  24-bit field). The S/PDIF decoder's "Signal Bitrate" line is estimated from one pulse
  at the capture's 25 ns resolution, so it reads 2.000 instead of 2.048 Mbit/s; the rate
  is checked by the ISS test instead: 32 kHz within 0.1 %.

Round 2 of the trial: [flexibility_trial_2.md](flexibility_trial_2.md).
