# Formal verification

This document describes the formal proofs of the protocol emulator: what each job
proves, what it assumes, how long it takes, and how each proof was checked with a
deliberately broken design. All jobs use SymbiYosys from the OSS CAD Suite and read the
RTL in `src/` unchanged.

Run every job with `make -C formal` (OSS CAD Suite in `PATH`). One job:
`cd formal/fifo && sby -f fifo.sby`.

## 1. Method

Simulation checks the stimuli we write. A formal tool checks a property against every
input sequence: the inputs of a wrapper module are left free, and an SAT/SMT solver
searches for any sequence that breaks an `assert`.

- `assume`: a rule the environment follows (for example the host timing of
  `isa.md` Section 3.7). Proofs hold only for environments that follow these rules.
- `assert`: what the design guarantees under those rules.
- `cover`: a situation the solver must be able to reach. A reached cover shows that the
  asserts were not passed vacuously (for example a FIFO that can never fill).

Every job below is an **unbounded** proof: it holds for any number of clocks. Jobs with
a reference model use IC3/PDR (`abc pdr`), which finds the inductive invariant itself.
Jobs whose rules relate one clock to the next use k-induction (`smtbmc`, depth 4).

Each wrapper writes its expected values **independently** of the RTL: a FIFO without
pointers, a byte collector at the pads, a bit-by-bit decoder of the side-set table, a
bit-by-bit model of `OUT` and `IN`. Internal signals of `sm.v` are made visible with the
Yosys `expose` command in the `.sby` script; `src/` is not edited.

Every job was checked with at least one mutation: a deliberately broken copy of the RTL
must make the proof fail at the expected `assert`.

## 2. Jobs

### 2.1 FIFO (`formal/fifo`)

`fifo.v` is used for all eight TX and RX FIFOs (4 x 32 bit, first-word fall-through).

| | |
|---|---|
| Proves | `empty`, `full`, `overflow` and `pop_data` always equal those of a reference queue written without pointers (head in the low bits, shift on pop). Covers push when full (rejected), pop when empty (ignored), push and pop in one clock, sticky overflow, set winning over clear |
| Data width | 8 bits in the proof, 32 on the chip. The control logic does not depend on the data, so the result carries over; this step is an argument, not part of the proof |
| Assumes | reset in the first clock; all other inputs free (including reset later) |
| Engine, time | `abc pdr`, 2 s |
| Covers | full (step 5), full after a pop, i.e. pointer wrap (6), overflow (6), push and pop at count 2 (3), overflow set and clear in one clock (6) |
| Mutation | `do_push = push` (no full check): fails `full == m_full` after a fifth push |

### 2.2 SPI target byte delivery (`formal/spi`, `spi_slave.sby`)

| | |
|---|---|
| Proves | Every byte completed at the pads (8 SCK rising edges while CS_n is low) produces exactly one `rx_valid` with the right `rx_byte`, at most 4 clocks after its last edge. No `rx_valid` without a completed byte; a partial byte at the end of a frame is dropped |
| Assumes | host rules of `isa.md` 3.7: SCK high and low at least 2 clocks, at least 2 clocks from CS_n low to the first SCK edge, CS_n high at least 2 clocks between frames, MOSI changes only while SCK is low, SCK low while CS_n is high. **No rule** between the last SCK edge and CS_n rising. Synchronizer model: every pad change is seen in the same clock or one clock later, independently per signal (metastability resolving either way) |
| Engine, time | `abc pdr`, 1.4 s |
| Covers | a byte delivered (step 35); the last byte delivered in the clock in which CS_n is already seen high (36), which needs SCK seen late and CS_n seen on time; a second frame after a byte |
| Mutation | `rx_valid` one bit early (`bit_cnt == 6`): fails the `rx_valid` assert |

### 2.3 SPI target and host controller (`formal/spi`, `spi_host.sby`)

The CS-hold bug found in simulation (the last byte of a frame was lost when CS_n rose
right after the last SCK edge) is covered here.

| | |
|---|---|
| Proves | With `spi_slave` driving `host_ctrl` as on the chip: every data byte of a TX_BYTES frame (`0x1n`) and every 4-byte word of a TX_WORDS frame (`0x2n`) produces exactly one `tx_push` to the right SM with the right data, including the last byte of the frame. TX_BYTES alignment follows the target SM's `PINCTRL[16]` |
| Assumes | the host rules and synchronizer model of 2.2. The host may send **any** frame sequence (any command, short frames, register writes in between); the core-side inputs (FIFO states, RX data) are free |
| Engine, time | `abc pdr`, 67 s |
| Covers | a TX_BYTES push (step 68); the last data byte arriving with CS_n already seen high (68) |
| Mutation | the original bug (`if (rx_valid && frame_active)` in the FSM): fails the delivery assert; the counterexample is the CS-hold race |

