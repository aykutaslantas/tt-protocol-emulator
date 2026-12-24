# SPDX-License-Identifier: Apache-2.0
"""
SPI master that imitates the RP2350 (bit-bang, mode 0, MSB first).

Uses only the chip pins (ui_in, uo_out), so it works in both RTL and gate-level
simulation. The same API will later be used in the RP2350 MicroPython
firmware.
"""

from cocotb.triggers import Timer

# Pin assignments
CS, SCK, MOSI = 4, 5, 6        # ui_in bits
MISO = 7                       # uo_out bit

# SPI commands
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


# STATUS fields (1 bit per SM)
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

    # --- pin level ---
    def _set(self, bit, v):
        if v:
            self.ui |= 1 << bit
        else:
            self.ui &= ~(1 << bit)
        self.dut.ui_in.value = self.ui

    def _miso(self):
        return (int(self.dut.uo_out.value) >> MISO) & 1

    async def xfer(self, data):
        """One CS frame. Sends data on MOSI, at the same time returns the bytes read
        from MISO as a list (SPI full-duplex)."""
        rx = []
        self._set(CS, 0)
        await self.half                         # CS setup
        for b in data:
            r = 0
            for i in range(7, -1, -1):
                self._set(MOSI, (b >> i) & 1)   # mode 0: data changes while SCK is low
                await self.half
                self._set(SCK, 1)
                r = (r << 1) | self._miso()     # the master samples on the rising edge
                await self.half
                self._set(SCK, 0)
            rx.append(r)
        await self.half
        self._set(CS, 1)
        for _ in range(4):                      # gap between frames
            await self.half
        return rx

    # --- command level ---
    async def imem_write(self, addr, words):
        data = [CMD_IMEM_WRITE, addr]
        for w in words:
            data += [(w >> 8) & 0xFF, w & 0xFF]
        await self.xfer(data)

    async def reg_write(self, reg, value):
        await self.xfer([CMD_REG_WRITE, reg, *value.to_bytes(4, "big")])

    async def reg_read(self, reg):
        rx = await self.xfer([CMD_REG_READ, reg, 0, 0, 0, 0])
        # byte 0: command, byte 1: address, byte 2..5: b3 b2 b1 b0 (one byte delayed)
        return int.from_bytes(bytes(rx[2:6]), "big")

    async def tx_bytes(self, sm, data):
        await self.xfer([CMD_TX_BYTES | sm, *data])

    async def tx_words(self, sm, words):
        data = [CMD_TX_WORDS | sm]
        for w in words:
            data += list(w.to_bytes(4, "big"))
        await self.xfer(data)

    async def rx_read(self, sm, n=1):
        """Read n words from the SM's RX FIFO. There is no address byte, the data starts right
        after the command: rx[0] is during the command (meaningless), rx[1..4] is word 1,
        rx[5..8] word 2 ... Reading more than the FIFO holds returns 0 for the rest; check
        STATUS (rx_empty) first."""
        rx = await self.xfer([CMD_RX_READ | sm] + [0] * (4 * n))
        return [int.from_bytes(bytes(rx[1 + 4 * i:5 + 4 * i]), "big") for i in range(n)]
