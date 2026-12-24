# SPDX-License-Identifier: Apache-2.0
"""
protoemu_protocols.py - UART, SPI and I2C on top of protoemu_host.py.

Each class configures one SM for one program of tools/programs (as a module from
asm.py -f module) and turns the program's host words into simple calls. The program must
already be loaded (ProtoEmu.load) and the SM stopped; start the SM (or several SMs in
the same clock) with ProtoEmu.start after creating the objects.

    import uart_tx, i2c_master_v2
    emu.load(uart_tx); emu.load(i2c_master_v2)
    tx = UartTx(emu, 0, uart_tx, pin=0, baud=115200)
    i2c = I2cMaster(emu, 1, i2c_master_v2, sda=8, freq=400_000)
    emu.start(0, 1)
    tx.write(b"hello")
    i2c.write(0x50, b"\\x10\\x42")
"""

# Code comments and user-visible messages are in English.

from protoemu_host import ProtoEmuError, clkdiv, clkdiv_for, execctrl, pinctrl

CLK_HZ = 40_000_000


def _entry(program):
    """Start address: the 'entry' label if present (pindirs prologue), else the program start."""
    return program.LABELS.get("entry", program.BASE)


def _has_side_set(program):
    return getattr(program, "EXECCTRL_SIDE_BASE_SHIFT", None) is not None


class UartTx:
    """uart_tx.haay / uart_tx_wrap.haay: 8N1, 8 ticks/bit."""
    TICKS = 8

    def __init__(self, emu, sm, program, pin, baud, clk_hz=CLK_HZ):
        self.emu, self.sm = emu, sm
        emu.configure(sm, clkdiv_for(clk_hz, self.TICKS * baud),
                      pinctrl(out_base=pin, out_count=1, set_base=pin, set_count=1,
                              start_addr=_entry(program)),
                      execctrl(program))

    def write(self, data):
        self.emu.send(self.sm, data)


class UartRx:
    """uart_rx.haay / uart_rx_wrap.haay: 8N1, 16 ticks/bit; one byte per word, [31:24]."""
    TICKS = 16

    def __init__(self, emu, sm, program, pin, baud, clk_hz=CLK_HZ):
        self.emu, self.sm = emu, sm
        emu.configure(sm, clkdiv_for(clk_hz, self.TICKS * baud),
                      pinctrl(in_base=pin, jmp_pin=pin, start_addr=_entry(program)),
                      execctrl(program))

    def read(self, n):
        return bytes(w >> 24 for w in self.emu.receive(self.sm, n))


class SpiMaster:
    """spi_master.haay, spi_master_v2.haay (side-set), spi_mode1/2/3.haay. MSB first.
    CS = sck + 1, on a uio pin (8..15) with a pull-up. div: integer CLKDIV; the SCK frequency
    depends on the program's ticks per bit (in the header: mode 0 6, v2 5, mode 1/3 7)."""

    def __init__(self, emu, sm, program, mosi, sck, miso, div=1, frac=0):
        if not 8 <= sck + 1 <= 15:
            raise ValueError("CS (sck + 1) must be a uio pin, 8..15")
        self.emu, self.sm = emu, sm
        side = _has_side_set(program)
        emu.configure(sm, clkdiv(div, frac),
                      pinctrl(out_base=mosi, out_count=1, set_base=sck, set_count=2,
                              out_shiftdir=1, start_addr=_entry(program), in_base=miso,
                              in_shiftdir=1),
                      execctrl(program, side_base=sck if side else 0))
        self._init = True                # first word: enable the MOSI output ([31] = 1)

    def transfer(self, data):
        """One CS window: sends data, returns the bytes read at the same time."""
        if not data:
            return b""
        words = [((b & 0xFF) << 24) | ((i == len(data) - 1) << 23) for i, b in enumerate(data)]
        if self._init:
            words.insert(0, 1 << 31)
            self._init = False
        rx = self.emu.transfer(self.sm, words, len(data))
        return bytes(w & 0xFF for w in rx)           # v2: bit 8 is an extra sample


class I2cNack(ProtoEmuError):
    pass


class I2cMaster:
    """i2c_master.haay, i2c_master_fast.haay (10 ticks/bit), i2c_master_v2.haay (side-set,
    9 ticks/bit). SDA = sda, SCL = sda + 1, both on a uio pin (8..15) with a pull-up."""

    def __init__(self, emu, sm, program, sda, freq=100_000, clk_hz=CLK_HZ):
        if not 8 <= sda <= 14:
            raise ValueError("SDA and SCL (sda + 1) must be uio pins, sda 8..14")
        self.emu, self.sm = emu, sm
        self.v2 = _has_side_set(program)
        ticks = 9 if self.v2 else 10
        fields = dict(out_base=sda, out_count=1, out_shiftdir=1, start_addr=_entry(program),
                      in_base=sda, in_shiftdir=1)
        if self.v2:
            ex = execctrl(program, side_base=sda + 1, release_on_disable=True)
        else:
            fields.update(set_base=sda + 1, set_count=1)
            ex = execctrl(program)
        # the SCL frequency is an upper limit: the divider is rounded up
        emu.configure(sm, clkdiv_for(clk_hz, ticks * freq, up=True), pinctrl(**fields), ex)
        self._shift = 22 if self.v2 else 21          # the 9 bits of BYTE: [30:22] / [29:21]

    # --- host words (program headers) ---
    START = (0b10 << 30) | (0b01 << 28)               # release SDA, then pull
    STOP = (0b11 << 30) | (0b10 << 28)                # pull SDA, then release

    def _wr(self, byte):
        return ((~byte & 0xFF) << 1) << self._shift   # pindirs 1 = pull to 0; release for ACK

    def _rd(self, ack):
        return int(ack) << self._shift                # release 8 bits; the 9th bit 1 = ACK

    def _run(self, words):
        rx = self.emu.transfer(self.sm, words, sum(1 for w in words if w >> 31 == 0))
        return [((w >> 1) & 0xFF, w & 1) for w in rx]  # (data, ack bit: 0 = ACK)

    @staticmethod
    def _check(res, what):
        for i, (_, nack) in enumerate(res):
            if nack:
                raise I2cNack("%s: no ACK for byte %d" % (what, i))

    def probe(self, addr):
        """Does a device at the address give ACK."""
        (_, nack), = self._run([self.START, self._wr(addr << 1), self.STOP])
        return not nack

    def write(self, addr, data):
        res = self._run([self.START, self._wr(addr << 1)] + [self._wr(b) for b in data]
                        + [self.STOP])
        self._check(res, "write to 0x%02X" % addr)

    def read(self, addr, n):
        return self.write_read(addr, b"", n)

    def write_read(self, addr, data, n):
        """Writes data (if not empty), reads n bytes with a repeated START; last byte is NACKed."""
        words = []
        if data:
            words += [self.START, self._wr(addr << 1)] + [self._wr(b) for b in data]
        words += [self.START, self._wr((addr << 1) | 1)]
        words += [self._rd(i < n - 1) for i in range(n)] + [self.STOP]
        res = self._run(words)
        head = len(res) - n                           # written bytes + read address
        self._check(res[:head], "read from 0x%02X" % addr)
        return bytes(d for d, _ in res[head:])
