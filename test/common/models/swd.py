# SPDX-License-Identifier: Apache-2.0
"""
swd.py - SWD target modeli (Arm Debug Interface, SW-DP) ve host tarafi yardimcilari.

Model zamanla ilerler: her ornekte SWCLK'yi ve host'un SWDIO'ya surdugu degeri (surmuyorsa
None) alir, target'in surdugu degeri (ya da None) dondurur.

    target = SwdTarget(dpidr=0x2BA01477)
    drive = target.step(t_ns, swclk, host)
    target.errors                      # zamanlama ve protokol ihlalleri

Protokol (bitler LSB once, iki taraf da yukselen kenara gore):
  - Line reset: en az 50 cycle SWDIO = 1, sonra en az 1 cycle 0. Reset'ten sonra ilk
    islem DPIDR okumasi olmali. require_switch=True ise target once JTAG modundadir:
    line reset, 16 bit 0xE79E, line reset gorene kadar cevap vermez.
  - Request: start(1), APnDP, RnW, A[2], A[3], parity, stop(0), park(1).
  - Turnaround 1 cycle, ACK 3 bit (OK = 001, WAIT = 010, FAULT = 100).
  - Okuma: 32 bit veri + parity (target), turnaround. Yazma: turnaround, 32 bit veri +
    parity (host). WAIT / FAULT'ta veri fazi yok.
  - AP okumalari gecikmeli (posted): donen deger bir onceki AP okumasinindir, sonuncusu
    DP RDBUFF'tan okunur.

Zamanlama (ns): host surdugunde SWDIO yukselen kenardan t_setup once ve t_hold sonra sabit
olmali; SWCLK yuksek ve dusuk sureleri en az t_high / t_low. Target SWDIO'yu yukselen
kenardan t_v sonra degistirir.
"""

ACK_OK, ACK_WAIT, ACK_FAULT = 0b001, 0b010, 0b100
SWITCH = 0xE79E                 # JTAG -> SWD secme dizisi (LSB once)
DP_IDCODE, DP_ABORT, DP_CTRL_STAT, DP_SELECT, DP_RDBUFF = 0x0, 0x0, 0x4, 0x8, 0xC


def parity(v):
    return bin(v).count("1") & 1


