"""
host_ctrl unit tests (byte level).

Instead of spi_slave, the test drives rx_byte/rx_valid/frame_active directly.
Instead of core, the test collects the imem/tx_push/tx_clear_ovf/rx_pop/rx_clear_ovf pulses with a
monitor and supplies the tx_*/rx_* status inputs itself. There is a small Python model
(rx_fifo_model) for the RX FIFO.
All inputs change on the falling edge of clk.
"""

from collections import deque

import cocotb
from cocotb.clock import Clock
from cocotb.triggers import FallingEdge, RisingEdge, ReadOnly

NSM = 4


# ------------------------------------------------------------------
# Helpers
# ------------------------------------------------------------------
async def monitor(dut, log):
    """Record the pulses going to the core on every rising edge."""
    while True:
        await RisingEdge(dut.clk)
        await ReadOnly()
        if int(dut.imem_we.value):
            log["imem"].append((int(dut.imem_waddr.value), int(dut.imem_wdata.value)))
        push = int(dut.tx_push.value)
        if push:
            log["push"].append((push, int(dut.tx_push_data.value)))
        clr = int(dut.tx_clear_ovf.value)
        if clr:
            log["clr"].append(clr)
        pop = int(dut.rx_pop.value)
        if pop:
            log["pop"].append(pop)
        rclr = int(dut.rx_clear_ovf.value)
        if rclr:
            log["rclr"].append(rclr)


async def setup(dut):
    cocotb.start_soon(Clock(dut.clk, 16, unit="ns").start())
    dut.rst_n.value = 0
    dut.frame_active.value = 0
    dut.rx_valid.value = 0
    dut.rx_byte.value = 0
    dut.tx_full.value = 0
    dut.tx_empty.value = 0
    dut.tx_overflow.value = 0
    dut.rx_rdata.value = 0
    dut.rx_empty.value = 0
    dut.rx_full.value = 0
    dut.rx_overflow.value = 0
    for _ in range(3):
        await FallingEdge(dut.clk)
    dut.rst_n.value = 1
    await FallingEdge(dut.clk)
    log = {"imem": [], "push": [], "clr": [], "pop": [], "rclr": []}
    cocotb.start_soon(monitor(dut, log))
    return log


async def frame(dut, data, between=None, cs_lag=None):
    """CS low -> bytes -> CS high.
    Reads tx_byte in the rx_valid cycle of each byte and returns them as a list.
    (spi_slave sends that value on MISO in the NEXT byte.)
    between(i): called after the i-th byte (to change the inputs).
    cs_lag: when frame_active falls relative to the last byte.
      None: 3 cycles after the last byte (normal, old behavior)
      0:    in the rx_valid cycle of the last byte (the host released CS too early)
      1:    1 cycle after the last byte"""
    dut.frame_active.value = 1
    await FallingEdge(dut.clk)
    await FallingEdge(dut.clk)
    sampled = []
    for i, b in enumerate(data):
        last = (i == len(data) - 1)
        dut.rx_byte.value = b
        dut.rx_valid.value = 1
        if last and cs_lag == 0:
            dut.frame_active.value = 0     # same cycle as rx_valid
        await ReadOnly()
        sampled.append(int(dut.tx_byte.value))
        await FallingEdge(dut.clk)
        dut.rx_valid.value = 0
        if last and cs_lag == 1:
            dut.frame_active.value = 0     # next cycle
        if between:
            between(i)
        for _ in range(3):                 # on real SPI there are ~48 cycles between bytes
            await FallingEdge(dut.clk)
    dut.frame_active.value = 0
    for _ in range(3):
        await FallingEdge(dut.clk)
    return sampled


async def reg_write(dut, addr, val, extra=()):
    await frame(dut, [0x02, addr, *val.to_bytes(4, "big"), *extra])


async def reg_read(dut, addr, between=None):
    s = await frame(dut, [0x03, addr, 0, 0, 0, 0], between)
    # b3 prepared at the address byte s[1], b2 b1 b0 at the dummies s[2..4]
    return int.from_bytes(bytes(s[1:5]), "big")


