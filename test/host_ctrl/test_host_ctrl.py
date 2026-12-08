"""
host_ctrl birim testleri (byte seviyesi).

spi_slave yerine test, rx_byte/rx_valid/frame_active'i dogrudan surer.
core yerine test, imem/tx_push/tx_clear_ovf/rx_pop/rx_clear_ovf pulse'larini bir
monitor ile toplar ve tx_*/rx_* durum girislerini kendisi verir. RX FIFO icin
kucuk bir Python modeli (rx_fifo_model) var.
Butun girisler clk'nin dusen kenarinda degistirilir.
"""

from collections import deque

import cocotb
from cocotb.clock import Clock
from cocotb.triggers import FallingEdge, RisingEdge, ReadOnly

NSM = 4


# ------------------------------------------------------------------
# Yardimcilar
# ------------------------------------------------------------------
async def monitor(dut, log):
    """Her yukselen kenarda core'a giden pulse'lari kaydet."""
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
    """CS low -> byte'lar -> CS high.
    Her byte'in rx_valid cycle'inda tx_byte'i okur ve liste olarak dondurur.
    (spi_slave o degeri bir SONRAKI byte'ta MISO'dan gonderir.)
    between(i): i. byte'tan sonra cagrilir (girisleri degistirmek icin).
    cs_lag: frame_active son byte'a gore ne zaman duser.
      None: son byte'tan 3 cycle sonra (normal, eski davranis)
      0:    son byte'in rx_valid cycle'inda (host CS'i cok erken kaldirdi)
      1:    son byte'tan 1 cycle sonra"""
    dut.frame_active.value = 1
    await FallingEdge(dut.clk)
    await FallingEdge(dut.clk)
    sampled = []
    for i, b in enumerate(data):
        last = (i == len(data) - 1)
        dut.rx_byte.value = b
        dut.rx_valid.value = 1
        if last and cs_lag == 0:
            dut.frame_active.value = 0     # rx_valid ile ayni cycle
        await ReadOnly()
        sampled.append(int(dut.tx_byte.value))
        await FallingEdge(dut.clk)
        dut.rx_valid.value = 0
        if last and cs_lag == 1:
            dut.frame_active.value = 0     # bir sonraki cycle
        if between:
            between(i)
        for _ in range(3):                 # gercek SPI'da byte'lar arasi ~48 cycle var
            await FallingEdge(dut.clk)
    dut.frame_active.value = 0
    for _ in range(3):
        await FallingEdge(dut.clk)
    return sampled


async def reg_write(dut, addr, val, extra=()):
    await frame(dut, [0x02, addr, *val.to_bytes(4, "big"), *extra])


async def reg_read(dut, addr, between=None):
    s = await frame(dut, [0x03, addr, 0, 0, 0, 0], between)
    # s[1] adres byte'inda hazirlanan b3, s[2..4] dummy'lerde b2 b1 b0
    return int.from_bytes(bytes(s[1:5]), "big")


async def rx_read(dut, sm, n):
    """RX_READ: komut + 4n dummy byte. Veri komut byte'inda baslar:
    s[0..3] = 1. word (b3..b0), s[4..7] = 2. word ...
    (s[4n], son dummy'de bakilan ama hic gonderilmeyen word'un b3'u: kullanilmaz.)"""
    s = await frame(dut, [0x30 | sm] + [0] * (4 * n))
    return [int.from_bytes(bytes(s[4 * i:4 * i + 4]), "big") for i in range(n)]


async def rx_fifo_model(dut, sm, q, junk=0xBAD0BAD0):
    """SM 'sm'nin RX FIFO'su (FWFT). q: deque, test icinden de bakilabilir.
    Bosken cikista cop (junk) var: gercek FIFO'da da bos mem okunur (X)."""
    others = ((1 << NSM) - 1) & ~(1 << sm)          # diger FIFO'lar bos
    while True:
        dut.rx_rdata.value = (q[0] if q else junk) << (32 * sm)
        dut.rx_empty.value = others | ((0 if q else 1) << sm)
        await RisingEdge(dut.clk)
        await ReadOnly()
        if (int(dut.rx_pop.value) >> sm) & 1:
            assert q, "Bos FIFO'dan pop!"
            q.popleft()
        await FallingEdge(dut.clk)


def cfg(dut, name, n):
    return (int(getattr(dut, name).value) >> (32 * n)) & 0xFFFFFFFF


# ------------------------------------------------------------------
# Testler
# ------------------------------------------------------------------
@cocotb.test()
async def test_imem_write(dut):
    """Adres otomatik artar, tek kalan byte yazilmaz, adres 63'ten 0'a sarar."""
    log = await setup(dut)
    await frame(dut, [0x01, 0x05, 0x70, 0x01, 0x40, 0x40, 0x76])
    assert log["imem"] == [(5, 0x7001), (6, 0x4040)], log["imem"]

    log["imem"].clear()
    await frame(dut, [0x01, 0x3F, 0x12, 0x34, 0x56, 0x78])
    assert log["imem"] == [(63, 0x1234), (0, 0x5678)], log["imem"]


