# SPDX-License-Identifier: Apache-2.0
"""Lockstep test: the RTL core (4 SMs) and the ISS (tools/iss.py) side by side, compared each clock.

The same program, the same config, the same input pins and the same host traffic (TX push, RX pop,
overflow clearing, enable/disable) are given to both sides. After every edge, the registers of
each SM (pc, x, osr, isr, pins, pindirs, delay), the FIFO states, the tick/execute/stall
decisions from before the edge and the registered pin outputs of the core are compared.
A difference is a bug in the RTL, in the ISS, or in isa.md.

Level: core.v. Inputs reach the core synchronized (the synchronizer is in project.v), so the
ISS has input_latency=0; the core outputs are registered, the ISS has output_latency=1 (isa.md 3.7).
The ISS models a single SM; the merging of the pins of the 4 SMs is done here per isa.md 8.4.

To reproduce: LOCKSTEP_SEED=<seed> make  (the seed is in the error message).
Longer run: LOCKSTEP_RUNS, LOCKSTEP_CYCLES.
"""

import os
import random
from collections import Counter
from pathlib import Path

import cocotb
from cocotb.clock import Clock
from cocotb.triggers import ClockCycles, FallingEdge, ReadOnly, RisingEdge

import asm
from iss import IMEM_WORDS, MASK24, Sm

NSM = 4
PROGRAMS = Path(__file__).resolve().parents[2] / "tools" / "programs"
REGS = (("pc", "pc"), ("x", "x"), ("osr", "osr"), ("isr", "isr"),
        ("pins", "pins"), ("pindirs", "pindirs"), ("delay", "delay_cnt"))
TRACE = 12            # number of last clocks to show in the error message


def env_int(name, default):
    return int(os.environ.get(name, default))


def val(handle):
    """Value of the RTL signal; None if X/Z (reported as a difference)."""
    v = handle.value
    return int(v) if v.is_resolvable else None


def merge_pads(states):
    """Pad values of the 4 SMs -> core output: the highest-numbered SM that drives the pin wins
    (isa.md 8.4). 0 if nobody drives."""
    out = oe = 0
    for st in states:
        out = (out & ~st.pad_oe) | (st.pad_out & st.pad_oe)
        oe |= st.pad_oe
    return out, oe


# ======================================================================
# Random config
# ======================================================================
def rand_clkdiv(rng):
    integer = rng.choice([0, 1, 1, 1, 2, 3, rng.randint(0, 6)])
    frac = rng.choice([0, 0, rng.randint(0, 255)])
    return (integer << 16) | (frac << 8)


def rand_pinctrl(rng, start=None):
    word = rng.getrandbits(32)
    if start is not None:
        word = (word & ~(0x3F << 17)) | (start << 17)
    return word


def rand_word(rng):
    """Random instruction word. 10% is fully random 16 bits (including reserved opcodes,
    sources and destinations); the rest is distributed weighted toward the opcodes and mostly
    without delay, so the SMs spend their time running rather than waiting."""
    if rng.random() < 0.1:
        return rng.getrandbits(16)
    op = rng.choice([0x0, 0x0, 0x1, 0x2, 0x3, 0x4, 0x4, 0x4, 0x7, 0x7,
                     rng.choice([0x5, 0x6] + list(range(0x8, 0x10)))])
    delay = 0 if rng.random() < 0.75 else rng.randint(1, 15)
    return (op << 12) | (delay << 8) | rng.getrandbits(8)


def rand_execctrl(rng):
    """0 (v1), wrap only, or all 22 bits random (side-set, reserved side_count = 3
    and side_count = 0 with side_opt, including release_on_disable). Sometimes [31:22] is
    filled too: reserved bits must have no effect (isa.md 9.6)."""
    word = rng.choice([0, rng.getrandbits(13), rng.getrandbits(13) | (1 << 12),
                       rng.getrandbits(22), rng.getrandbits(22), rng.getrandbits(22)])
    if rng.random() < 0.1:
        word |= rng.getrandbits(10) << 22
    return word