async def rx_read(dut, sm, n):
    """RX_READ: command + 4n dummy bytes. The data starts in the command byte:
    s[0..3] = word 1 (b3..b0), s[4..7] = word 2 ...
    (s[4n] is b3 of the word looked at in the last dummy but never sent: unused.)"""
    s = await frame(dut, [0x30 | sm] + [0] * (4 * n))
    return [int.from_bytes(bytes(s[4 * i:4 * i + 4]), "big") for i in range(n)]


async def rx_fifo_model(dut, sm, q, junk=0xBAD0BAD0):
    """RX FIFO of SM 'sm' (FWFT). q: deque, can also be inspected from the test.
    Junk on the output when empty: reading an empty mem gives X on a real FIFO too."""
    others = ((1 << NSM) - 1) & ~(1 << sm)          # the other FIFOs are empty
    while True:
        dut.rx_rdata.value = (q[0] if q else junk) << (32 * sm)
        dut.rx_empty.value = others | ((0 if q else 1) << sm)
        await RisingEdge(dut.clk)
        await ReadOnly()
        if (int(dut.rx_pop.value) >> sm) & 1:
            assert q, "Pop from an empty FIFO!"
            q.popleft()
        await FallingEdge(dut.clk)


def cfg(dut, name, n):
    return (int(getattr(dut, name).value) >> (32 * n)) & 0xFFFFFFFF


# ------------------------------------------------------------------
# Tests
# ------------------------------------------------------------------
@cocotb.test()
async def test_imem_write(dut):
    """Address auto-increments, a leftover single byte is not written, address wraps 63 -> 0."""
    log = await setup(dut)
    await frame(dut, [0x01, 0x05, 0x70, 0x01, 0x40, 0x40, 0x76])
    assert log["imem"] == [(5, 0x7001), (6, 0x4040)], log["imem"]

    log["imem"].clear()
    await frame(dut, [0x01, 0x3F, 0x12, 0x34, 0x56, 0x78])
    assert log["imem"] == [(63, 0x1234), (0, 0x5678)], log["imem"]


@cocotb.test()
async def test_reg_write_read(dut):
    """Config and CTRL are written, read back with REG_READ."""
    await setup(dut)
    await reg_write(dut, 0x10, 0x00411A00)        # SM0_CLKDIV = 65 + 26/256
    await reg_write(dut, 0x17, 0xDEADBEEF)        # SM3_PINCTRL
    await reg_write(dut, 0x00, 0x0000000A)        # CTRL: SM1 and SM3

    assert cfg(dut, "cfg_clkdiv", 0) == 0x00411A00
    assert cfg(dut, "cfg_pinctrl", 3) == 0xDEADBEEF
    assert int(dut.sm_en.value) == 0xA

    assert await reg_read(dut, 0x10) == 0x00411A00
    assert await reg_read(dut, 0x17) == 0xDEADBEEF
    assert await reg_read(dut, 0x00) == 0x0000000A
    assert await reg_read(dut, 0x12) == 0          # SM1_CLKDIV was never written


@cocotb.test()
async def test_atomic_write(dut):
    """A half-finished write does not change the register; extra bytes are ignored."""
    await setup(dut)
    await frame(dut, [0x02, 0x12, 0xAA, 0xBB, 0xCC])        # CS released after 3 bytes
    assert cfg(dut, "cfg_clkdiv", 1) == 0

    await reg_write(dut, 0x12, 0x11223344, extra=(0x55, 0x66))
    assert cfg(dut, "cfg_clkdiv", 1) == 0x11223344


@cocotb.test()
async def test_status_snapshot(dut):
    """STATUS gives the value when the address byte arrives; later changes are not visible."""
    await setup(dut)
    dut.tx_full.value = 0b0011
    dut.tx_empty.value = 0b1100
    dut.tx_overflow.value = 0b0001

    def change(i):
        if i == 1:                                  # right after the address byte
            dut.tx_full.value = 0b1111
            dut.tx_empty.value = 0b0000
            dut.tx_overflow.value = 0b1111

    assert await reg_read(dut, 0x01, between=change) == 0x1C3
    assert await reg_read(dut, 0x01) == 0xF0F          # a new read sees the new value