@cocotb.test()
async def test_reg_write_read(dut):
    """Config ve CTRL yazilir, REG_READ ile geri okunur."""
    await setup(dut)
    await reg_write(dut, 0x10, 0x00411A00)        # SM0_CLKDIV = 65 + 26/256
    await reg_write(dut, 0x17, 0xDEADBEEF)        # SM3_PINCTRL
    await reg_write(dut, 0x00, 0x0000000A)        # CTRL: SM1 ve SM3

    assert cfg(dut, "cfg_clkdiv", 0) == 0x00411A00
    assert cfg(dut, "cfg_pinctrl", 3) == 0xDEADBEEF
    assert int(dut.sm_en.value) == 0xA

    assert await reg_read(dut, 0x10) == 0x00411A00
    assert await reg_read(dut, 0x17) == 0xDEADBEEF
    assert await reg_read(dut, 0x00) == 0x0000000A
    assert await reg_read(dut, 0x12) == 0          # SM1_CLKDIV hic yazilmadi


@cocotb.test()
async def test_atomic_write(dut):
    """Yarim kalan yazma register'i degistirmez; fazla byte'lar yok sayilir."""
    await setup(dut)
    await frame(dut, [0x02, 0x12, 0xAA, 0xBB, 0xCC])        # 3 byte'ta CS kalkti
    assert cfg(dut, "cfg_clkdiv", 1) == 0

    await reg_write(dut, 0x12, 0x11223344, extra=(0x55, 0x66))
    assert cfg(dut, "cfg_clkdiv", 1) == 0x11223344


@cocotb.test()
async def test_status_snapshot(dut):
    """STATUS, adres byte'inin geldigi andaki degeri verir; sonraki degisimler gorunmez."""
    await setup(dut)
    dut.tx_full.value = 0b0011
    dut.tx_empty.value = 0b1100
    dut.tx_overflow.value = 0b0001

    def change(i):
        if i == 1:                                  # adres byte'indan hemen sonra
            dut.tx_full.value = 0b1111
            dut.tx_empty.value = 0b0000
            dut.tx_overflow.value = 0b1111

    assert await reg_read(dut, 0x01, between=change) == 0x1C3
    assert await reg_read(dut, 0x01) == 0xF0F          # yeni okuma yeni degeri gorur


@cocotb.test()
async def test_status_w1c(dut):
    """STATUS'a yazinca [11:8]'de 1 olan SM'lerin overflow'u temizlenir."""
    log = await setup(dut)
    await reg_write(dut, 0x01, 0x00000500)
    assert log["clr"] == [0b0101], log["clr"]


@cocotb.test()
async def test_tx_bytes_align(dut):
    """shiftdir=0 (LSB once): byte [7:0]'a; shiftdir=1 (MSB once): byte [31:24]'e."""
    log = await setup(dut)
    await frame(dut, [0x11, 0x41, 0x42])                    # SM1, shiftdir=0
    assert log["push"] == [(0b0010, 0x41), (0b0010, 0x42)], log["push"]

    log["push"].clear()
    await reg_write(dut, 0x15, 0x00010000)                  # SM2_PINCTRL: shiftdir=1
    await frame(dut, [0x12, 0x9A])
    assert log["push"] == [(0b0100, 0x9A000000)], log["push"]


@cocotb.test()
async def test_tx_words(dut):
    """4 byte = 1 word (MSB once); eksik kalan son word gonderilmez."""
    log = await setup(dut)
    await frame(dut, [0x23, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11])
    assert log["push"] == [(0b1000, 0x01020304), (0b1000, 0x05060708)], log["push"]


@cocotb.test()
async def test_invalid_ignored(dut):
    """Gecersiz komutlar ve adresler hicbir seyi degistirmez."""
    log = await setup(dut)
    for cmd in (0x00, 0x04, 0x14, 0x2F, 0xFF):              # 0x14: SM4 yok
        await frame(dut, [cmd, 0x01, 0x10, 0x12, 0x34, 0x56, 0x78])
    await reg_write(dut, 0x30, 0xFFFFFFFF)                  # tanimsiz register
    await reg_write(dut, 0x18, 0xFFFFFFFF)                  # SM4_CLKDIV yok

    assert log == {"imem": [], "push": [], "clr": [], "pop": [], "rclr": []}, log
    assert int(dut.cfg_clkdiv.value) == 0
    assert int(dut.cfg_pinctrl.value) == 0
    assert int(dut.sm_en.value) == 0
    assert await reg_read(dut, 0x30) == 0