class SwdTarget:
    def __init__(self, dpidr=0x2BA01477, require_switch=False, t_v=10.0, t_setup=10.0,
                 t_hold=10.0, t_high=20.0, t_low=20.0, waits=0):
        self.dpidr = dpidr
        self.t_v, self.t_setup, self.t_hold = t_v, t_setup, t_hold
        self.t_high, self.t_low = t_high, t_low
        self.waits = waits              # ilk bu kadar AP erisimine WAIT
        self.fault = False              # AP erisimlerine FAULT; ABORT yazmak temizler
        self.ap = {}                    # AP register'lari: adres (0, 4, 8, 12) -> deger
        self.ctrl_stat = self.select = self.rdbuff = 0
        self.log = []                   # ("R"/"W", "DP"/"AP", adres, deger ya da None, ack)
        self.errors = []
        self.switched = not require_switch
        self.drive = None
        self._drive_next = None         # (zaman, deger)
        self._clk = 0
        self._host = None
        self._last_change = 0.0
        self._last_rise = self._last_fall = None
        self._ones = 0
        self._history = 0               # son 16 host biti
        self._state = "lockout"         # line reset gelene kadar
        self._bits = []
        self._queue = []                # her yukselen kenarda bir adim
        self._need_dpidr = False

    # ------------------------------------------------------------------
    def step(self, t, swclk, host):
        if host is not None and self.drive is not None:
            self._error(t, "host and target drive SWDIO at the same time")
        if host != self._host:
            if self._host is not None and host is not None and self._last_rise is not None \
                    and t - self._last_rise < self.t_hold:
                self._error(t, f"SWDIO changed {t - self._last_rise:g} ns after the rising "
                               f"edge (hold {self.t_hold:g} ns)")
            self._host = host
            self._last_change = t
        if swclk != self._clk:
            if swclk:
                self._rise(t)
            else:
                if self._last_rise is not None and t - self._last_rise < self.t_high:
                    self._error(t, f"SWCLK high {t - self._last_rise:g} ns")
                self._last_fall = t
            self._clk = swclk
        if self._drive_next is not None and t >= self._drive_next[0]:
            self.drive = self._drive_next[1]
            self._drive_next = None
        return self.drive

    # ------------------------------------------------------------------
    def _set(self, t, value):
        self._drive_next = (t + self.t_v, value)

    def _rise(self, t):
        if self._last_fall is not None and t - self._last_fall < self.t_low:
            self._error(t, f"SWCLK low {t - self._last_fall:g} ns")
        self._last_rise = t
        if self._host is not None and t - self._last_change < self.t_setup:
            self._error(t, f"SWDIO changed {t - self._last_change:g} ns before the rising "
                           f"edge (setup {self.t_setup:g} ns)")
        bit = 1 if self._host is None else self._host
        if self._host is not None:
            self._history = (self._history >> 1) | (bit << 15)
        # line reset: her durumdan
        self._ones = self._ones + 1 if self._host == 1 else 0
        if self._ones >= 50:
            self._state, self._queue = "reset", []
            self._set(t, None)
            return
        if not self.switched:
            if self._history == SWITCH:
                self.switched, self._state = True, "lockout"
            return
        if self._queue:
            self._queue.pop(0)(t, bit)
            return
        if self._state == "reset":
            if bit == 0:
                self._state, self._need_dpidr = "idle", True
        elif self._state == "idle":
            if self._host == 1:                     # start biti
                self._state, self._bits = "request", [1]
        elif self._state == "request":
            self._bits.append(bit)
            if len(self._bits) == 8:
                self._request(t)

    def _request(self, t):
        _, apndp, rnw, a2, a3, par, stop, park = self._bits
        if stop != 0 or park != 1 or par != (apndp ^ rnw ^ a2 ^ a3):
            if 0 in self._bits:                     # hepsi 1 ise line reset basliyor
                self._error(t, f"bad request {self._bits}")
            self._state = "lockout"
            return
        addr = (a2 << 2) | (a3 << 3)
        if self._need_dpidr:
            if not (rnw and not apndp and addr == DP_IDCODE):
                self._error(t, "first transaction after line reset is not a DPIDR read")
            self._need_dpidr = False
        ack = ACK_OK
        if apndp and self.fault:
            ack = ACK_FAULT
        elif apndp and self.waits:
            self.waits -= 1
            ack = ACK_WAIT
        self._state = "data"
        port = "AP" if apndp else "DP"
        q = [lambda t, b, v=(ack >> i) & 1: self._set(t, v) for i in range(3)]
        if ack != ACK_OK:
            self.log.append(("R" if rnw else "W", port, addr, None, ack))
            q += [self._release, self._done]        # ikinci: turnaround
        elif rnw:
            value = self._read(apndp, addr)
            self.log.append(("R", port, addr, value, ack))
            bits = [(value >> i) & 1 for i in range(32)] + [parity(value)]
            q += [lambda t, b, v=v: self._set(t, v) for v in bits]
            q += [self._release, self._done]        # ikinci: turnaround
        else:
            data = []
            q += [self._release, self._skip]        # turnaround
            q += [lambda t, b: data.append(b)] * 32
            q.append(lambda t, b: self._write(t, apndp, addr, data, b))
        self._queue = q

    def _release(self, t, bit):
        self._set(t, None)

    def _skip(self, t, bit):
        pass

    def _done(self, t, bit):
        self._state = "idle"

    def _read(self, apndp, addr):
        if apndp:
            value, self.rdbuff = self.rdbuff, self.ap.get(addr, 0)
            return value
        return {DP_IDCODE: self.dpidr, DP_CTRL_STAT: self.ctrl_stat,
                DP_RDBUFF: self.rdbuff}.get(addr, 0)

    def _write(self, t, apndp, addr, data, par):
        value = sum(b << i for i, b in enumerate(data))
        self._state = "idle"
        if par != parity(value):
            self._error(t, f"write parity wrong for 0x{value:08X}")
            return
        if apndp:
            self.ap[addr] = value
        elif addr == DP_ABORT:
            self.fault = False
        elif addr == DP_CTRL_STAT:
            self.ctrl_stat = value
        elif addr == DP_SELECT:
            self.select = value
        self.log.append(("W", "AP" if apndp else "DP", addr, value, ACK_OK))

    def _error(self, t, text):
        self.errors.append((t, text))


# ======================================================================
# Host tarafi: swd.haay komut word'leri ve cevaplarin cozulmesi
# ======================================================================
def drive(value, n):
    """n cycle boyunca value'nun bitlerini sur (n <= 26)."""
    assert 1 <= n <= 26 and value >> n == 0, (value, n)
    return 1 | ((n - 1) << 1) | (value << 6)


def release(n):
    """n cycle boyunca SWDIO birakilir ve okunur (n <= 32)."""
    assert 1 <= n <= 32, n
    return (n - 1) << 1


def sample(word, n):
    """RX word'u -> n cycle'lik ornek degeri (ilk cycle en dusuk bitte)."""
    return word >> (32 - n)


def request(apndp, rnw, addr):
    a2, a3 = (addr >> 2) & 1, (addr >> 3) & 1
    bits = [1, apndp, rnw, a2, a3, apndp ^ rnw ^ a2 ^ a3, 0, 1]
    return sum(b << i for i, b in enumerate(bits))


def header(apndp, rnw, addr):
    """Request, turnaround, ACK: 3 word; ACK ucuncunun cevabinda (sample(w, 3))."""
    return [drive(request(apndp, rnw, addr), 8), release(1), release(3)]


def read_data():
    """OK'ten sonra okuma: 32 bit veri, parity, turnaround. 3 word."""
    return [release(32), release(1), release(1)]


def write_data(value):
    """OK'ten sonra yazma: turnaround, 32 bit veri + parity, 8 bos cycle. 4 word."""
    return [release(1), drive(value & 0xFFFF, 16),
            drive((value >> 16) | (parity(value) << 16), 17), drive(0, 8)]


def line_reset():
    """56 cycle 1, 8 cycle 0. 4 word."""
    return [drive(0x3FFFFFF, 26), drive(0x3FFFFFF, 26), drive(0xF, 4), drive(0, 8)]


def switch_to_swd():
    """Line reset, JTAG -> SWD secme dizisi, line reset. 9 word."""
    return line_reset() + [drive(SWITCH, 16)] + line_reset()