# ======================================================================
# Test bench
# ======================================================================
class Lockstep:
    def __init__(self, dut, seed):
        self.dut = dut
        self.seed = seed
        self.rng = random.Random(seed)
        self.iss = [Sm(input_latency=0, output_latency=1) for _ in range(NSM)]
        self.sms = [dut.g_sm[i].u_sm for i in range(NSM)]
        self.txf = [dut.g_sm[i].u_txf for i in range(NSM)]
        self.rxf = [dut.g_sm[i].u_rxf for i in range(NSM)]
        self.imem = [0] * IMEM_WORDS
        self.cfg = [[0, 0, 0] for _ in range(NSM)]      # clkdiv, pinctrl, execctrl
        self.en = 0
        self.cycle = 0
        self.cnt = None                     # model of the bench's cycle counter (see count_cycles)
        self.trace = []
        self.mode = ["normal"] * NSM        # host traffic phase, per SM (see HOST_MODES)
        self.cov = Counter()                # coverage: which situations really occurred

    # --- bench inputs ---
    def idle_inputs(self):
        d = self.dut
        d.imem_we.value = 0
        d.imem_waddr.value = 0
        d.imem_wdata.value = 0
        d.tx_push.value = 0
        d.tx_push_data.value = 0
        d.tx_clear_ovf.value = 0
        d.rx_pop.value = 0
        d.rx_clear_ovf.value = 0
        d.pins_in.value = 0

    def write_cfg(self):
        d = self.dut
        d.sm_en.value = self.en
        for name, k in (("cfg_clkdiv", 0), ("cfg_pinctrl", 1), ("cfg_execctrl", 2)):
            word = 0
            for i in range(NSM):
                word |= self.cfg[i][k] << (32 * i)
            getattr(d, name).value = word

    async def reset(self):
        """RTL reset + ISS from scratch. imem is kept on both sides at reset (isa.md 2.3)."""
        d = self.dut
        await FallingEdge(d.clk)            # leave the ReadOnly phase
        self.en = 0
        self.write_cfg()
        self.idle_inputs()
        d.rst_n.value = 0
        await ClockCycles(d.clk, 3)
        await FallingEdge(d.clk)
        d.rst_n.value = 1
        for sm in self.iss:
            sm.reset()
            sm.imem_write(0, self.imem)

    async def load_imem(self, words):
        """Write 64 words through the IMEM_WRITE port while all SMs are disabled."""
        assert len(words) == IMEM_WORDS and self.en == 0
        d = self.dut
        for a, w in enumerate(words):
            await FallingEdge(d.clk)
            d.imem_we.value = 1
            d.imem_waddr.value = a
            d.imem_wdata.value = w
        await FallingEdge(d.clk)
        d.imem_we.value = 0
        self.imem = list(words)
        for sm in self.iss:
            sm.imem_write(0, self.imem)

    def configure(self, i, clkdiv, pinctrl, execctrl):
        assert not (self.en >> i) & 1, "config is written only while the SM is disabled (isa.md 9.5)"
        self.cfg[i] = [clkdiv, pinctrl, execctrl]
        self.iss[i].set_clkdiv(clkdiv)
        self.iss[i].set_pinctrl(pinctrl)
        self.iss[i].set_execctrl(execctrl)

    def set_enable(self, i, on):
        self.en = (self.en & ~(1 << i)) | (int(on) << i)
        self.iss[i].enable(on)

    async def count_cycles(self):
        """Model of the shared cycle counter: 0 at reset, then +1 on every rising edge, wraps at 24
        bits. Every edge is counted, including load_imem and the reset clocks; the ISS's own cycle
        counts only the clocks that are step()ed, so it cannot be used for this."""
        d = self.dut
        while True:
            await RisingEdge(d.clk)
            rst_n = val(d.rst_n)
            if rst_n == 0:
                self.cnt = 0
            elif rst_n == 1 and self.cnt is not None:
                self.cnt = (self.cnt + 1) & MASK24

    # --- one clock ---
    async def clock(self, pins, host, imem=None):
        """Drive the inputs before the edge, process the edge, compare both sides.
        host(i, lockstep) picks the host operations of this clock for each SM and returns
        (tx_push, rx_pop, clear_tx, clear_rx). imem: (address, word) or
        None; IMEM_WRITE while the SMs run (isa.md 3.2)."""
        d = self.dut
        await FallingEdge(d.clk)
        if imem is None:
            d.imem_we.value = 0
        else:
            addr, w = imem
            d.imem_we.value = 1
            d.imem_waddr.value = addr
            d.imem_wdata.value = w
            for sm in self.iss:
                sm.imem_write(addr, w)
            self.imem[addr] = w
        tx_push = tx_word = rx_pop = clr_tx = clr_rx = 0
        rx_heads = []
        word_for_tx = self.rng.getrandbits(32)
        for i in range(NSM):
            want_tx, want_pop, want_ctx, want_crx = host(i, self)
            if want_tx:
                tx_push |= 1 << i
                tx_word = word_for_tx       # the TX data bus in the core is single: the same word
                self.iss[i].tx_push(word_for_tx)
            if want_pop:
                head = self.iss[i].rx_pop()
                if head is not None:
                    rx_pop |= 1 << i
                    rx_heads.append((i, head))
            if want_ctx:
                clr_tx |= 1 << i
                self.iss[i].clear_tx_overflow()
            if want_crx:
                clr_rx |= 1 << i
                self.iss[i].clear_rx_overflow()
        self.write_cfg()
        d.pins_in.value = pins
        d.tx_push.value = tx_push
        d.tx_push_data.value = tx_word
        d.rx_pop.value = rx_pop
        d.tx_clear_ovf.value = clr_tx
        d.rx_clear_ovf.value = clr_rx

        # Before the edge: combinational decisions and the FWFT RX output
        await ReadOnly()
        pre = []
        for i in range(NSM):
            sm = self.sms[i]
            en, tick, delay = val(sm.en), val(sm.tick), val(sm.delay_cnt)
            ex, stall = val(sm.exec), val(sm.stall)
            pre.append((en, tick, delay, ex, stall))
        # Shared counter: the value at the clock where IN runs is given to the ISS as an input
        cnt = self.cnt
        self.check(None, "cycle_cnt", val(d.cycle_cnt), cnt)
        # rx_rdata is the bus of the 4 SMs: slice so X of empty FIFOs does not corrupt the others
        bits = str(d.rx_rdata.value)                    # MSB first
        for i, head in rx_heads:
            word = bits[len(bits) - 32 * (i + 1):len(bits) - 32 * i]
            got = int(word, 2) if set(word) <= {"0", "1"} else None
            self.check(i, "rx_rdata (FWFT head)", got, head)

        before = [(sm.en, sm.pc, sm.x, sm.tx.empty, sm.rx.full,
                   sm.tx.overflow, sm.rx.overflow) for sm in self.iss]
        await RisingEdge(d.clk)
        await ReadOnly()
        states = [sm.step(pins, cycle_cnt=cnt) for sm in self.iss]
        for i in range(NSM):
            self.cover(i, before[i], states[i])
            if imem is not None and before[i][0]:
                addr = imem[0]
                if not states[i].executed and before[i][1] == addr:
                    self.cov["imem write at pc (not executing)"] += 1
                if states[i].executed and states[i].pc == addr:
                    self.cov["imem write on move clock"] += 1
        self.cycle += 1
        self.trace.append((self.cycle, pins, states))
        del self.trace[:-TRACE]
        self.compare(states, pre)

    # --- coverage ---
    def cover(self, i, before, st):
        en, pc, x, tx_empty, rx_full, tx_ovf, rx_ovf = before
        ex = self.iss[i].execctrl
        c = self.cov
        if not st.en and ex.release_on_disable and st.pindirs:
            c["release_on_disable: SM off, pindirs != 0"] += 1
        if not en or not st.tick:
            return
        word = self.imem[pc]
        op = word >> 12
        name = OPNAMES.get(op, "reserved")
        if op == 0x4:
            name = "push" if (word >> 7) & 1 else "pull"
        block = (word >> 6) & 1
        issued = st.stalled or st.executed
        _, side = ex.split(word)
        if issued and side is not None:
            c["side-set"] += 1
            if st.stalled:
                c["side-set on a stalled instruction"] += 1
            dest = (word >> 5) & 0b111
            if st.executed and op in (0x3, 0x7) and dest in (0b000, 0b100):
                cfg = self.iss[i].pinctrl
                group = cfg.out_mask if op == 0x3 else cfg.set_mask
                if group & ex.side_mask and ex.side_pindir == (dest == 0b100):
                    c["side-set and OUT/SET on the same pin"] += 1
        if issued and (ex.side_count == 3 or (ex.side_count == 0 and ex.side_opt)):
            c["reserved side-set setting"] += 1
        if st.stalled:
            c[f"stall {name}"] += 1
            if name == "push" and rx_full:
                c["push block, RX full: stall"] += 1
            return
        if not st.executed:
            return
        c[name] += 1
        if name == "in" and (word >> 5) & 0b111 == 0b010:
            c["in cnt"] += 1
        if name == "pull" and not block and tx_empty and x != 0:
            c["pull noblock, TX empty, x != 0"] += 1
        if name == "push" and not block and rx_full:
            c["push noblock, RX full"] += 1
        if name == "jmp":
            c["jmp taken" if st.pc == (word & 0x3F) else "jmp not taken"] += 1
        if ex.wrap_en and pc == ex.wrap_top and st.pc == ex.wrap_bottom:
            c["wrap"] += 1
        if st.tx_overflow and not tx_ovf:
            c["TX overflow"] += 1
        if st.rx_overflow and not rx_ovf:
            c["RX overflow"] += 1
        if st.delay:
            c["delay > 0"] += 1

    def missing(self, required):
        return [k for k in required if self.cov[k] == 0]

    def check_coverage(self, required):
        log = self.dut._log
        for k in sorted(self.cov):
            log.info(f"  coverage {k:32s} {self.cov[k]}")
        missing = self.missing(required)
        assert not missing, f"seed={self.seed}: situations that never occurred: {missing}"

    # --- comparison ---
    def compare(self, states, pre):
        d = self.dut
        for i, st in enumerate(states):
            sm = self.sms[i]
            en, tick, delay, ex, stall = pre[i]
            # decisions before the edge
            rtl_tick = None if None in (en, tick) else bool(en and tick)
            self.check(i, "tick", rtl_tick, st.tick)
            self.check(i, "execute", None if ex is None else bool(ex), st.executed)
            if None in (en, tick, delay, stall):
                rtl_stalled = None
            else:
                rtl_stalled = bool(en and tick and delay == 0 and stall)
            self.check(i, "stall", rtl_stalled, st.stalled)
            # registers after the edge
            for field, rtl_name in REGS:
                self.check(i, field, val(getattr(sm, rtl_name)), getattr(st, field))
            # FIFOs
            self.check(i, "tx_level", val(self.txf[i].count), st.tx_level)
            self.check(i, "rx_level", val(self.rxf[i].count), st.rx_level)
            self.check(i, "tx_overflow", val(self.txf[i].overflow), int(st.tx_overflow))
            self.check(i, "rx_overflow", val(self.rxf[i].overflow), int(st.rx_overflow))
        out, oe = merge_pads(states)
        self.check(None, "pins_out", val(d.pins_out), out)
        self.check(None, "pins_driven", val(d.pins_driven), oe)

    def check(self, i, field, rtl, iss):
        if rtl == iss:
            return
        who = "core" if i is None else f"SM{i}"
        lines = [f"LOCKSTEP DIFFERENCE seed={self.seed} clock={self.cycle} {who} {field}: "
                 f"RTL={fmt(rtl)} ISS={fmt(iss)}"]
        if i is not None:
            c = self.cfg[i]
            lines.append(f"  SM{i} config: CLKDIV={c[0]:#010x} PINCTRL={c[1]:#010x} "
                         f"EXECCTRL={c[2]:#010x} en={(self.en >> i) & 1}")
            lines.append(f"  last {TRACE} clock (ISS):")
            for cyc, pins, states in self.trace:
                st = states[i]
                word = self.imem[st.pc]
                lines.append(f"    {cyc:6d} pins={pins:04x} pc={st.pc:2d} "
                             f"[{asm.disassemble(word):24s}] w={word:04x} x={st.x:08x} osr={st.osr:08x} "
                             f"isr={st.isr:08x} pins={st.pins:04x} dirs={st.pindirs:04x} "
                             f"d={st.delay} ex={int(st.executed)} st={int(st.stalled)}")
        lines.append(f"  reproduce: LOCKSTEP_SEED={self.seed} make")
        raise AssertionError("\n".join(lines))


