# SPDX-License-Identifier: Apache-2.0
"""
jtag.py - JTAG target modeli (IEEE 1149.1 TAP) ve host tarafi yardimcilari.

ISS testleri (tools/tests/test_jtag.py) bu dosyayi kullanir; RTL core ve system testleri
de ayni modeli kullanacak. Model zamanla ilerler: her ornekte TCK, TMS ve TDI'nin
seviyesini alir, TDO'nun seviyesini dondurur.

    tap = JtagTap(idcode=0x1BEEF0DD, ir_len=4)
    tdo = tap.step(t_ns, tck, tms, tdi)
    tap.errors                      # zamanlama ve protokol ihlalleri
    tap.state                       # TAP durumu ("RTI", "SHIFT_DR", ...)

    chain = JtagChain([tap0, tap1])  # TDI -> tap0 -> tap1 -> TDO

TAP (IEEE 1149.1-2013, bolum 6):
  - 16 durum; TMS her yukselen kenarda okunur. TMS = 1 ile 5 clock her durumdan
    Test-Logic-Reset'e goturur.
  - Shift-IR / Shift-DR'da TDI yukselen kenarda kaydirilir (LSB once), TDO dusen kenarda
    degisir: shift durumunda yazicinin LSB'si, digerlerinde TDO kullanilmaz (model 1
    birakir, gercek cipte yuksek empedans).
  - Capture-IR, IR'nin iki LSB'sine 01 yukler (standardin sarti); Update-IR yeni
    instruction'i gecerli yapar. Test-Logic-Reset'te instruction IDCODE.
Instruction'lar (ir_len bitlik): IDCODE = 1, USER = 2 (yazilip okunan user_len bitlik
register), BYPASS = hepsi 1 (1 bit, Capture-DR'da 0). Taninmayan kodlar BYPASS gibi
davranir (standart boyle ister).

Zamanlama denetimi (ns): TMS ve TDI yukselen kenardan en az t_setup once ve en az t_hold
sonra sabit olmali; TCK yuksek ve dusuk sureleri en az t_high / t_low. TDO, dusen
kenardan t_v sonra degisir (cikis gecikmesi; testler bunu buyutup host'un toleransini
olcer).
"""

IDCODE, USER = 0b0001, 0b0010

# (durum, TMS) -> sonraki durum
NEXT = {
    "TLR": ("RTI", "TLR"),
    "RTI": ("RTI", "SEL_DR"),
    "SEL_DR": ("CAP_DR", "SEL_IR"),
    "CAP_DR": ("SHIFT_DR", "EXIT1_DR"),
    "SHIFT_DR": ("SHIFT_DR", "EXIT1_DR"),
    "EXIT1_DR": ("PAUSE_DR", "UPD_DR"),
    "PAUSE_DR": ("PAUSE_DR", "EXIT2_DR"),
    "EXIT2_DR": ("SHIFT_DR", "UPD_DR"),
    "UPD_DR": ("RTI", "SEL_DR"),
    "SEL_IR": ("CAP_IR", "TLR"),
    "CAP_IR": ("SHIFT_IR", "EXIT1_IR"),
    "SHIFT_IR": ("SHIFT_IR", "EXIT1_IR"),
    "EXIT1_IR": ("PAUSE_IR", "UPD_IR"),
    "PAUSE_IR": ("PAUSE_IR", "EXIT2_IR"),
    "EXIT2_IR": ("SHIFT_IR", "UPD_IR"),
    "UPD_IR": ("RTI", "SEL_DR"),
}


