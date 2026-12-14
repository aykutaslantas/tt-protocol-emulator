# SPDX-License-Identifier: Apache-2.0
"""
ps2_host.haay, ISS uzerinde (cip seviyesi gecikmelerle), PS/2 cihaz modeline karsi.

Cihaz modeli ve frame yardimcilari: test/common/models/ps2.py (RTL core ve system
testleri de ayni dosyayi kullanir; zamanlama kurallari orada). Model kurallara uymayan
her seyi errors'a yazar; testler errors == [] ister.
"""

import pathlib
import sys

import pytest

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(ROOT / "test" / "common"))

from models.ps2 import (ACK, NACK, Ps2Device as _Ps2Device, decode_frame,   # noqa: E402
                        tx_word)
from test_iss_programs import Board, RxDrain, TxFeeder, clkdiv, pinctrl   # noqa: E402

DATA, CLK = 8, 9                # uio[0], uio[1]
US = 40                         # 40 MHz: 1 us = 40 clock
NS_PER_CLOCK = 25
PINS = dict(in_base=DATA, set_base=DATA, set_count=2, out_base=DATA, out_count=1,
            out_shiftdir=1, in_shiftdir=0)


class Ps2Device(_Ps2Device):
    """Ortak model, ISS Board'una bagli: sureler clock cinsinden verilir, model ns gorur."""

    def __init__(self, send=(), half=40 * US, answer=0xFA, ack=True, start=50 * US,
                 bad_parity=(), data_delay=None):
        ns = NS_PER_CLOCK
        super().__init__(send=send, half=half * ns, answer=answer, ack=ack, start=start * ns,
                         bad_parity=bad_parity,
                         data_delay=None if data_delay is None else data_delay * ns)

    def clock(self, board):
        pc, pd = self.step(board.cycle * NS_PER_CLOCK, board.line(CLK), board.line(DATA))
        pl = board.pull_low & ~((1 << DATA) | (1 << CLK))
        board.pull_low = pl | (int(pd) << DATA) | (int(pc) << CLK)


def run(device, words=(), clk=clkdiv(40), start_label=None, until=None, limit=2_000_000):
    b = Board("ps2_host.haay", clk, dict(PINS), start_label=start_label)
    drain = RxDrain()
    b.devices += [TxFeeder(list(words)), device, drain]
    b.run_until(until(b, device, drain), limit=limit)
    return b, drain.words


# ----------------------------------------------------------------------
# cihaz -> host
# ----------------------------------------------------------------------
KEYS = [0x1C, 0xF0, 0x1C, 0x5A, 0x00, 0xFF, 0x80, 0x7F]


@pytest.mark.parametrize("div", [40, 400])                    # tick 1 us, 10 us
@pytest.mark.parametrize("data_delay_us", [None, 5])          # yari periyot ortasi, en kotu
@pytest.mark.parametrize("half_us", [30, 40, 50])            # 16.7, 12.5, 10 kHz
def test_receive_frames(half_us, data_delay_us, div):
    """Spec'in uclarinda: en hizli ve en yavas clock, DATA kenardan sadece 5 us sonra
    degisiyor. Tick 10 us'de program DATA'yi dusen kenardan en gec 10 us sonra okur, yine
    CLK dusukken (en az 30 us)."""
    dd = None if data_delay_us is None else data_delay_us * US
    dev = Ps2Device(send=KEYS, half=half_us * US, data_delay=dd)
    _, words = run(dev, clk=clkdiv(div),
                   until=lambda b, d, r: lambda: len(r.words) == len(KEYS))
    frames = [decode_frame(w) for w in words]
    assert [e for _, e in frames] == [[]] * len(KEYS)
    assert [byte for byte, _ in frames] == KEYS
    assert dev.errors == []


