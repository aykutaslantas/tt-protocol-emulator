# SPDX-License-Identifier: Apache-2.0
"""
host/protoemu_spi.py: against a pin-level SPI target model. The model uses the chip's
worst-case MISO behavior for software: the next bit is driven immediately on the SCK
rising edge.
"""

import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from protoemu_spi import BitBangSpi  # noqa: E402


class Target:
    """Returns to the start on CS falling; takes MOSI on the SCK rising edge and shifts MISO."""

    def __init__(self, reply=b""):
        self.reply = reply
        self.cs, self.sck, self.mosi = 0, 1, 0     # the transport must pull these to idle
        self.bits, self.frames, self.log = [], [], []

    def miso(self):
        i = len(self.bits)
        byte = self.reply[i // 8] if i // 8 < len(self.reply) else 0
        return (byte >> (7 - i % 8)) & 1

    def set(self, name, v):
        old = getattr(self, name)
        setattr(self, name, v)
        if old != v:
            self.log.append((name, v))             # only the edges
        if name == "cs" and old != v:
            if v:
                assert len(self.bits) % 8 == 0 and self.sck == 0
                self.frames.append(bytes(int("".join(map(str, self.bits[i:i + 8])), 2)
                                         for i in range(0, len(self.bits), 8)))
            else:
                assert self.sck == 0, "CS fell while SCK was high"
                self.bits = []
        elif name == "sck" and v and not old:
            assert self.cs == 0, "SCK edge outside a frame"
            self.bits.append(self.mosi)


class Pin:
    def __init__(self, target, name):
        self.target, self.name = target, name

    def value(self, v=None):
        if v is None:
            return self.target.miso()
        self.target.set(self.name, v)


def make(reply=b"", **kw):
    t = Target(reply)
    spi = BitBangSpi(Pin(t, "cs"), Pin(t, "sck"), Pin(t, "mosi"), Pin(t, "miso"), **kw)
    del t.frames[:]                 # the model starts with CS low: the rise in setup is not a frame
    return t, spi


def test_idle_levels():
    t, _ = make()
    assert (t.cs, t.sck) == (1, 0)


def test_full_duplex_msb_first():
    reply = bytes((0x00, 0xA5, 0x80, 0x01, 0xFF))
    t, spi = make(reply)
    sent = bytes((0x03, 0x01, 0x80, 0x5A, 0x01))
    assert spi.xfer(sent) == reply
    assert t.frames[-1] == sent


def test_one_cs_window_per_frame():
    t, spi = make()
    del t.log[:]
    spi.xfer(b"\x01\x02")
    spi.xfer(b"\x03")
    assert [v for name, v in t.log if name == "cs"] == [0, 1, 0, 1]
    assert t.frames == [b"\x01\x02", b"\x03"]


def test_delay_after_every_edge():
    events = []
    t, spi = make(delay=lambda: events.append("d"))
    t.log = events
    del events[:]
    spi.xfer(b"\x55")
    edges = [i for i, e in enumerate(events) if e != "d" and e[0] in ("cs", "sck")]
    for a, b in zip(edges, edges[1:]):          # both SCK phases, and CS setup/hold too
        assert "d" in events[a + 1:b], (events[a], events[b])
    assert events[-1] == "d"                    # CS high between frames


def test_frame_closed_after_interrupt():
    t = Target()

    class Broken(Pin):
        def value(self, v=None):
            if v is None:
                raise KeyboardInterrupt
            super().value(v)

    spi = BitBangSpi(Pin(t, "cs"), Pin(t, "sck"), Pin(t, "mosi"), Broken(t, "miso"))
    with pytest.raises(KeyboardInterrupt):
        spi.xfer(b"\x01")
    assert (t.cs, t.sck) == (1, 0)