@cocotb.test()
async def test_status_w1c(dut):
    """Writing to STATUS clears the overflow of the SMs that have 1 in [11:8]."""
    log = await setup(dut)
    await reg_write(dut, 0x01, 0x00000500)
    assert log["clr"] == [0b0101], log["clr"]


@cocotb.test()
async def test_tx_bytes_align(dut):
    """shiftdir=0 (LSB first): byte goes to [7:0]; shiftdir=1 (MSB first): byte goes to [31:24]."""
    log = await setup(dut)
    await frame(dut, [0x11, 0x41, 0x42])                    # SM1, shiftdir=0
    assert log["push"] == [(0b0010, 0x41), (0b0010, 0x42)], log["push"]

    log["push"].clear()
    await reg_write(dut, 0x15, 0x00010000)                  # SM2_PINCTRL: shiftdir=1
    await frame(dut, [0x12, 0x9A])
    assert log["push"] == [(0b0100, 0x9A000000)], log["push"]


@cocotb.test()
async def test_tx_words(dut):
    """4 bytes = 1 word (MSB first); an incomplete last word is not sent."""
    log = await setup(dut)
    await frame(dut, [0x23, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11])
    assert log["push"] == [(0b1000, 0x01020304), (0b1000, 0x05060708)], log["push"]


@cocotb.test()
async def test_invalid_ignored(dut):
    """Invalid commands and addresses change nothing."""
    log = await setup(dut)
    for cmd in (0x00, 0x04, 0x14, 0x2F, 0xFF):              # 0x14: no SM4
        await frame(dut, [cmd, 0x01, 0x10, 0x12, 0x34, 0x56, 0x78])
    await reg_write(dut, 0x30, 0xFFFFFFFF)                  # undefined register
    await reg_write(dut, 0x18, 0xFFFFFFFF)                  # no SM4_CLKDIV

    assert log == {"imem": [], "push": [], "clr": [], "pop": [], "rclr": []}, log
    assert int(dut.cfg_clkdiv.value) == 0
    assert int(dut.cfg_pinctrl.value) == 0
    assert int(dut.sm_en.value) == 0
    assert await reg_read(dut, 0x30) == 0


# ------------------------------------------------------------------
# ISA v1: RX side
# ------------------------------------------------------------------
@cocotb.test()
async def test_status_rx_bits(dut):
    """STATUS [15:12] rx_empty, [19:16] rx_full, [23:20] rx_overflow."""
    await setup(dut)
    dut.rx_empty.value = 0b1010
    dut.rx_full.value = 0b0101
    dut.rx_overflow.value = 0b0011
    await FallingEdge(dut.clk)
    assert await reg_read(dut, 0x01) == 0x35A000


@cocotb.test()
async def test_status_w1c_rx(dut):
    """Writing to STATUS: clears the [11:8] TX and [23:20] RX overflows separately."""
    log = await setup(dut)
    await reg_write(dut, 0x01, 0x00A00300)
    assert log["clr"] == [0b0011], log["clr"]
    assert log["rclr"] == [0b1010], log["rclr"]

    log["clr"].clear()
    log["rclr"].clear()
    await reg_write(dut, 0x01, 0x00100000)            # RX SM0 only
    assert log["clr"] == [], log["clr"]
    assert log["rclr"] == [0b0001], log["rclr"]


@cocotb.test()
async def test_rx_read_words(dut):
    """3 words in SM2: RX_READ returns all of them MSB first, exactly 3 pops."""
    log = await setup(dut)
    words = [0x11223344, 0xA5A50001, 0xDEADBEEF]
    q = deque(words)
    cocotb.start_soon(rx_fifo_model(dut, 2, q))

    got = await rx_read(dut, 2, 3)
    assert got == words, [hex(w) for w in got]
    assert log["pop"] == [0b0100] * 3, log["pop"]
    assert not q


