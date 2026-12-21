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


To be filled after the window: protocol, class, program size, time spent, commits,
toolchain fixes (if any), and what we learned.