def fmt(v):
    if v is None:
        return "X"
    if isinstance(v, bool):
        return str(int(v))
    return f"{v:#x}"


# ======================================================================
# Host traffic
# ======================================================================
OPNAMES = {0x0: "jmp", 0x1: "wait", 0x2: "in", 0x3: "out", 0x7: "set"}

# Host traffic phases: (TX push probability, RX pop probability). 'starve' leaves TX empty
# (blocking PULL waits, noblock PULL takes x), 'stuck' fills RX (blocking PUSH
# waits, noblock PUSH overflows), 'flood' overflows TX.
HOST_MODES = {"normal": (0.15, 0.15), "starve": (0.0, 0.3), "stuck": (0.3, 0.0),
              "flood": (0.7, 0.7)}


def random_host(scale=1.0, p_clear=0.01):
    def host(i, ls):
        r = ls.rng
        p_tx, p_pop = HOST_MODES[ls.mode[i]]
        return (r.random() < p_tx * scale, r.random() < p_pop * scale,
                r.random() < p_clear, r.random() < p_clear)
    return host


def random_pins(rng, prev):
    """On most clocks the pins stay constant, sometimes a few bits change: so the WAITs both
    wait and pass."""
    if rng.random() < 0.3:
        return prev ^ rng.getrandbits(16) & rng.getrandbits(16)
    return prev