# ------------------------------------------------------------------
# ISA v1: RX tarafi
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
    """STATUS'a yazma: [11:8] TX, [23:20] RX overflow'larini ayri ayri temizler."""
    log = await setup(dut)
    await reg_write(dut, 0x01, 0x00A00300)
    assert log["clr"] == [0b0011], log["clr"]
    assert log["rclr"] == [0b1010], log["rclr"]

    log["clr"].clear()
    log["rclr"].clear()
    await reg_write(dut, 0x01, 0x00100000)            # sadece RX SM0
    assert log["clr"] == [], log["clr"]
    assert log["rclr"] == [0b0001], log["rclr"]


@cocotb.test()
async def test_rx_read_words(dut):
    """SM2'de 3 word: RX_READ hepsini MSB once dondurur, tam 3 pop."""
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
    """Commit point: tam N word okununca N+1. word'e sadece bakilir, pop edilmez.
    Bir sonraki RX_READ onu kayipsiz alir."""
    log = await setup(dut)
    words = [0x01010101, 0x02020202, 0x03030303]
    q = deque(words)
    cocotb.start_soon(rx_fifo_model(dut, 0, q))

    assert await rx_read(dut, 0, 2) == words[:2]
    assert len(log["pop"]) == 2, log["pop"]
    assert list(q) == words[2:], "3. word kaybolmamaliydi"

    assert await rx_read(dut, 0, 1) == words[2:]
    assert len(log["pop"]) == 3, log["pop"]
    assert not q


@cocotb.test()
async def test_rx_read_overread(dut):
    """1 word varken 2 okunursa: ikincisi 0 (cop degil), sadece 1 pop."""
    log = await setup(dut)
    q = deque([0xCAFEF00D])
    cocotb.start_soon(rx_fifo_model(dut, 1, q))

    got = await rx_read(dut, 1, 2)
    assert got == [0xCAFEF00D, 0], [hex(w) for w in got]
    assert log["pop"] == [0b0010], log["pop"]


@cocotb.test()
async def test_rx_read_invalid_sm(dut):
    """0x34..0x3F (SM4+ yok): frame yok sayilir, MISO 0, pop yok."""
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
    """EXECCTRL (0x18+n): yaz/oku, rezerve bitler 0, CLKDIV/PINCTRL ile aliasing yok."""
    await setup(dut)
    # Once butun CLKDIV/PINCTRL'lere bilinen degerler
    for a in range(0x10, 0x18):
        await reg_write(dut, a, 0xC0DE0000 | a)

    # Her SM'e farkli bir deger: wrap_en=1, wrap_top=10+n, wrap_bottom=n
    vals = [(1 << 12) | ((10 + n) << 6) | n for n in range(NSM)]
    for n in range(NSM):
        await reg_write(dut, 0x18 + n, vals[n])
    for n in range(NSM):
        assert cfg(dut, "cfg_execctrl", n) == vals[n]
        assert await reg_read(dut, 0x18 + n) == vals[n]

    # Mask: sadece [21:0] saklanir
    await reg_write(dut, 0x18, 0xFFFFFFFF)
    assert cfg(dut, "cfg_execctrl", 0) == 0x003FFFFF
    assert await reg_read(dut, 0x18) == 0x003FFFFF

    # 0x1C..0x1F: tanimsiz, yazma etkisiz, okuma 0
    for a in (0x1C, 0x1F):
        await reg_write(dut, a, 0xFFFFFFFF)
        assert await reg_read(dut, a) == 0
    assert [cfg(dut, "cfg_execctrl", n) for n in range(NSM)] == [0x3FFFFF] + vals[1:]

    # CLKDIV/PINCTRL hic degismedi
    for a in range(0x10, 0x18):
        assert await reg_read(dut, a) == 0xC0DE0000 | a, hex(a)


