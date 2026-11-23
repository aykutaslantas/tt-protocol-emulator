SIM ?= icarus
TOPLEVEL_LANG ?= verilog

SRC_DIR = $(PWD)/../../src
VERILOG_SOURCES += $(SRC_DIR)/spi_slave.v

COCOTB_TOPLEVEL     = spi_slave
COCOTB_TEST_MODULES = test_spi_slave

include $(shell cocotb-config --makefiles)/Makefile.sim
