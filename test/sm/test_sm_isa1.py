# SPDX-License-Identifier: Apache-2.0
"""
sm.v ISA v1 birim testleri: WAIT, IN, PUSH, PINDIRS, JMP PIN ve UART RX programi.

Test, imem'i (pc_o -> instr) ve FIFO'lari kendisi taklit eder. Butun girisler
clk'nin dusen kenarinda degistirilir.
"""

import os
import random
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "common"))

import cocotb
from cocotb.clock import Clock
from cocotb.triggers import ClockCycles, FallingEdge, ReadOnly, RisingEdge, Timer

from protoemu import (NOP, SET_PINS, SET_X, OUT_PINDIRS, PULL, JMP, COND_PIN,
                      WAIT, WAIT_GPIO, WAIT_PIN, IN_PINS, IN_X, IN_NULL, PUSH,
                      SET_PINDIRS, UART_RX_PROG, UART_RX_TICKS_PER_BIT)


# ------------------------------------------------------------------
# Yardimcilar
# ------------------------------------------------------------------
class Bench:
    def __init__(self, dut, prog):
        self.dut = dut
        self.prog = prog
        self.pins = 0                  # pins_in'in kopyasi
        self.pushes = []               # (rx_data) listesi

    async def imem(self):
        """Kombinasyonel imem taklidi: imem_addr'deki instruction'i ver (prefetch).
        imem_addr testin dusen kenarda surdugu girislere de bagli (JMP PIN -> pins_in),
        o yuzden dusen kenardan 1 ns SONRA okunur: girisler oturmus, yukselen kenar 4 ns uzakta."""
        while True:
            await FallingEdge(self.dut.clk)
            await Timer(1, unit="ns")
            a = int(self.dut.imem_addr.value)
            self.dut.instr.value = self.prog[a] if a < len(self.prog) else NOP

    async def rx_monitor(self):
        # rx_push ve rx_data KOMBINASYONEL: FIFO bunlari yukselen kenarda, kenardan
        # ONCEKI degerleriyle ornekler. Monitor de ayni degerleri gormeli: dusen kenarda
        # (imem yeni instruction'i verdikten sonra) ve bir sonraki yukselen kenardan once.
        while True:
            await FallingEdge(self.dut.clk)
            await ReadOnly()
            if int(self.dut.rx_push.value):
                self.pushes.append(int(self.dut.rx_data.value))

    def set_pin(self, idx, v):
        if v:
            self.pins |= 1 << idx
        else:
            self.pins &= ~(1 << idx)
        self.dut.pins_in.value = self.pins


# Ayni test icinde setup() birden fazla cagrilabilir: clock bir kez baslar,
# onceki bench'in imem/monitor coroutine'leri iptal edilir.
_ctx = {"clk": None, "tasks": []}


async def setup(dut, prog, pins_init=0, **cfg):
    """Reset, config, sonra enable (config enable'dan once yazilir)."""
    if _ctx["clk"] is None or _ctx["clk"].done():
        _ctx["clk"] = cocotb.start_soon(Clock(dut.clk, 10, unit="ns").start())
    for t in _ctx["tasks"]:
        t.cancel()
    _ctx["tasks"] = []
    b = Bench(dut, prog)
    b.pins = pins_init
    defaults = dict(clkdiv_int=1, clkdiv_frac=0, out_base=0, out_count=0, set_base=0,
                    set_count=1, out_shiftdir=0, start_addr=0, in_base=0, in_shiftdir=0,
                    jmp_pin=0, wrap_en=0, wrap_top=0, wrap_bottom=0,
                    side_base=0, side_count=0, side_pindir=0, side_opt=0,
                    release_on_disable=0, cycle_cnt=0)
    defaults.update(cfg)
    dut.rst_n.value = 0
    dut.en.value = 0
    for k, v in defaults.items():
        getattr(dut, k).value = v
    dut.tx_data.value = 0
    dut.tx_empty.value = 1
    dut.rx_full.value = 0
    dut.pins_in.value = b.pins
    dut.instr.value = NOP
    for _ in range(3):
        await FallingEdge(dut.clk)
    dut.rst_n.value = 1
    _ctx["tasks"] = [cocotb.start_soon(b.imem()), cocotb.start_soon(b.rx_monitor())]
    await ClockCycles(dut.clk, 2, rising=False)
    dut.en.value = 1
    return b


