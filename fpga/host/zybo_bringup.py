# SPDX-License-Identifier: Apache-2.0
"""
zybo_bringup.py - first test on the board: bridge ping, chip reset, host link check.

    python fpga/host/zybo_bringup.py COM5
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", "host"))

from protoemu_host import ProtoEmu, REG_STATUS, STATUS_RESET   # noqa: E402
from zybo_bridge import ZyboBridge                              # noqa: E402

port = sys.argv[1] if len(sys.argv) > 1 else "COM5"
br = ZyboBridge(port)
print("bridge ping: ok")
br.reset()
print("chip reset: ok")

raw = br.xfer(bytes([0x03, REG_STATUS, 0, 0, 0, 0]))
print("REG_READ STATUS raw MISO:", raw.hex(" "))
status = int.from_bytes(raw[2:6], "big")
print(f"STATUS = 0x{status:08X} (expected 0x{STATUS_RESET:08X})")

emu = ProtoEmu(br)
emu.check_link()
print("check_link: ok")
br.close()
