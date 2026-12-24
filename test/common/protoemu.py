# SPDX-License-Identifier: Apache-2.0
"""Helpers shared by the tests: ISA v0 encoding, config packing, UART receiver."""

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


# UART TX (8N1), 8 ticks per bit
UART_PROG = [
    SET_PINS(1),             # 0: line idle = 1
    PULL(),                  # 1: loop
    SET_PINS(0, d=6),        # 2: start bit
    SET_X(7),                # 3
    OUT_PINS(1, d=6),        # 4: data bit
    JMP(4, COND_XDEC),       # 5
    SET_PINS(1, d=7),        # 6: stop bit
    JMP(1),                  # 7
]

# ======================================================================
# Config register packing (same format as core.v)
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
# UART receiver (8N1). get_bit: a function returning the current value of the line.
# ======================================================================
async def uart_receive_byte(clk, get_bit, bit_cycles):
    waited = 0
    while get_bit() == 0:                       # first let the line be idle (1)
        await RisingEdge(clk)
        waited += 1
        assert waited < 4 * bit_cycles, "Line did not go idle (1)"
    waited = 0
    while get_bit() == 1:                       # wait for the start bit
        await RisingEdge(clk)
        waited += 1
        assert waited < 4 * bit_cycles, "Start bit did not arrive"
    await ClockCycles(clk, bit_cycles // 2)
    assert get_bit() == 0, "Start bit is not 0 in the middle"
    value = 0
    for i in range(8):
        await ClockCycles(clk, bit_cycles)
        value |= get_bit() << i
    await ClockCycles(clk, bit_cycles)
    assert get_bit() == 1, "Stop bit is not 1"
    return value


async def uart_receive(clk, get_bit, bit_cycles, n):
    out = bytearray()
    for _ in range(n):
        out.append(await uart_receive_byte(clk, get_bit, bit_cycles))
    return bytes(out)



# ======================================================================
# ISA v1 additions (to be appended at the END of protoemu.py)
# ======================================================================
OP_WAIT, OP_IN = 0x1, 0x2
DEST_PINDIRS = 0b100
SRC_PINS, SRC_X, SRC_NULL = 0b000, 0b001, 0b011
COND_PIN = 0b11
WAIT_GPIO, WAIT_PIN = 0b00, 0b01      # absolute pin / relative to in_base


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


# UART RX (8N1), 16 ticks per bit (16x oversampling): CLKDIV = clk / (16 * baud).
# in_base = jmp_pin = RX pin, in_shiftdir = 0. Received byte is in ISR[31:24] (host: word >> 24).
# If the stop bit is 0 (framing error) there is no push.
#
# For back-to-back bytes (like FTDI, no gap between them) and fast/slow transmitters:
#  - 16x oversampling: the start edge is seen at most 1/16 bit late.
#  - The last data bit is outside the loop: the stop bit is checked at bit 9.375 (instead of
#    9.5), so the program returns to WAIT before the next start (bit 9.5).
#  - On the good path, a copy of the start sequence instead of JMP 0: the return is 1 tick shorter.
# Measured tolerance (back-to-back stream): transmitter -5% (fast) ... +4% (slow).
# The first version had the structure of pico-examples uart_rx.pio (8 ticks/bit, stop @ 9.5 bit);
# in that form it broke on back-to-back bytes if the transmitter was faster than ~1%.
UART_RX_TICKS_PER_BIT = 16
UART_RX_PROG = [
    WAIT(0, 0),               # 0:  t      falling edge of the start bit
    SET_X(6, d=15),           # 1:  t+1    x = 6 -> loop of 7 rounds (bit 0..6)
    JMP(3, d=6),              # 2:  t+17   padding: wait until the middle of bit 0
    IN_PINS(1),               # 3:  t+24   bitloop: sample mid-bit (bit 0 @ 1.5 bit)
    JMP(3, COND_XDEC, d=14),  # 4:         round = 16 ticks = 1 bit
    IN_PINS(1, d=13),         # 5:  t+136  bit 7 (8.5 bit)
    JMP(9, COND_PIN),         # 6:  t+150  stop bit (9.375 bit) if 1 -> good
    WAIT(1, 0),               # 7:         framing error: wait until the line returns to idle
    JMP(0),                   # 8
    PUSH(block=0),            # 9:  t+151  good: byte -> RX FIFO
    WAIT(0, 0),               # 10: t+152  next start (ready at bit 9.5)
    SET_X(6, d=15),           # 11:        copy of 1-2: same alignment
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
# Program placement (by hand until the assembler/linker exists)
# ======================================================================
def relocate(prog, base):
    """Shift the JMP addresses to move the program to address 'base' in imem.
    (When the assembler arrives it will do this with label/address resolution.)"""
    out = []
    for w in prog:
        if (w >> 12) == 0x0:                      # JMP: [5:0] address
            w = (w & ~0x3F) | ((w + base) & 0x3F)
        out.append(w)
    return out


def uart_tx_with_oe(base=0):
    """UART_PROG + pindirs prologue. In ISA v1 pindirs is 0 at reset (high-Z), so the
    SM starts from the prologue: first make the line idle (1), THEN start driving (no glitch),
    then jump to the program. Returns: (program, start_addr)."""
    prog = relocate(UART_PROG, base) + [SET_PINS(1), SET_PINDIRS(1), JMP(base)]
    return prog, base + len(UART_PROG)


# ======================================================================
# SPI master, mode 0 (ISA v1)
# ======================================================================
# Pins (test: MOSI = 0, MISO = 3, SCK = 8, CS = 9):
#   MOSI = out_base (OUT group, 1 pin)
#   SCK  = set_base, CS = set_base + 1 (SET group, 2 pins: SET PINS writes both at once)
#   MISO = in_base
#   CS must be on an external pull-up uio pin (8-15): uo_out pins give 0 while not driven,
#   so CS would stay active from reset until the first command of the program.
# Mode 0: SCK idles at 0; MOSI changes while SCK is low, MISO is read when SCK rises.
# The first TX word is "init": [31] = 1 -> opens the pindirs of MOSI (there is no other way to
#   open the direction of the OUT group: the SET group is only SCK/CS, and there is no MOV).
# Every following TX word is a byte:
#   [31:24] data (MSB first), [23] last: 1 = release CS after this byte
# PUSH blocks: the host must read one word from RX per byte, else the SM stops after 4 bytes.
# Timing: 6 ticks per bit (SCK 3 ticks high, 3 ticks low) -> 10 MHz at clkdiv 1.

_SPI_ALWAYS, _SPI_XDEC, _SPI_XZERO = 0b00, 0b01, 0b10
_SPI_DST_PINS, _SPI_DST_X, _SPI_DST_PINDIRS = 0b000, 0b001, 0b100
_SPI_CS_LOW_SCK_LOW, _SPI_CS_LOW_SCK_HIGH, _SPI_CS_HIGH = 0b00, 0b01, 0b10  # SET: [1]=CS, [0]=SCK


def _spi_jmp(addr, cond=_SPI_ALWAYS, d=0):
    return _enc(0x0, d, ((cond & 0x3) << 6) | (addr & 0x3F))


def _spi_out(dest, n, d=0):
    return _enc(0x3, d, (dest << 5) | (n & 0x1F))


def _spi_set(dest, value, d=0):
    return _enc(0x7, d, (dest << 5) | (value & 0x1F))


_SPI_IN_MISO = _enc(0x2, 0, (0b000 << 5) | 1)       # IN PINS, 1
_SPI_PULL = _enc(0x4, 0, 0x40)                       # PULL block
_SPI_PUSH = _enc(0x4, 0, 0xC0)                       # PUSH block

SPI_PROG = [
    # --- prologue: value first, then direction ---
    _spi_set(_SPI_DST_PINS, _SPI_CS_HIGH),           # 0  CS = 1 (inactive), SCK = 0
    _spi_set(_SPI_DST_PINDIRS, 0b11),                # 1  SCK and CS outputs
    _SPI_PULL,                                       # 2  init word
    _spi_out(_SPI_DST_PINDIRS, 1),                   # 3  MOSI output
    # --- byte ---
    _SPI_PULL,                                       # 4  top: data + last
    _spi_set(_SPI_DST_PINS, _SPI_CS_LOW_SCK_LOW),    # 5  CS active (no change if already active)
    _spi_set(_SPI_DST_X, 7),                         # 6  8 bits
    _spi_out(_SPI_DST_PINS, 1),                      # 7  bit: MOSI <- OSR (SCK low)
    _spi_set(_SPI_DST_PINS, _SPI_CS_LOW_SCK_HIGH, d=1),  # 8  SCK up
    _SPI_IN_MISO,                                    # 9  read MISO (SCK high)
    _spi_set(_SPI_DST_PINS, _SPI_CS_LOW_SCK_LOW),    # 10 SCK down
    _spi_jmp(7, _SPI_XDEC),                          # 11 until the 8 bits are done
    _SPI_PUSH,                                       # 12 read byte -> RX FIFO
    _spi_out(_SPI_DST_X, 1),                         # 13 last bit
    _spi_jmp(4, _SPI_XZERO),                         # 14 last = 0 -> CS stays low
    _spi_set(_SPI_DST_PINS, _SPI_CS_HIGH),           # 15 last = 1 -> release CS
    _spi_jmp(4),                                     # 16
]


def spi_pinctrl(mosi, sck, miso, start_addr=0):
    """MOSI = OUT group, SCK/CS = SET group (CS = sck + 1), MISO = in_base."""
    return ((mosi & 0xF)                 # [3:0]   out_base
            | (1 << 4)                   # [8:4]   out_count = 1
            | ((sck & 0xF) << 9)         # [12:9]  set_base
            | (2 << 13)                  # [15:13] set_count = 2 (SCK, CS)
            | (1 << 16)                  # [16]    out_shiftdir = 1 (MSB first)
            | ((start_addr & 0x3F) << 17)
            | ((miso & 0xF) << 23)       # [26:23] in_base
            | (1 << 31))                 # [31]    in_shiftdir = 1 (left)


# Host side
def spi_init():
    return 1 << 31                               # MOSI pindirs = 1


def spi_byte(byte, last=False):
    return ((byte & 0xFF) << 24) | ((1 if last else 0) << 23)


def spi_xfer(data):
    """One CS window: last = 1 on the last byte."""
    return [spi_byte(b, i == len(data) - 1) for i, b in enumerate(data)]

# I2C master (ISA v1)
# ======================================================================
# Pins: SDA = out_base = in_base, SCL = SDA + 1 = set_base.
# Open-drain: the pins value is always 0; only pindirs drives the line:
#   pindirs 1 = pull the line to 0, pindirs 0 = release (the pull-up makes it 1).
# Command word (out_shiftdir = 1, MSB first):
#   [31:30] op: 00 BYTE, 10 START, 11 STOP
#   [29:..] bits sent in order to OUT PINDIRS (1 = pull SDA, 0 = release)
# BYTE: 9 bits (8 data + ACK) are sent and SDA is read at the same time; the 9 bits read
# (in_shiftdir = 1) are pushed to the RX FIFO: [8:1] data, [0] ACK (0 = ACK).
# Timing: 10 ticks per bit (SCL 5 ticks low, 5 ticks high).
#   100 kHz @ 40 MHz -> clkdiv = 40. Clock stretching: WAIT after SCL is released.

_I2C_ALWAYS, _I2C_XDEC, _I2C_XZERO = 0b00, 0b01, 0b10
_I2C_DST_X, _I2C_DST_PINDIRS = 0b001, 0b100


def _i2c_jmp(addr, cond=_I2C_ALWAYS, d=0):
    return _enc(0x0, d, ((cond & 0x3) << 6) | (addr & 0x3F))


def _i2c_wait_scl_high(d=0):
    # WAIT 1, source 01 (relative to in_base), idx 1 -> SCL (= SDA + 1)
    return _enc(0x1, d, (1 << 7) | (0b01 << 5) | 1)


def _i2c_in_sda(d=0):
    return _enc(0x2, d, (0b000 << 5) | 1)           # IN PINS, 1


def _i2c_out(dest, n, d=0):
    return _enc(0x3, d, (dest << 5) | (n & 0x1F))


def _i2c_set(dest, value, d=0):
    return _enc(0x7, d, (dest << 5) | (value & 0x1F))


_I2C_PULL = _enc(0x4, 0, 0x40)                       # PULL block
_I2C_PUSH = _enc(0x4, 0, 0xC0)                       # PUSH block

I2C_PROG = [
    # --- decode command ---
    _I2C_PULL,                                       # 0  top: command word
    _i2c_out(_I2C_DST_X, 1),                         # 1  op[31]
    _i2c_jmp(16, _I2C_XZERO),                        # 2  0x -> BYTE
    _i2c_out(_I2C_DST_X, 1),                         # 3  op[30]
    _i2c_jmp(10, _I2C_XZERO),                        # 4  10 -> START, 11 -> STOP
    # --- STOP (entered while SCL is low) ---
    _i2c_out(_I2C_DST_PINDIRS, 1, d=4),              # 5  pull SDA (host: 1)
    _i2c_set(_I2C_DST_PINDIRS, 0, d=4),              # 6  release SCL
    _i2c_wait_scl_high(d=4),                         # 7  SCL is really 1
    _i2c_out(_I2C_DST_PINDIRS, 1, d=4),              # 8  release SDA (host: 0) -> STOP
    _i2c_jmp(0),                                     # 9
    # --- START / repeated START ---
    _i2c_out(_I2C_DST_PINDIRS, 1, d=4),              # 10 release SDA (host: 0)
    _i2c_set(_I2C_DST_PINDIRS, 0, d=4),              # 11 release SCL
    _i2c_wait_scl_high(d=4),                         # 12 SCL is really 1
    _i2c_out(_I2C_DST_PINDIRS, 1, d=4),              # 13 pull SDA (host: 1) -> START
    _i2c_set(_I2C_DST_PINDIRS, 1, d=4),              # 14 pull SCL
    _i2c_jmp(0),                                     # 15
    # --- BYTE: 9 bits (entered while SCL is low, left while low) ---
    _i2c_out(_I2C_DST_X, 1),                         # 16 discard op[30]
    _i2c_set(_I2C_DST_X, 8),                         # 17 9 bits
    _i2c_out(_I2C_DST_PINDIRS, 1, d=2),              # 18 bit: SDA <- OSR (SCL low)
    _i2c_set(_I2C_DST_PINDIRS, 0),                   # 19 release SCL
    _i2c_wait_scl_high(d=1),                         # 20 clock stretching
    _i2c_in_sda(d=1),                                # 21 read SDA
    _i2c_set(_I2C_DST_PINDIRS, 1),                   # 22 pull SCL
    _i2c_jmp(18, _I2C_XDEC),                         # 23 until the 9 bits are done
    _I2C_PUSH,                                       # 24 9 bits -> RX FIFO
    _i2c_jmp(0),                                     # 25
]


def i2c_pinctrl(sda, start_addr=0):
    """SDA = sda, SCL = sda + 1. OUT -> SDA, SET -> SCL, IN/WAIT in_base = SDA."""
    scl = sda + 1
    return ((sda & 0xF)                  # [3:0]   out_base
            | (1 << 4)                   # [8:4]   out_count = 1
            | ((scl & 0xF) << 9)         # [12:9]  set_base
            | (1 << 13)                  # [15:13] set_count = 1
            | (1 << 16)                  # [16]    out_shiftdir = 1 (MSB first)
            | ((start_addr & 0x3F) << 17)
            | ((sda & 0xF) << 23)        # [26:23] in_base
            | (1 << 31))                 # [31]    in_shiftdir = 1 (left)


# Host side: command words
def i2c_start():
    return (0b10 << 30) | (0b01 << 28)          # release SDA, then pull


def i2c_stop():
    return (0b11 << 30) | (0b10 << 28)          # pull SDA, then release


def i2c_write(byte):
    # pindirs 1 = pull to 0 -> data inverted; 9th bit 0 = release SDA (the slave will give ACK)
    return (((~byte & 0xFF) << 1) | 0) << 21


def i2c_read(ack=True):
    # 8 bits release SDA (the slave will drive); 9th bit: 1 = ACK (pull), 0 = NACK (release)
    return (1 if ack else 0) << 21


def i2c_result(word):
    """RX word -> (data, ack_bit). ack_bit 0 = ACK."""
    return (word >> 1) & 0xFF, word & 1

# ======================================================================
# ISA v2: wrap (EXECCTRL, 0x18 + n)
# ======================================================================
def pack_execctrl(wrap_bottom=0, wrap_top=0, wrap_en=1):
    """EXECCTRL: [5:0] wrap_bottom, [11:6] wrap_top, [12] wrap_en."""
    return ((wrap_en & 1) << 12) | ((wrap_top & 0x3F) << 6) | (wrap_bottom & 0x3F)


# UART TX v2: wrap (6 -> 1) instead of the closing JMP(1). 7 words.
# Stop bit is 9 ticks (10 in v1 because of the JMP): still >= 1 bit.
UART_TX_V2 = UART_PROG[:7]
UART_TX_V2_WRAP = (1, 6)            # (wrap_bottom, wrap_top), relative to the program


def uart_tx_v2_with_oe(base=0):
    """UART_TX_V2 + pindirs prologue (same order as uart_tx_with_oe).
    The prologue stops at wrap_top, wrap does not affect it.
    Returns: (program, start_addr, execctrl)."""
    prog = relocate(UART_TX_V2, base) + [SET_PINS(1), SET_PINDIRS(1), JMP(base)]
    bot, top = UART_TX_V2_WRAP
    return prog, base + len(UART_TX_V2), pack_execctrl(base + bot, base + top)


# UART RX v2: wrap (9 -> 0) instead of the copy of 10-12 on the good path. 10 words.
# Timing same as v1: PUSH t+151, WAIT(0) with wrap t+152 (the copy was also at t+152).
UART_RX_V2 = UART_RX_PROG[:10]
UART_RX_V2_WRAP = (0, 9)


def uart_rx_v2(base=0):
    """Returns: (program, execctrl). start_addr = base."""
    bot, top = UART_RX_V2_WRAP
    return relocate(UART_RX_V2, base), pack_execctrl(base + bot, base + top)
