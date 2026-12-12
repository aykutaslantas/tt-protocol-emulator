# SPDX-License-Identifier: Apache-2.0
"""
protoemu_spi.py - bit-banged SPI transport for protoemu_host (MicroPython and CPython).

The pins are passed in by the caller: any object with the value() method of machine.Pin
(value() reads, value(x) drives). The module knows no board and no GPIO numbers.

    from machine import Pin
    transport = BitBangSpi(cs=Pin(..., Pin.OUT), sck=Pin(..., Pin.OUT),
                           mosi=Pin(..., Pin.OUT), miso=Pin(..., Pin.IN))
    emu = ProtoEmu(transport)

cs drives ui_in[4], sck ui_in[5], mosi ui_in[6]; miso reads uo_out[7].
"""

# Kod yorumlari Turkce (ASCII); kullanicinin gordugu metinler (hata mesajlari) Ingilizce.


def _no_delay():
    pass


class BitBangSpi:
    def __init__(self, cs, sck, mosi, miso, delay=None):
        """delay: her SCK kenarindan ve her CS degisiminden sonra cagrilir. MicroPython'da
        pin cagrilari cipin sinirlarindan (isa.md 3.7) cok yavas oldugu icin gerekmez; pin
        erisimi hizli olan bir host SCK'yi bununla yavaslatir."""
        self._cs = cs
        self._sck = sck
        self._mosi = mosi
        self._miso = miso
        self._delay = delay or _no_delay
        sck.value(0)                    # SPI mode 0: SCK bosta 0
        cs.value(1)
        self._delay()

    def xfer(self, data):
        """Bir CS_n-low frame'i: data'yi MSB once gonderir, MISO'dan okunan byte'lari
        dondurur."""
        sck, mosi, miso, delay = self._sck, self._mosi, self._miso, self._delay
        out = bytearray(len(data))
        self._cs.value(0)
        delay()
        try:
            for n, byte in enumerate(data):
                r = 0
                for i in range(7, -1, -1):
                    mosi.value((byte >> i) & 1)
                    delay()
                    # MISO, SCK YUKSELMEDEN once okunur: cip bir sonraki biti yukselen
                    # kenardan 3-4 clock sonra surer (isa.md 3.7), yazilimla kenardan
                    # sonra yapilan okuma o yeni biti gorur.
                    r = (r << 1) | miso.value()
                    sck.value(1)
                    delay()
                    sck.value(0)
                out[n] = r
        finally:                        # yarida kesilse de (Ctrl-C) frame kapanir
            sck.value(0)
            delay()
            self._cs.value(1)
            delay()
        return bytes(out)
