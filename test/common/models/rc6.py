# SPDX-License-Identifier: Apache-2.0
"""
rc6.py - RC-6 infrared remote, mode 0: host-side words for nec_tx.haay and a line model.

Source: the Philips RC-6 format. Carrier 36 kHz; the time unit T is 16 carrier periods
(444.4 us). A frame is a leader (6 T mark, 2 T space), a start bit 1, three mode bits (000 for
mode 0), the trailer bit with halves of 2 T (the toggle bit: it changes with every key press,
not while a key is held), 8 address bits and 8 command bits, MSB first: 52 T. Manchester code:
1 = mark then space, 0 = space then mark. At least 6 T without a signal follow.

Program: nec_tx.haay unchanged. Its host word is a pair (mark, space); the host merges equal
neighbouring halves into such pairs.

Host side:
    words = rc6.build([(toggle, address, command), ...])

Line model (period_ns: the carrier period, so that the same words can run at another CLKDIV):
    line = rc6.Rc6Line(period_ns)
    line.step(t_ns, level)
    line.decode()    -> [(toggle, address, command), ...]
    line.envelope()  -> [(t_ns, level), ...], what an IR receiver module makes of the carrier
    line.errors      -> carrier, timing and coding violations
"""

from .nec import PERIOD_TICKS, NecLine, _word, duration_ticks  # noqa: F401

CLKDIV = (370, 95)                       # 40 MHz: 370 + 95/256, 36 kHz carrier
PERIOD_NS = 1e9 / 36000
FAST, FAST_PERIOD_NS = (10, 0), 750.0    # 37 times faster, for the slow simulations
T_PERIODS = 16
FRAME_T = 52
GAP_T = 16                               # time without a signal after a frame (at least 6)
_HALVES = [1] * 4 + [2] + [1] * 16       # half-bit lengths: start, mode, trailer, data


# ---------------------------------------------------------------- host side

def levels(toggle, address, command, mode=0):
    """The 52 levels of a frame, one per T."""
    bits = [1] + [(mode >> i) & 1 for i in (2, 1, 0)] + [toggle]
    bits += [(address >> i) & 1 for i in range(7, -1, -1)]
    bits += [(command >> i) & 1 for i in range(7, -1, -1)]
    out = [1] * 6 + [0] * 2
    for bit, half in zip(bits, _HALVES):
        out += [bit] * half + [1 - bit] * half
    return out


def pairs(lv):
    """Levels (one per T, first one 1) -> nec_tx.haay words."""
    words, i = [], 0
    while i < len(lv):
        mark = i
        while i < len(lv) and lv[i]:
            i += 1
        space = i
        while i < len(lv) and not lv[i]:
            i += 1
        words.append(_word((space - mark) * T_PERIODS,
                           (i - space) * T_PERIODS * PERIOD_TICKS))
    return words


def build(frames, gap=GAP_T):
    """Words for a sequence of (toggle, address, command), gap T after each frame."""
    return [w for f in frames for w in pairs(levels(*f) + [0] * gap)]


# ---------------------------------------------------------------- line model

class Rc6Line(NecLine):
    """The carrier check (period +-1 %, duty) is the one of the NEC model."""

    def __init__(self, period_ns=PERIOD_NS):
        super().__init__(period_ns / PERIOD_TICKS)
        self.t = T_PERIODS * period_ns

    def envelope(self):
        out = []
        for start, mark in self.bursts():
            out += [(start, 1), (start + mark, 0)]
        return out

    def _units(self, what, t, ns):
        """A mark or space in T; it must be a multiple of T within 5 % of T."""
        n = round(ns / self.t)
        if n < 1 or abs(ns / self.t - n) > 0.05:
            self.errors.append(f"{what} of {ns / self.t:.2f} T at {t:g} ns")
        return n

    def decode(self):
        b, groups = self.bursts(), []
        for start, mark in b:                     # a space of 4 T or more separates frames
            if groups and start - end < 4 * self.t:
                groups[-1][1].extend([0] * self._units("space", end, start - end))
            else:
                groups.append((start, []))
            groups[-1][1].extend([1] * self._units("mark", start, mark))
            end = start + mark
        for (t0, _), (t1, _) in zip(groups, groups[1:]):
            free = (t1 - t0) / self.t - FRAME_T
            if free < 5.95:
                self.errors.append(f"only {free:.2f} T without a signal before {t1:g} ns")
        frames = [self._frame(t, lv) for t, lv in groups]
        return [f for f in frames if f]

    def _frame(self, t, lv):
        where = f"in the frame at {t:g} ns"
        if not FRAME_T - 2 <= len(lv) <= FRAME_T:
            self.errors.append(f"{len(lv)} T instead of {FRAME_T} {where}")
            return None
        lv = lv + [0] * (FRAME_T - len(lv))
        if lv[:8] != [1] * 6 + [0] * 2:
            self.errors.append(f"wrong leader {where}")
            return None
        bits, i = [], 8
        for n, half in enumerate(_HALVES):
            first, second = lv[i:i + half], lv[i + half:i + 2 * half]
            if len(set(first)) != 1 or second != [1 - first[0]] * half:
                self.errors.append(f"bit {n} is not Manchester coded {where}")
                return None
            bits.append(first[0])
            i += 2 * half
        value = lambda part: int("".join(map(str, part)), 2)           # noqa: E731
        if bits[0] != 1 or value(bits[1:4]) != 0:
            self.errors.append(f"start bit {bits[0]}, mode {value(bits[1:4])} {where}")
            return None
        return bits[4], value(bits[5:13]), value(bits[13:21])
