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


# ======================================================================
# SPI master, mode 0 (ISA v1)
# ======================================================================
# Pinler (test: MOSI = 0, MISO = 3, SCK = 8, CS = 9):
#   MOSI = out_base (OUT grubu, 1 pin)
#   SCK  = set_base, CS = set_base + 1 (SET grubu, 2 pin: SET PINS ikisini birden yazar)
#   MISO = in_base
#   CS, harici pull-up'li bir uio pininde (8-15) olmali: uo_out pinleri surulmezken 0
#   verir, yani CS reset'ten programin ilk komutuna kadar aktif kalirdi.
# Mode 0: SCK bosta 0; MOSI SCK dusukken degisir, MISO SCK yukselince okunur.
# Ilk TX word'u "init": [31] = 1 -> MOSI'nin pindirs'ini acar (OUT grubunun yonunu
#   acmanin baska yolu yok: SET grubu sadece SCK/CS, MOV da yok).
# Sonraki her TX word'u bir byte:
#   [31:24] data (MSB once), [23] last: 1 = bu byte'tan sonra CS'yi kaldir
# PUSH bloklu: host her byte icin RX'ten bir word okumali, yoksa SM 4 byte'tan sonra durur.
# Zamanlama: bit basina 6 tick (SCK 3 tick yuksek, 3 tick dusuk) -> clkdiv 1'de 10 MHz.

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
    # --- prolog: once deger, sonra yon ---
    _spi_set(_SPI_DST_PINS, _SPI_CS_HIGH),           # 0  CS = 1 (pasif), SCK = 0
    _spi_set(_SPI_DST_PINDIRS, 0b11),                # 1  SCK ve CS cikis
    _SPI_PULL,                                       # 2  init word'u
    _spi_out(_SPI_DST_PINDIRS, 1),                   # 3  MOSI cikis
    # --- byte ---
    _SPI_PULL,                                       # 4  top: data + last
    _spi_set(_SPI_DST_PINS, _SPI_CS_LOW_SCK_LOW),    # 5  CS aktif (zaten aktifse degismez)
    _spi_set(_SPI_DST_X, 7),                         # 6  8 bit
    _spi_out(_SPI_DST_PINS, 1),                      # 7  bit: MOSI <- OSR (SCK dusuk)
    _spi_set(_SPI_DST_PINS, _SPI_CS_LOW_SCK_HIGH, d=1),  # 8  SCK yukari
    _SPI_IN_MISO,                                    # 9  MISO'yu oku (SCK yuksek)
    _spi_set(_SPI_DST_PINS, _SPI_CS_LOW_SCK_LOW),    # 10 SCK asagi
    _spi_jmp(7, _SPI_XDEC),                          # 11 8 bit bitene kadar
    _SPI_PUSH,                                       # 12 okunan byte -> RX FIFO
    _spi_out(_SPI_DST_X, 1),                         # 13 last biti
    _spi_jmp(4, _SPI_XZERO),                         # 14 last = 0 -> CS dusuk kalsin
    _spi_set(_SPI_DST_PINS, _SPI_CS_HIGH),           # 15 last = 1 -> CS'yi kaldir
    _spi_jmp(4),                                     # 16
]


def spi_pinctrl(mosi, sck, miso, start_addr=0):
    """MOSI = OUT grubu, SCK/CS = SET grubu (CS = sck + 1), MISO = in_base."""
    return ((mosi & 0xF)                 # [3:0]   out_base
            | (1 << 4)                   # [8:4]   out_count = 1
            | ((sck & 0xF) << 9)         # [12:9]  set_base
            | (2 << 13)                  # [15:13] set_count = 2 (SCK, CS)
            | (1 << 16)                  # [16]    out_shiftdir = 1 (MSB once)
            | ((start_addr & 0x3F) << 17)
            | ((miso & 0xF) << 23)       # [26:23] in_base
            | (1 << 31))                 # [31]    in_shiftdir = 1 (sola)


# Host tarafi
def spi_init():
    return 1 << 31                               # MOSI pindirs = 1