def pin_out(dut, n):
    return (int(dut.pins_out.value) >> n) & 1


def isr_model(isr, data, n, shiftdir):
    """IN'in golden modeli: data'nin alt n bitini ISR'a kaydir."""
    mask = (1 << n) - 1
    data &= mask
    if shiftdir:                                   # sola: alttan girer
        return ((isr << n) | data) & 0xFFFFFFFF
    return ((isr >> n) | (data << (32 - n))) & 0xFFFFFFFF   # saga: ustten girer


# ------------------------------------------------------------------
# Testler
# ------------------------------------------------------------------
@cocotb.test()
async def test_wait_absolute_and_relative(dut):
    """WAIT kosul saglanana kadar stall eder; mutlak ve in_base'e gore pin."""
    prog = [WAIT(1, 2, WAIT_GPIO),   # 0: pin 2 = 1 olana kadar bekle
            SET_PINS(1),             # 1
            WAIT(0, 1, WAIT_PIN),    # 2: pin (in_base + 1) = 6 -> 0 olana kadar bekle
            SET_PINS(0),             # 3
            JMP(4)]                  # 4: dur
    b = await setup(dut, prog, pins_init=1 << 6, in_base=5)

    await ClockCycles(dut.clk, 20, rising=False)
    assert int(dut.pc_o.value) == 0, "WAIT stall etmedi"
    assert pin_out(dut, 0) == 0

    b.set_pin(2, 1)
    await ClockCycles(dut.clk, 5, rising=False)
    assert pin_out(dut, 0) == 1, "WAIT 1 gpio 2 bitmedi"

    await ClockCycles(dut.clk, 20, rising=False)
    assert int(dut.pc_o.value) == 2, "goreli WAIT stall etmedi"

    b.set_pin(6, 0)
    await ClockCycles(dut.clk, 5, rising=False)
    assert pin_out(dut, 0) == 0, "WAIT 0 pin 1 (in_base=5 -> pin 6) bitmedi"


@cocotb.test()
async def test_in_shift_both_directions(dut):
    """IN X / IN NULL / IN PINS, saga ve sola kaydirma; golden modelle karsilastirma."""
    for shiftdir in (0, 1):
        prog = [SET_X(0b10110),      # 0
                IN_X(5),             # 1
                IN_NULL(3),          # 2
                PUSH(),              # 3
                IN_PINS(4),          # 4: in_base = 4 -> pins_in[7:4]
                PUSH(),              # 5
                JMP(6)]              # 6: dur
        b = await setup(dut, prog, in_base=4, in_shiftdir=shiftdir)
        b.set_pin(4, 1)
        b.set_pin(6, 1)              # pins_in[7:4] = 0b0101
        await ClockCycles(dut.clk, 20, rising=False)

        isr = isr_model(0, 0b10110, 5, shiftdir)
        isr = isr_model(isr, 0, 3, shiftdir)
        exp1 = isr
        exp2 = isr_model(0, 0b0101, 4, shiftdir)     # PUSH ISR'i sifirlar
        assert b.pushes == [exp1, exp2], \
            f"shiftdir={shiftdir}: {[hex(p) for p in b.pushes]} != {[hex(exp1), hex(exp2)]}"
        dut._log.info(f"shiftdir={shiftdir}: {[hex(p) for p in b.pushes]}")


@cocotb.test()
async def test_push_block_and_noblock(dut):
    """Dolu RX FIFO: block=1 stall eder, block=0 push'u yine verir (FIFO atar)."""
    prog = [SET_X(1), IN_X(1), PUSH(block=1), SET_PINS(1), JMP(4)]
    b = await setup(dut, prog)
    dut.rx_full.value = 1
    await ClockCycles(dut.clk, 20, rising=False)
    assert b.pushes == [] and pin_out(dut, 0) == 0, "block=1 dolu FIFO'da stall etmedi"
    dut.rx_full.value = 0
    await ClockCycles(dut.clk, 5, rising=False)
    assert b.pushes == [0x80000000] and pin_out(dut, 0) == 1

    prog = [SET_X(1), IN_X(1), PUSH(block=0), SET_PINS(1), JMP(4)]
    b = await setup(dut, prog)
    dut.rx_full.value = 1
    await ClockCycles(dut.clk, 10, rising=False)
    assert b.pushes == [0x80000000], "block=0 push vermedi"
    assert pin_out(dut, 0) == 1, "block=0 stall etti"