def test_parity_error_is_visible():
    """Cihaz yanlis parity gonderirse host word'de gorur (program kontrol etmez, host eder)."""
    dev = Ps2Device(send=[0x3C, 0x3D], bad_parity={0x3C})
    _, words = run(dev, until=lambda b, d, r: lambda: len(r.words) == 2)
    assert [decode_frame(w) for w in words] == [(0x3C, ["parity"]), (0x3D, [])]


def test_rx_overflow_is_visible():
    """Host okumazsa 4 frame'den sonrakiler duser ve RX overflow biti kalkar."""
    dev = Ps2Device(send=KEYS[:6], half=30 * US)
    b = Board("ps2_host.haay", clkdiv(40), dict(PINS))
    b.devices += [dev]
    b.run_until(lambda: len(dev.sent) == 6, limit=2_000_000)
    assert b.sm.state.rx_overflow


# ----------------------------------------------------------------------
# host -> cihaz
# ----------------------------------------------------------------------
@pytest.mark.parametrize("byte", [0xFF, 0xED, 0x00, 0xF4])   # reset, LED, 0, enable
def test_send_command_and_get_answer(byte):
    """tx'ten basla: inhibit, request to send, 10 bit, ACK; sonra rx'e gec ve cihazin
    cevabini (0xFA) al."""
    dev = Ps2Device()
    b, words = run(dev, [tx_word(byte)], start_label="tx",
                   until=lambda b, d, r: lambda: len(r.words) == 2)
    assert dev.received == [byte]
    assert dev.errors == []
    assert words[0] == ACK
    assert decode_frame(words[1]) == (0xFA, [])
    assert b.line(CLK) == 1 and b.line(DATA) == 1                # hatlar serbest


def test_send_without_ack():
    dev = Ps2Device(ack=False, answer=None)
    _, words = run(dev, [tx_word(0xED)], start_label="tx",
                   until=lambda b, d, r: lambda: len(r.words) == 1)
    assert words == [NACK]


def test_inhibit_is_at_least_100us():
    """Model inhibit suresini olcer: 100 us'den kisaysa hata yazar (128 tick = 128 us)."""
    dev = Ps2Device()
    run(dev, [tx_word(0xF4)], start_label="tx",
        until=lambda b, d, r: lambda: len(r.words) == 1)
    assert dev.errors == []


def test_send_interrupts_device_and_device_resends():
    """Cihaz bir frame gonderirken host komut gonderir: cihaz frame'i birakir, komutu alir,
    cevabini ve kesilen byte'i sonra gonderir. Host, SM'i durdurup tx'ten baslatir."""
    dev = Ps2Device(send=[0x1C], half=40 * US)
    b = Board("ps2_host.haay", clkdiv(40), dict(PINS))
    drain = RxDrain()
    b.devices += [dev, drain]
    b.run_until(lambda: dev.state == "tx" and dev.k == 4, limit=500_000)   # frame ortasi
    # host: SM'i durdur, start_addr = tx, yeniden baslat, komutu yaz
    b.sm.enable(False)
    pins = dict(PINS, start_addr=b.labels["tx"])
    b.sm.set_pinctrl(pinctrl(**pins))
    for _ in range(10):                 # ayri SPI frame'leri: SM kapaliyken pc <- start_addr
        b.step()
    b.sm.enable()
    feeder = TxFeeder([tx_word(0xED)])
    b.devices.insert(0, feeder)
    b.run_until(lambda: len(drain.words) == 3, limit=2_000_000)
    assert dev.aborted == 1
    assert dev.received == [0xED]
    assert drain.words[0] == ACK
    assert [decode_frame(w) for w in drain.words[1:]] == [(0xFA, []), (0x1C, [])] or \
        [decode_frame(w) for w in drain.words[1:]] == [(0x1C, []), (0xFA, [])]
    assert dev.errors == []


def test_program_size():
    import asm
    p = asm.assemble_file(HERE.parent / "programs" / "ps2_host.haay")
    assert len(p.words) == 23
    assert p.labels["rx"] == 0
