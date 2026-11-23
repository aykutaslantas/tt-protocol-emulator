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
