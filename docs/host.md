# Host library

`host/protoemu_host.py` drives the chip from the RP2350 on the demo board (MicroPython) or
from any Python host. It builds the SPI frames of the host interface
([info.md](info.md), Host interface; [isa.md](isa.md), Section 3.7) and handles flow
control through STATUS. It does not touch pins itself: every frame goes through a
transport object, so the same code runs on the board, against the simulated chip and in
unit tests.

## Transport

A transport is any object with one method:

```python
transport.xfer(data: bytes) -> bytes
```

`xfer` sends `data` in one CS_n-low period (SPI mode 0, MSB first) and returns the bytes
read on MISO, one per byte sent. The timing rules (SCK limits, CS_n high for at least two
clocks between frames) are in isa.md Section 3.7.

### Bit-banged transport

`host/protoemu_spi.py` provides `BitBangSpi`, a transport on four pin objects. A pin object
is anything with the `value()` method of MicroPython's `machine.Pin`; the caller creates
them, so the module knows no board and no GPIO numbers.

```python
from machine import Pin
from protoemu_spi import BitBangSpi

transport = BitBangSpi(cs=Pin(CS_GPIO, Pin.OUT),      # to ui_in[4]
                       sck=Pin(SCK_GPIO, Pin.OUT),    # to ui_in[5]
                       mosi=Pin(MOSI_GPIO, Pin.OUT),  # to ui_in[6]
                       miso=Pin(MISO_GPIO, Pin.IN))   # from uo_out[7]
```

MISO is read before SCK is raised, not after. The chip drives the next MISO bit 3 to 4
clocks after the rising edge (isa.md Section 3.7). A hardware SPI master samples on the
edge itself, but a software read that follows `sck.value(1)` comes later than that and
would return the next bit.

The optional `delay` callable runs after every SCK edge and CS change. MicroPython pin
calls are far slower than the limits of Section 3.7, so it is only needed by a host with
fast pin access.

## Programs

Programs come from the assembler as MicroPython modules:

```
python tools/asm.py -f module tools/programs/uart_tx.haay -o uart_tx.py
```

The module holds `BASE`, `WORDS`, `LABELS` and `EXECCTRL` (and the side-set base shift
for programs with `.side_set`). Copy it to the board next to `protoemu_host.py`.

## Example: UART transmitter

```python
import uart_tx
from protoemu_host import ProtoEmu, clkdiv_for, pinctrl

emu = ProtoEmu(transport)
emu.check_link()                          # STATUS after reset: all FIFOs empty
emu.load(uart_tx)                         # IMEM_WRITE at uart_tx.BASE
emu.configure(0, clkdiv_for(40_000_000, 8 * 115200),
              pinctrl(out_base=0, out_count=1, set_base=0, set_count=1,
                      start_addr=uart_tx.LABELS["entry"]))
emu.start(0)
emu.send(0, b"Hi")
```

These calls send exactly the frames of the UART example in info.md; the unit tests check
this against the table in that file.

## API

| Call | Frames | Notes |
|------|--------|-------|
| `imem_write(addr, words)` | `01` | Range checked against the 64-word memory |
| `reg_write(reg, value)`, `reg_read(reg)` | `02`, `03` | `REG_CTRL`, `REG_STATUS`, `REG_CLKDIV(n)`, `REG_PINCTRL(n)`, `REG_EXECCTRL(n)` |
| `tx_bytes(sm, data)`, `tx_words(sm, words)` | `1n`, `2n` | No flow control: use `send` |
| `rx_read(sm, n)` | `3n` | Words beyond the FIFO contents read as 0: use `receive` |
| `status()`, `check_link()` | `03 01` | `check_link` expects `0x0000F0F0` |
| `load(program)` | `01` | At the module's `BASE`: jump targets are absolute |
| `configure(sm, clkdiv, pinctrl, execctrl=0)` | `03 00`, `02` x 3 | Refuses a running SM (isa.md Section 9.5) |
| `start(*sms)`, `stop(*sms)` | `03 00`, `02 00` | Read-modify-write of CTRL; the SMs given start in the same clock |
| `send(sm, data, words=False)` | `03 01`, `1n`/`2n` | Four items into an empty TX FIFO, one into a FIFO that is not full; never overflows |
| `receive(sm, n)` | `03 01`, `3n` | Four words from a full RX FIFO, one from a FIFO that is not empty; RX overflow raises |
| `transfer(sm, data, n_rx, words=True)` | `03 01`, `3n`, `2n`/`1n` | Send and receive interleaved, for programs with a blocking PUSH (SPI, I2C); never overflows |
| `clear_overflow(sm)` | `02 01` | Write 1 to clear both overflow flags |
| `flush_tx(sm, addr)` | `03`, `01`, `02` | Empties the TX FIFO of a stopped SM with one instruction written to `addr` |

Programs with a blocking PUSH (`spi_master`, the I2C programs) stop while their RX FIFO is
full and then take no more words from the TX FIFO. `send` followed by `receive` therefore
locks up after four results: use `transfer`, which reads the RX FIFO first after every
STATUS read and then writes the TX FIFO, both safe for the same STATUS value (the RX FIFO
can only fill and the TX FIFO only empty in between). For SPI, `n_rx` is one less than the
number of words, because the init word has no answer.

A program that is stopped in the middle of a transfer can leave words in its TX FIFO, and the
next program would send them. `flush_tx(sm, addr)` removes them while the other SMs keep
running (isa.md Section 3.6). It needs one instruction word: a free one, or one of a program
that no SM is running and that is loaded again afterwards. The pins stay as they are while the
SM is stopped: held at their level, or released with `release_on_disable`.