async def start(dut):
    cocotb.start_soon(Clock(dut.clk, 10, unit="ns").start())
    seed = env_int("LOCKSTEP_SEED", random.SystemRandom().randrange(1 << 32))
    dut._log.info(f"LOCKSTEP_SEED={seed}")
    ls = Lockstep(dut, seed)
    cocotb.start_soon(ls.count_cycles())
    return ls


def imem_target(ls):
    """Address to write while running: mostly the pc of an SM, pc + 1 or wrap_bottom
    (the corner cases of isa.md 3.2), sometimes random."""
    rng = ls.rng
    sm = rng.choice(ls.iss)
    return rng.choice([sm.pc, sm.pc, (sm.pc + 1) % IMEM_WORDS, sm.execctrl.wrap_bottom,
                       rng.randrange(IMEM_WORDS)])


async def run_session(ls, cycles, host, toggle=0.002, p_imem=0.0):
    """Random pins and host traffic for cycles clocks; once in a while an SM is disabled and
    enabled with a new config (config is written only while disabled). p_imem: probability
    of IMEM_WRITE per clock while running."""
    rng = ls.rng
    pins = rng.getrandbits(16)
    for _ in range(cycles):
        pins = random_pins(rng, pins)
        for i in range(NSM):
            if rng.random() < 1 / 300:
                ls.mode[i] = rng.choice(list(HOST_MODES))
            if rng.random() < toggle:
                if (ls.en >> i) & 1:
                    ls.set_enable(i, False)
                else:
                    start_addr = rng.randrange(IMEM_WORDS)
                    ls.configure(i, rand_clkdiv(rng), rand_pinctrl(rng, start_addr),
                                 rand_execctrl(rng))
                    ls.set_enable(i, True)
        imem = None
        if rng.random() < p_imem:
            imem = (imem_target(ls), rand_word(rng))
        await ls.clock(pins, host, imem)


