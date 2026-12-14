# SPDX-License-Identifier: Apache-2.0
"""
protoemu_host.py - host library for the Protocol Emulator chip (MicroPython and CPython).

Builds the SPI frames of the host interface (docs/info.md, docs/isa.md Section 3.7) and
handles flow control through STATUS. It knows nothing about the board: every frame goes
through a transport object with one method,

    transport.xfer(data: bytes) -> bytes      # one CS_n-low frame, MISO bytes back

Usage:
    import uart_tx                            # asm.py -f module tools/programs/uart_tx.haay
    emu = ProtoEmu(transport)
    emu.load(uart_tx)
    emu.configure(0, clkdiv_for(40_000_000, 8 * 115200),
                  pinctrl(out_base=0, out_count=1, set_base=0, set_count=1,
                          start_addr=uart_tx.LABELS["entry"]))
    emu.start(0)
    emu.send(0, b"Hi")
"""

# Kod yorumlari Turkce (ASCII); kullanicinin gordugu metinler (hata mesajlari) Ingilizce.

NSM = 4
FIFO_DEPTH = 4
IMEM_WORDS = 64

# Komutlar (docs/info.md, Host interface)
CMD_IMEM_WRITE = 0x01
CMD_REG_WRITE = 0x02
CMD_REG_READ = 0x03
CMD_TX_BYTES = 0x10            # | sm
CMD_TX_WORDS = 0x20            # | sm
CMD_RX_READ = 0x30             # | sm

# Register map
REG_CTRL = 0x00
REG_STATUS = 0x01


def REG_CLKDIV(n):
    return 0x10 + 2 * n


def REG_PINCTRL(n):
    return 0x11 + 2 * n


def REG_EXECCTRL(n):
    return 0x18 + n


# STATUS alanlari: SM basina bir bit
def tx_full(status, sm):
    return (status >> sm) & 1


def tx_empty(status, sm):
    return (status >> (4 + sm)) & 1


def tx_overflow(status, sm):
    return (status >> (8 + sm)) & 1


def rx_empty(status, sm):
    return (status >> (12 + sm)) & 1


def rx_full(status, sm):
    return (status >> (16 + sm)) & 1


def rx_overflow(status, sm):
    return (status >> (20 + sm)) & 1


STATUS_RESET = 0x0000F0F0      # butun FIFO'lar bos


class ProtoEmuError(Exception):
    pass


# ======================================================================
# Register degerleri
# ======================================================================
def _check(name, value, lo, hi):
    if not lo <= value <= hi:
        raise ValueError("%s must be %d..%d, got %d" % (name, lo, hi, value))


def clkdiv(integer, frac=0):
    """SMn_CLKDIV: tick periyodu integer + frac/256 clock (isa.md 9.3)."""
    _check("clkdiv integer", integer, 1, 0xFFFF)
    _check("clkdiv frac", frac, 0, 0xFF)
    return (integer << 16) | (frac << 8)


def clkdiv_for(clk_hz, tick_hz, up=False):
    """tick_hz'e en yakin CLKDIV (1/256 clock adim). Ornek: UART TX 8 tick/bit ->
    clkdiv_for(40_000_000, 8 * 115200) = 43 + 103/256.
    up=True: tick hizi tick_hz'i asmasin diye yukari yuvarlar (I2C gibi ust sinirli
    protokoller: 400 kHz'de en yakin deger frekansi sinirin biraz ustune cikarir)."""
    if tick_hz <= 0 or tick_hz > clk_hz:
        raise ValueError("tick rate must be in (0, clk_hz], got %r" % (tick_hz,))
    # tamsayi aritmetigi: 256 * clk / tick, en yakina yuvarla
    if up:
        q = (256 * clk_hz + tick_hz - 1) // tick_hz
    else:
        q = (256 * clk_hz * 2 + tick_hz) // (2 * tick_hz)
    integer, frac = q >> 8, q & 0xFF
    if integer > 0xFFFF:
        raise ValueError("tick rate too low: CLKDIV integer part %d > 65535" % integer)
    return clkdiv(integer, frac)


def pinctrl(out_base=0, out_count=0, set_base=0, set_count=0, out_shiftdir=0,
            start_addr=0, in_base=0, jmp_pin=0, in_shiftdir=0):
    """SMn_PINCTRL (isa.md 9.4). Varsayilan: hicbir pin grubu yok (out_count = set_count = 0)."""
    _check("out_base", out_base, 0, 15)
    _check("out_count", out_count, 0, 16)
    _check("set_base", set_base, 0, 15)
    _check("set_count", set_count, 0, 7)
    _check("out_shiftdir", out_shiftdir, 0, 1)
    _check("start_addr", start_addr, 0, IMEM_WORDS - 1)
    _check("in_base", in_base, 0, 15)
    _check("jmp_pin", jmp_pin, 0, 15)
    _check("in_shiftdir", in_shiftdir, 0, 1)
    return (out_base | (out_count << 4) | (set_base << 9) | (set_count << 13)
            | (out_shiftdir << 16) | (start_addr << 17) | (in_base << 23)
            | (jmp_pin << 27) | (in_shiftdir << 31))


