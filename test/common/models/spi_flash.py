# SPDX-License-Identifier: Apache-2.0
"""SPI slave model (mode 0-3): a small "SPI flash".

  0x02 addr data...  write
  0x03 addr ...      read (the address increments on every byte)

mode: CPOL = mode >> 1 (idle level of SCK), CPHA = mode & 1. The leading edge is the edge
where SCK leaves the idle level; the trailing edge is the one where it returns.
  CPHA 0: samples MOSI on leading, drives the next MISO bit on trailing
          (the first bit of a byte on CS falling or on the last trailing edge of the previous byte).
  CPHA 1: drives the MISO bit on leading, samples MOSI on trailing.

step(cs, sck, mosi) is called on every clock cycle with the current line values; the MISO
bit is in self.miso. The MOSI bytes received in each CS window are recorded in transactions.
The core test (test/core/test_spi.py) and the system test (test/test.py) use the same model.
"""


class SPISlave:
    def __init__(self, mode=0):
        self.cpol, self.cpha = mode >> 1, mode & 1
        self.mem = bytearray(256)
        self.transactions = []          # MOSI bytes received in each CS window
        self.miso = 0
        self.prev_cs, self.prev_sck = 1, self.cpol
        self.cur = []
        self.nbit, self.shift, self.tx = 0, 0, 0
        self.state, self.cmd, self.ptr = "cmd", 0, 0

    def _handle(self, b):
        """A byte arrived: prepare the next byte to send (tx)."""
        if self.state == "cmd":
            self.cmd, self.state, self.tx = b, "addr", 0
        elif self.state == "addr":
            self.ptr, self.state = b, "data"
            self.tx = self.mem[self.ptr] if self.cmd == 0x03 else 0
        else:
            if self.cmd == 0x02:
                self.mem[self.ptr] = b
                self.tx = 0
            self.ptr = (self.ptr + 1) & 0xFF
            if self.cmd == 0x03:
                self.tx = self.mem[self.ptr]

    def step(self, cs, sck, mosi):
        if self.prev_cs and not cs:                      # CS fell: new transaction
            self.cur, self.nbit, self.shift = [], 0, 0
            self.state, self.tx = "cmd", 0
            self.miso = 0
        elif not self.prev_cs and cs:                    # CS rose: transaction done
            self.transactions.append(self.cur)
        elif not cs and sck != self.prev_sck:
            leading = self.prev_sck == self.cpol
            if leading != bool(self.cpha):               # sampling edge: read MOSI
                self.shift = ((self.shift << 1) | mosi) & 0xFF
                self.nbit += 1
                if self.nbit == 8:
                    self.cur.append(self.shift)
                    self._handle(self.shift)
                    self.nbit, self.shift = 0, 0
            else:                                        # drive edge: next MISO bit
                self.miso = (self.tx >> (7 - self.nbit)) & 1
        self.prev_cs, self.prev_sck = cs, sck