@cocotb.test()
async def test_rx_read_exact_boundary(dut):
    """Commit point: when exactly N words are read, word N+1 is only looked at, not popped.
    The next RX_READ gets it without loss."""
    log = await setup(dut)
    words = [0x01010101, 0x02020202, 0x03030303]
    q = deque(words)
    cocotb.start_soon(rx_fifo_model(dut, 0, q))

    assert await rx_read(dut, 0, 2) == words[:2]
    assert len(log["pop"]) == 2, log["pop"]
    assert list(q) == words[2:], "the 3rd word must not be lost"

    assert await rx_read(dut, 0, 1) == words[2:]
    assert len(log["pop"]) == 3, log["pop"]
    assert not q


@cocotb.test()
async def test_rx_read_overread(dut):
    """With 1 word, reading 2: the second is 0 (not junk), only 1 pop."""
    log = await setup(dut)
    q = deque([0xCAFEF00D])
    cocotb.start_soon(rx_fifo_model(dut, 1, q))

    got = await rx_read(dut, 1, 2)
    assert got == [0xCAFEF00D, 0], [hex(w) for w in got]
    assert log["pop"] == [0b0010], log["pop"]


@cocotb.test()
async def test_rx_read_invalid_sm(dut):
    """0x34..0x3F (no SM4+): the frame is ignored, MISO 0, no pop."""
    log = await setup(dut)
    q = deque([0x12345678])
    cocotb.start_soon(rx_fifo_model(dut, 0, q))

    for cmd in (0x34, 0x3F):
        s = await frame(dut, [cmd, 0, 0, 0, 0])
        assert s == [0] * 5, s
    assert log["pop"] == [], log["pop"]
    assert list(q) == [0x12345678]

@cocotb.test()
async def test_execctrl_readback(dut):
    """EXECCTRL (0x18+n): write/read, reserved bits 0, no aliasing with CLKDIV/PINCTRL."""
    await setup(dut)
    # First known values into all CLKDIV/PINCTRLs
    for a in range(0x10, 0x18):
        await reg_write(dut, a, 0xC0DE0000 | a)

    # A different value for each SM: wrap_en=1, wrap_top=10+n, wrap_bottom=n
    vals = [(1 << 12) | ((10 + n) << 6) | n for n in range(NSM)]
    for n in range(NSM):
        await reg_write(dut, 0x18 + n, vals[n])
    for n in range(NSM):
        assert cfg(dut, "cfg_execctrl", n) == vals[n]
        assert await reg_read(dut, 0x18 + n) == vals[n]

    # Mask: only [21:0] is stored
    await reg_write(dut, 0x18, 0xFFFFFFFF)
    assert cfg(dut, "cfg_execctrl", 0) == 0x003FFFFF
    assert await reg_read(dut, 0x18) == 0x003FFFFF

    # 0x1C..0x1F: undefined, write has no effect, read 0
    for a in (0x1C, 0x1F):
        await reg_write(dut, a, 0xFFFFFFFF)
        assert await reg_read(dut, a) == 0
    assert [cfg(dut, "cfg_execctrl", n) for n in range(NSM)] == [0x3FFFFF] + vals[1:]

    # CLKDIV/PINCTRL did not change at all
    for a in range(0x10, 0x18):
        assert await reg_read(dut, a) == 0xC0DE0000 | a, hex(a)


