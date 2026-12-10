# SPDX-License-Identifier: Apache-2.0
"""I2C bus timing checker: measures the bus against the limits of the I2C specification
(NXP UM10204, Table 10) for Standard-mode and Fast-mode.

Feed it the line levels once per clock; it keeps the shortest value seen of each interval:

    t = I2cTiming(clock_ns=25)            # 40 MHz
    for each clock: t.step(scl, sda)
    assert t.violations("fast") == []

Used by the ISS tests (tools/tests/test_iss_programs.py) and the RTL tests (test/core,
test/test.py), so the same rules check the model and the chip.

The lines are ideal (the edges have no rise time), so a measured value is the time between
two level changes. On a real bus the rise time (up to 300 ns in Fast-mode) is taken from
t_HIGH and the setup times; the margins in the reports show how much is left for it.

Intervals (all in ns, minimum over the run):
  t_LOW     SCL low, from a falling to the next rising edge
  t_HIGH    SCL high, from a rising to the next falling edge, while the bus is busy
  t_HD;STA  START (SDA falls while SCL is high) to the next SCL falling edge
  t_SU;STA  SCL rising edge to a repeated START
  t_SU;STO  SCL rising edge to STOP (SDA rises while SCL is high)
  t_BUF     STOP to the next START
  t_SU;DAT  last SDA change while SCL is low to the SCL rising edge
  period    SCL rising edge to the next rising edge, while the bus is busy (1 / f_SCL)
"""

# Minimum values in ns (period: 1 / maximum f_SCL)
LIMITS = {
    "standard": {"t_LOW": 4700, "t_HIGH": 4000, "t_HD;STA": 4000, "t_SU;STA": 4700,
                 "t_SU;STO": 4000, "t_BUF": 4700, "t_SU;DAT": 250, "period": 10000},
    "fast":     {"t_LOW": 1300, "t_HIGH": 600, "t_HD;STA": 600, "t_SU;STA": 600,
                 "t_SU;STO": 600, "t_BUF": 1300, "t_SU;DAT": 100, "period": 2500},
}


class I2cTiming:
    def __init__(self, clock_ns=25.0):
        self.clock_ns = clock_ns
        self.min = {k: None for k in LIMITS["fast"]}
        self.count = {k: 0 for k in LIMITS["fast"]}
        self.prev = None
        self.t = 0
        self.busy = False
        self.scl_fall = self.scl_rise = self.sda_change = self.stop = self.start = None

    def _note(self, name, clocks):
        ns = clocks * self.clock_ns
        if self.min[name] is None or ns < self.min[name]:
            self.min[name] = ns
        self.count[name] += 1

    def step(self, scl, sda):
        """Line levels in this clock (1 = high)."""
        t = self.t
        self.t += 1
        if self.prev is None:
            self.prev = (scl, sda)
            return
        pscl, psda = self.prev
        self.prev = (scl, sda)
        if pscl and scl and psda and not sda:                  # START / repeated START
            if self.busy and self.scl_rise is not None:
                self._note("t_SU;STA", t - self.scl_rise)
            elif self.stop is not None:
                self._note("t_BUF", t - self.stop)
            self.busy, self.start = True, t
        elif pscl and scl and not psda and sda:                # STOP
            if self.scl_rise is not None:
                self._note("t_SU;STO", t - self.scl_rise)
            self.busy, self.stop = False, t
        elif psda != sda and not scl:                          # data change, SCL low
            self.sda_change = t
        if pscl and not scl:                                   # SCL falls
            if self.start is not None:
                self._note("t_HD;STA", t - self.start)
                self.start = None
            if self.busy and self.scl_rise is not None:
                self._note("t_HIGH", t - self.scl_rise)
            self.scl_fall = t
        elif not pscl and scl:                                 # SCL rises
            if self.scl_fall is not None:
                self._note("t_LOW", t - self.scl_fall)
            if self.sda_change is not None and self.scl_fall is not None \
                    and self.sda_change > self.scl_fall:
                self._note("t_SU;DAT", t - self.sda_change)
            if self.busy and self.scl_rise is not None:
                self._note("period", t - self.scl_rise)
            self.scl_rise = t

    def violations(self, mode):
        """List of 'name: measured < limit' for every interval below the minimum of the
        mode ('standard' or 'fast'). Intervals that never occurred are not listed."""
        out = []
        for name, limit in LIMITS[mode].items():
            got = self.min[name]
            if got is not None and got < limit:
                out.append(f"{name}: {got:g} ns < {limit} ns")
        return out

    def report(self, mode):
        """One line per interval: shortest measured value, limit and margin."""
        lines = []
        for name, limit in LIMITS[mode].items():
            got = self.min[name]
            if got is None:
                lines.append(f"{name:9s} not seen")
            else:
                lines.append(f"{name:9s} {got:8g} ns  (min {limit} ns, margin {got - limit:+g} ns,"
                             f" {self.count[name]} times)")
        return "\n".join(lines)