@cocotb.test()
async def test_pindirs(dut):
    """pindirs reset'te 0; SET PINDIRS ve OUT PINDIRS; pins_oe = pindirs & mask."""
    prog = [JMP(1),                  # 0: biraz bekle
            SET_PINDIRS(0b11),       # 1: pin 8, 9 -> sur
            SET_PINDIRS(0b01),       # 2: pin 9 -> birak
            PULL(),                  # 3: tx_data = 0b10 -> OSR
            OUT_PINDIRS(2),          # 4: pin 8 -> birak, pin 9 -> sur
            JMP(5)]                  # 5: dur
    b = await setup(dut, prog, clkdiv_int=4, set_base=8, set_count=2,
                    out_base=8, out_count=2)
    dut.tx_data.value = 0b10
    dut.tx_empty.value = 0

    seen = []
    for _ in range(40):
        await FallingEdge(dut.clk)
        oe = int(dut.pins_oe.value)
        if not seen or seen[-1] != oe:
            seen.append(oe)
    assert seen == [0x0000, 0x0300, 0x0100, 0x0200], [hex(s) for s in seen]


@cocotb.test()
async def test_jmp_pin(dut):
    """JMP PIN: pins_in[jmp_pin] = 1 ise atlar."""
    prog = [JMP(3, COND_PIN),        # 0
            SET_PINS(0),             # 1
            JMP(0),                  # 2
            SET_PINS(1),             # 3
            JMP(0)]                  # 4
    b = await setup(dut, prog, jmp_pin=3)
    await ClockCycles(dut.clk, 10, rising=False)
    assert pin_out(dut, 0) == 0
    b.set_pin(3, 1)
    await ClockCycles(dut.clk, 10, rising=False)
    assert pin_out(dut, 0) == 1
    b.set_pin(3, 0)
    await ClockCycles(dut.clk, 10, rising=False)
    assert pin_out(dut, 0) == 0


async def uart_send(dut, b, pin, byte, bit_cycles, stop=1):
    """Pin uzerinden 8N1 bir byte gonder (LSB once)."""
    bits = [0] + [(byte >> i) & 1 for i in range(8)] + [stop]
    for bit in bits:
        b.set_pin(pin, bit)
        await ClockCycles(dut.clk, bit_cycles, rising=False)
    b.set_pin(pin, 1)


@cocotb.test()
async def test_uart_rx(dut):
    """UART RX programi: rastgele byte'lar, +-%3 baud hatasi ve framing hatasi."""
    RX_PIN, CLKDIV = 6, 2
    NOMINAL = UART_RX_TICKS_PER_BIT * CLKDIV   # 32 clock / bit

    for err in (0.0, -0.03, +0.03):
        bit_cycles = round(NOMINAL * (1 + err))
        b = await setup(dut, UART_RX_PROG, pins_init=1 << RX_PIN,   # hat bosta 1
                        clkdiv_int=CLKDIV, in_base=RX_PIN, jmp_pin=RX_PIN, in_shiftdir=0)
        await ClockCycles(dut.clk, 3 * NOMINAL, rising=False)

        data = [random.randrange(256) for _ in range(16)]
        for byte in data:
            await uart_send(dut, b, RX_PIN, byte, bit_cycles)
            await ClockCycles(dut.clk, random.randrange(0, 3 * NOMINAL), rising=False)
        await ClockCycles(dut.clk, 2 * NOMINAL, rising=False)

        got = [(p >> 24) & 0xFF for p in b.pushes]
        dut._log.info(f"hata {err:+.0%}, {bit_cycles} clk/bit: {bytes(got).hex()}")
        assert got == data, f"hata {err:+.0%}: {bytes(got).hex()} != {bytes(data).hex()}"

    # Framing hatasi: stop biti 0 olan byte atilir, sonraki byte dogru alinir
    b = await setup(dut, UART_RX_PROG, pins_init=1 << RX_PIN,
                    clkdiv_int=CLKDIV, in_base=RX_PIN, jmp_pin=RX_PIN, in_shiftdir=0)
    await ClockCycles(dut.clk, 3 * NOMINAL, rising=False)
    await uart_send(dut, b, RX_PIN, 0x55, NOMINAL, stop=0)
    await ClockCycles(dut.clk, 2 * NOMINAL, rising=False)
    await uart_send(dut, b, RX_PIN, 0xA7, NOMINAL)
    await ClockCycles(dut.clk, 2 * NOMINAL, rising=False)
    got = [(p >> 24) & 0xFF for p in b.pushes]

    assert got == [0xA7], f"framing: {bytes(got).hex()}"


