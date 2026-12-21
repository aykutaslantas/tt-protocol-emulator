# SPDX-License-Identifier: Apache-2.0
"""
nec.py - NEC infrared remote: host-side words for nec_tx.haay and a line model.

Source: the NEC transmission format of the uPD6121 / uPD6122 remote control transmitter
(NEC Electronics data sheet): 38 kHz carrier with 1/3 duty; leader 9 ms burst + 4.5 ms
space; 32 bits, LSB first (address, inverted address, command, inverted command); bit 0 =
0.56 ms burst in a 1.125 ms period, bit 1 = 0.56 ms burst in a 2.25 ms period; a final
0.56 ms burst; a key held down repeats the code 9 ms + 2.25 ms + 0.56 ms burst; frames and
repeat codes start every 108 ms.

Host side:
    words = nec.build([("frame", 0x5A, 0x3C), ("repeat",), ("repeat",)])

Line model (time scaled with the tick, so the same words can run at another CLKDIV):
    line = nec.NecLine(tick_ns)          # tick_ns: the SM tick, 3 ticks per carrier period
    line.step(t_ns, level)
    line.decode()  -> [("frame", addr, cmd), ("repeat",), ...]
    line.errors    -> carrier and timing violations
"""

CLK_NS = 25.0                            # 40 MHz
CLKDIV = (350, 225)                      # 350 + 225/256: 113 999 Hz tick
NOMINAL_TICK_NS = CLK_NS * (CLKDIV[0] + CLKDIV[1] / 256)
CARRIER_HZ = 38000.0
PERIOD_TICKS = 3                         # carrier period in ticks (program: 1 high, 2 low)

LEADER_MARK_US = 9000.0
LEADER_SPACE_US = 4500.0
REPEAT_SPACE_US = 2250.0
BIT_MARK_US = 562.5
BIT0_PERIOD_US = 1125.0
BIT1_PERIOD_US = 2250.0
FRAME_PERIOD_US = 108000.0
TOL = 0.10                               # mark and space tolerance (+-10 %)


def tick_ns(integer, frac=0):
    return CLK_NS * (integer + frac / 256)


# ---------------------------------------------------------------- host side

def _periods(mark_us):
    """Carrier periods for a mark of mark_us (at the nominal tick)."""
    return max(1, round(mark_us * 1000 / (PERIOD_TICKS * NOMINAL_TICK_NS)))


def _ticks(us):
    return round(us * 1000 / NOMINAL_TICK_NS)


def _word(periods, space_ticks):
    s = space_ticks - 4                  # the program adds 4 low ticks (header)
    assert 1 <= periods <= 0x10000 and 0 <= s <= 0xFFFF, (periods, s)
    return (periods - 1) | (s << 16)


def _bursts(item):
    """(mark_us, period_us) pairs of one frame or repeat code, the last without period."""
    if item[0] == "frame":
        _, addr, cmd = item
        data = addr | ((~addr & 0xFF) << 8) | (cmd << 16) | ((~cmd & 0xFF) << 24)
        out = [(LEADER_MARK_US, LEADER_MARK_US + LEADER_SPACE_US)]
        for i in range(32):
            out.append((BIT_MARK_US, BIT1_PERIOD_US if (data >> i) & 1 else BIT0_PERIOD_US))
        return out + [(BIT_MARK_US, None)]
    assert item[0] == "repeat"
    return [(LEADER_MARK_US, LEADER_MARK_US + REPEAT_SPACE_US), (BIT_MARK_US, None)]


def build(items):
    """Words for a sequence of ("frame", addr, cmd) and ("repeat",); each item starts
    FRAME_PERIOD_US after the previous one. Spaces are set so that every period (mark +
    space) has the nominal length."""
    words = []
    for n, item in enumerate(items):
        start = 0                        # ticks since this item's first mark
        for mark_us, period_us in _bursts(item):
            periods = _periods(mark_us)
            mark_ticks = periods * PERIOD_TICKS
            if period_us is not None:
                space = _ticks(period_us) - mark_ticks
            elif n + 1 < len(items):
                space = _ticks(FRAME_PERIOD_US) - start - mark_ticks
            else:
                space = 4                # last burst: the pin then idles low
            words.append(_word(periods, space))
            start += mark_ticks + space
    return words


