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

# Code comments and user-visible messages (error messages) are in English.

NSM = 4
FIFO_DEPTH = 4
IMEM_WORDS = 64

# Commands (docs/info.md, Host interface)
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


# STATUS fields: one bit per SM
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


STATUS_RESET = 0x0000F0F0      # all FIFOs empty


class ProtoEmuError(Exception):
    pass


# ======================================================================
# Register values
# ======================================================================
def _check(name, value, lo, hi):
    if not lo <= value <= hi:
        raise ValueError("%s must be %d..%d, got %d" % (name, lo, hi, value))


def clkdiv(integer, frac=0):
    """SMn_CLKDIV: tick period of integer + frac/256 clocks (isa.md 9.3)."""
    _check("clkdiv integer", integer, 1, 0xFFFF)
    _check("clkdiv frac", frac, 0, 0xFF)
    return (integer << 16) | (frac << 8)


def clkdiv_for(clk_hz, tick_hz, up=False):
    """The CLKDIV closest to tick_hz (1/256 clock steps). Example: UART TX 8 ticks/bit ->
    clkdiv_for(40_000_000, 8 * 115200) = 43 + 103/256.
    up=True: rounds up so the tick rate does not exceed tick_hz (for protocols with an upper limit
    such as I2C: at 400 kHz the closest value could put the frequency slightly over the limit)."""
    if tick_hz <= 0 or tick_hz > clk_hz:
        raise ValueError("tick rate must be in (0, clk_hz], got %r" % (tick_hz,))
    # integer arithmetic: 256 * clk / tick, round to nearest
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
    """SMn_PINCTRL (isa.md 9.4). Default: no pin groups (out_count = set_count = 0)."""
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


EXECCTRL_WRAP_EN = 1 << 12
EXECCTRL_SIDE_COUNT = 3 << 17
EXECCTRL_SIDE_OPT = 1 << 20
EXECCTRL_RELEASE_ON_DISABLE = 1 << 21

INSTR_PULL_BLOCK = 0x4040       # pull block (isa.md 5.5), used by flush_tx()


