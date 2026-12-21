# SPDX-License-Identifier: Apache-2.0
"""
diag_lps22hb.py - register dump of the LPS22HB on the X-NUCLEO-IKS01A2 (address 0x5D):
single-byte reads of 0x10..0x2C after a one-shot measurement, then the same output
registers as one 5-byte auto-increment read. Same wiring as demo_i2c_iks01a2.py.

    python fpga/host/diag_lps22hb.py COM7
"""

import os
import sys
import time

here = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, here)
sys.path.insert(0, os.path.join(here, "..", "..", "host"))

import i2c_master_v2                                    # noqa: E402
from protoemu_host import ProtoEmu                      # noqa: E402
from protoemu_protocols import I2cMaster                # noqa: E402
from zybo_bridge import ZyboBridge                      # noqa: E402

A = 0x5D
port = sys.argv[1] if len(sys.argv) > 1 else "COM7"
br = ZyboBridge(port)
br.reset()
emu = ProtoEmu(br, max_polls=1000)
emu.load(i2c_master_v2)
i2c = I2cMaster(emu, 0, i2c_master_v2, sda=8, freq=100_000)
emu.start(0)


def rd(reg):
    return i2c.write_read(A, bytes([reg]), 1)[0]


i2c.write(A, bytes([0x11, 0x11]))           # CTRL_REG2: IF_ADD_INC | ONE_SHOT
time.sleep(0.05)
print("single-byte reads:")
for reg in list(range(0x10, 0x13)) + list(range(0x25, 0x2D)):
    print(f"  0x{reg:02X} = 0x{rd(reg):02X}")

i2c.write(A, bytes([0x11, 0x11]))
time.sleep(0.05)
blk = i2c.write_read(A, bytes([0x28]), 5)
print("5-byte read from 0x28:", " ".join(f"{b:02X}" for b in blk))
blk7 = i2c.write_read(A, bytes([0x26]), 7)
print("7-byte read from 0x26:", " ".join(f"{b:02X}" for b in blk7))
