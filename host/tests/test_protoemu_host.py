# SPDX-License-Identifier: Apache-2.0
"""
host/protoemu_host.py unit tests (CPython, pytest): python -m pytest host/tests

FakeChip instead of a transport: imitates the host interface in docs/info.md (commands,
registers, 4-word FIFOs, STATUS) at frame level and records every frame.
Frames are compared one to one with the example table in docs/info.md (read from the file).
"""

import pathlib
import random
import re
import sys
import types

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "host"))
sys.path.insert(0, str(ROOT / "tools"))
sys.path.insert(0, str(ROOT / "test" / "common"))

import asm                                                    # noqa: E402
import iss                                                    # noqa: E402
import protoemu_host as pe                                    # noqa: E402
from protoemu import pack_pinctrl_v1                          # noqa: E402

CLK = 40_000_000


def module(name):
    """tools/programs/<name>.haay -> asm.py -f module output, as if imported."""
    prog = asm.assemble_file(ROOT / "tools" / "programs" / f"{name}.haay")
    mod = types.ModuleType(name)
    exec(prog.to_module(name), mod.__dict__)
    return mod, prog


class FakeChip:
    """Host interface, at frame level. step(): called after every frame (the SMs)."""

    def __init__(self, step=None):
        self.imem = [0] * pe.IMEM_WORDS
        self.regs = {}
        self.tx = [[] for _ in range(pe.NSM)]
        self.rx = [[] for _ in range(pe.NSM)]
        self.txovf = [0] * pe.NSM
        self.rxovf = [0] * pe.NSM
        self.frames = []
        self.step = step

    def status(self):
        st = 0
        for n in range(pe.NSM):
            st |= (len(self.tx[n]) == 4) << n
            st |= (len(self.tx[n]) == 0) << (4 + n)
            st |= self.txovf[n] << (8 + n)
            st |= (len(self.rx[n]) == 0) << (12 + n)
            st |= (len(self.rx[n]) == 4) << (16 + n)
            st |= self.rxovf[n] << (20 + n)
        return st

    def push_tx(self, n, w):
        if len(self.tx[n]) == 4:
            self.txovf[n] = 1
        else:
            self.tx[n].append(w)

    def push_rx(self, n, w):
        if len(self.rx[n]) == 4:
            self.rxovf[n] = 1
        else:
            self.rx[n].append(w)

    def xfer(self, data):
        self.frames.append(bytes(data))
        miso = bytearray(len(data))
        cmd = data[0]
        if cmd == 0x01:
            for i in range(2, len(data) - 1, 2):
                self.imem[data[1] + (i - 2) // 2] = (data[i] << 8) | data[i + 1]
        elif cmd == 0x02:
            value = int.from_bytes(data[2:6], "big")
            if data[1] == pe.REG_STATUS:                     # 1-written overflow bits clear
                for n in range(pe.NSM):
                    if (value >> (8 + n)) & 1:
                        self.txovf[n] = 0
                    if (value >> (20 + n)) & 1:
                        self.rxovf[n] = 0
            else:
                self.regs[data[1]] = value
        elif cmd == 0x03:
            value = self.status() if data[1] == pe.REG_STATUS else self.regs.get(data[1], 0)
            miso[2:6] = value.to_bytes(4, "big")
        elif cmd & 0xF0 == 0x10:
            for b in data[1:]:
                self.push_tx(cmd & 3, b)
        elif cmd & 0xF0 == 0x20:
            for i in range(1, len(data), 4):
                self.push_tx(cmd & 3, int.from_bytes(data[i:i + 4], "big"))
        elif cmd & 0xF0 == 0x30:
            for i in range((len(data) - 1) // 4):
                w = self.rx[cmd & 3].pop(0) if self.rx[cmd & 3] else 0
                miso[1 + 4 * i:5 + 4 * i] = w.to_bytes(4, "big")
        if self.step:
            self.step(self)
        return bytes(miso)


def info_md_frames():
    """The frames in the 'Example: UART transmitter' table of docs/info.md: {step: bytes}."""
    text = (ROOT / "docs" / "info.md").read_text()
    rows = re.findall(r"^\| ([A-Za-z]\w*)\s*\| `([0-9A-F ]+)` \|", text, re.M)
    return {step: bytes.fromhex(hexs) for step, hexs in rows}


# ----------------------------------------------------------------------
# Frames: one to one with docs/info.md
# ----------------------------------------------------------------------
def test_uart_example_frames_match_info_md():
    """Writing the UART example of info.md with the library gives the same frames."""
    doc = info_md_frames()
    assert set(doc) == {"Program", "CLKDIV", "PINCTRL", "Enable", "Send"}
    uart_tx, _ = module("uart_tx")
    chip = FakeChip()
    emu = pe.ProtoEmu(chip)
    emu.load(uart_tx)
    emu.configure(0, pe.clkdiv_for(CLK, 8 * 115200),
                  pe.pinctrl(out_base=0, out_count=1, set_base=0, set_count=1,
                             start_addr=uart_tx.LABELS["entry"]))
    emu.start(0)
    emu.send(0, b"Hi")
    writes = [f for f in chip.frames if f[0] != pe.CMD_REG_READ]
    assert writes[0] == doc["Program"]
    assert writes[1] == doc["CLKDIV"]
    assert writes[2] == doc["PINCTRL"]
    assert writes[3] == bytes.fromhex("02 18 00 00 00 00")      # EXECCTRL 0 (no wrap)
    assert writes[4] == doc["Enable"]
    assert writes[5] == doc["Send"]
    assert len(writes) == 6
    assert chip.imem[:len(uart_tx.WORDS)] == uart_tx.WORDS


def test_check_link_frame_and_value():
    """info.md: STATUS read is 03 01 00 00 00 00, after reset 00 00 F0 F0."""
    chip = FakeChip()
    pe.ProtoEmu(chip).check_link()
    assert chip.frames == [bytes.fromhex("03 01 00 00 00 00")]
    chip.tx[2].append(5)
    with pytest.raises(pe.ProtoEmuError, match="0x0000F0B0"):
        pe.ProtoEmu(chip).check_link()


def test_frame_formats():
    chip = FakeChip()
    emu = pe.ProtoEmu(chip)
    emu.imem_write(5, [0x1234, 0xABCD])
    emu.reg_write(pe.REG_PINCTRL(3), 0x89ABCDEF)
    emu.tx_words(2, [0x01020304, 0xA0B0C0D0])
    emu.tx_bytes(1, b"\x7f")
    emu.rx_read(3, 2)
    assert chip.frames == [bytes.fromhex("01 05 12 34 AB CD"),
                           bytes.fromhex("02 17 89 AB CD EF"),
                           bytes.fromhex("22 01 02 03 04 A0 B0 C0 D0"),
                           bytes.fromhex("11 7F"),
                           bytes.fromhex("33") + bytes(8)]


def test_reg_read_takes_the_last_four_bytes():
    chip = FakeChip()
    chip.regs[pe.REG_CLKDIV(1)] = 0x00281A00
    assert pe.ProtoEmu(chip).reg_read(pe.REG_CLKDIV(1)) == 0x00281A00


def test_rx_read_words_msb_first_and_zero_when_empty():
    chip = FakeChip()
    chip.rx[0] += [0xDEADBEEF]
    assert pe.ProtoEmu(chip).rx_read(0, 2) == [0xDEADBEEF, 0]


def test_short_transport_reply_is_an_error():
    class Short:
        def xfer(self, data):
            return bytes(len(data) - 1)
    with pytest.raises(pe.ProtoEmuError, match="transport"):
        pe.ProtoEmu(Short()).status()


# ----------------------------------------------------------------------
# Register values
# ----------------------------------------------------------------------
def test_register_addresses():
    assert [pe.REG_CLKDIV(n) for n in range(4)] == [0x10, 0x12, 0x14, 0x16]
    assert [pe.REG_PINCTRL(n) for n in range(4)] == [0x11, 0x13, 0x15, 0x17]
    assert [pe.REG_EXECCTRL(n) for n in range(4)] == [0x18, 0x19, 0x1A, 0x1B]


@pytest.mark.parametrize("tick,expect", [
    (8 * 115200, (43, 103)),        # info.md: 43 + 103/256
    (16 * 115200, (21, 180)),       # uart_rx: 21 + 180/256
    (1_000_000, (40, 0)),           # 1-Wire: 1 us
    (20_000, (2000, 0)),            # CEC: 50 us
    (CLK, (1, 0)),
])
def test_clkdiv_for(tick, expect):
    assert pe.clkdiv_for(CLK, tick) == pe.clkdiv(*expect)


def test_clkdiv_for_rounds_to_nearest():
    for tick in random.Random(1).sample(range(700, CLK), 200):
        word = pe.clkdiv_for(CLK, tick)
        period = (word >> 16) + ((word >> 8) & 0xFF) / 256
        assert abs(period - CLK / tick) <= 1 / 512 + 1e-9


def test_clkdiv_for_up_never_faster():
    """up=True: the tick period is never shorter than requested, at most 1/256 clock longer."""
    for tick in random.Random(3).sample(range(700, CLK), 200):
        word = pe.clkdiv_for(CLK, tick, up=True)
        period = (word >> 16) + ((word >> 8) & 0xFF) / 256
        assert 0 <= period - CLK / tick < 1 / 256 + 1e-9
    assert pe.clkdiv_for(CLK, 1_000_000, up=True) == pe.clkdiv(40)   # same for exact division


def test_clkdiv_limits():
    with pytest.raises(ValueError):
        pe.clkdiv_for(CLK, 2 * CLK)
    with pytest.raises(ValueError):
        pe.clkdiv_for(CLK, 600)                  # > 65535 clocks
    with pytest.raises(ValueError):
        pe.clkdiv(0)
    with pytest.raises(ValueError):
        pe.clkdiv(1, 256)


def test_pinctrl_matches_test_encoder():
    """The same word as the independent encoder (test/common/protoemu.py, used by the tests)."""
    rng = random.Random(2)
    for _ in range(300):
        f = dict(out_base=rng.randrange(16), out_count=rng.randrange(17),
                 set_base=rng.randrange(16), set_count=rng.randrange(8),
                 start_addr=rng.randrange(64), in_base=rng.randrange(16),
                 jmp_pin=rng.randrange(16), in_shiftdir=rng.randrange(2))
        sd = rng.randrange(2)
        assert pe.pinctrl(out_shiftdir=sd, **f) == pack_pinctrl_v1(shiftdir=sd, **f)


@pytest.mark.parametrize("field,value", [("out_count", 17), ("set_count", 8),
                                          ("start_addr", 64), ("jmp_pin", 16), ("in_base", -1)])
def test_pinctrl_range_checks(field, value):
    with pytest.raises(ValueError, match=field):
        pe.pinctrl(**{field: value})


def test_execctrl_matches_assembler():
    """Programs with and without side-set: same as asm.Program.execctrl_for."""
    for name, base in [("spi_master_v2", 9), ("i2c_master_v2", 13), ("uart_rx_wrap", 0)]:
        mod, prog = module(name)
        sb = base if prog.side_set else 0
        for rel in (False, True):
            assert pe.execctrl(mod, sb, rel) == prog.execctrl_for(sb, rel)


def test_execctrl_side_base_without_side_set():
    mod, _ = module("uart_rx_wrap")
    with pytest.raises(ValueError, match="side_set"):
        pe.execctrl(mod, side_base=3)


# ----------------------------------------------------------------------
# Setup
# ----------------------------------------------------------------------
def test_load_at_module_base():
    mod = types.SimpleNamespace(BASE=20, WORDS=[0x7001, 0x0014])
    chip = FakeChip()
    assert pe.ProtoEmu(chip).load(mod) == 20
    assert chip.imem[20:22] == [0x7001, 0x0014]


def test_imem_write_must_fit():
    with pytest.raises(ValueError, match="do not fit"):
        pe.ProtoEmu(FakeChip()).imem_write(60, [0] * 5)


def test_configure_refuses_running_sm():
    chip = FakeChip()
    chip.regs[pe.REG_CTRL] = 0b0100
    emu = pe.ProtoEmu(chip)
    emu.configure(1, pe.clkdiv(4), 0)                  # SM 1 disabled: allowed
    with pytest.raises(pe.ProtoEmuError, match="SM 2 is running"):
        emu.configure(2, pe.clkdiv(4), 0)


def test_start_stop_keep_other_sms():
    chip = FakeChip()
    emu = pe.ProtoEmu(chip)
    emu.start(0, 2)
    assert chip.regs[pe.REG_CTRL] == 0b0101
    emu.start(3)
    assert chip.regs[pe.REG_CTRL] == 0b1101
    emu.stop(0, 3)
    assert chip.regs[pe.REG_CTRL] == 0b0100
    # two SMs start with a single REG_WRITE (same clock)
    assert sum(f[:2] == bytes((2, 0)) for f in chip.frames) == 3


def test_clear_overflow_writes_one_to_clear():
    chip = FakeChip()
    chip.txovf[1] = chip.rxovf[1] = chip.rxovf[2] = 1
    pe.ProtoEmu(chip).clear_overflow(1)
    assert chip.txovf == [0, 0, 0, 0] and chip.rxovf == [0, 0, 1, 0]


# ----------------------------------------------------------------------
# flush_tx: the SMs are the ISS
# ----------------------------------------------------------------------
class IssChip(FakeChip):
    """FakeChip with four SMs of tools/iss.py behind the registers, the instruction memory and the
    TX FIFOs. After every frame CLOCKS clocks pass. The input pins are all 1."""

    CLOCKS = 50

    def __init__(self):
        super().__init__()
        self.sms = [iss.Sm() for _ in range(pe.NSM)]
        self.pads = [set() for _ in range(pe.NSM)]          # (driven, level) seen, per SM

    def clock(self, n=1):
        for _ in range(n):
            for i, sm in enumerate(self.sms):
                st = sm.step(0xFFFF)
                self.tx[i] = [None] * st.tx_level
                self.pads[i].add((st.pad_oe, st.pad_out & st.pad_oe))

    def push_tx(self, n, w):
        self.sms[n].tx_push(w)
        self.clock()

    def xfer(self, data):
        miso = super().xfer(data)
        for n, sm in enumerate(self.sms):
            if data[0] == 0x01:
                sm.imem_write(0, self.imem)
            elif data[0] == 0x02:
                sm.enable((self.regs.get(pe.REG_CTRL, 0) >> n) & 1)
                for reg, write in ((pe.REG_CLKDIV, sm.set_clkdiv), (pe.REG_PINCTRL, sm.set_pinctrl),
                                   (pe.REG_EXECCTRL, sm.set_execctrl)):
                    if data[1] == reg(n):
                        write(self.regs[reg(n)])
        self.clock(self.CLOCKS)
        return miso


def test_flush_tx_word_matches_assembler():
    for addr in (0, 17, 63):
        prog = asm.assemble(".wrap_target\n pull block\n.wrap\n", base=addr)
        assert prog.words == [pe.INSTR_PULL_BLOCK]
        assert prog.execctrl_for(0, False) == addr | (addr << 6) | pe.EXECCTRL_WRAP_EN


UART_PINS = dict(out_base=0, out_count=1, set_base=0, set_count=1)
SPI_PINS = dict(out_base=1, out_count=1, set_base=8, set_count=2, out_shiftdir=1, in_base=10,
                in_shiftdir=1)
I2C_PINS = dict(out_base=8, out_count=1, set_base=9, set_count=1, out_shiftdir=1, in_base=8,
                in_shiftdir=1)
UART_WORDS = [0x55, 0x00, 0xAA, 0x0F]
SPI_WORDS = [1 << 31, 0xA5 << 24, 0x3C << 24, (0x81 << 24) | (1 << 23)]      # init, three bytes
I2C_WORDS = [0b1001 << 28, 0xFF << 22, 0x55 << 22, 0b1110 << 28]           # START, bytes, STOP


@pytest.mark.parametrize("clocks", [0, 7, 40, 111, 230])
@pytest.mark.parametrize("name, pins, words, side, release", [
    ("uart_tx_wrap", UART_PINS, UART_WORDS, 0, False),
    ("spi_master_v2", SPI_PINS, SPI_WORDS, 8, False),
    ("i2c_master_fast", I2C_PINS, I2C_WORDS, 0, True),
])
def test_flush_tx(name, pins, words, side, release, clocks):
    """A program is stopped at different moments with words left in the FIFO. After flush_tx() the
    FIFO is empty and the registers are as before. During the flush the pads do not change:
    held at their level, or not driven at all with release_on_disable."""
    chip = IssChip()
    emu = pe.ProtoEmu(chip, max_polls=20)
    mod, _ = module(name)
    emu.load(mod)
    regs = (pe.clkdiv(4), pe.pinctrl(start_addr=mod.LABELS.get("entry", mod.BASE), **pins),
            pe.execctrl(mod, side_base=side, release_on_disable=release))
    emu.configure(1, *regs)
    emu.start(1)
    emu.tx_words(1, words)
    chip.clock(clocks)
    emu.stop(1)
    if not chip.tx[1]:
        emu.tx_words(1, words)
    assert chip.tx[1]

    chip.pads[1].clear()
    emu.flush_tx(1, 63)
    assert chip.tx[1] == []
    assert len(chip.pads[1]) == 1, chip.pads[1]
    if release:
        assert chip.pads[1] == {(0, 0)}
    assert tuple(emu.reg_read(r(1)) for r in (pe.REG_CLKDIV, pe.REG_PINCTRL,
                                              pe.REG_EXECCTRL)) == regs
    assert emu.reg_read(pe.REG_CTRL) == 0


def test_flush_tx_leaves_the_other_sms_alone():
    """SM 0 sends UART bytes; SM 2, same program, is flushed. SM 0's program, registers and
    FIFO are not touched and it keeps running."""
    chip = IssChip()
    emu = pe.ProtoEmu(chip)
    mod, _ = module("uart_tx_wrap")
    emu.load(mod)
    pinctrl = pe.pinctrl(start_addr=mod.LABELS["entry"], **UART_PINS)
    for sm in (0, 2):
        emu.configure(sm, pe.clkdiv(100), pinctrl, pe.execctrl(mod))
    emu.start(0)
    emu.send(0, b"abcd")
    emu.send(2, b"wxyz")
    level = len(chip.tx[0])
    emu.flush_tx(2, 63)
    assert chip.tx[2] == [] and 0 < level and len(chip.tx[0]) in (level, level - 1)
    assert emu.reg_read(pe.REG_CTRL) == 0b0001
    assert chip.imem[:len(mod.WORDS)] == list(mod.WORDS)


def test_flush_tx_empty_fifo_writes_nothing():
    chip = IssChip()
    pe.ProtoEmu(chip).flush_tx(0, 63)
    assert all(f[0] == pe.CMD_REG_READ for f in chip.frames)


def test_flush_tx_refuses_running_sm():
    chip = FakeChip()
    emu = pe.ProtoEmu(chip)
    emu.start(3)
    with pytest.raises(pe.ProtoEmuError, match="SM 3 is running"):
        emu.flush_tx(3, 63)


def test_flush_tx_gives_up_and_restores():
    """A chip whose SMs never take a word: an error, with the SM stopped and its registers back."""
    chip = FakeChip()
    emu = pe.ProtoEmu(chip, max_polls=10)
    regs = (pe.clkdiv(9), pe.pinctrl(**UART_PINS), 0)
    emu.configure(0, *regs)
    emu.tx_bytes(0, b"x")
    with pytest.raises(pe.ProtoEmuError, match="not empty"):
        emu.flush_tx(0, 5)
    assert chip.regs[pe.REG_CTRL] == 0
    assert tuple(chip.regs[r(0)] for r in (pe.REG_CLKDIV, pe.REG_PINCTRL, pe.REG_EXECCTRL)) == regs


# ----------------------------------------------------------------------
# Flow control
# ----------------------------------------------------------------------
def consumer(sm, every):
    """SM: takes one word from the TX FIFO every 'every' frames."""
    taken, count = [], [0]

    def step(chip):
        count[0] += 1
        if count[0] % every == 0 and chip.tx[sm]:
            taken.append(chip.tx[sm].pop(0))
    return step, taken


@pytest.mark.parametrize("every", [1, 3, 7])
def test_send_never_overflows(every):
    step, taken = consumer(2, every)
    chip = FakeChip(step)
    data = bytes(range(37))
    pe.ProtoEmu(chip).send(2, data)
    while chip.tx[2]:
        step(chip)
    assert bytes(taken) == data
    assert chip.txovf == [0, 0, 0, 0]
    sends = [f for f in chip.frames if f[0] == 0x12]
    assert max(len(f) - 1 for f in sends) == 4          # 4 bytes at once into an empty FIFO


def test_send_words():
    step, taken = consumer(0, 2)
    chip = FakeChip(step)
    words = [0xFFFFFFFF, 0x12345678, 0, 0x80000001, 0xCAFEBABE]
    pe.ProtoEmu(chip).send(0, words, words=True)
    while chip.tx[0]:
        step(chip)
    assert taken == words


def test_send_gives_up_when_sm_stalls():
    chip = FakeChip()
    with pytest.raises(pe.ProtoEmuError, match="TX FIFO full"):
        pe.ProtoEmu(chip, max_polls=50).send(0, bytes(9))


def producer(sm, words, every):
    left, count = list(words), [0]

    def step(chip):
        count[0] += 1
        if count[0] % every == 0 and left:
            chip.push_rx(sm, left.pop(0))
    return step


@pytest.mark.parametrize("every", [2, 3, 5])
def test_receive_in_order(every):
    """The SM produces one word every 'every' frames. The host spends at least two frames per
    word (STATUS + RX_READ); an SM producing a word every frame cannot be caught up with (even
    reading 4 at a time once the FIFO is full): that rate is in test_receive_reports_lost_words."""
    words = [random.Random(every).getrandbits(32) for _ in range(23)]
    chip = FakeChip(producer(1, words, every))
    assert pe.ProtoEmu(chip).receive(1, len(words)) == words


def test_receive_reads_four_from_full_fifo():
    chip = FakeChip()
    chip.rx[3] += [1, 2, 3, 4]
    assert pe.ProtoEmu(chip).receive(3, 4) == [1, 2, 3, 4]
    assert chip.frames[-1] == bytes((0x33,)) + bytes(16)


def test_receive_reports_lost_words():
    chip = FakeChip(producer(0, list(range(10)), 1))
    chip.rxovf[0] = 1
    with pytest.raises(pe.ProtoEmuError, match="RX overflow"):
        pe.ProtoEmu(chip).receive(0, 10)


def test_receive_times_out():
    with pytest.raises(pe.ProtoEmuError, match="0 of 2"):
        pe.ProtoEmu(FakeChip(), max_polls=20).receive(0, 2)


# ----------------------------------------------------------------------
# transfer: 'push block' programs (SPI, I2C)
# ----------------------------------------------------------------------
def blocking_sm(sm, every, silent=0):
    """Like an SPI/I2C program: every 'every' frames, if the RX FIFO is not full, takes one word
    from TX and pushes a response (word ^ 0xFFFF). Stalls while RX is full (push block). The
    first 'silent' words produce no response (like the init word in SPI)."""
    count, seen = [0], [0]

    def step(chip):
        count[0] += 1
        if count[0] % every or not chip.tx[sm] or len(chip.rx[sm]) == 4:
            return
        w = chip.tx[sm].pop(0)
        seen[0] += 1
        if seen[0] > silent:
            chip.push_rx(sm, w ^ 0xFFFF)
    return step


def test_send_then_receive_deadlocks_on_blocking_sm():
    """Why transfer exists: after 4 responses the SM stalls, send() cannot go on as TX is full."""
    chip = FakeChip(blocking_sm(1, 1))
    with pytest.raises(pe.ProtoEmuError, match="TX FIFO full"):
        pe.ProtoEmu(chip, max_polls=200).send(1, list(range(12)), words=True)


@pytest.mark.parametrize("every", [1, 2, 5])
def test_transfer_blocking_sm(every):
    words = [random.Random(every).getrandbits(32) for _ in range(37)]
    chip = FakeChip(blocking_sm(1, every))
    got = pe.ProtoEmu(chip).transfer(1, words, len(words))
    assert got == [w ^ 0xFFFF for w in words]
    assert chip.txovf == [0] * 4 and chip.rxovf == [0] * 4


def test_transfer_silent_first_word():
    """Like SPI: the init word produces no response; n_rx = len(data) - 1."""
    chip = FakeChip(blocking_sm(0, 2, silent=1))
    got = pe.ProtoEmu(chip).transfer(0, [0x80000000] + list(range(10)), 10)
    assert got == [w ^ 0xFFFF for w in range(10)]


def test_transfer_bytes():
    chip = FakeChip(blocking_sm(2, 3))
    assert pe.ProtoEmu(chip).transfer(2, b"\x01\x02\x03\x04\x05", 5, words=False) == \
        [0xFFFE, 0xFFFD, 0xFFFC, 0xFFFB, 0xFFFA]
    assert all(f[0] in (0x03, 0x12, 0x32) for f in chip.frames)


def test_transfer_reports_lost_words():
    chip = FakeChip(blocking_sm(0, 1))
    chip.rxovf[0] = 1
    with pytest.raises(pe.ProtoEmuError, match="RX overflow"):
        pe.ProtoEmu(chip).transfer(0, [1, 2], 2)


def test_transfer_times_out_when_sm_never_answers():
    with pytest.raises(pe.ProtoEmuError, match="transfer stalled, 4 of 6 items sent, 0 of 6"):
        pe.ProtoEmu(FakeChip(), max_polls=30).transfer(0, list(range(6)), 6)
