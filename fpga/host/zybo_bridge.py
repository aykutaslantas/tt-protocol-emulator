# SPDX-License-Identifier: Apache-2.0
"""
zybo_bridge.py - transport for protoemu_host over the Zybo Z7-20 bridge (fpga/zybo/bridge).

The PC talks to the Zynq PS over the board's USB-UART; the PS bit-bangs the chip's host
SPI through EMIO GPIO. Same interface as BitBangSpi: xfer(data) -> bytes, one CS_n-low frame.

    from zybo_bridge import ZyboBridge
    from protoemu_host import ProtoEmu
    emu = ProtoEmu(ZyboBridge("COM5"))      # Linux: /dev/ttyUSB1

Needs pyserial.
"""

import serial

MAXN = 4096


class BridgeError(Exception):
    pass


class ZyboBridge:
    def __init__(self, port, baud=115200, timeout=2.0):
        self._s = serial.Serial(port, baud, timeout=timeout)
        self._s.reset_input_buffer()
        self.ping()

    def close(self):
        self._s.close()

    def _read(self, n):
        r = self._s.read(n)
        if len(r) != n:
            raise BridgeError(f"bridge timeout: expected {n} bytes, got {len(r)}")
        return r

    def ping(self):
        self._s.write(b"\x03")
        r = self._read(3)
        if r != b"\x03PE":
            raise BridgeError(f"bad ping reply {r.hex()}")

    def reset(self):
        """Chip reset: rst_n low for 1 ms."""
        self._s.write(b"\x02")
        if self._read(1) != b"\x02":
            raise BridgeError("bad reset reply")

    def xfer(self, data):
        data = bytes(data)
        out = bytearray()
        # Frames longer than MAXN never occur in protoemu_host (imem is 64 words).
        if not 1 <= len(data) <= MAXN:
            raise BridgeError(f"frame length {len(data)} outside 1..{MAXN}")
        n = len(data)
        self._s.write(bytes([0x01, n >> 8, n & 0xFF]) + data)
        hdr = self._read(3)
        if hdr != bytes([0x01, n >> 8, n & 0xFF]):
            raise BridgeError(f"bad frame header {hdr.hex()}")
        out += self._read(n)
        return bytes(out)