async def uart_send_stream(dut, b, pin, data, bit_cycles):
    """Byte'lari araya bosluk koymadan gonder (FTDI gibi). bit_cycles kesirli olabilir:
    bit sinirlari toplam sureden yuvarlanir, yuvarlama hatasi birikmez."""
    t, now = 0.0, 0
    for byte in data:
        for bit in [0] + [(byte >> i) & 1 for i in range(8)] + [1]:
            b.set_pin(pin, bit)
            t += bit_cycles
            n = round(t) - now
            await ClockCycles(dut.clk, n, rising=False)
            now += n
    b.set_pin(pin, 1)


@cocotb.test()
async def test_uart_rx_back_to_back(dut):
    """UART RX, bitisik byte'lar (araya bosluk yok) ve +-%3 baud hatasi.
    Regresyon: eski program (stop @ 9.5 bit, JMP 0 ile donus) burada hizli vericide
    bir sonraki start bitini gec goruyordu."""
    RX_PIN, CLKDIV = 6, 8                      # 128 clock / bit: ince zaman cozunurlugu
    NOMINAL = UART_RX_TICKS_PER_BIT * CLKDIV

    for err in (-0.03, 0.0, +0.03):
        b = await setup(dut, UART_RX_PROG, pins_init=1 << RX_PIN,
                        clkdiv_int=CLKDIV, in_base=RX_PIN, jmp_pin=RX_PIN, in_shiftdir=0)
        await ClockCycles(dut.clk, 3 * NOMINAL + random.randrange(NOMINAL), rising=False)

        data = [random.randrange(256) for _ in range(32)]
        await uart_send_stream(dut, b, RX_PIN, data, NOMINAL * (1 + err))
        await ClockCycles(dut.clk, 2 * NOMINAL, rising=False)

        got = [(p >> 24) & 0xFF for p in b.pushes]
        dut._log.info(f"bitisik, hata {err:+.0%}: {bytes(got).hex()}")
        assert got == data, f"bitisik, hata {err:+.0%}: {bytes(got).hex()} != {bytes(data).hex()}"


@cocotb.test()
async def test_prefetch_first_instruction(dut):
    """Prefetch: SM acildigi ilk clock'ta start_addr'daki instruction calisir (v1 ile ayni).
    instr_q SM kapaliyken imem[start_addr] ile dolmazsa bu test bozulur."""
    prog = [JMP(0), JMP(1), JMP(2),
            SET_PINS(1),             # 3: start_addr
            JMP(4)]
    b = await setup(dut, prog, start_addr=3)     # dusen kenar F0'da en=1 ile doner
    assert pin_out(dut, 0) == 0
    await ClockCycles(dut.clk, 1, rising=False)  # F1: R1'de SET execute
    assert pin_out(dut, 0) == 1, "ilk clock'ta start_addr'daki instruction calismadi"


@cocotb.test()
async def test_prefetch_imem_change_while_disabled(dut):
    """SM kapaliyken imem degisirse, SM acildigi ilk clock'ta YENI instruction calisir."""
    prog = [SET_PINS(1), JMP(1)]
    b = await setup(dut, prog)
    await ClockCycles(dut.clk, 5, rising=False)
    assert pin_out(dut, 0) == 1
    dut.en.value = 0
    b.prog[0] = SET_PINS(0)                      # host'un IMEM_WRITE'i gibi
    await ClockCycles(dut.clk, 3, rising=False)
    assert pin_out(dut, 0) == 1                  # kapaliyken pinler korunur
    dut.en.value = 1
    await ClockCycles(dut.clk, 1, rising=False)
    assert pin_out(dut, 0) == 0, "eski instruction calisti (instr_q tazelenmedi)"

