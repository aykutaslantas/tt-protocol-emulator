# SPDX-License-Identifier: Apache-2.0
"""
demo_uart_loopback.py - UART TX and RX on two state machines, wired back on the board.

SM0 runs uart_tx on pin 0 (uo_out[0] = Pmod JD1), SM1 runs uart_rx on pin 1
(ui_in[1] = Pmod JE2). One jumper wire JD1 -> JE2. 115200 baud 8N1.

Assemble the programs first (uart_rx at base 16, after uart_tx):
    python tools/asm.py -f module tools/programs/uart_tx.haay -o uart_tx.py
    python tools/asm.py -f module -b 16 tools/programs/uart_rx.haay -o uart_rx.py

    python fpga/host/demo_uart_loopback.py COM7
"""

import os
import sys
import time

here = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, here)
sys.path.insert(0, os.path.join(here, "..", "..", "host"))

import uart_rx                                                  # noqa: E402
import uart_tx                                                  # noqa: E402
from protoemu_host import ProtoEmu, rx_overflow, tx_overflow    # noqa: E402
from protoemu_protocols import UartRx, UartTx                   # noqa: E402
from zybo_bridge import ZyboBridge                              # noqa: E402

BAUD = 115200
port = sys.argv[1] if len(sys.argv) > 1 else "COM7"

br = ZyboBridge(port)
br.reset()
emu = ProtoEmu(br, max_polls=1000)     # fail in seconds instead of minutes
emu.check_link()

emu.load(uart_tx)
emu.load(uart_rx)
tx = UartTx(emu, 0, uart_tx, pin=0, baud=BAUD)
rx = UartRx(emu, 1, uart_rx, pin=1, baud=BAUD)

# Start TX first: after reset the TX pin is 0 until uart_tx drives it high, and a receiver
# that is already running takes that low level for a start bit (one 0xFF byte in the RX
# FIFO). A UART line must be idle (high) before the receiver is enabled.
emu.start(0)
time.sleep(0.01)
emu.start(1)

msg = b"Hello from the protocol emulator on Zybo! 0123456789"
got = bytearray()
t0 = time.time()
# The RX FIFO holds 4 bytes and a bridge round trip takes about a millisecond, so send
# 4 bytes at a time and read them back before sending more.
for i in range(0, len(msg), 4):
    chunk = msg[i:i + 4]
    tx.write(chunk)
    got += rx.read(len(chunk))
dt = time.time() - t0

status = emu.status()
print("sent:    ", msg)
print("received:", bytes(got))
print(f"{len(msg)} bytes in {dt:.2f} s, STATUS = 0x{status:08X}")
ovf = tx_overflow(status, 0) or rx_overflow(status, 1)
if bytes(got) == msg and not ovf:
    print("UART loopback: PASS")
else:
    print("UART loopback: FAIL" + (" (FIFO overflow)" if ovf else ""))
    sys.exit(1)
