# SPDX-License-Identifier: Apache-2.0
"""I2C models: an EEPROM-like slave and a line-independent protocol decoder.

  I2CSlave:   address 0x50; writes the register pointer, then reads/writes. Gives ACK/NACK,
              optionally stretches the clock after every byte.
  I2CMonitor: records START, STOP and (byte, ack).

step(scl, sda) is called on every clock cycle with the current line values. Whether the slave
pulls the line is in sda_low / scl_low (open drain: the line model combines them).
The core test (test/core/test_i2c.py) and the system test (test/test.py) use the same models.
"""

ADDR = 0x50


class I2CSlave:
    def __init__(self, addr=ADDR, stretch=0):
        self.addr = addr
        self.stretch = stretch          # how many cycles to hold SCL after each byte
        self.mem = bytearray(256)
        self.ptr = 0
        self.sda_low = False            # is the slave pulling SDA to 0
        self.scl_low = False            # is the slave pulling SCL to 0 (stretching)
        self.hold = 0
        self.stretches = 0
        self.held = 0                   # cycles the slave held although the master released SCL
        self.prev_scl, self.prev_sda = 1, 1
        self.mode = "idle"              # idle, addr, write, read_pending, read, ignore
        self.first_data = False
        self.master_ack = False
        self.nbit, self.shift, self.tx = 0, 0, 0

    def _drive_tx_bit(self, i):
        self.sda_low = not ((self.tx >> i) & 1)

    def _load_tx(self):
        self.tx = self.mem[self.ptr]
        self.ptr = (self.ptr + 1) & 0xFF
        self._drive_tx_bit(7)

    def _got_byte(self, b):
        if self.mode == "addr":
            if (b >> 1) == self.addr:
                self.sda_low = True                      # ACK
                self.mode = "read_pending" if b & 1 else "write"
                self.first_data = True
            else:
                self.sda_low = False                     # NACK
                self.mode = "ignore"
        else:                                            # write
            if self.first_data:
                self.ptr = b                             # first byte: register pointer
                self.first_data = False
            else:
                self.mem[self.ptr] = b
                self.ptr = (self.ptr + 1) & 0xFF
            self.sda_low = True                          # ACK

    def step(self, scl, sda):
        """Called on every clock cycle with the current line values."""
        if self.hold:
            self.hold -= 1
            if self.hold == 0:
                self.scl_low = False
        pscl, psda = self.prev_scl, self.prev_sda
        self.prev_scl, self.prev_sda = scl, sda

        if scl and pscl and psda and not sda:            # START (or repeated START)
            self.mode, self.nbit, self.shift = "addr", 0, 0
            self.sda_low = False
            return
        if scl and pscl and not psda and sda:            # STOP
            self.mode, self.sda_low = "idle", False
            return
        if self.mode in ("idle", "ignore"):
            return

        if scl and not pscl:                             # SCL rose: sample
            self.nbit += 1
            if self.nbit <= 8:
                self.shift = ((self.shift << 1) | sda) & 0xFF
            elif self.mode == "read":                    # 9th clock: the master's ACK
                self.master_ack = (sda == 0)
        elif pscl and not scl:                           # SCL fell: drive the next bit
            if self.nbit == 8 and self.mode in ("addr", "write"):
                self._got_byte(self.shift)
            elif self.nbit == 8 and self.mode == "read":
                self.sda_low = False                     # release so the master can give ACK
            elif self.nbit == 9:
                self.nbit, self.shift = 0, 0
                self.sda_low = False
                if self.stretch:
                    self.scl_low, self.hold = True, self.stretch
                    self.stretches += 1
                if self.mode == "read_pending":
                    self.mode = "read"
                    self._load_tx()
                elif self.mode == "read":
                    if self.master_ack:
                        self._load_tx()
                    else:
                        self.mode = "ignore"             # NACK: wait for STOP
            elif self.mode == "read" and 1 <= self.nbit <= 7:
                self._drive_tx_bit(7 - self.nbit)


class I2CMonitor:
    def __init__(self):
        self.log = []
        self.prev_scl, self.prev_sda = 1, 1
        self.active, self.nbit, self.shift = False, 0, 0

    def step(self, scl, sda):
        pscl, psda = self.prev_scl, self.prev_sda
        self.prev_scl, self.prev_sda = scl, sda
        if scl and pscl and psda and not sda:
            self.log.append("S")
            self.active, self.nbit, self.shift = True, 0, 0
        elif scl and pscl and not psda and sda:
            self.log.append("P")
            self.active = False
        elif self.active and scl and not pscl:
            self.nbit += 1
            if self.nbit <= 8:
                self.shift = (self.shift << 1) | sda
            else:
                self.log.append((self.shift, sda))       # (byte, ack bit)
                self.nbit, self.shift = 0, 0