# ------------------------------------------------------------------
# Wrap (EXECCTRL)
# ------------------------------------------------------------------
async def pc_trace(dut, n):
    """Su anki dusen kenardan baslayarak n dusen kenarda pc_o.
    pc rising edge'de degisir; dusen kenarda okunan deger siradaki instruction'in adresi.
    Liste = execute sirasi (clkdiv 1: her clock bir tick)."""
    t = []
    for i in range(n):
        if i:
            await FallingEdge(dut.clk)
        t.append(int(dut.pc_o.value))
    return t


@cocotb.test()
async def test_wrap_no_tick(dut):
    """wrap_top'tan wrap_bottom'a donus ekstra tick harcamaz: 2 instruction'lik dongu = 2 tick."""
    prog = [SET_PINS(1),             # 0: wrap_bottom
            SET_PINS(0)]             # 1: wrap_top (jmp yok)
    await setup(dut, prog, wrap_en=1, wrap_top=1, wrap_bottom=0)
    assert await pc_trace(dut, 8) == [0, 1] * 4
    # pin her clock'ta degisir: periyot 2 clock (jmp'li v1 dongusu 3 olurdu)
    levels = []
    for _ in range(6):
        await FallingEdge(dut.clk)
        levels.append(pin_out(dut, 0))
    assert levels in ([1, 0] * 3, [0, 1] * 3), levels


@cocotb.test()
async def test_wrap_jmp_at_top(dut):
    """wrap_top'taki JMP: alinmazsa wrap eder, alinirsa hedefe gider (jump kazanir)."""
    prog = [SET_PINS(0),             # 0: wrap_bottom
            JMP(4, COND_PIN),        # 1: wrap_top
            SET_PINS(1),             # 2: wrap varsa hic calismaz
            JMP(2),                  # 3
            SET_PINS(1),             # 4: jump hedefi
            JMP(4)]                  # 5
    # pin low: JMP alinmaz -> pc+1 (2) degil wrap_bottom (0)
    await setup(dut, prog, jmp_pin=3, wrap_en=1, wrap_top=1, wrap_bottom=0)
    assert await pc_trace(dut, 6) == [0, 1, 0, 1, 0, 1]
    assert pin_out(dut, 0) == 0

    # pin high: JMP alinir -> wrap degil hedef (4)
    await setup(dut, prog, pins_init=1 << 3, jmp_pin=3, wrap_en=1, wrap_top=1, wrap_bottom=0)
    assert await pc_trace(dut, 6) == [0, 1, 4, 5, 4, 5]


@cocotb.test()
async def test_wrap_disabled(dut):
    """wrap_en=0: wrap_top/wrap_bottom dolu olsa da v1 davranisi (pc+1)."""
    prog = [SET_PINS(1), SET_PINS(0)]            # sonrasi NOP
    await setup(dut, prog, wrap_en=0, wrap_top=1, wrap_bottom=0)
    assert await pc_trace(dut, 6) == [0, 1, 2, 3, 4, 5]


@cocotb.test()
async def test_wrap_after_delay_and_stall(dut):
    """wrap_top'taki instruction delay ve stall bitene kadar PC orada kalir, sonra wrap eder."""
    prog = [SET_PINS(1, d=2),        # 0: wrap_bottom, 1 + 2 tick
            WAIT(1, 3)]              # 1: wrap_top, pin 3 high olana kadar stall
    b = await setup(dut, prog, wrap_en=1, wrap_top=1, wrap_bottom=0)
    # R1: SET, R2-R3: delay, R4..: WAIT stall (pin low) -> pc 1'de kalir
    assert await pc_trace(dut, 8) == [0, 1, 1, 1, 1, 1, 1, 1]
    b.set_pin(3, 1)
    # bir sonraki rising edge'de WAIT gecer ve wrap eder
    await FallingEdge(dut.clk)
    assert await pc_trace(dut, 6) == [0, 1, 1, 1, 0, 1]

from protoemu import UART_RX_V2, UART_RX_V2_WRAP  # noqa: E402


