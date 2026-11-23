# SPDX-License-Identifier: Apache-2.0
"""fifo.v unit testleri."""

import random
from collections import deque

import cocotb
from cocotb.clock import Clock
from cocotb.triggers import ClockCycles, FallingEdge

DEPTH = 4


async def setup(dut):
    cocotb.start_soon(Clock(dut.clk, 10, unit="ns").start())
    dut.push.value = 0
    dut.push_data.value = 0
    dut.pop.value = 0
    dut.clear_overflow.value = 0
    dut.rst_n.value = 0
    await ClockCycles(dut.clk, 3)
    dut.rst_n.value = 1
    await FallingEdge(dut.clk)


async def step(dut, push=0, data=0, pop=0, clear=0):
    """Bir clock cycle. Girisler dusen kenarda surulur, yukselen kenarda
    uygulanir; fonksiyon bir sonraki dusen kenarda doner (cikislar oturmus olur)."""
    dut.push.value = push
    dut.push_data.value = data
    dut.pop.value = pop
    dut.clear_overflow.value = clear
    await FallingEdge(dut.clk)


def flags(dut):
    return int(dut.empty.value), int(dut.full.value), int(dut.overflow.value)


@cocotb.test()
async def test_order(dut):
    """Yazilan sirayla okunmali; FWFT: ilk word yazilir yazilmaz cikista."""
    await setup(dut)
    vals = [0x1111_1111, 0x2222_2222, 0x3333_3333]

    await step(dut, push=1, data=vals[0])
    assert int(dut.pop_data.value) == vals[0], "FWFT: ilk word hemen cikista olmali"
    for v in vals[1:]:
        await step(dut, push=1, data=v)

    for v in vals:
        assert int(dut.empty.value) == 0
        assert int(dut.pop_data.value) == v, f"{int(dut.pop_data.value):#x} geldi, {v:#x} bekleniyordu"
        await step(dut, pop=1)

    assert int(dut.empty.value) == 1


@cocotb.test()
async def test_full_empty(dut):
    """empty/full bayraklari her doluluk seviyesinde dogru olmali."""
    await setup(dut)
    assert flags(dut)[:2] == (1, 0), "Reset sonrasi bos olmali"

    for i in range(DEPTH):
        await step(dut, push=1, data=i)
        expected_full = 1 if i == DEPTH - 1 else 0
        assert flags(dut)[:2] == (0, expected_full), f"{i + 1} word sonrasi bayraklar yanlis"

    for i in range(DEPTH):
        await step(dut, pop=1)
        expected_empty = 1 if i == DEPTH - 1 else 0
        assert flags(dut)[:2] == (expected_empty, 0), f"{i + 1} pop sonrasi bayraklar yanlis"


@cocotb.test()
async def test_overflow(dut):
    """Doluyken yazilan word reddedilmeli, overflow sticky olmali."""
    await setup(dut)
    for i in range(DEPTH):
        await step(dut, push=1, data=i)
    assert flags(dut) == (0, 1, 0)

    await step(dut, push=1, data=0xDEAD)               # dolu FIFO'ya yazma
    assert int(dut.overflow.value) == 1, "Overflow bayragi kalkmadi"
    assert int(dut.full.value) == 1

    for i in range(DEPTH):                             # icerik bozulmamali
        assert int(dut.pop_data.value) == i
        await step(dut, pop=1)
    assert int(dut.empty.value) == 1, "Reddedilen word FIFO'ya girmis"

    assert int(dut.overflow.value) == 1, "Overflow sticky olmali"
    await step(dut, clear=1)
    assert int(dut.overflow.value) == 0, "clear_overflow bayragi temizlemedi"


@cocotb.test()
async def test_push_pop_same_cycle(dut):
    """Ayni cycle'da push + pop: bos, yari dolu ve dolu durumlarda."""
    await setup(dut)

    # Bosken: pop yok sayilir, push gerceklesir
    await step(dut, push=1, data=0xA, pop=1)
    assert int(dut.empty.value) == 0
    assert int(dut.pop_data.value) == 0xA

    # Yari doluyken: ikisi de gerceklesir, doluluk ayni kalir
    await step(dut, push=1, data=0xB)                  # FIFO: A, B
    await step(dut, push=1, data=0xC, pop=1)           # A cikar, C girer -> B, C
    assert int(dut.pop_data.value) == 0xB
    await step(dut, pop=1)
    assert int(dut.pop_data.value) == 0xC
    await step(dut, pop=1)
    assert int(dut.empty.value) == 1

    # Doluyken: push reddedilir (overflow), pop gerceklesir
    for i in range(DEPTH):
        await step(dut, push=1, data=i)
    await step(dut, push=1, data=0xEE, pop=1)
    assert int(dut.overflow.value) == 1
    assert int(dut.full.value) == 0, "Pop olmali, push reddedilmeli -> 3 word"


@cocotb.test()
async def test_random(dut):
    """Rastgele push/pop, Python deque golden model ile karsilastirma."""
    await setup(dut)
    model = deque()
    model_ovf = False
    hits = {"empty": 0, "full": 0, "overflow": 0, "push_pop": 0}

    for block in range(20):
        p_push = random.uniform(0.2, 0.8)              # her blokta farkli egilim
        p_pop = random.uniform(0.2, 0.8)
        for _ in range(100):
            # 1) Donanim modelle ayni durumda mi?
            empty, full, ovf = flags(dut)
            assert empty == (len(model) == 0), "empty uyusmuyor"
            assert full == (len(model) == DEPTH), "full uyusmuyor"
            assert ovf == int(model_ovf), "overflow uyusmuyor"
            if model:
                assert int(dut.pop_data.value) == model[0], "pop_data uyusmuyor"

            # 2) Rastgele girisler
            push = int(random.random() < p_push)
            pop = int(random.random() < p_pop)
            clear = int(random.random() < 0.05)
            data = random.getrandbits(32)

            # 3) Modeli guncelle (donanimla ayni kurallar)
            do_push = push and len(model) < DEPTH
            do_pop = pop and len(model) > 0
            if push and len(model) == DEPTH:
                model_ovf = True
                hits["overflow"] += 1
            elif clear:
                model_ovf = False
            if do_push and do_pop:
                hits["push_pop"] += 1
            if do_pop:
                model.popleft()
            if do_push:
                model.append(data)
            hits["empty"] += len(model) == 0
            hits["full"] += len(model) == DEPTH

            # 4) Ayni girisleri donanima uygula
            await step(dut, push=push, data=data, pop=pop, clear=clear)

    dut._log.info(f"Coverage: {hits}")
    for name, n in hits.items():
        assert n > 0, f"Rastgele test '{name}' durumuna hic ulasmadi"