def spi_byte(byte, last=False):
    return ((byte & 0xFF) << 24) | ((1 if last else 0) << 23)


def spi_xfer(data):
    """Bir CS penceresi: son byte'ta last = 1."""
    return [spi_byte(b, i == len(data) - 1) for i, b in enumerate(data)]

# I2C master (ISA v1)
# ======================================================================
# Pinler: SDA = out_base = in_base, SCL = SDA + 1 = set_base.
# Open-drain: pins degeri hep 0; hatti sadece pindirs surer:
#   pindirs 1 = hatti 0'a cek, pindirs 0 = birak (pull-up 1 yapar).
# Komut word'u (out_shiftdir = 1, MSB once):
#   [31:30] op: 00 BYTE, 10 START, 11 STOP
#   [29:..] OUT PINDIRS'e sirayla giden bitler (1 = SDA'yi cek, 0 = birak)
# BYTE: 9 bit (8 data + ACK) gonderilir ve ayni anda SDA okunur; okunan 9 bit
# (in_shiftdir = 1) RX FIFO'ya push edilir: [8:1] data, [0] ACK (0 = ACK).
# Zamanlama: bit basina 10 tick (SCL 5 tick dusuk, 5 tick yuksek).
#   100 kHz @ 60 MHz -> clkdiv = 60. Clock stretching: SCL birakildiktan sonra WAIT.

_I2C_ALWAYS, _I2C_XDEC, _I2C_XZERO = 0b00, 0b01, 0b10
_I2C_DST_X, _I2C_DST_PINDIRS = 0b001, 0b100


def _i2c_jmp(addr, cond=_I2C_ALWAYS, d=0):
    return _enc(0x0, d, ((cond & 0x3) << 6) | (addr & 0x3F))


def _i2c_wait_scl_high(d=0):
    # WAIT 1, kaynak 01 (in_base'e gore), idx 1 -> SCL (= SDA + 1)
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
    # --- komut coz ---
    _I2C_PULL,                                       # 0  top: komut word'u
    _i2c_out(_I2C_DST_X, 1),                         # 1  op[31]
    _i2c_jmp(16, _I2C_XZERO),                        # 2  0x -> BYTE
    _i2c_out(_I2C_DST_X, 1),                         # 3  op[30]
    _i2c_jmp(10, _I2C_XZERO),                        # 4  10 -> START, 11 -> STOP
    # --- STOP (SCL dusukken girilir) ---
    _i2c_out(_I2C_DST_PINDIRS, 1, d=4),              # 5  SDA'yi cek (host: 1)
    _i2c_set(_I2C_DST_PINDIRS, 0, d=4),              # 6  SCL'yi birak
    _i2c_wait_scl_high(d=4),                         # 7  SCL gercekten 1
    _i2c_out(_I2C_DST_PINDIRS, 1, d=4),              # 8  SDA'yi birak (host: 0) -> STOP
    _i2c_jmp(0),                                     # 9
    # --- START / repeated START ---
    _i2c_out(_I2C_DST_PINDIRS, 1, d=4),              # 10 SDA'yi birak (host: 0)
    _i2c_set(_I2C_DST_PINDIRS, 0, d=4),              # 11 SCL'yi birak
    _i2c_wait_scl_high(d=4),                         # 12 SCL gercekten 1
    _i2c_out(_I2C_DST_PINDIRS, 1, d=4),              # 13 SDA'yi cek (host: 1) -> START
    _i2c_set(_I2C_DST_PINDIRS, 1, d=4),              # 14 SCL'yi cek
    _i2c_jmp(0),                                     # 15
    # --- BYTE: 9 bit (SCL dusukken girilir, dusukken cikilir) ---
    _i2c_out(_I2C_DST_X, 1),                         # 16 op[30]'u at
    _i2c_set(_I2C_DST_X, 8),                         # 17 9 bit
    _i2c_out(_I2C_DST_PINDIRS, 1, d=2),              # 18 bit: SDA <- OSR (SCL dusuk)
    _i2c_set(_I2C_DST_PINDIRS, 0),                   # 19 SCL'yi birak
    _i2c_wait_scl_high(d=1),                         # 20 clock stretching
    _i2c_in_sda(d=1),                                # 21 SDA'yi oku
    _i2c_set(_I2C_DST_PINDIRS, 1),                   # 22 SCL'yi cek
    _i2c_jmp(18, _I2C_XDEC),                         # 23 9 bit bitene kadar
    _I2C_PUSH,                                       # 24 9 bit -> RX FIFO
    _i2c_jmp(0),                                     # 25
]


