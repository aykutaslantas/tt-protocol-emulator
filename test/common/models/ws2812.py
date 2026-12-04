# SPDX-License-Identifier: Apache-2.0
"""
ws2812.py - WS2812 LED zinciri modeli: tek veri hattini cozer ve zamanlamayi denetler.

Protokol (tek tel, 800 kHz):
  - Her bit bir yuksek darbe ve onu izleyen dusuk sureden olusur; deger yuksek darbenin
    genisliginden anlasilir.
  - Her LED 24 bit alir (G, R, B; MSB once), gerisini zincirde sonrakine iletir.
  - Hat RESET_NS'ten uzun dusuk kalinca LED'ler aldiklari renkleri gosterir (latch).

Nominal zamanlama ve tolerans (ns):
  0 biti: yuksek 400 +- 150, dusuk 850 +- 150
  1 biti: yuksek 800 +- 150, dusuk 450 +- 150
  reset : dusuk >= 50 000

Kullanim (framework'ten bagimsiz):
    chain = Ws2812Chain(n_leds=3)
    chain.edge(t_ns, level)      # hat her degistiginde
    chain.finish(t_ns)           # yakalama bitti
    chain.frames                 # her latch icin piksel listesi: [0xGGRRBB, ...]
    chain.leds                   # son latch'te ilk n_leds LED'in rengi
    chain.errors                 # zamanlama ihlalleri (zaman ve aciklama)
    chain.pulses                 # her bitin (yukselen kenar zamani, yuksek sure)

cocotb ile:
    cocotb.start_soon(monitor(dut.uo_out, 0, chain))
"""

from dataclasses import dataclass

BITS_PER_LED = 24


@dataclass(frozen=True)
class Window:
    lo: float
    hi: float

    def __contains__(self, t):
        return self.lo <= t <= self.hi

    def __str__(self):
        return f"{self.lo:g}..{self.hi:g} ns"


T0H = Window(250, 550)
T1H = Window(650, 950)
T0L = Window(700, 1000)
T1L = Window(300, 600)
RESET_NS = 50_000


class Ws2812Chain:
    """Bir veri hattina bagli LED zinciri. Hat baslangicta dusuk kabul edilir."""

    def __init__(self, n_leds=None, reset_ns=RESET_NS):
        self.n_leds = n_leds
        self.reset_ns = reset_ns
        self.frames = []          # her latch: o ana kadar alinan pikseller
        self.errors = []          # (t_ns, aciklama)
        self.pulses = []          # (yukselen kenar, yuksek sure), ns
        self._bits = []           # son latch'ten beri alinan bitler
        self._level = 0
        self._rise = None         # son yukselen kenarin zamani
        self._fall = None         # son dusen kenarin zamani
        self._last_bit = None     # dusuk suresi henuz denetlenmemis son bit

    # ------------------------------------------------------------------
    @property
    def leds(self):
        """Son latch'te zincirin ilk n_leds LED'inin rengi (n_leds yoksa hepsi)."""
        if not self.frames:
            return []
        frame = self.frames[-1]
        return frame[:self.n_leds] if self.n_leds is not None else list(frame)

    def edge(self, t_ns, level):
        level = 1 if level else 0
        if level == self._level:
            return
        self._level = level
        if level:
            self._rising(t_ns)
        else:
            self._falling(t_ns)

    def finish(self, t_ns):
        """Yakalama sonu: hat yeterince dusuk kaldiysa bekleyen bitler latch edilir."""
        if self._level == 0 and self._fall is not None and t_ns - self._fall >= self.reset_ns:
            self._latch(t_ns)

    # ------------------------------------------------------------------
    def _rising(self, t):
        if self._fall is not None:
            low = t - self._fall
            if low >= self.reset_ns:
                self._latch(t)
            elif self._last_bit is not None:
                window = T1L if self._last_bit else T0L
                if low not in window:
                    self._error(t, f"bit {self._last_bit}: low time {low:g} ns, "
                                   f"expected {window}")
        self._last_bit = None
        self._rise = t

    def _falling(self, t):
        self._fall = t
        if self._rise is None:            # hat yuksek basladi: ilk darbe yarim
            return
        high = t - self._rise
        self.pulses.append((self._rise, high))
        if high in T0H:
            bit = 0
        elif high in T1H:
            bit = 1
        else:
            self._error(t, f"high time {high:g} ns is neither a 0 ({T0H}) nor a 1 ({T1H})")
            bit = 1 if high > (T0H.hi + T1H.lo) / 2 else 0
        self._bits.append(bit)
        self._last_bit = bit

    def _latch(self, t):
        bits, self._bits = self._bits, []
        self._last_bit = None
        if not bits:
            return
        if len(bits) % BITS_PER_LED:
            self._error(t, f"{len(bits)} bits before reset, not a multiple of {BITS_PER_LED}")
        pixels = []
        for i in range(0, len(bits) - BITS_PER_LED + 1, BITS_PER_LED):
            value = 0
            for b in bits[i:i + BITS_PER_LED]:
                value = (value << 1) | b
            pixels.append(value)
        self.frames.append(pixels)

    def _error(self, t, text):
        self.errors.append((t, text))


# ======================================================================
# cocotb sarmalayicisi
# ======================================================================
async def monitor(signal, bit, chain):
    """signal'in bit'inci bitini izler, her degisimi chain.edge'e verir (zaman: ns).
    cocotb.start_soon(monitor(dut.uo_out, 0, chain)) ile baslatilir."""
    from cocotb.triggers import ValueChange
    from cocotb.utils import get_sim_time

    def level():
        # Bus'in baska bir biti X/Z olabilir: sadece izlenen bitin karakterine bak
        text = str(signal.value)                  # MSB once
        return 1 if text[len(text) - 1 - bit] == "1" else 0

    chain.edge(get_sim_time(unit="ns"), level())
    while True:
        await ValueChange(signal)
        chain.edge(get_sim_time(unit="ns"), level())