### 2.4 Side-set and pin writes (`formal/sm`, `sm.sby`)

| | |
|---|---|
| Proves | (1) An instruction with side-set sets its side pins (or pindirs) in the next clock when it **issues**, also when it stalls and also when the same instruction writes the same pin with SET or OUT (side-set wins). (2) Without an issue no pin and no pindir changes. (3) During a stall only the side-set pins may change. (4) With `release_on_disable` a disabled SM drives no pin. The expected side values are decoded from the table in `isa.md` independently of `sm.v` |
| Assumes | reset in the first clock; program (`instr`), configuration, `en`, FIFO states and pins free |
| Engine, time | `smtbmc`, k-induction depth 4, seconds |
| Covers | side-set during a stall; open-drain `wait ... side` during a stall; SET and side-set on the same pin |
| Mutations | side-set applied at `exec` instead of `issue`; side bits taken from the wrong field. Both fail rule (1), in the base case (reachable from reset) |

### 2.5 Instruction semantics (`formal/sm`, `sm_isa.sby`)

| | |
|---|---|
| Proves | For every instruction that executes, the next `pc`, `x`, OSR, ISR, pins, pindirs and delay counter are those of `isa.md` Section 5: JMP (four conditions, `x--` always decrements, taken jump wins over wrap), wrap, WAIT (absolute and relative pin, reserved source never waits), IN (four sources, both shift directions, 1 to 32 bits), OUT (both directions, 1 to 32 bits, reserved destination still shifts), PULL and PUSH (blocking and non-blocking, empty and full FIFO), SET, reserved opcodes as NOP, the delay field without the side-set bits. Also: an issued instruction executes exactly when its stall condition is false, and `tx_pop`, `rx_push`, `rx_data` follow the FIFO rules. Side-set pins are excluded here (2.4) |
| Assumes | as 2.4 |
| Engine, time | `smtbmc`, k-induction depth 4, about 3 minutes |
| Covers | 12, among them taken and not-taken JMP at the wrap point, `x--` from 0, WAIT and PULL stalls, non-blocking PULL on an empty FIFO, OUT of 32 bits, `in cnt`, a reserved opcode, a counting delay |
| Mutations | `x--` only when taken; wrap winning over a taken JMP; OUT MSB-first one bit off. Each fails the `x` or `pc` assert in the base case |

Not covered by 2.5: the clock divider timing (`tick` is a free input here), and fetch
(which word reaches `instr_q`). The lockstep test (`test/lockstep`) compares fetch and
timing with the ISS on random programs.

## 3. Netlist equivalence (`formal/eqy`)

The proofs above are about the RTL. The equivalence check compares the RTL with the
post-route netlist of a GDS run (Yosys `eqy`):

    formal/eqy/run_eqy.sh <unzipped tt_submission artifact> <sg13cmos5l stdcell .lib>

Result for the GDS run of main after the JTAG merge (RTL tag `rtl-freeze`):
**551 of 553 partitions proven equivalent**, about 45 minutes with 8 jobs. This covers the
synthesized logic of that layout and everything place and route added (buffers, 3810 hold buffers,
resizing, clock tree).

- Synthesis recoded the 12-state host interface FSM from 4-bit binary to one-hot. The
  gold side applies the same Yosys `fsm` pass so that the flops match; this step is
  trusted, not proven.
- Two partitions are not proven: `u_host.rd_shadow` and `u_spi.tx_shift`, both on the
  MISO read path. Their next-state functions depend on the FSM state. Our reading is that
  synthesis simplified this logic using the one-hot property (one state bit, `state[4]`,
  was removed), which a single partition cannot see, so the checker also tries state
  encodings that cannot occur. This path is exercised by every register read and RX read
  of the gate-level system tests (29 at the time of this check).

## 4. Limits

- The SPI proofs hold for hosts that follow `isa.md` 3.7. A host breaking those rules
  gets no guarantee.
- Reset is applied in the first clock only (power-on). Mid-run reset is covered for the
  FIFO only.
- Not proven formally: clock divider timing, instruction fetch and the shared imem
  (including the rule for writes while an SM runs, `isa.md` 3.2), pin merging between
  SMs in `core.v`. Simulation and lockstep cover them.
- The equivalence check was not repeated on the final layout, whose RTL is the same.
- The equivalence check trusts the Liberty cell functions and the Yosys FSM recoding.
- Timing (STA), layout (DRC, LVS) and analog behaviour are checked by the flow, not here.
