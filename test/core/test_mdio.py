# SPDX-License-Identifier: Apache-2.0
"""
MDIO clause 22 at core level: swd.haay (unchanged) with the command words and the PHY model
of test/common/models/mdio.py. MDC on uo_out[0], MDIO on uio[0] (pull-up), CLKDIV 3
(1.67 MHz). The pad code, with the chip's 2-clock input synchronizer, is the one of
test_swd.py.
"""

import os
import sys

import cocotb
from cocotb.triggers import ClockCycles, FallingEdge

HERE = os.path.dirname(__file__)
sys.path.insert(0, os.path.join(HERE, "..", "common"))
sys.path.insert(0, os.path.join(HERE, "..", "..", "tools"))

from models import mdio                                       # noqa: E402
from test_swd import start                                    # noqa: E402

PHY = 1


@cocotb.test(timeout_time=5, timeout_unit="ms")
async def test_mdio_read_and_write(dut):
    """PHY ID read, register written and read back, an address without a PHY."""
    phy = mdio.MdioPhy(PHY, {2: 0x001C, 3: 0xC915, 4: 0x0000})
    host, edges = await start(dut, phy, div=mdio.CLKDIV)

    async def read(phyad, reg):
        return mdio.read_value((await host.send(mdio.read(phyad, reg)))[-1])

    assert await read(PHY, 2) == 0x001C
    assert await read(PHY, 3) == 0xC915
    await host.send(mdio.write(PHY, 4, 0x01E1))
    assert await read(PHY, 4) == 0x01E1
    assert await read(PHY + 1, 2) is None
    await ClockCycles(dut.clk, 4)
    await FallingEdge(dut.clk)
    assert phy.log == [("read", 2, 0x001C), ("read", 3, 0xC915), ("write", 4, 0x01E1),
                       ("read", 4, 0x01E1)]
    assert phy.errors == [], phy.errors
    rises = [c for c, v in edges if v == 1]
    assert min(b - a for a, b in zip(rises, rises[1:])) == 24
