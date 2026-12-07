# SPDX-License-Identifier: Apache-2.0
"""
onewire.py - 1-Wire target modeli (standart hiz): reset/presence, ROM komutlari,
scratchpad, CRC8 ve master zamanlamasinin denetimi.

Hat open-drain ve pull-up'li: master da target da hatti sadece 0'a cekebilir.
Model zamanla ilerler: her ornekte hattin seviyesini alir, hatti cekip cekmedigini dondurur.

    dev = OneWireTarget(rom=OneWireTarget.make_rom(0x2D, 0x0123456789AB))
    dev = OneWireTarget(rom, read0_low=READ0_LOW_MIN)   # en kotu durum cihazi
    pull = dev.step(t_ns, line)     # line: hattin seviyesi (cekmeler dahil); pull: 0'a cek
    dev.errors                      # zamanlama ve protokol ihlalleri (zaman, aciklama)
    dev.log                         # olaylar: ("reset",), ("rx", byte), ("tx", byte)

Master zamanlamasi (us), denetlenen sinirlar:
  reset   : dusuk >= 480
  yazma 1 : dusuk 1..15          yazma 0 : dusuk 60..120
  slot    : iki slot baslangici arasi >= 61 (60 + 1 recovery)
Target zamanlamasi (us):
  presence: reset bittikten 30 sonra, 120 boyunca dusuk
  okuma 0 : slot basindan itibaren read0_low boyunca dusuk. Varsayilan 30 (tipik
            cihaz); READ0_LOW_MIN = 15 standardin izin verdigi en kisa sure: master
            hatti 15 us'den once orneklemeli
  yazilan biti slot basindan 30 sonra ornekler

Komutlar (byte'lar LSB once):
  ROM      : 0x33 READ ROM (8 byte gonderir), 0xCC SKIP ROM
  islev    : 0x4E WRITE SCRATCHPAD (sonraki byte'lar, en fazla 8),
             0xBE READ SCRATCHPAD (8 byte + CRC8)
"""

US = 1000.0                      # ns

RESET_MIN = 480 * US
WRITE1 = (1 * US, 15 * US)
WRITE0 = (60 * US, 120 * US)
SLOT_MIN = 61 * US
PRESENCE_WAIT = 30 * US
PRESENCE_LOW = 120 * US
SAMPLE_AT = 30 * US
READ0_LOW = 30 * US              # tipik cihaz
READ0_LOW_MIN = 15 * US          # en kotu durum: cihaz 0 bitini sadece 15 us tutar

READ_ROM, SKIP_ROM = 0x33, 0xCC
WRITE_SCRATCHPAD, READ_SCRATCHPAD = 0x4E, 0xBE


def crc8(data):
    """1-Wire CRC8: x^8 + x^5 + x^4 + 1, LSB once (yansitilmis polinom 0x8C)."""
    crc = 0
    for byte in data:
        for _ in range(8):
            mix = (crc ^ byte) & 1
            crc >>= 1
            if mix:
                crc ^= 0x8C
            byte >>= 1
    return crc