class JtagTap:
    def __init__(self, idcode, ir_len=4, user_len=8, t_v=10.0, t_setup=10.0, t_hold=10.0,
                 t_high=20.0, t_low=20.0):
        if idcode & 1 != 1:
            raise ValueError("IDCODE bit 0 must be 1 (IEEE 1149.1, 12.1.1)")
        self.idcode, self.ir_len, self.user_len = idcode, ir_len, user_len
        self.t_v, self.t_setup, self.t_hold = t_v, t_setup, t_hold
        self.t_high, self.t_low = t_high, t_low
        self.state = "TLR"
        self.ir = IDCODE                    # gecerli instruction
        self.user = 0                       # USER register'inin guncel degeri
        self.updates = []                   # (instruction, deger) her Update-DR'da
        self.errors = []
        self.tdo = 1
        self._shift = 0                     # shift register (IR ya da DR)
        self._shift_len = 0
        self._tck = 0
        self._tms = self._tdi = None
        self._last_change = 0.0             # TMS/TDI'nin son degistigi zaman
        self._last_rise = self._last_fall = None
        self._tdo_next = None               # (zaman, deger): dusen kenardan t_v sonra

    # ------------------------------------------------------------------
    def bypass(self):
        return (1 << self.ir_len) - 1

    def dr_len(self, ir=None):
        ir = self.ir if ir is None else ir
        return {IDCODE: 32, USER: self.user_len}.get(ir, 1)

    def step(self, t, tck, tms, tdi):
        if (tms, tdi) != (self._tms, self._tdi):
            if self._tms is not None and self._last_rise is not None \
                    and t - self._last_rise < self.t_hold:
                self._error(t, f"TMS/TDI changed {t - self._last_rise:g} ns after the "
                               f"rising edge (hold {self.t_hold:g} ns)")
            self._tms, self._tdi = tms, tdi
            self._last_change = t
        if tck != self._tck:
            if tck == 1:
                self._rise(t)
            else:
                self._fall(t)
            self._tck = tck
        if self._tdo_next is not None and t >= self._tdo_next[0]:
            self.tdo = self._tdo_next[1]
            self._tdo_next = None
        return self.tdo

    # ------------------------------------------------------------------
    def _rise(self, t):
        if self._last_fall is not None and t - self._last_fall < self.t_low:
            self._error(t, f"TCK low {t - self._last_fall:g} ns < {self.t_low:g} ns")
        if t - self._last_change < self.t_setup:
            self._error(t, f"TMS/TDI changed {t - self._last_change:g} ns before the "
                           f"rising edge (setup {self.t_setup:g} ns)")
        self._last_rise = t
        tms, tdi = self._tms or 0, self._tdi or 0
        st = self.state
        if st in ("SHIFT_IR", "SHIFT_DR"):
            self._shift = (self._shift >> 1) | (tdi << (self._shift_len - 1))
        elif st == "CAP_IR":
            self._shift, self._shift_len = 0b01, self.ir_len
        elif st == "CAP_DR":
            self._shift_len = self.dr_len()
            self._shift = {IDCODE: self.idcode, USER: self.user}.get(self.ir, 0)
        nxt = NEXT[st][tms]
        self.state = nxt
        # Update'in etkisi duruma girilen kenarda (standartta Update durumundaki dusen
        # kenar; TDO'dan gozlenebilir bir fark yok)
        if nxt == "UPD_IR":
            self.ir = self._shift & self.bypass()
        elif nxt == "UPD_DR":
            if self.ir == USER:
                self.user = self._shift & ((1 << self.user_len) - 1)
            self.updates.append((self.ir, self._shift))
        elif nxt == "TLR":
            self.ir = IDCODE

    def _fall(self, t):
        if self._last_rise is not None and t - self._last_rise < self.t_high:
            self._error(t, f"TCK high {t - self._last_rise:g} ns < {self.t_high:g} ns")
        self._last_fall = t
        out = self._shift & 1 if self.state in ("SHIFT_IR", "SHIFT_DR") else 1
        self._tdo_next = (t + self.t_v, out)

    def _error(self, t, text):
        self.errors.append((t, text))


class JtagChain:
    """TAP'ler seri: TDI -> taps[0] -> taps[1] -> ... -> TDO. Her TAP bir onceki TAP'in
    TDO'sunu (bu ornekten onceki degeri) TDI olarak gorur."""

    def __init__(self, taps):
        self.taps = list(taps)

    @property
    def errors(self):
        return [e for tap in self.taps for e in tap.errors]

    def step(self, t, tck, tms, tdi):
        prev = [tap.tdo for tap in self.taps]
        d = tdi
        for i, tap in enumerate(self.taps):
            tap.step(t, tck, tms, d)
            d = prev[i]
        return self.taps[-1].tdo


# ======================================================================
# Host tarafi: TMS/TDI dizisi kurma, host word'lerine paketleme, TDO'yu cozme
# ======================================================================
class JtagSeq:
    """TCK cycle'lari listesi: (tms, tdi). Durum takibi icin TAP'in nerede oldugunu bilir
    (Test-Logic-Reset'ten baslar). shift_ir / shift_dr okunacak TDO bitlerinin cycle
    indekslerini dondurur."""

    def __init__(self):
        self.cycles = []
        self.state = "TLR"

    def _clock(self, tms, tdi=0):
        self.cycles.append((tms, tdi))
        self.state = NEXT[self.state][tms]

    def reset(self):
        """5 x TMS = 1: her durumdan Test-Logic-Reset; sonra Run-Test/Idle."""
        for _ in range(5):
            self._clock(1)
        self._clock(0)
        return self

    def idle(self, n=1):
        assert self.state == "RTI"
        for _ in range(n):
            self._clock(0)
        return self

    def _shift(self, path, value, n):
        assert self.state == "RTI", self.state
        for tms in path:
            self._clock(tms)
        first = len(self.cycles)
        for i in range(n):
            self._clock(1 if i == n - 1 else 0, (value >> i) & 1)  # son bit: Exit1
        self._clock(1)                                             # Update
        self._clock(0)                                             # Run-Test/Idle
        return list(range(first, first + n))

    def shift_ir(self, value, n):
        return self._shift((1, 1, 0, 0), value, n)                 # Sel-DR, Sel-IR, Cap, Shift

    def shift_dr(self, value, n):
        return self._shift((1, 0, 0), value, n)                    # Sel-DR, Cap, Shift


def pack_words(cycles, pad_tms=0):
    """16 cycle'lik host word'leri; eksik kalan son word pad_tms ile doldurulur."""
    cycles = list(cycles)
    while len(cycles) % 16:
        cycles.append((pad_tms, 0))
    words = []
    for k in range(0, len(cycles), 16):
        w = 0
        for i, (tms, tdi) in enumerate(cycles[k:k + 16]):
            w |= (tdi | (tms << 1)) << (2 * i)
        words.append(w)
    return words


def tdo_bits(rx_words):
    """RX word'leri -> her cycle'in TDO biti (cycle i: word i // 16, bit 16 + i % 16)."""
    return [(w >> (16 + i)) & 1 for w in rx_words for i in range(16)]


def bits_value(tdo, idx):
    """Cycle indekslerindeki TDO bitlerinden deger (LSB once)."""
    return sum(tdo[c] << i for i, c in enumerate(idx))