@cocotb.test()
async def test_uart_rx_v2(dut):
    """UART RX v2 (wrap 9 -> 0, 10-12 kopyasi yok): zamanlama v1 ile ayni olmali.
    Bitisik akis, toleransin kenarlari dahil (v1 olcumu: -5% .. +4%), sonra framing hatasi.
    Wrap donuse bir tick ekleseydi hizli vericide (-4.5%) sonraki start gec gorulurdu."""
    RX_PIN, CLKDIV = 6, 8                      # 128 clock / bit
    NOMINAL = UART_RX_TICKS_PER_BIT * CLKDIV
    bot, top = UART_RX_V2_WRAP
    kw = dict(pins_init=1 << RX_PIN, clkdiv_int=CLKDIV, in_base=RX_PIN, jmp_pin=RX_PIN,
              in_shiftdir=0, wrap_en=1, wrap_top=top, wrap_bottom=bot)

    for err in (-0.045, -0.03, 0.0, +0.03, +0.035):
        b = await setup(dut, UART_RX_V2, **kw)
        await ClockCycles(dut.clk, 3 * NOMINAL + random.randrange(NOMINAL), rising=False)

        data = [random.randrange(256) for _ in range(32)]
        await uart_send_stream(dut, b, RX_PIN, data, NOMINAL * (1 + err))
        await ClockCycles(dut.clk, 2 * NOMINAL, rising=False)

        got = [(p >> 24) & 0xFF for p in b.pushes]
        dut._log.info(f"v2 bitisik, hata {err:+.1%}: {bytes(got).hex()}")
        assert got == data, f"v2 bitisik, hata {err:+.1%}: {bytes(got).hex()} != {bytes(data).hex()}"

    # Framing hatasi: stop biti 0 olan byte atilir (yol: 7-8, wrap'e girmez), sonraki dogru alinir
    b = await setup(dut, UART_RX_V2, **kw)
    await ClockCycles(dut.clk, 3 * NOMINAL, rising=False)
    await uart_send(dut, b, RX_PIN, 0x55, NOMINAL, stop=0)
    await ClockCycles(dut.clk, 2 * NOMINAL, rising=False)
    await uart_send(dut, b, RX_PIN, 0xA7, NOMINAL)
    await ClockCycles(dut.clk, 2 * NOMINAL, rising=False)
    got = [(p >> 24) & 0xFF for p in b.pushes]
    assert got == [0xA7], f"v2 framing: {bytes(got).hex()}"

# ------------------------------------------------------------------
# Side-set ve release_on_disable (EXECCTRL [21:13])
# ------------------------------------------------------------------
def side_field(count, opt, s=0, delay=0, en=1):
    """[11:8] alanini side-set tablosuna gore kur (isa-v2-proposal 4.1).
    count + opt bit ustten alinir: [11] en (opt=1 ise), sonra s1 s0, en altta delay."""
    nb = count + opt
    assert 0 <= delay < (1 << (4 - nb)), "delay, side bitlerine tasiyor"
    f = delay
    if count:
        f |= s << (4 - nb)
    if opt and en:
        f |= 1 << 3
    return f


def with_side(word, field):
    """Delay'i 0 olan bir instruction'a [11:8] alanini ekle."""
    assert word & 0x0F00 == 0
    return word | (field << 8)


async def trace(dut, n, f):
    """Sonraki n dusen kenarda f()'nin degeri."""
    out = []
    for _ in range(n):
        await FallingEdge(dut.clk)
        out.append(f())
    return out


def run_lengths(seq):
    """[1,1,0,0,0] -> [(1,2),(0,3)]"""
    out = []
    for v in seq:
        if out and out[-1][0] == v:
            out[-1][1] += 1
        else:
            out.append([v, 1])
    return [tuple(r) for r in out]


def pins_field(dut, base, width):
    return (int(dut.pins_out.value) >> base) & ((1 << width) - 1)


def oe_bit(dut, n):
    return (int(dut.pins_oe.value) >> n) & 1


