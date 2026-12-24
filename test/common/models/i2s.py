# SPDX-License-Identifier: Apache-2.0
"""
i2s.py - I2S transmitter: host words for i2s_tx.haay and a line model.

Source: I2S bus specification (Philips Semiconductors, June 1996 revision): SD is MSB first,
changes on the falling edge of the serial clock and is valid on the rising edge; the word
select changes on the falling edge, one clock before the MSB of the new word; low = left
channel. 16-bit samples in 16-bit slots (32 clocks per frame).

Host side:   words = i2s.build([(left, right), ...])        # first word enables SD
Line model:  line = i2s.I2sLine(); line.step(t_ns, bclk, ws, sd); line.decode()
    decode() -> [(left, right), ...]; line.errors lists violations (clock period and duty,
    word select position, sample count, changes of WS/SD while BCLK is high).
"""

SETUP_WORD = 0x80000000                  # out pindirs, 1 (SD output enable)
CLK_NS = 25.0
CLKDIV = (4, 87)                         # 4 + 87/256: 48 kHz, BCLK 1.536 MHz
TICKS_PER_BCLK = 6
NOMINAL_BCLK_NS = TICKS_PER_BCLK * CLK_NS * (CLKDIV[0] + CLKDIV[1] / 256)
TOL = 0.05    # BCLK period: the fractional divider makes a tick 4 or 5 clocks, so +-1 clock


def build(frames):
    return [SETUP_WORD] + [((l & 0xFFFF) << 16) | (r & 0xFFFF) for l, r in frames]


class I2sLine:
    def __init__(self, bclk_ns=NOMINAL_BCLK_NS):
        self.bclk_ns = bclk_ns
        self.bclk, self.ws, self.sd = 1, 0, 0
        self.rises = []                  # (time, ws, sd) at every BCLK rising edge
        self.errors = []
        self._fall = None
        self.edges = {"bclk": [(0.0, 1)], "ws": [(0.0, 0)], "sd": [(0.0, 0)]}

    def step(self, t, bclk, ws, sd):
        for name, v in (("bclk", bclk), ("ws", ws), ("sd", sd)):
            if v != self.edges[name][-1][1]:
                self.edges[name].append((t, v))
        if bclk != self.bclk:
            if bclk:
                if ws != self.ws or sd != self.sd:     # setup time: none at the sampling edge
                    self.errors.append(f"WS or SD changed at the BCLK rising edge at {t:g} ns")
                self.rises.append((t, ws, sd))
                if self._fall is not None:
                    low = t - self._fall
                    if abs(low - self.bclk_ns / 2) > 0.1 * self.bclk_ns:
                        self.errors.append(f"BCLK low {low:g} ns")
            else:
                self._fall = t
        elif bclk and self._fall is not None and (ws != self.ws or sd != self.sd):
            self.errors.append(f"WS or SD changed while BCLK is high at {t:g} ns")
        self.bclk, self.ws, self.sd = bclk, ws, sd

    def decode(self):
        r = [(None, 1, 0)] + self.rises          # idle before the stream: right channel (WS 1)
        for a, b in zip(self.rises, self.rises[1:]):                    # period, ignoring gaps (idle)
            p = b[0] - a[0]
            if p < 1.5 * self.bclk_ns and abs(p - self.bclk_ns) > TOL * self.bclk_ns:
                self.errors.append(f"BCLK period {p:g} ns, want {self.bclk_ns:g} ns")
        # a WS change seen at rising edge n: edge n + 1 carries the MSB of the new channel
        chans, i = [], 1
        while i < len(r):
            if r[i][1] != r[i - 1][1]:
                bits = [x[2] for x in r[i + 1:i + 17]]
                if len(bits) < 16:
                    break
                nxt = i + 17
                if nxt < len(r) and r[nxt][1] == r[i][1] and len(r) > nxt:
                    self.errors.append("WS did not change after 16 bits")
                chans.append((r[i][1], sum(b << (15 - k) for k, b in enumerate(bits))))
                i += 16
            else:
                i += 1
        frames, k = [], 0
        while k + 1 < len(chans):
            if chans[k][0] == 1 and chans[k + 1][0] == 0:   # right then left: skip right
                k += 1
                continue
            if chans[k][0] == 0 and chans[k + 1][0] == 1:
                frames.append((chans[k][1], chans[k + 1][1]))
                k += 2
            else:
                self.errors.append("channel order wrong")
                k += 1
        return frames

    def gaps(self):
        """BCLK periods longer than 1.5 nominal after the first frame started (the stream
        must run without a gap once the first frame is out)."""
        r = [x[0] for x in self.rises]
        return [b - a for a, b in zip(r[2:], r[3:]) if b - a > 1.5 * self.bclk_ns]