# Situations that must occur in random programs (isa.md 3-7)
REQUIRED = ["jmp taken", "jmp not taken", "wait", "in", "out", "pull", "push", "set",
            "in cnt", "reserved", "stall wait", "stall pull", "stall push",
            "push block, RX full: stall", "push noblock, RX full",
            "pull noblock, TX empty, x != 0", "wrap", "delay > 0",
            "TX overflow", "RX overflow",
            "imem write at pc (not executing)", "imem write on move clock",
            "side-set", "side-set on a stalled instruction",
            "side-set and OUT/SET on the same pin", "reserved side-set setting",
            "release_on_disable: SM off, pindirs != 0"]


# ======================================================================
# Tests
# ======================================================================
@cocotb.test()
async def test_random_programs(dut):
    """64 random words (rand_word: including reserved encodings), random
    CLKDIV/PINCTRL/EXECCTRL for each SM, random pins and host traffic; IMEM_WRITE while the
    SMs run (isa.md 3.2: the current address, the address passed).
    A rare situation can be absent from the first runs by chance: up to twice as many runs are
    added until every required one has occurred."""
    ls = await start(dut)
    runs, cycles = env_int("LOCKSTEP_RUNS", 12), env_int("LOCKSTEP_CYCLES", 3000)
    for run in range(3 * runs):
        if run >= runs and not ls.missing(REQUIRED):
            break
        await ls.reset()
        await ls.load_imem([rand_word(ls.rng) for _ in range(IMEM_WORDS)])
        for i in range(NSM):
            ls.configure(i, rand_clkdiv(ls.rng), rand_pinctrl(ls.rng), rand_execctrl(ls.rng))
        # a few clocks while the SMs are disabled: pc <- start_addr, instr_q fills
        for _ in range(3):
            await ls.clock(0, lambda i, l: (False, False, False, False))
        for i in range(NSM):
            ls.set_enable(i, ls.rng.random() < 0.9)
        await run_session(ls, cycles, random_host(), p_imem=0.02)
        dut._log.info(f"run {run}: {cycles} clock, no difference")
    ls.check_coverage(REQUIRED)