@cocotb.test()
async def test_sideset_basic(dut):
    """side_count=2: her instruction s1 s0'i side_base, side_base+1'e yazar, ayni clock'ta.
    Side pinleri pins_mask'e eklenir."""
    f = lambda s: side_field(2, 0, s)
    prog = [with_side(SET_X(0), f(0b01)),
            with_side(SET_X(0), f(0b10)),
            with_side(SET_X(0), f(0b11)),
            with_side(JMP(3), f(0b00))]
    await setup(dut, prog, side_base=4, side_count=2)
    assert await trace(dut, 5, lambda: pins_field(dut, 4, 2)) == [0b01, 0b10, 0b11, 0, 0]
    assert int(dut.pins_mask.value) & 0x0030 == 0x0030, hex(int(dut.pins_mask.value))
    assert int(dut.pins_oe.value) == 0, "pindirs 0 iken side pinleri surulmemeli"


@cocotb.test()
async def test_sideset_delay_range(dut):
    """Tablonun her satiri: side bitleri delay'e sizmaz, delay kalan bitlerle tam calisir.
    Pin s0 her instruction'da degisir; high ve low run'lari tam (max_delay + 1) tick."""
    for count, opt, max_delay in ((1, 0, 7), (2, 0, 3), (1, 1, 3), (2, 1, 1)):
        ones = (1 << count) - 1
        prog = [with_side(SET_X(0), side_field(count, opt, ones, max_delay)),
                with_side(JMP(0), side_field(count, opt, 0, max_delay))]
        await setup(dut, prog, side_base=4, side_count=count, side_opt=opt)
        r = run_lengths(await trace(dut, 12 * (max_delay + 1), lambda: pins_field(dut, 4, 1)))
        r = r[1:-1]                                    # yarim ilk/son run'i at
        assert r, f"count={count} opt={opt}: pin degismedi"
        assert all(n == max_delay + 1 for _, n in r), f"count={count} opt={opt}: {r}"


@cocotb.test()
async def test_sideset_opt_enable(dut):
    """side_opt=1: en=0 olan instruction side pinine dokunmaz, en=1 olan yazar."""
    f = lambda s, en: side_field(1, 1, s, en=en)
    prog = [with_side(SET_X(0), f(1, 1)),      # 0: pin = 1
            with_side(SET_X(0), f(0, 0)),      # 1: en=0 -> pin 1 kalir
            with_side(SET_X(0), f(0, 1)),      # 2: pin = 0
            with_side(JMP(3), f(1, 0))]        # 3: en=0 -> pin 0 kalir (s=1 olsa da)
    await setup(dut, prog, side_base=4, side_count=1, side_opt=1)
    assert await trace(dut, 5, lambda: pins_field(dut, 4, 1)) == [1, 1, 0, 0, 0]


@cocotb.test()
async def test_sideset_pindir(dut):
    """side_pindir=1: side bitleri pins'e degil pindirs'e yazilir (open drain).
    Pin degeri 0 kalir, sadece output enable degisir."""
    f = lambda s: side_field(1, 0, s)
    prog = [with_side(SET_X(0), f(1)),         # 0: pindirs[8] = 1 (hatti cek)
            with_side(SET_X(0), f(0)),         # 1: pindirs[8] = 0 (birak)
            with_side(JMP(2), f(0))]
    await setup(dut, prog, side_base=8, side_count=1, side_pindir=1)
    oe, val = [], []
    for _ in range(4):
        await FallingEdge(dut.clk)
        oe.append(oe_bit(dut, 8))
        val.append(pins_field(dut, 8, 1))
    assert oe == [1, 0, 0, 0], oe
    assert val == [0, 0, 0, 0], val


