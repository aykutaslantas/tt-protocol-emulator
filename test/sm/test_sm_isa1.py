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
from cocotb.triggers import ClockCycles, FallingEdge, ReadOnly, RisingEdge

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
        """Her dusen kenarda pc'ye karsilik gelen instruction'i ver (kombinasyonel okuma gibi)."""
        while True:
            await FallingEdge(self.dut.clk)
            pc = int(self.dut.pc_o.value)
            self.dut.instr.value = self.prog[pc] if pc < len(self.prog) else NOP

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
                    jmp_pin=0)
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
async def test_input_latency(dut):
    """ISA v2: girisler SM icinde 1 flop daha gecer (pins_abs/pins_rel).
    Pin dusen kenarda degisir; WAIT 2. yukselen kenarda gecer, SET 3.'de yazar."""
    prog = [WAIT(1, 2, WAIT_GPIO),   # 0: pin 2 = 1 bekle
            SET_PINS(1),             # 1
            JMP(2)]                  # 2: dur
    b = await setup(dut, prog, set_count=1)
    await ClockCycles(dut.clk, 10, rising=False)
    assert int(dut.pc_o.value) == 0

    b.set_pin(2, 1)                              # dusen kenar F0
    await ClockCycles(dut.clk, 2, rising=False)  # F2: R1 pins_abs, R2 WAIT execute
    assert pin_out(dut, 0) == 0, "giris gecikmesi 1 clock'tan kisa (v1 davranisi?)"
    await ClockCycles(dut.clk, 1, rising=False)  # F3: R3 SET execute
    assert pin_out(dut, 0) == 1, "WAIT beklenen clock'ta gecmedi"

@cocotb.test()
async def test_in_pins_wraps(dut):
    """ISA v2: IN pins 15'ten 0'a sarar (rotate). in_base=14, 4 bit: pin 14, 15, 0, 1."""
    prog = [IN_PINS(4),              # 0
            PUSH(),                  # 1
            JMP(2)]                  # 2: dur
    pins = (1 << 15) | (1 << 0)      # pin14=0, pin15=1, pin0=1, pin1=0
    b = await setup(dut, prog, pins_init=pins, in_base=14, in_shiftdir=1)
    await ClockCycles(dut.clk, 10, rising=False)
    assert len(b.pushes) == 1, f"push sayisi {len(b.pushes)}"
    assert b.pushes[0] == 0b0110, f"ISR={b.pushes[0]:#x}, beklenen 0x6 (v1: 0x2)"
