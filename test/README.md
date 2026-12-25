# Tests

Every level uses cocotb with Icarus Verilog (`pip install -r requirements.txt`).

| Folder | What runs | Command |
|---|---|---|
| `test/` (this folder) | The whole chip through its SPI host interface at the Tiny Tapeout pins: every protocol program against a device model, plus the host library (`test_host_lib.py`). The same tests run on the gate-level netlist in the GDS workflow. | `make` (RTL), `make GATES=yes` (netlist) |
| `core/` | The four state machines, FIFOs and instruction memory without the SPI interface; programs fed directly into the FIFOs | `make -C core` |
| `sm/` | One state machine, instruction by instruction | `make -C sm` |
| `lockstep/` | RTL and the ISS (`tools/iss.py`) side by side, compared every clock on random programs | `make -C lockstep` |
| `spi_slave/`, `host_ctrl/` | The SPI target and the command decoder | `make -C spi_slave`, `make -C host_ctrl` |
| `fifo/`, `imem/` | The FIFO and the instruction memory | `make -C fifo`, `make -C imem` |
| `common/` | The host model (`host.py`), the device models (`models/`) and `vcd.py` | |

The ISS-level tests of the programs are in `tools/tests/` (`python -m pytest tools/tests`).
Whole-chip tests of the flexibility-trial protocols write their pin waveforms to
`sigrok_out/`; `tools/sigrok_decode.sh` decodes them with sigrok.