def i2c_pinctrl(sda, start_addr=0):
    """SDA = sda, SCL = sda + 1. OUT -> SDA, SET -> SCL, IN/WAIT in_base = SDA."""
    scl = sda + 1
    return ((sda & 0xF)                  # [3:0]   out_base
            | (1 << 4)                   # [8:4]   out_count = 1
            | ((scl & 0xF) << 9)         # [12:9]  set_base
            | (1 << 13)                  # [15:13] set_count = 1
            | (1 << 16)                  # [16]    out_shiftdir = 1 (MSB once)
            | ((start_addr & 0x3F) << 17)
            | ((sda & 0xF) << 23)        # [26:23] in_base
            | (1 << 31))                 # [31]    in_shiftdir = 1 (sola)


# Host tarafi: komut word'leri
def i2c_start():
    return (0b10 << 30) | (0b01 << 28)          # SDA birak, sonra cek


def i2c_stop():
    return (0b11 << 30) | (0b10 << 28)          # SDA cek, sonra birak


def i2c_write(byte):
    # pindirs 1 = 0'a cek -> veri ters; 9. bit 0 = SDA'yi birak (slave ACK verecek)
    return (((~byte & 0xFF) << 1) | 0) << 21


def i2c_read(ack=True):
    # 8 bit SDA'yi birak (slave surecek); 9. bit: 1 = ACK (cek), 0 = NACK (birak)
    return (1 if ack else 0) << 21


def i2c_result(word):
    """RX word'u -> (data, ack_biti). ack_biti 0 = ACK."""
    return (word >> 1) & 0xFF, word & 1

# ======================================================================
# ISA v2: wrap (EXECCTRL, 0x18 + n)
# ======================================================================
def pack_execctrl(wrap_bottom=0, wrap_top=0, wrap_en=1):
    """EXECCTRL: [5:0] wrap_bottom, [11:6] wrap_top, [12] wrap_en."""
    return ((wrap_en & 1) << 12) | ((wrap_top & 0x3F) << 6) | (wrap_bottom & 0x3F)


# UART TX v2: kapanistaki JMP(1) yerine wrap (6 -> 1). 7 word.
# Stop biti 9 tick (v1'de JMP yuzunden 10): yine >= 1 bit.
UART_TX_V2 = UART_PROG[:7]
UART_TX_V2_WRAP = (1, 6)            # (wrap_bottom, wrap_top), programa goreli


def uart_tx_v2_with_oe(base=0):
    """UART_TX_V2 + pindirs prologu (uart_tx_with_oe ile ayni sira).
    Prolog wrap_top'tan sonra durur, wrap onu etkilemez.
    Donus: (program, start_addr, execctrl)."""
    prog = relocate(UART_TX_V2, base) + [SET_PINS(1), SET_PINDIRS(1), JMP(base)]
    bot, top = UART_TX_V2_WRAP
    return prog, base + len(UART_TX_V2), pack_execctrl(base + bot, base + top)


# UART RX v2: good yolundaki 10-12 kopyasi yerine wrap (9 -> 0). 10 word.
# Zamanlama v1 ile ayni: PUSH t+151, wrap ile WAIT(0) t+152 (kopya da t+152'deydi).
UART_RX_V2 = UART_RX_PROG[:10]
UART_RX_V2_WRAP = (0, 9)


def uart_rx_v2(base=0):
    """Donus: (program, execctrl). start_addr = base."""
    bot, top = UART_RX_V2_WRAP
    return relocate(UART_RX_V2, base), pack_execctrl(base + bot, base + top)
