# SPDX-License-Identifier: Apache-2.0
"""Testlerin ortak kullandigi yardimcilar: ISA v0 encoding, config paketleme, UART alici."""

from cocotb.triggers import ClockCycles, RisingEdge

# ======================================================================
# ISA v0 encoding (mini assembler)
# ======================================================================
OP_JMP, OP_OUT, OP_PULL, OP_SET = 0x0, 0x3, 0x4, 0x7
DEST_PINS, DEST_X = 0b000, 0b001
COND_ALWAYS, COND_XDEC, COND_NOTX = 0b00, 0b01, 0b10
NOP = 0xF000


def _enc(op, delay, operand):
    assert 0 <= delay <= 15 and 0 <= operand <= 0xFF
    return (op << 12) | (delay << 8) | operand


def SET_PINS(v, d=0):
    return _enc(OP_SET, d, (DEST_PINS << 5) | (v & 0x1F))


def SET_X(v, d=0):
    return _enc(OP_SET, d, (DEST_X << 5) | (v & 0x1F))


def OUT_PINS(n, d=0):
    return _enc(OP_OUT, d, (DEST_PINS << 5) | (n & 0x1F))


def OUT_X(n, d=0):
    return _enc(OP_OUT, d, (DEST_X << 5) | (n & 0x1F))


def PULL(d=0, block=1):
    return _enc(OP_PULL, d, block << 6)


def JMP(addr, cond=COND_ALWAYS, d=0):
    return _enc(OP_JMP, d, (cond << 6) | (addr & 0x3F))


# UART TX (8N1), bit basina 8 tick
UART_PROG = [
    SET_PINS(1),             # 0: hat idle = 1
    PULL(),                  # 1: loop
    SET_PINS(0, d=6),        # 2: start bit
    SET_X(7),                # 3
    OUT_PINS(1, d=6),        # 4: data bit
    JMP(4, COND_XDEC),       # 5
    SET_PINS(1, d=7),        # 6: stop bit
    JMP(1),                  # 7
]

# ======================================================================
# Config register paketleme (core.v ile ayni format)
# ======================================================================
def pack_clkdiv(integer, frac=0):
    return ((integer & 0xFFFF) << 16) | ((frac & 0xFF) << 8)


def pack_pinctrl(out_base=0, out_count=1, set_base=0, set_count=1,
                 shiftdir=0, start_addr=0):
    return ((out_base & 0xF)
            | ((out_count & 0x1F) << 4)
            | ((set_base & 0xF) << 9)
            | ((set_count & 0x7) << 13)
            | ((shiftdir & 0x1) << 16)
            | ((start_addr & 0x3F) << 17))


