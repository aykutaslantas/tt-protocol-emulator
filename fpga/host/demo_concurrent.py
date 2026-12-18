# SPDX-License-Identifier: Apache-2.0
"""
demo_concurrent.py - all four state machines at once, three protocols, one instruction
memory: I2C to a real sensor, SPI and UART in loopback.

  SM0 i2c_master_v2  imem  0..18  SDA pin 8 (JC1), SCL pin 9 (JC2) -> X-NUCLEO-IKS01A2
  SM1 spi_master_v2  imem 19..31  SCK 10 (JC3), CS 11 (JC4), MOSI 12 (JC7), MISO 13 (JC8)
  SM2 uart_tx_wrap   imem 32..41  TX pin 0 (JD1)
  SM3 uart_rx_wrap   imem 42..51  RX pin 1 (JE2)
Wires: JC7 -> JC8 (SPI loopback), JD1 -> JE2 (UART loopback), IKS01A2 as in
demo_i2c_iks01a2.py. UART at 2400 baud, so one 4-byte UART burst (about 17 ms) overlaps the
I2C and SPI transfers that the host runs meanwhile.

Assemble first (the bases place the four programs side by side, 52 of 64 words):
    python tools/asm.py -f module        tools/programs/i2c_master_v2.haay -o i2c_master_v2.py
    python tools/asm.py -f module -b 19 tools/programs/spi_master_v2.haay -o spi_master_v2.py
    python tools/asm.py -f module -b 32 tools/programs/uart_tx_wrap.haay  -o uart_tx_wrap.py
    python tools/asm.py -f module -b 42 tools/programs/uart_rx_wrap.haay  -o uart_rx_wrap.py

    python fpga/host/demo_concurrent.py COM7
"""

import math
import os
import sys
import time

here = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, here)
sys.path.insert(0, os.path.join(here, "..", "..", "host"))

import i2c_master_v2                                            # noqa: E402
import spi_master_v2                                            # noqa: E402
import uart_rx_wrap                                             # noqa: E402
import uart_tx_wrap                                             # noqa: E402
from protoemu_host import ProtoEmu, rx_overflow, tx_overflow    # noqa: E402
from protoemu_protocols import I2cMaster, SpiMaster, UartRx, UartTx   # noqa: E402
from zybo_bridge import ZyboBridge                              # noqa: E402

BAUD = 2400
LSM6DSL = 0x6B
port = sys.argv[1] if len(sys.argv) > 1 else "COM7"

br = ZyboBridge(port)
br.reset()
emu = ProtoEmu(br, max_polls=1000)
emu.check_link()

for prog in (i2c_master_v2, spi_master_v2, uart_tx_wrap, uart_rx_wrap):
    emu.load(prog)
print("imem: i2c_master_v2 @0, spi_master_v2 @19, uart_tx_wrap @32, uart_rx_wrap @42")

i2c = I2cMaster(emu, 0, i2c_master_v2, sda=8, freq=100_000)
spi = SpiMaster(emu, 1, spi_master_v2, mosi=12, sck=10, miso=13, div=8)   # 1 MHz
tx = UartTx(emu, 2, uart_tx_wrap, pin=0, baud=BAUD)
rx = UartRx(emu, 3, uart_rx_wrap, pin=1, baud=BAUD)

# TX first: its pin is 0 until uart_tx drives the idle level (see demo_uart_loopback.py).
emu.start(2)
time.sleep(0.01)
emu.start(0, 1, 3)
print("SM0..SM3 running")

i2c.write(LSM6DSL, bytes([0x10, 0x40]))         # accelerometer: 104 Hz, +-2 g
time.sleep(0.1)

msg = b"4 SMs, 3 protocols, 1 imem: I2C+SPI+UART at once!"
uart_got = bytearray()
spi_ok = 0
spi_n = 0
acc = []
t0 = time.time()
for k, i in enumerate(range(0, len(msg), 4)):
    chunk = msg[i:i + 4]
    tx.write(chunk)                                   # SM2 starts shifting out (17 ms)
    d = i2c.write_read(LSM6DSL, bytes([0x28]), 6)     # SM0: accel X, Y, Z
    acc.append([int.from_bytes(d[j:j + 2], "little", signed=True) * 0.061e-3
                for j in (0, 2, 4)])
    out = bytes([k, 0xFF - k, 0x55, 0xAA, 0x01, 0x80, 0x3C, 0xC3])
    back = spi.transfer(out)                          # SM1: loopback
    spi_n += 1
    spi_ok += back == out
    if back != out:
        print(f"  SPI mismatch: sent {out.hex(' ')}, got {back.hex(' ')}")
    uart_got += rx.read(len(chunk))                   # SM3: what SM2 sent
dt = time.time() - t0
i2c.write(LSM6DSL, bytes([0x10, 0x00]))

ax = sum(a[0] for a in acc) / len(acc)
ay = sum(a[1] for a in acc) / len(acc)
az = sum(a[2] for a in acc) / len(acc)
g = math.sqrt(ax * ax + ay * ay + az * az)
st = emu.status()
ovf = any(tx_overflow(st, s) or rx_overflow(st, s) for s in range(4))

uart_pass = bytes(uart_got) == msg
spi_pass = spi_ok == spi_n
i2c_pass = 0.9 < g < 1.1
print(f"{dt:.2f} s, {spi_n} rounds, STATUS = 0x{st:08X}")
print(f"  UART (SM2 -> SM3, {BAUD} baud): {bytes(uart_got)}  {'ok' if uart_pass else 'FAIL'}")
print(f"  SPI  (SM1 loopback, 1 MHz):     {spi_ok}/{spi_n} transfers equal  "
      f"{'ok' if spi_pass else 'FAIL'}")
print(f"  I2C  (SM0, LSM6DSL, {len(acc)} reads): x {ax:+.3f} y {ay:+.3f} z {az:+.3f} g, "
      f"|a| = {g:.3f} g  {'ok' if i2c_pass else 'FAIL'}")
ok = uart_pass and spi_pass and i2c_pass and not ovf
print("concurrent demo: " + ("PASS" if ok else "FAIL" + (" (FIFO overflow)" if ovf else "")))
sys.exit(0 if ok else 1)