def execctrl(program, side_base=0, release_on_disable=False):
    """SMn_EXECCTRL: the wrap and side-set fields come from the program's module (asm.py -f
    module), the location of the side-set pins (side_base) is chosen on the host (isa.md 9.6)."""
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
        self.max_polls = max_polls       # send/receive: limit on STATUS reads

    def _xfer(self, data):
        rx = self.transport.xfer(bytes(data))
        if len(rx) != len(data):
            raise ProtoEmuError("transport returned %d bytes for a %d-byte frame"
                                % (len(rx), len(data)))
        return rx

    # --- frames (docs/info.md table, one to one) ---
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
        """n words from the RX FIFO. More than what is in the FIFO returns 0: check STATUS first."""
        _check("sm", sm, 0, NSM - 1)
        rx = self._xfer(bytes((CMD_RX_READ | sm,)) + bytes(4 * n))
        return [_word(rx, 1 + 4 * i) for i in range(n)]

    def status(self):
        return self.reg_read(REG_STATUS)

    # --- setup ---
    def check_link(self):
        """After reset: STATUS must show all FIFOs empty (docs/info.md, How to test)."""
        st = self.status()
        if st != STATUS_RESET:
            raise ProtoEmuError("STATUS is 0x%08X, expected 0x%08X after reset: check the "
                                "SPI wiring and the chip reset" % (st, STATUS_RESET))

    def load(self, program):
        """Loads the program at the BASE address of the module (asm.py -f module). Addresses are
        absolute inside the program, so it cannot be moved to another address."""
        self.imem_write(program.BASE, program.WORDS)
        return program.BASE

    def configure(self, sm, clkdiv_value, pinctrl_value, execctrl_value=0):
        """CLKDIV, PINCTRL, EXECCTRL: only while the SM is disabled (isa.md 9.5)."""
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
        """Starts the SMs with the same REG_WRITE (on the same clock)."""
        self._ctrl(sms, True)

    def stop(self, *sms):
        self._ctrl(sms, False)

    def clear_overflow(self, sm):
        """TX and RX overflow bits: cleared by writing 1."""
        self.reg_write(REG_STATUS, (1 << (8 + sm)) | (1 << (20 + sm)))

    def flush_tx(self, sm, addr):
        """Empties the TX FIFO of a stopped SM. The chip has no command for this: a word that a
        stopped program did not take stays, and the next program would take it as its first.
        The SM runs one instruction at addr, 'pull block' wrapped to itself, until the FIFO is
        empty; then its registers are restored. The other SMs keep running.
        addr: a free instruction word, or one of a program that no SM is running; the old
        word is lost (the memory cannot be read back), so load that program again.
        Pins: with release_on_disable = 1 the SM drives nothing during the flush, as while it
        is stopped (a shared bus stays free). With 0 its pins keep their level.
        osr changes (it holds the last word taken), x and isr do not."""
        _check("sm", sm, 0, NSM - 1)
        _check("address", addr, 0, IMEM_WORDS - 1)
        if (self.reg_read(REG_CTRL) >> sm) & 1:
            raise ProtoEmuError("SM %d is running: stop it before flush_tx()" % sm)
        if tx_empty(self.status(), sm):
            return
        saved = [self.reg_read(REG_CLKDIV(sm)), self.reg_read(REG_PINCTRL(sm)),
                 self.reg_read(REG_EXECCTRL(sm))]
        wrap = addr | (addr << 6) | EXECCTRL_WRAP_EN
        if saved[2] & EXECCTRL_RELEASE_ON_DISABLE:
            # no OUT, SET or side-set group: no pin can be driven (isa.md 8.3)
            pins, ex = 0, wrap | EXECCTRL_RELEASE_ON_DISABLE
        else:
            # Same groups, so the same pins stay driven. With side_opt = 1 the instruction has no
            # side-set (its enable bit is 0) and the side-set pins keep their level too.
            pins, ex = saved[1] & ~(0x3F << 17), (saved[2] & ~0x1FFF) | wrap
            if ex & EXECCTRL_SIDE_COUNT:
                ex |= EXECCTRL_SIDE_OPT
        self.imem_write(addr, (INSTR_PULL_BLOCK,))
        self.configure(sm, clkdiv(1), pins | (addr << 17), ex)
        self.start(sm)
        polls = 0
        while not tx_empty(self.status(), sm) and polls <= self.max_polls:
            polls += 1
        self.stop(sm)
        self.configure(sm, *saved)
        if polls > self.max_polls:
            raise ProtoEmuError("SM %d: TX FIFO not empty after %d polls" % (sm, polls))

    # --- flow control ---
    def send(self, sm, data, words=False):
        """data into the TX FIFO without overflowing it: 4 items to an empty FIFO, 1 to a
        non-full one. words=False: each byte is one word (TX_BYTES); True: 32-bit words
        (TX_WORDS)."""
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
        """Send and receive, interleaved: for programs that use 'push block' (SPI, I2C).
        Such an SM stalls while the RX FIFO is full and takes no new word from TX; sending
        everything with send() and then reading with receive() would deadlock after 4 results.
        After every STATUS read, RX is read first (4 from a full FIFO, 1 from a non-empty one),
        then TX is written (4 to an empty FIFO, 1 to a non-full one). Both are safe against the
        same STATUS: RX can only fill up, TX can only drain.
        data: 32-bit words (TX_WORDS) if words=True, bytes (TX_BYTES) if False.
        n_rx: number of words to read (example: in SPI the init word produces no response).
        max_polls: limit on consecutive STATUS reads where nothing could be done."""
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
        """n words from the RX FIFO: 4 from a full FIFO, 1 from a non-empty one. RX overflow (lost
        word) raises an error."""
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