class OneWireTarget:
    def __init__(self, rom, scratchpad=None, read0_low=READ0_LOW):
        if len(rom) != 8 or crc8(rom[:7]) != rom[7]:
            raise ValueError("rom must be 8 bytes with a valid CRC8 in the last byte")
        if read0_low < READ0_LOW_MIN:
            raise ValueError("read0_low must be at least 15 us (READ0_LOW_MIN)")
        self.read0_low = read0_low
        self.rom = bytes(rom)
        self.scratchpad = bytearray(scratchpad or bytes(8))
        self.errors = []
        self.log = []
        self._line = 1
        self._fall = None            # son dusen kenar (master'in slot ya da reset baslangici)
        self._rise = None
        self._pull_until = None      # hatti bu zamana kadar cekiyoruz
        self._pull_from = None
        self._sample_at = None       # yazilan biti bu zamanda ornekle
        self._state = "idle"         # idle, rom, func, write_sp
        self._rx_bits = []
        self._tx_bits = []
        self._sending = False        # bu slotta biz bit gonderiyoruz

    @staticmethod
    def make_rom(family, serial):
        """family (8 bit) + serial (48 bit, LSB once) + CRC8."""
        body = bytes([family]) + serial.to_bytes(6, "little")
        return body + bytes([crc8(body)])

    # ------------------------------------------------------------------
    def step(self, t, line):
        line = 1 if line else 0
        pulling = self._pulling(t)
        if line != self._line:
            if line == 0 and not pulling:
                self._falling(t)
            elif line == 1:
                self._rising(t)
            self._line = line
        if self._sample_at is not None and t >= self._sample_at:
            self._sample_at = None
            self._got_bit(line)
        return self._pulling(t)

    def _pulling(self, t):
        if self._pull_until is None:
            return False
        if t >= self._pull_until:
            self._pull_until = self._pull_from = None
            return False
        return t >= self._pull_from

    # ------------------------------------------------------------------
    def _falling(self, t):
        if self._fall is not None and self._rise is not None and t - self._fall < SLOT_MIN:
            self._error(t, f"slot too short: {(t - self._fall) / US:g} us between slot starts")
        self._fall = t
        if self._state == "idle":
            return
        if self._tx_bits:                                    # okuma slotu: biz gonderiyoruz
            self._sending = True
            bit = self._tx_bits.pop(0)
            if bit == 0:
                self._pull_from, self._pull_until = t, t + self.read0_low
        else:
            self._sending = False
            self._sample_at = t + SAMPLE_AT

    def _rising(self, t):
        self._rise = t
        if self._fall is None:
            return
        low = t - self._fall
        if low >= RESET_MIN:
            self._reset(t)
            return
        if self._sending or self._state == "idle":
            return                                           # kendi bitimiz ya da reset bekleniyor
        if WRITE1[0] <= low <= WRITE1[1] or WRITE0[0] <= low <= WRITE0[1]:
            return
        self._error(t, f"low time {low / US:g} us is neither a 1 (1..15 us), "
                       f"a 0 (60..120 us) nor a reset (>= 480 us)")

    def _reset(self, t):
        self.log.append(("reset",))
        self._state = "rom"
        self._rx_bits, self._tx_bits = [], []
        self._sample_at = None
        self._sending = False
        self._fall = None
        self._pull_from = t + PRESENCE_WAIT
        self._pull_until = self._pull_from + PRESENCE_LOW

    def _got_bit(self, bit):
        self._rx_bits.append(bit)
        if len(self._rx_bits) == 8:
            byte = sum(b << i for i, b in enumerate(self._rx_bits))
            self._rx_bits = []
            self.log.append(("rx", byte))
            self._command(byte)

    def _command(self, byte):
        if self._state == "rom":
            if byte == READ_ROM:
                self._send(self.rom)
                self._state = "func"
            elif byte == SKIP_ROM:
                self._state = "func"
            else:
                self._error(None, f"unknown ROM command 0x{byte:02X}")
                self._state = "idle"
        elif self._state == "func":
            if byte == WRITE_SCRATCHPAD:
                self._state, self._wp = "write_sp", 0
            elif byte == READ_SCRATCHPAD:
                self._send(bytes(self.scratchpad) + bytes([crc8(self.scratchpad)]))
            else:
                self._error(None, f"unknown function command 0x{byte:02X}")
                self._state = "idle"
        elif self._state == "write_sp":
            if self._wp < len(self.scratchpad):
                self.scratchpad[self._wp] = byte
                self._wp += 1

    def _send(self, data):
        for byte in data:
            self.log.append(("tx", byte))
            self._tx_bits += [(byte >> i) & 1 for i in range(8)]

    def _error(self, t, text):
        self.errors.append((t, text))