# ------------------------------------------------------------------
# SPI CS-hold: CS son byte ile ayni anda kalkarsa
# ------------------------------------------------------------------
@cocotb.test()
async def test_cs_rise_on_last_byte(dut):
    """Host CS'i son SCK'dan cok kisa sure sonra kaldirirsa spi_slave, son byte'in
    rx_valid'ini ve frame_active=0'i AYNI cycle'da verebilir (cs_lag=0).
    Son byte yine islenmeli: REG_WRITE commit, IMEM yazma, TX push, RX pop.
    cs_lag=1 karsilastirma icin. Her komuttan sonra normal bir REG_WRITE,
    state'in S_CMD'ye dondugunu kontrol eder.
    Hatalar toplanir, en sonda hepsi birden raporlanir."""
    log = await setup(dut)
    q = deque()
    cocotb.start_soon(rx_fifo_model(dut, 0, q))
    errors = []
    probe = [0x50000000]                        # her kontrol frame'inde farkli deger

    def check(ok, msg):
        if not ok:
            errors.append(msg)

    async def next_frame_ok(tag):
        """Normal bir frame calisiyor mu? (SM3_CLKDIV = 0x16)"""
        probe[0] += 1
        await reg_write(dut, 0x16, probe[0])
        check(cfg(dut, "cfg_clkdiv", 3) == probe[0],
              f"{tag}: sonraki normal frame calismadi")

    for lag in (0, 1):
        # REG_WRITE: 4. data byte'inda commit (SM1_CLKDIV = 0x12)
        tag = f"REG_WRITE cs_lag={lag}"
        val = 0xA0BBCCD0 | lag
        await frame(dut, [0x02, 0x12, *val.to_bytes(4, "big")], cs_lag=lag)
        got = cfg(dut, "cfg_clkdiv", 1)
        check(got == val, f"{tag}: CLKDIV1 = {got:#010x}, beklenen {val:#010x}")
        await next_frame_ok(tag)

        # IMEM_WRITE: lo byte'inda yazma
        tag = f"IMEM_WRITE cs_lag={lag}"
        log["imem"].clear()
        await frame(dut, [0x01, 0x07, 0x12, 0x30 | lag], cs_lag=lag)
        check(log["imem"] == [(7, 0x1230 | lag)], f"{tag}: imem log = {log['imem']}")
        await next_frame_ok(tag)

        # TX_BYTES: her byte bir push (SM1, shiftdir=0)
        tag = f"TX_BYTES cs_lag={lag}"
        log["push"].clear()
        await frame(dut, [0x11, 0x40 | lag], cs_lag=lag)
        check(log["push"] == [(0b0010, 0x40 | lag)], f"{tag}: push log = {log['push']}")
        await next_frame_ok(tag)

        # TX_WORDS: 4. byte'ta push (SM2)
        tag = f"TX_WORDS cs_lag={lag}"
        log["push"].clear()
        await frame(dut, [0x22, 0x01, 0x02, 0x03, 0x04 | lag], cs_lag=lag)
        check(log["push"] == [(0b0100, 0x01020304 | lag)], f"{tag}: push log = {log['push']}")
        await next_frame_ok(tag)

        # RX_READ: pop frame'in son byte'inda DEGIL, b0 teslim edilince (4. byte). Bug'dan
        # etkilenmez; fix sonrasi bozulmadigini kontrol eder (tam 1 pop, SM0)
        tag = f"RX_READ cs_lag={lag}"
        word = 0xCAFE0000 | lag
        q.append(word)
        log["pop"].clear()
        s = await frame(dut, [0x30, 0, 0, 0, 0], cs_lag=lag)
        got = int.from_bytes(bytes(s[0:4]), "big")
        check(got == word, f"{tag}: okunan {got:#010x}, beklenen {word:#010x}")
        check(log["pop"] == [0b0001], f"{tag}: pop log = {log['pop']}")
        check(not q, f"{tag}: word FIFO'da kaldi (pop olmadi)")
        q.clear()
        await next_frame_ok(tag)

    assert not errors, "\n" + "\n".join(errors)


# ------------------------------------------------------------------
# Frame basinda MISO (Antigravity #3)
# ------------------------------------------------------------------
@cocotb.test()
async def test_miso_zero_at_frame_start(dut):
    """spi_slave, frame basinda (cs_fall) tx_byte'i MISO shifter'ina yukler. O anda
    rx_byte hala onceki frame'in son byte'idir. Onceki frame 0x30 (RX_READ) ile bitse ve
    SM0'in RX FIFO'su dolu olsa bile komut byte'i sirasinda MISO 0 olmali: FIFO verisi
    sizmaz, pop olmaz. Sonraki normal RX_READ word'u eksiksiz alir."""
    log = await setup(dut)
    word = 0xA5112233
    q = deque([word])
    cocotb.start_soon(rx_fifo_model(dut, 0, q))

    await frame(dut, [0x30])                  # sadece komut: rx_byte = 0x30 kalir, pop yok
    assert int(dut.rx_byte.value) == 0x30

    dut.frame_active.value = 1                # yeni frame basliyor, henuz rx_valid yok
    await ReadOnly()
    got = int(dut.tx_byte.value)
    assert got == 0, f"frame basinda tx_byte = {got:#04x} (FIFO verisi MISO'ya sizdi)"
    await FallingEdge(dut.clk)
    dut.frame_active.value = 0
    for _ in range(3):
        await FallingEdge(dut.clk)

    assert log["pop"] == [], log["pop"]
    assert await rx_read(dut, 0, 1) == [word]
    assert log["pop"] == [0b0001], log["pop"]
