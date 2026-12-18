# SPDX-License-Identifier: Apache-2.0
"""
demo_i2c_iks01a2.py - I2C master on one state machine, talking to the five sensors of an
ST X-NUCLEO-IKS01A2 board: bus scan, WHO_AM_I of every sensor, then a physical
measurement from the LSM6DSL: acceleration (gravity, about 1 g) and temperature.

SM0 runs i2c_master_v2: SDA on pin 8 (uio[0] = Pmod JC1), SCL on pin 9 (uio[1] = JC2).
Board wiring (X-NUCLEO-IKS01A2, UM2121): SDA CN5.9, SCL CN5.10, 3V3 CN6.4, GND CN6.6.
Sensor power jumpers JP1..JP4 must be closed: an unpowered sensor loads the bus.

Assemble first:
    python tools/asm.py -f module tools/programs/i2c_master_v2.haay -o i2c_master_v2.py

    python fpga/host/demo_i2c_iks01a2.py COM7 [freq_hz]
"""

import math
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

port = sys.argv[1] if len(sys.argv) > 1 else "COM7"
freq = int(sys.argv[2]) if len(sys.argv) > 2 else 100_000

# (name, 7-bit address, WHO_AM_I register, expected value)
SENSORS = [
    ("LSM303AGR accel", 0x19, 0x0F, 0x33),
    ("LSM303AGR mag",   0x1E, 0x4F, 0x40),
    ("LPS22HB",         0x5D, 0x0F, 0xB1),
    ("HTS221",          0x5F, 0x0F, 0xBC),
    ("LSM6DSL",         0x6B, 0x0F, 0x6A),
]
LSM6DSL = 0x6B

br = ZyboBridge(port)
br.reset()
emu = ProtoEmu(br, max_polls=1000)     # fail in about a second instead of minutes
emu.check_link()
emu.load(i2c_master_v2)
i2c = I2cMaster(emu, 0, i2c_master_v2, sda=8, freq=freq)
emu.start(0)
print(f"I2C master on SM0, SCL <= {freq / 1000:.0f} kHz")

# 1. Bus scan
t0 = time.time()
found = [a for a in range(0x08, 0x78) if i2c.probe(a)]
print(f"scan ({time.time() - t0:.1f} s): " + " ".join(f"0x{a:02X}" for a in found))

# 2. WHO_AM_I
ok = True
for name, addr, reg, exp in SENSORS:
    try:
        v = i2c.write_read(addr, bytes([reg]), 1)[0]
        res = "ok" if v == exp else "MISMATCH"
        ok &= v == exp
        print(f"  {name:16s} 0x{addr:02X}  WHO_AM_I = 0x{v:02X} (expected 0x{exp:02X})  {res}")
    except Exception as e:
        ok = False
        print(f"  {name:16s} 0x{addr:02X}  error: {e}")

# 3. LSM6DSL: accelerometer on (CTRL1_XL 0x10 = 0x40: 104 Hz, +-2 g, 0.061 mg/LSB),
#    then one 14-byte auto-increment read from 0x20: OUT_TEMP (2), gyro (6, off: 0),
#    accel X, Y, Z (6). Temperature: 256 LSB/C, 0 = 25 C. Average of 8 samples.
def s16(lo, hi):
    return int.from_bytes(bytes([lo, hi]), "little", signed=True)


try:
    i2c.write(LSM6DSL, bytes([0x10, 0x40]))
    time.sleep(0.1)
    n, ax, ay, az, tc = 8, 0.0, 0.0, 0.0, 0.0
    for _ in range(n):
        d = i2c.write_read(LSM6DSL, bytes([0x20]), 14)
        tc += 25.0 + s16(d[0], d[1]) / 256.0
        ax += s16(d[8], d[9]) * 0.061e-3
        ay += s16(d[10], d[11]) * 0.061e-3
        az += s16(d[12], d[13]) * 0.061e-3
        time.sleep(0.02)
    ax, ay, az, tc = ax / n, ay / n, az / n, tc / n
    g = math.sqrt(ax * ax + ay * ay + az * az)
    print(f"  LSM6DSL accel: x {ax:+.3f} g, y {ay:+.3f} g, z {az:+.3f} g, |a| = {g:.3f} g")
    print(f"  LSM6DSL temperature: {tc:.1f} C")
    phys = 0.9 < g < 1.1 and 0.0 < tc < 60.0
    print("  physical check (|a| ~ 1 g, 0..60 C): " + ("ok" if phys else "FAIL"))
    ok &= phys
    i2c.write(LSM6DSL, bytes([0x10, 0x00]))       # accelerometer off
except Exception as e:
    ok = False
    print(f"  LSM6DSL measurement error: {e}")

print("I2C demo: " + ("PASS" if ok else "FAIL"))
sys.exit(0 if ok else 1)
