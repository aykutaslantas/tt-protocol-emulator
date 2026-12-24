# SPDX-License-Identifier: Apache-2.0
"""
cec.py - HDMI-CEC follower model: decodes the line, ACKs blocks addressed to it,
checks the initiator timing.

The line is open-drain with a pull-up. The model advances in time: it takes the line level
at each sample and returns whether it pulls the line.

    dev = CecFollower(address=0)
    pull = dev.step(t_ns, line)
    dev.frames      # completed messages: CecFrame(initiator, destination, data, acks)
    dev.errors      # timing violations (time, description)

A message: a start bit, then blocks. Each block is 10 bits, MSB first: 8 data bits, EOM
(1 = last block), ACK. The first block is the header: [7:4] initiator, [3:0] destination.
ACK: the initiator sends 1. A directly addressed follower holds the line low for up to
1.5 ms (ACK = 0). On broadcast (destination 15) the follower does not pull the line; 0 means reject.

Timing (ms), the limits that are checked:
  start bit : low 3.5..3.9, period 4.3..4.7
  data bit  : low 0.4..0.8 (1) or 1.3..1.7 (0), period 2.05..2.75
  the follower samples the bit 1.05 ms after the falling edge; holds low 1.5 ms for ACK.
"""

from dataclasses import dataclass, field

MS = 1_000_000.0                 # ns

START_LOW = (3.5 * MS, 3.9 * MS)
START_PERIOD = (4.3 * MS, 4.7 * MS)
BIT1_LOW = (0.4 * MS, 0.8 * MS)
BIT0_LOW = (1.3 * MS, 1.7 * MS)
BIT_PERIOD = (2.05 * MS, 2.75 * MS)
SAMPLE_AT = 1.05 * MS
ACK_LOW = 1.5 * MS
BROADCAST = 0xF


def _inside(t, window):
    return window[0] <= t <= window[1]


@dataclass
class CecFrame:
    initiator: int
    destination: int
    data: list = field(default_factory=list)     # bytes after the header
    acks: list = field(default_factory=list)     # ACK bit of each block (sampled on the line)


class CecFollower:
    def __init__(self, address, ack=True):
        self.address = address
        self.ack = ack                   # False: never ACKs (as if the device were busy/absent)
        self.frames = []
        self.errors = []
        self._line = 1
        self._fall = None                # last falling edge
        self._after_start = False        # the next falling edge is the first bit after the start
        self._sample_at = None
        self._pull_until = None
        self._bits = None                # None: waiting for a start bit
        self._blocks = []
        self._acks = []

    # ------------------------------------------------------------------
    def step(self, t, line):
        line = 1 if line else 0
        pulling = self._pull_until is not None and t < self._pull_until
        if not pulling:
            self._pull_until = None
        if line != self._line:
            if line == 0 and not pulling:
                self._falling(t)
            elif line == 1 and not pulling:
                self._rising(t)
            self._line = line
        if self._sample_at is not None and t >= self._sample_at:
            self._sample_at = None
            self._got_bit(t, line)
        return self._pull_until is not None and t < self._pull_until

    # ------------------------------------------------------------------
    def _falling(self, t):
        if self._fall is not None and self._bits is not None:
            period = t - self._fall
            window = START_PERIOD if self._after_start else BIT_PERIOD
            if not _inside(period, window):
                self._error(t, f"bit period {period / MS:g} ms outside "
                               f"{window[0] / MS:g}..{window[1] / MS:g} ms")
        self._after_start = False
        self._fall = t
        if self._bits is None:
            return
        self._sample_at = t + SAMPLE_AT
        if len(self._bits) == 9 and self._acks_this_block():
            self._pull_until = t + ACK_LOW       # ACK: hold the line for up to 1.5 ms

    def _rising(self, t):
        if self._fall is None:
            return
        low = t - self._fall
        if _inside(low, START_LOW):
            self._bits, self._blocks, self._acks = [], [], []
            self._sample_at = None
            self._after_start = True
            return
        if self._bits is None:
            return
        if not (_inside(low, BIT1_LOW) or _inside(low, BIT0_LOW)):
            self._error(t, f"low time {low / MS:g} ms is neither a 1 (0.4..0.8 ms), "
                           f"a 0 (1.3..1.7 ms) nor a start bit (3.5..3.9 ms)")

    def _acks_this_block(self):
        if not self.ack:
            return False
        dest = (self._blocks[0] & 0xF) if self._blocks else (self._byte(self._bits[:8]) & 0xF)
        return dest == self.address and dest != BROADCAST

    @staticmethod
    def _byte(bits):
        value = 0
        for b in bits:
            value = (value << 1) | b
        return value

    def _got_bit(self, t, bit):
        if self._bits is None:
            return
        self._bits.append(bit)
        if len(self._bits) < 10:
            return
        byte, eom, ack = self._byte(self._bits[:8]), self._bits[8], self._bits[9]
        self._bits = []
        self._blocks.append(byte)
        self._acks.append(ack)
        if eom:
            header = self._blocks[0]
            self.frames.append(CecFrame(header >> 4, header & 0xF,
                                        self._blocks[1:], list(self._acks)))
            self._bits = None                    # waiting for a new start bit

    def _error(self, t, text):
        self.errors.append((t, text))