def duration_ticks(words):
    """Ticks from the first mark to the end of the last space."""
    return sum(((w & 0xFFFF) + 1) * PERIOD_TICKS + (w >> 16) + 4 for w in words)


# ---------------------------------------------------------------- line model

class NecLine:
    def __init__(self, tick=NOMINAL_TICK_NS):
        self.scale = tick / NOMINAL_TICK_NS
        self.period_ns = PERIOD_TICKS * tick
        self.edges = [(0.0, 0)]          # (time, new level); idle: no carrier
        self.errors = []

    def step(self, t, level):
        if level != self.edges[-1][1]:
            self.edges.append((t, level))

    def _near(self, what, got_ns, want_us):
        want = want_us * 1000 * self.scale
        if abs(got_ns - want) > TOL * want:
            self.errors.append(f"{what}: {got_ns / 1000 / self.scale:.1f} us, "
                               f"want {want_us:g} us +-{TOL:.0%}")
            return False
        return True

    def bursts(self):
        """[(start, mark_ns)]: carrier bursts. Also checks carrier frequency and duty."""
        rises = [t for t, lv in self.edges if lv == 1]
        falls = {i: t for i, (t, lv) in enumerate(self.edges) if lv == 0}
        out = []
        for t in rises:
            if out and t - prev <= 2 * self.period_ns:
                p = t - prev
                if abs(p - self.period_ns) > 0.01 * self.period_ns:
                    self.errors.append(f"carrier period {p:g} ns at {t:g} ns, "
                                       f"want {self.period_ns:g} ns +-1 %")
            else:
                out.append([t, None])
            out[-1][1] = t + self.period_ns - out[-1][0]
            prev = t
        for i, (t, lv) in enumerate(self.edges[1:], 1):     # duty from each high pulse
            if lv == 1 and i + 1 in falls:
                duty = (falls[i + 1] - t) / self.period_ns
                if not 0.25 <= duty <= 0.42:
                    self.errors.append(f"carrier duty {duty:.2f} at {t:g} ns, want 1/3")
                    break
        return [tuple(b) for b in out]

    def decode(self):
        b = self.bursts()
        events, starts, i = [], [], 0
        while i < len(b):
            start, mark = b[i]
            if not self._near("leader mark", mark, LEADER_MARK_US) or i + 1 >= len(b):
                self.errors.append(f"no leader at {start:g} ns")
                return events
            if starts:
                self._near("frame period", start - starts[-1], FRAME_PERIOD_US)
            starts.append(start)
            space = b[i + 1][0] - start - mark
            if abs(space - REPEAT_SPACE_US * 1000 * self.scale) < \
                    abs(space - LEADER_SPACE_US * 1000 * self.scale):
                self._near("repeat space", space, REPEAT_SPACE_US)
                self._near("repeat burst", b[i + 1][1], BIT_MARK_US)
                events.append(("repeat",))
                i += 2
                continue
            self._near("leader space", space, LEADER_SPACE_US)
            if i + 34 > len(b):
                self.errors.append(f"frame at {start:g} ns has {len(b) - i - 2} bits")
                return events
            data = 0
            for k in range(32):
                s, m = b[i + 1 + k]
                self._near(f"bit {k} mark", m, BIT_MARK_US)
                period = b[i + 2 + k][0] - s
                one = abs(period - BIT1_PERIOD_US * 1000 * self.scale) < \
                    abs(period - BIT0_PERIOD_US * 1000 * self.scale)
                self._near(f"bit {k} period", period, BIT1_PERIOD_US if one else BIT0_PERIOD_US)
                data |= one << k
            self._near("stop burst", b[i + 33][1], BIT_MARK_US)
            addr, naddr = data & 0xFF, (data >> 8) & 0xFF
            cmd, ncmd = (data >> 16) & 0xFF, (data >> 24) & 0xFF
            if addr ^ naddr != 0xFF or cmd ^ ncmd != 0xFF:
                self.errors.append(f"inverted bytes wrong: {data:#010x}")
            events.append(("frame", addr, cmd))
            i += 34
        return events
