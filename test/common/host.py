# SPDX-License-Identifier: Apache-2.0
"""
RP2350'yi taklit eden SPI master (bit-bang, mode 0, MSB once).

Sadece cipin pinlerini kullanir (ui_in, uo_out), bu yuzden hem RTL'de hem
gate-level simulasyonda calisir. Ayni API ileride RP2350 MicroPython
firmware'inde de kullanilacak.
"""

from cocotb.triggers import Timer

# Pin atamalari
CS, SCK, MOSI = 4, 5, 6        # ui_in bitleri
MISO = 7                       # uo_out biti

# SPI komutlari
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


# STATUS alanlari (SM basina 1 bit)
def tx_full(status, sm):
    return (status >> (0 + sm)) & 1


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


class ProtoEmuHost:
    def __init__(self, dut, sck_hz=8_000_000):
        self.dut = dut
        self.half = Timer(round(1e12 / sck_hz / 2), unit="ps")
        self.ui = 1 << CS                       # idle: CS=1, SCK=0, MOSI=0
        dut.ui_in.value = self.ui

    # --- pin seviyesi ---
    def _set(self, bit, v):
        if v:
            self.ui |= 1 << bit
        else:
            self.ui &= ~(1 << bit)
        self.dut.ui_in.value = self.ui

    def _miso(self):
        return (int(self.dut.uo_out.value) >> MISO) & 1

    async def xfer(self, data):
        """Bir CS frame'i. data'yi MOSI'den gonderir, ayni anda MISO'dan
        okunan byte'lari liste olarak dondurur (SPI full-duplex)."""
        rx = []
        self._set(CS, 0)
        await self.half                         # CS setup
        for b in data:
            r = 0
            for i in range(7, -1, -1):
                self._set(MOSI, (b >> i) & 1)   # mode 0: data SCK low iken degisir
                await self.half
                self._set(SCK, 1)
                r = (r << 1) | self._miso()     # master yukselen kenarda ornekler
                await self.half
                self._set(SCK, 0)
            rx.append(r)
        await self.half
        self._set(CS, 1)
        for _ in range(4):                      # frame'ler arasi bosluk
            await self.half
        return rx

    # --- komut seviyesi ---
    async def imem_write(self, addr, words):
        data = [CMD_IMEM_WRITE, addr]
        for w in words:
            data += [(w >> 8) & 0xFF, w & 0xFF]
        await self.xfer(data)

    async def reg_write(self, reg, value):
        await self.xfer([CMD_REG_WRITE, reg, *value.to_bytes(4, "big")])

    async def reg_read(self, reg):
        rx = await self.xfer([CMD_REG_READ, reg, 0, 0, 0, 0])
        # byte 0: komut, byte 1: adres, byte 2..5: b3 b2 b1 b0 (bir byte gecikmeli)
        return int.from_bytes(bytes(rx[2:6]), "big")

    async def tx_bytes(self, sm, data):
        await self.xfer([CMD_TX_BYTES | sm, *data])

    async def tx_words(self, sm, words):
        data = [CMD_TX_WORDS | sm]
        for w in words:
            data += list(w.to_bytes(4, "big"))
        await self.xfer(data)

    async def rx_read(self, sm, n=1):
        """SM'in RX FIFO'sundan n word oku. Adres byte'i yok, veri komuttan hemen
        sonra baslar: rx[0] komut sirasinda (anlamsiz), rx[1..4] 1. word, rx[5..8] 2. ...
        FIFO'dakinden fazla okunursa fazlasi 0 doner; once STATUS'a bakin (rx_empty)."""
        rx = await self.xfer([CMD_RX_READ | sm] + [0] * (4 * n))
        return [int.from_bytes(bytes(rx[1 + 4 * i:5 + 4 * i]), "big") for i in range(n)]