# ======================================================================
# UART alici (8N1). get_bit: hattin anlik degerini donduren fonksiyon.
# ======================================================================
async def uart_receive_byte(clk, get_bit, bit_cycles):
    waited = 0
    while get_bit() == 0:                       # once hat idle (1) olsun
        await RisingEdge(clk)
        waited += 1
        assert waited < 4 * bit_cycles, "Hat idle'a (1) gelmedi"
    waited = 0
    while get_bit() == 1:                       # start bit'i bekle
        await RisingEdge(clk)
        waited += 1
        assert waited < 4 * bit_cycles, "Start bit gelmedi"
    await ClockCycles(clk, bit_cycles // 2)
    assert get_bit() == 0, "Start bit ortasinda 0 degil"
    value = 0
    for i in range(8):
        await ClockCycles(clk, bit_cycles)
        value |= get_bit() << i
    await ClockCycles(clk, bit_cycles)
    assert get_bit() == 1, "Stop bit 1 degil"
    return value


async def uart_receive(clk, get_bit, bit_cycles, n):
    out = bytearray()
    for _ in range(n):
        out.append(await uart_receive_byte(clk, get_bit, bit_cycles))
    return bytes(out)



# ======================================================================
# ISA v1 eklemeleri (protoemu.py'nin SONUNA eklenecek)
# ======================================================================
OP_WAIT, OP_IN = 0x1, 0x2
DEST_PINDIRS = 0b100
SRC_PINS, SRC_X, SRC_NULL = 0b000, 0b001, 0b011
COND_PIN = 0b11
WAIT_GPIO, WAIT_PIN = 0b00, 0b01      # mutlak pin / in_base'e gore


def WAIT(level, idx, src=WAIT_PIN, d=0):
    return _enc(OP_WAIT, d, ((level & 1) << 7) | ((src & 0x3) << 5) | (idx & 0xF))


def IN_PINS(n, d=0):
    return _enc(OP_IN, d, (SRC_PINS << 5) | (n & 0x1F))


def IN_X(n, d=0):
    return _enc(OP_IN, d, (SRC_X << 5) | (n & 0x1F))


def IN_NULL(n, d=0):
    return _enc(OP_IN, d, (SRC_NULL << 5) | (n & 0x1F))


def PUSH(d=0, block=0):
    return _enc(OP_PULL, d, 0x80 | ((block & 1) << 6))


def SET_PINDIRS(v, d=0):
    return _enc(OP_SET, d, (DEST_PINDIRS << 5) | (v & 0x1F))


def OUT_PINDIRS(n, d=0):
    return _enc(OP_OUT, d, (DEST_PINDIRS << 5) | (n & 0x1F))


# UART RX (8N1), bit basina 16 tick (16x ornekleme): CLKDIV = clk / (16 * baud).
# in_base = jmp_pin = RX pini, in_shiftdir = 0. Alinan byte ISR[31:24]'te (host: word >> 24).
# Stop biti 0 ise (framing hatasi) push yok.
#
# Bitisik byte'lar (FTDI gibi, araya bosluk yok) ve hizli/yavas verici icin:
#  - 16x ornekleme: start kenari en fazla 1/16 bit gec gorulur.
#  - Son data biti dongu disinda: stop biti 9.375. bitte kontrol edilir (9.5 yerine),
#    boylece program bir sonraki start'tan once WAIT'e doner (9.5. bit).
#  - good yolunda JMP 0 yerine baslangic dizisinin kopyasi: donus 1 tick kisalir.
# Olculen tolerans (bitisik akis): verici -5% (hizli) ... +4% (yavas).
# Ilk surum pico-examples uart_rx.pio'nun yapisindaydi (8 tick/bit, stop @ 9.5 bit);
# o haliyle bitisik byte'larda verici ~%1'den hizliysa bozuluyordu.
UART_RX_TICKS_PER_BIT = 16
UART_RX_PROG = [
    WAIT(0, 0),               # 0:  t      start bitinin dusen kenari
    SET_X(6, d=15),           # 1:  t+1    x = 6 -> dongu 7 tur (bit 0..6)
    JMP(3, d=6),              # 2:  t+17   dolgu: bit 0'in ortasina kadar bekle
    IN_PINS(1),               # 3:  t+24   bitloop: bitin ortasinda ornekle (bit 0 @ 1.5 bit)
    JMP(3, COND_XDEC, d=14),  # 4:         tur = 16 tick = 1 bit
    IN_PINS(1, d=13),         # 5:  t+136  bit 7 (8.5 bit)
    JMP(9, COND_PIN),         # 6:  t+150  stop biti (9.375 bit) 1 ise -> good
    WAIT(1, 0),               # 7:         framing hatasi: hat bosa donene kadar bekle
    JMP(0),                   # 8
    PUSH(block=0),            # 9:  t+151  good: byte -> RX FIFO
    WAIT(0, 0),               # 10: t+152  sonraki start (9.5. bitte hazir)
    SET_X(6, d=15),           # 11:        1-2'nin kopyasi: ayni hizalama
    JMP(3, d=6),              # 12
]


def pack_pinctrl_v1(out_base=0, out_count=1, set_base=0, set_count=1, shiftdir=0,
                    start_addr=0, in_base=0, jmp_pin=0, in_shiftdir=0):
    """PINCTRL, ISA v1 alanlariyla: [26:23] in_base, [30:27] jmp_pin, [31] in_shiftdir."""
    return (pack_pinctrl(out_base, out_count, set_base, set_count, shiftdir, start_addr)
            | ((in_base & 0xF) << 23)
            | ((jmp_pin & 0xF) << 27)
            | ((in_shiftdir & 0x1) << 31))


# ======================================================================
# Program yerlesimi (assembler/linker gelene kadar elle)
# ======================================================================
def relocate(prog, base):
    """Programi imem'de 'base' adresine tasimak icin JMP adreslerini kaydir.
    (Assembler gelince bunu label/adres cozumu yapacak.)"""
    out = []
    for w in prog:
        if (w >> 12) == 0x0:                      # JMP: [5:0] adres
            w = (w & ~0x3F) | ((w + base) & 0x3F)
        out.append(w)
    return out


def uart_tx_with_oe(base=0):
    """UART_PROG + pindirs prologu. ISA v1'de pindirs reset'te 0 (high-Z), bu yuzden
    SM prologdan baslar: once hatti idle (1) yap, SONRA surmeye basla (glitch olmasin),
    sonra programa atla. Donus: (program, start_addr)."""
    prog = relocate(UART_PROG, base) + [SET_PINS(1), SET_PINDIRS(1), JMP(base)]
    return prog, base + len(UART_PROG)