EXECCTRL_RELEASE_ON_DISABLE = 1 << 21


def execctrl(program, side_base=0, release_on_disable=False):
    """SMn_EXECCTRL: wrap ve side-set alanlari programin modulunden (asm.py -f module),
    side-set pinlerinin yeri (side_base) host'ta secilir (isa.md 9.6)."""
    _check("side_base", side_base, 0, 15)
    word = program.EXECCTRL
    shift = getattr(program, "EXECCTRL_SIDE_BASE_SHIFT", None)
    if shift is not None:
        word |= side_base << shift
    elif side_base:
        raise ValueError("side_base given, but the program has no .side_set")
    if release_on_disable:
        word |= EXECCTRL_RELEASE_ON_DISABLE
    return word


# ======================================================================
# Host
# ======================================================================
def _word_bytes(w):
    return bytes(((w >> 24) & 0xFF, (w >> 16) & 0xFF, (w >> 8) & 0xFF, w & 0xFF))


def _word(b, i):
    return (b[i] << 24) | (b[i + 1] << 16) | (b[i + 2] << 8) | b[i + 3]


class ProtoEmu:
    def __init__(self, transport, max_polls=100000):
        self.transport = transport
        self.max_polls = max_polls       # send/receive: STATUS okuma siniri

    def _xfer(self, data):
        rx = self.transport.xfer(bytes(data))
        if len(rx) != len(data):
            raise ProtoEmuError("transport returned %d bytes for a %d-byte frame"
                                % (len(rx), len(data)))
        return rx

    # --- frame'ler (docs/info.md tablosu, birebir) ---
    def imem_write(self, addr, words):
        _check("address", addr, 0, IMEM_WORDS - 1)
        if addr + len(words) > IMEM_WORDS:
            raise ValueError("%d words from address %d do not fit in %d words"
                             % (len(words), addr, IMEM_WORDS))
        data = bytearray((CMD_IMEM_WRITE, addr))
        for w in words:
            _check("instruction", w, 0, 0xFFFF)
            data.append(w >> 8)
            data.append(w & 0xFF)
        self._xfer(data)

    def reg_write(self, reg, value):
        self._xfer(bytes((CMD_REG_WRITE, reg)) + _word_bytes(value))

    def reg_read(self, reg):
        rx = self._xfer(bytes((CMD_REG_READ, reg, 0, 0, 0, 0)))
        return _word(rx, 2)

    def tx_bytes(self, sm, data):
        _check("sm", sm, 0, NSM - 1)
        self._xfer(bytes((CMD_TX_BYTES | sm,)) + bytes(data))

    def tx_words(self, sm, words):
        _check("sm", sm, 0, NSM - 1)
        data = bytearray((CMD_TX_WORDS | sm,))
        for w in words:
            data += _word_bytes(w)
        self._xfer(data)

    def rx_read(self, sm, n=1):
        """RX FIFO'dan n word. FIFO'da olandan fazlasi 0 doner: once STATUS'a bakin."""
        _check("sm", sm, 0, NSM - 1)
        rx = self._xfer(bytes((CMD_RX_READ | sm,)) + bytes(4 * n))
        return [_word(rx, 1 + 4 * i) for i in range(n)]

    def status(self):
        return self.reg_read(REG_STATUS)

    # --- kurulum ---
    def check_link(self):
        """Reset sonrasi: STATUS butun FIFO'lar bos olmali (docs/info.md, How to test)."""
        st = self.status()
        if st != STATUS_RESET:
            raise ProtoEmuError("STATUS is 0x%08X, expected 0x%08X after reset: check the "
                                "SPI wiring and the chip reset" % (st, STATUS_RESET))

    def load(self, program):
        """Programi modulun BASE adresine yukler (asm.py -f module). Adresler programin
        icinde mutlak oldugu icin baska bir adrese tasinamaz."""
        self.imem_write(program.BASE, program.WORDS)
        return program.BASE

    def configure(self, sm, clkdiv_value, pinctrl_value, execctrl_value=0):
        """CLKDIV, PINCTRL, EXECCTRL: sadece SM kapaliyken (isa.md 9.5)."""
        _check("sm", sm, 0, NSM - 1)
        if (self.reg_read(REG_CTRL) >> sm) & 1:
            raise ProtoEmuError("SM %d is running: stop it before configure()" % sm)
        self.reg_write(REG_CLKDIV(sm), clkdiv_value)
        self.reg_write(REG_PINCTRL(sm), pinctrl_value)
        self.reg_write(REG_EXECCTRL(sm), execctrl_value)

    def _ctrl(self, sms, on):
        mask = 0
        for sm in sms:
            _check("sm", sm, 0, NSM - 1)
            mask |= 1 << sm
        ctrl = self.reg_read(REG_CTRL)
        self.reg_write(REG_CTRL, (ctrl | mask) if on else (ctrl & ~mask & 0xF))

    def start(self, *sms):
        """SM'leri ayni REG_WRITE ile baslatir (ayni clock'ta)."""
        self._ctrl(sms, True)

    def stop(self, *sms):
        self._ctrl(sms, False)

    def clear_overflow(self, sm):
        """TX ve RX overflow bitleri: 1 yazilarak temizlenir."""
        self.reg_write(REG_STATUS, (1 << (8 + sm)) | (1 << (20 + sm)))

    # --- akis kontrolu ---
    def send(self, sm, data, words=False):
        """data'yi TX FIFO'ya, FIFO tasmadan: bos FIFO'ya 4, dolu olmayana 1 oge.
        words=False: her byte bir word (TX_BYTES); True: 32 bit word'ler (TX_WORDS)."""
        items = list(data)
        i, polls = 0, 0
        while i < len(items):
            st = self.status()
            if tx_overflow(st, sm):
                raise ProtoEmuError("TX overflow on SM %d" % sm)
            if tx_empty(st, sm):
                n = FIFO_DEPTH
            elif not tx_full(st, sm):
                n = 1
            else:
                polls += 1
                if polls > self.max_polls:
                    raise ProtoEmuError("SM %d does not take data (TX FIFO full)" % sm)
                continue
            chunk = items[i:i + n]
            if words:
                self.tx_words(sm, chunk)
            else:
                self.tx_bytes(sm, chunk)
            i += len(chunk)

    def transfer(self, sm, data, n_rx, words=True):
        """Gonder ve al, ic ice: 'push block' kullanan programlar icin (SPI, I2C).
        Boyle bir SM, RX FIFO doluyken durur ve TX'ten yeni kelime almaz; send() ile
        hepsini gonderip sonra receive() ile okumak 4 sonuctan sonra kilitlenir.
        Her STATUS okumasindan sonra once RX okunur (dolu FIFO'dan 4, bos olmayandan 1),
        sonra TX'e yazilir (bos FIFO'ya 4, dolu olmayana 1). Ikisi de ayni STATUS'a
        gore guvenli: RX sadece dolabilir, TX sadece bosalabilir.
        data: words=True ise 32 bit word'ler (TX_WORDS), False ise byte'lar (TX_BYTES).
        n_rx: okunacak word sayisi (ornek: SPI'da init word'u cevap uretmez).
        max_polls: art arda hicbir sey yapilamayan STATUS okumasi siniri."""
        items = list(data)
        out, i, idle = [], 0, 0
        while i < len(items) or len(out) < n_rx:
            st = self.status()
            if tx_overflow(st, sm):
                raise ProtoEmuError("TX overflow on SM %d" % sm)
            if rx_overflow(st, sm):
                raise ProtoEmuError("RX overflow on SM %d: words were lost" % sm)
            moved = False
            if len(out) < n_rx and not rx_empty(st, sm):
                k = FIFO_DEPTH if rx_full(st, sm) and n_rx - len(out) >= FIFO_DEPTH else 1
                out += self.rx_read(sm, k)
                moved = True
            if i < len(items):
                n = FIFO_DEPTH if tx_empty(st, sm) else (0 if tx_full(st, sm) else 1)
                if n:
                    chunk = items[i:i + n]
                    if words:
                        self.tx_words(sm, chunk)
                    else:
                        self.tx_bytes(sm, chunk)
                    i += len(chunk)
                    moved = True
            if moved:
                idle = 0
            else:
                idle += 1
                if idle > self.max_polls:
                    raise ProtoEmuError("SM %d: transfer stalled, %d of %d items sent, "
                                        "%d of %d words read" % (sm, i, len(items),
                                                                 len(out), n_rx))
        return out

    def receive(self, sm, n):
        """RX FIFO'dan n word: dolu FIFO'dan 4, bos olmayandan 1. RX overflow (kayip word)
        hata verir."""
        out, polls = [], 0
        while len(out) < n:
            st = self.status()
            if rx_overflow(st, sm):
                raise ProtoEmuError("RX overflow on SM %d: words were lost" % sm)
            if rx_full(st, sm) and n - len(out) >= FIFO_DEPTH:
                out += self.rx_read(sm, FIFO_DEPTH)
            elif not rx_empty(st, sm):
                out += self.rx_read(sm, 1)
            else:
                polls += 1
                if polls > self.max_polls:
                    raise ProtoEmuError("SM %d: %d of %d words after %d polls"
                                        % (sm, len(out), n, polls))
        return out
