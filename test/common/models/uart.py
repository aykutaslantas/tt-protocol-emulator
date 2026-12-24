# SPDX-License-Identifier: Apache-2.0
"""
uart.py - UART line generator (8N1, LSB first) and decoder for the uart_sniff.haay output.

Generator: a line that sends bytes at the given start times; it gives the level on each
clock. The line idles at 1. Times are in clocks, the bit time may be fractional.

Word format (tools/programs/uart_sniff.haay):
  [31:24] byte; [23:0] shared cycle counter (clock), one tick after the start bit

Usage (framework-independent):
    line = UartLine(bit=64)
    line.send(100, 0x48)                 # start bit at clock 100
    line.send_stream(2000, b"Hi")        # back-to-back frames
    line.level(clock)
    line.frames                          # list of (start time, byte)
    decode_sniff(words)                  # list of (time, byte)
"""

CNT_MASK = (1 << 24) - 1


class UartLine:
    def __init__(self, bit, stop_bits=1):
        self.bit = bit
        self.stop_bits = stop_bits
        self.frames = []                  # (start, byte, stop level)

    def send(self, start, byte, stop=1):
        """A frame at the start time. stop=0: corrupt stop bit (framing error)."""
        self.frames.append((start, byte & 0xFF, stop))
        self.frames.sort()
        return start + (10 + self.stop_bits - 1) * self.bit

    def send_stream(self, start, data):
        """Back-to-back frames: each one right after the stop bit of the previous."""
        t = start
        for b in data:
            t = self.send(t, b)
        return t

    def level(self, clock):
        for start, byte, stop in self.frames:
            k = int((clock - start) // self.bit)        # bit index within the frame
            if 0 <= k < 10:
                if k == 0:
                    return 0
                if k <= 8:
                    return (byte >> (k - 1)) & 1
                return stop
        return 1

    @property
    def good(self):
        """Valid frames: (start, byte)."""
        return [(s, b) for s, b, stop in self.frames if stop]


def decode_sniff(words):
    """RX words -> (time, byte)."""
    return [(w & CNT_MASK, w >> 24) for w in words]