Register values: `clkdiv(integer, frac)`, `clkdiv_for(clk_hz, tick_hz, up=False)` (nearest
1/256 clock; `up=True` never ticks faster than `tick_hz`, for limits such as the I2C clock), `pinctrl(...)` (isa.md Section 9.4, all groups empty by default) and
`execctrl(program, side_base=0, release_on_disable=False)` (wrap and side-set fields from
the program module, the side-set pins chosen by the host). STATUS fields: `tx_full`,
`tx_empty`, `tx_overflow`, `rx_empty`, `rx_full`, `rx_overflow`, each `(status, sm)`.

Errors are `ValueError` for a value out of range and `ProtoEmuError` for the chip state
(running SM, overflow, a FIFO that does not move within `max_polls` STATUS reads).

## Protocol helpers

`host/protoemu_protocols.py` configures one SM for one program and turns the program's
host words (in the header of each `.haay` file) into calls. Load the program first and
create the objects while the SMs are stopped; then start the SMs, together if needed.

| Class | Programs | Calls |
|-------|----------|-------|
| `UartTx(emu, sm, program, pin, baud)` | `uart_tx`, `uart_tx_wrap` | `write(data)` |
| `UartRx(emu, sm, program, pin, baud)` | `uart_rx`, `uart_rx_wrap` | `read(n)` |
| `SpiMaster(emu, sm, program, mosi, sck, miso, div=1)` | `spi_master`, `spi_master_v2`, `spi_mode1` to `spi_mode3` | `transfer(data)`: one CS window, returns the bytes read |
| `I2cMaster(emu, sm, program, sda, freq=100_000)` | `i2c_master`, `i2c_master_fast`, `i2c_master_v2` | `probe(addr)`, `write(addr, data)`, `read(addr, n)`, `write_read(addr, data, n)` |

Pins follow the program headers: CS is `sck + 1`, SCL is `sda + 1`, and CS, SDA and SCL
must be uio pins with pull-ups. For programs with side-set the helper sets the side-set
base in EXECCTRL (and `release_on_disable` for I2C). The I2C divider is rounded up, so
SCL never runs above `freq`. A missing ACK raises `I2cNack` after the STOP.

The SPI programs expect one init word after each start, and `SpiMaster` sends it with the first
transfer. After `stop()` and `start()`, create the `SpiMaster` object again while the SM is
stopped.

Start a UART transmitter before the receiver that listens to it. After reset an
output pin is 0 until its program drives it (`uart_tx` sets the idle level in its
prologue); a receiver that already runs takes the low line for a start bit and pushes
one 0xFF word. On the FPGA ([fpga.md](fpga.md)) this overflowed the 4-word RX FIFO.

```python
import i2c_master_v2
from protoemu_protocols import I2cMaster

emu.load(i2c_master_v2)
i2c = I2cMaster(emu, 1, i2c_master_v2, sda=8, freq=400_000)
emu.start(1)
i2c.write(0x50, b"\x20\x5a\xa5")             # EEPROM address 0x20
print(i2c.write_read(0x50, b"\x20", 2))
```

## Throughput

Every `send` and `receive` step costs a STATUS read (6 bytes) and a data frame. The SM
FIFOs hold 4 words, so a protocol whose SM consumes or produces words faster than the
host can run these frames needs a fast transport. A bit-banged transport in MicroPython
is enough for loading, configuration and slow protocols.
Over the Zybo bridge ([fpga.md](fpga.md)) one frame takes about 2 ms; there a
lower `max_polls` (for example 1000) makes a missing device fail within seconds.

## Tests

`host/tests/test_protoemu_spi.py` checks `BitBangSpi` at pin level (bit order, CS windows,
delays, CS released after an interrupted frame), and one test in `test/test_host_lib.py`
drives the chip through it with simulated pins whose every access takes longer than the
MISO delay of the chip.

`host/tests/test_protoemu_host.py` (pytest, CPython) runs the library against a model of
the host interface that records every frame: the info.md example frame by frame, frame
formats, register encodings (PINCTRL against the encoder of the test benches, EXECCTRL
against the assembler), configuration rules and flow control without overflow, including `transfer` against an SM
that blocks on a full RX FIFO (and `send` then `receive` locking up on the same SM).

`test/test_host_lib.py` (cocotb) runs the same library against the whole chip, through its
pins, in RTL and gate-level simulation. The transport is the bit-banged SPI master of the
test bench (`test/common/host.py`); since the library is synchronous like on the board, the
test runs it in a thread with cocotb's `bridge` and `resume`, and every `xfer` drives one
SPI frame in the simulation. Tests: the example above with a message longer than the TX
FIFO, a UART loopback with two programs at two addresses (wrap from the module's
EXECCTRL), `configure` on a running SM, and an SPI flash write and read with `transfer`
whose chip-select windows are longer than the FIFOs. The helpers run there as well: UART loopback
with `UartTx`/`UartRx`, an SPI flash with `SpiMaster` on `spi_master_v2` at 8 MHz, and an I2C
EEPROM with `I2cMaster` on `i2c_master_v2` at 400 kHz, with the Fast-mode bus timing
measured at the pads. `host/tests/test_protoemu_protocols.py` checks the helpers' host words
against the encoders of the test benches and the CLKDIV values in the program headers.