def deal(rng, sizes, deck):
    """Names of the programs for one run: at most NSM, together at most IMEM_WORDS words.
    deck: the programs still waiting for their turn, in random order; they go first, the room
    that is left is filled with other programs. An empty deck is shuffled again."""
    if not deck:
        deck += rng.sample(sorted(sizes), len(sizes))
    others = sorted(set(sizes) - set(deck))
    picked, used = [], 0
    for name in deck + rng.sample(others, len(others)):
        if len(picked) < NSM and used + sizes[name] <= IMEM_WORDS:
            picked.append(name)
            used += sizes[name]
    deck[:] = [name for name in deck if name not in picked]
    return picked


@cocotb.test()
async def test_example_programs(dut):
    """The programs under tools/programs/, dealt from a shuffled deck, so that every program runs
    at least once: runs are added if LOCKSTEP_RUNS is too small for that. Each program has
    its own base address (relocation), its own entry and EXECCTRL value (random side_base for
    programs with side-set; random release_on_disable).
    Pins and host traffic random: no device, only whether the RTL and the ISS agree."""
    ls = await start(dut)
    files = {f.stem: f for f in PROGRAMS.glob("*.haay")}
    sizes = {name: len(asm.assemble_file(f).words) for name, f in files.items()}
    runs, cycles = env_int("LOCKSTEP_RUNS", 12), env_int("LOCKSTEP_CYCLES", 3000)
    deck, not_run, run = [], set(files), 0
    while run < runs or not_run:
        rng = ls.rng
        picked, base = [], 0
        for name in deal(rng, sizes, deck):
            picked.append((name, asm.assemble_file(files[name], base=base)))
            base += sizes[name]
        words = [rng.getrandbits(16) for _ in range(IMEM_WORDS)]
        for _, prog in picked:
            words[prog.base:prog.base + len(prog.words)] = prog.words
        await ls.reset()
        await ls.load_imem(words)
        for i in range(NSM):
            name, prog = picked[i % len(picked)]
            start_addr = prog.labels.get("entry", prog.base)
            execctrl = prog.execctrl_for(rng.randrange(16), rng.random() < 0.5)
            ls.configure(i, rand_clkdiv(rng), rand_pinctrl(rng, start_addr), execctrl)
        for _ in range(3):
            await ls.clock(0, lambda i, l: (False, False, False, False))
        for i in range(NSM):
            ls.set_enable(i, True)
        await run_session(ls, cycles, random_host(scale=2.0), toggle=0)
        dut._log.info(f"run {run}: {', '.join(n for n, _ in picked)}: no difference")
        not_run -= {n for n, _ in picked}
        run += 1
    dut._log.info(f"{len(files)} programs, each in at least one of {run} runs")
    ls.check_coverage(["jmp taken", "jmp not taken", "wait", "in", "out", "pull", "push",
                       "set", "stall wait", "stall pull", "wrap", "delay > 0"])