# ------------------------------------------------------------------
# SPI CS-hold: if CS is released at the same time as the last byte
# ------------------------------------------------------------------
@cocotb.test()
async def test_cs_rise_on_last_byte(dut):
    """If the host releases CS very shortly after the last SCK, spi_slave can give the last
    byte's rx_valid and frame_active=0 in the SAME cycle (cs_lag=0).
    The last byte must still be processed: REG_WRITE commit, IMEM write, TX push, RX pop.
    cs_lag=1 is for comparison. After every command a normal REG_WRITE
    checks that the state returned to S_CMD.
    Errors are collected and all reported together at the end."""
    log = await setup(dut)
    q = deque()
    cocotb.start_soon(rx_fifo_model(dut, 0, q))
    errors = []
    probe = [0x50000000]                        # a different value in each check frame

    def check(ok, msg):
        if not ok:
            errors.append(msg)

    async def next_frame_ok(tag):
        """Is a normal frame working? (SM3_CLKDIV = 0x16)"""
        probe[0] += 1
        await reg_write(dut, 0x16, probe[0])
        check(cfg(dut, "cfg_clkdiv", 3) == probe[0],
              f"{tag}: the next normal frame did not work")

    for lag in (0, 1):
        # REG_WRITE: commit at the 4th data byte (SM1_CLKDIV = 0x12)
        tag = f"REG_WRITE cs_lag={lag}"
        val = 0xA0BBCCD0 | lag
        await frame(dut, [0x02, 0x12, *val.to_bytes(4, "big")], cs_lag=lag)
        got = cfg(dut, "cfg_clkdiv", 1)
        check(got == val, f"{tag}: CLKDIV1 = {got:#010x}, expected {val:#010x}")
        await next_frame_ok(tag)

        # IMEM_WRITE: write at the lo byte
        tag = f"IMEM_WRITE cs_lag={lag}"
        log["imem"].clear()
        await frame(dut, [0x01, 0x07, 0x12, 0x30 | lag], cs_lag=lag)
        check(log["imem"] == [(7, 0x1230 | lag)], f"{tag}: imem log = {log['imem']}")
        await next_frame_ok(tag)

        # TX_BYTES: each byte is a push (SM1, shiftdir=0)
        tag = f"TX_BYTES cs_lag={lag}"
        log["push"].clear()
        await frame(dut, [0x11, 0x40 | lag], cs_lag=lag)
        check(log["push"] == [(0b0010, 0x40 | lag)], f"{tag}: push log = {log['push']}")
        await next_frame_ok(tag)

        # TX_WORDS: push at the 4th byte (SM2)
        tag = f"TX_WORDS cs_lag={lag}"
        log["push"].clear()
        await frame(dut, [0x22, 0x01, 0x02, 0x03, 0x04 | lag], cs_lag=lag)
        check(log["push"] == [(0b0100, 0x01020304 | lag)], f"{tag}: push log = {log['push']}")
        await next_frame_ok(tag)

        # RX_READ: the pop is NOT at the last byte of the frame but when b0 is delivered (4th byte).
        # Not affected by the bug; checks it is not broken after the fix (exactly 1 pop, SM0)
        tag = f"RX_READ cs_lag={lag}"
        word = 0xCAFE0000 | lag
        q.append(word)
        log["pop"].clear()
        s = await frame(dut, [0x30, 0, 0, 0, 0], cs_lag=lag)
        got = int.from_bytes(bytes(s[0:4]), "big")
        check(got == word, f"{tag}: read {got:#010x}, expected {word:#010x}")
        check(log["pop"] == [0b0001], f"{tag}: pop log = {log['pop']}")
        check(not q, f"{tag}: word stayed in the FIFO (no pop)")
        q.clear()
        await next_frame_ok(tag)

    assert not errors, "\n" + "\n".join(errors)


# ------------------------------------------------------------------
# MISO at the start of the frame (Antigravity #3)
# ------------------------------------------------------------------
@cocotb.test()
async def test_miso_zero_at_frame_start(dut):
    """spi_slave loads tx_byte into the MISO shifter at the start of a frame (cs_fall). At that
    moment rx_byte is still the last byte of the previous frame. Even if that frame ended with
    0x30 (RX_READ) and the RX FIFO of SM0 is full, MISO must be 0 during the command byte: no
    FIFO data leaks, no pop. The next normal RX_READ gets the word completely."""
    log = await setup(dut)
    word = 0xA5112233
    q = deque([word])
    cocotb.start_soon(rx_fifo_model(dut, 0, q))

    await frame(dut, [0x30])                  # command only: rx_byte stays 0x30, no pop
    assert int(dut.rx_byte.value) == 0x30

    dut.frame_active.value = 1                # a new frame is starting, no rx_valid yet
    await ReadOnly()
    got = int(dut.tx_byte.value)
    assert got == 0, f"tx_byte at frame start = {got:#04x} (FIFO data leaked to MISO)"
    await FallingEdge(dut.clk)
    dut.frame_active.value = 0
    for _ in range(3):
        await FallingEdge(dut.clk)

    assert log["pop"] == [], log["pop"]
    assert await rx_read(dut, 0, 1) == [word]
    assert log["pop"] == [0b0001], log["pop"]
