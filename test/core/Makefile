SIM ?= icarus
TOPLEVEL_LANG ?= verilog

SRC_DIR = $(PWD)/../../src
VERILOG_SOURCES += $(SRC_DIR)/core.v $(SRC_DIR)/sm.v $(SRC_DIR)/fifo.v $(SRC_DIR)/imem.v

COCOTB_TOPLEVEL     = core
COCOTB_TEST_MODULES = test_core,test_i2c,test_spi,test_ws2812,test_onewire,test_cec,test_sideset,test_pulse_capture,test_uart_sniff,test_ps2,test_jtag,test_swd,test_can,test_nec,test_i2s,test_spdif,test_mdio,test_lin,test_nes,test_rc6,test_em4100,test_tdm

# so that test/common/protoemu.py can be imported
export PYTHONPATH := $(PWD)/../common:$(PYTHONPATH)

include $(shell cocotb-config --makefiles)/Makefile.sim
