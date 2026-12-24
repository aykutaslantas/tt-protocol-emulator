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

# Code comments and user-visible messages (error messages) are in English.


def _no_delay():
    pass


class BitBangSpi:
    def __init__(self, cs, sck, mosi, miso, delay=None):
        """delay: called after every SCK edge and every CS change. Not needed on MicroPython,
        where pin calls are far too slow for the chip limits (isa.md 3.7); a host with fast
        pin access slows SCK down with it."""
        self._cs = cs
        self._sck = sck
        self._mosi = mosi
        self._miso = miso
        self._delay = delay or _no_delay
        sck.value(0)                    # SPI mode 0: SCK idles at 0
        cs.value(1)
        self._delay()

    def xfer(self, data):
        """One CS_n-low frame: sends data MSB first, returns the bytes read from
        MISO."""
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
                    # MISO is read BEFORE SCK rises: the chip drives the next bit 3-4
                    # clocks after the rising edge (isa.md 3.7), so a software read
                    # done after the edge would see that new bit.
                    r = (r << 1) | miso.value()
                    sck.value(1)
                    delay()
                    sck.value(0)
                out[n] = r
        finally:                        # the frame is closed even if interrupted (Ctrl-C)
            sck.value(0)
            delay()
            self._cs.value(1)
            delay()
        return bytes(out)