@cocotb.test()
async def test_sideset_issue_time_on_stall(dut):
    """Side-set ISSUE'da uygulanir, stall'u beklemez (I2C clock stretching).
    'wait 1 gpio 9 side 0': SCL (pin 9) once birakilir, sonra beklenir. Execute-time
    olsaydi SCL, beklenen 1 seviyesi hic gelmeden cekili kalirdi (deadlock)."""
    f = lambda s: side_field(1, 1, s)
    prog = [with_side(SET_X(0), f(1)),                   # 0: SCL'yi cek
            with_side(WAIT(1, 9, WAIT_GPIO), f(0)),      # 1: SCL'yi birak, SCL=1 bekle
            SET_PINS(1),                                 # 2: gecti isareti (pin 0)
            JMP(3)]
    b = await setup(dut, prog, side_base=9, side_count=1, side_opt=1, side_pindir=1)
    await FallingEdge(dut.clk)
    assert oe_bit(dut, 9) == 1, "SET side 1 SCL'yi cekmedi"
    for i in range(10):                                  # pin 9 low: WAIT stall
        await FallingEdge(dut.clk)
        assert oe_bit(dut, 9) == 0, f"stall'in {i}. clock'unda SCL hala cekili (execute-time?)"
        assert int(dut.pc_o.value) == 1 and pin_out(dut, 0) == 0, "WAIT stall etmedi"
    b.set_pin(9, 1)                                      # slave SCL'yi birakti
    await ClockCycles(dut.clk, 4, rising=False)
    assert pin_out(dut, 0) == 1, "WAIT gecmedi"


@cocotb.test()
async def test_sideset_priority(dut):
    """Ayni instruction ayni pine hem SET hem side ile yazarsa side-set kazanir
    (pins ve pindirs icin ayri ayri)."""
    f = lambda s: side_field(1, 0, s)
    # pins: SET grubu = side pini = pin 0
    prog = [with_side(SET_PINS(1), f(0)),      # SET 1, side 0 -> 0
            with_side(SET_PINS(0), f(1)),      # SET 0, side 1 -> 1
            with_side(JMP(2), f(1))]
    await setup(dut, prog, side_base=0, side_count=1)
    assert await trace(dut, 3, lambda: pin_out(dut, 0)) == [0, 1, 1]

    # pindirs: SET pindirs ve side_pindir ayni pinde (pin 8)
    prog = [with_side(SET_PINDIRS(1), f(0)),   # SET pindirs 1, side 0 -> 0
            with_side(SET_PINDIRS(0), f(1)),   # SET pindirs 0, side 1 -> 1
            with_side(JMP(2), f(1))]
    await setup(dut, prog, set_base=8, side_base=8, side_count=1, side_pindir=1)
    assert await trace(dut, 3, lambda: oe_bit(dut, 8)) == [0, 1, 1]


@cocotb.test()
async def test_sideset_reserved_and_no_wrap(dut):
    """side_count=3 ve (side_opt=1, side_count=0) rezerve: side-set yok, delay 4 bit tam.
    Side pinleri 15'in ustune tasmaz."""
    for count, opt in ((3, 0), (3, 1), (0, 1)):
        prog = [SET_PINS(1, d=15), SET_PINS(0, d=15)]
        await setup(dut, prog, side_base=0, side_count=count, side_opt=opt,
                    wrap_en=1, wrap_top=1, wrap_bottom=0)   # 2 instruction dongu
        r = run_lengths(await trace(dut, 80, lambda: pin_out(dut, 0)))[1:-1]
        assert r and all(n == 16 for _, n in r), f"count={count} opt={opt}: {r}"
        assert int(dut.pins_mask.value) == 0x0001, hex(int(dut.pins_mask.value))

    await setup(dut, [JMP(0)], side_base=15, side_count=2)
    assert int(dut.pins_mask.value) == 0x8001, hex(int(dut.pins_mask.value))  # pin 16 yok


@cocotb.test()
async def test_release_on_disable(dut):
    """release_on_disable=1: SM kapaliyken pins_oe = 0, pindirs korunur (acinca geri gelir).
    release_on_disable=0: v1 davranisi, kapali SM pinlerini surmeye devam eder."""
    prog = [SET_PINDIRS(1), JMP(1)]
    for rod in (1, 0):
        await setup(dut, prog, set_base=8, release_on_disable=rod)
        await ClockCycles(dut.clk, 3, rising=False)
        assert oe_bit(dut, 8) == 1
        dut.en.value = 0
        await Timer(1, unit="ns")
        assert oe_bit(dut, 8) == (0 if rod else 1), f"rod={rod}: kapaliyken oe={oe_bit(dut, 8)}"
        await ClockCycles(dut.clk, 3, rising=False)
        assert oe_bit(dut, 8) == (0 if rod else 1)
        dut.en.value = 1
        await Timer(1, unit="ns")                      # henuz hic instruction calismadi
        assert oe_bit(dut, 8) == 1, f"rod={rod}: pindirs korunmamis"
