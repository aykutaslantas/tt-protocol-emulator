SIM ?= icarus
TOPLEVEL_LANG ?= verilog

SRC_DIR = $(PWD)/../../src
VERILOG_SOURCES += $(SRC_DIR)/fifo.v

COCOTB_TOPLEVEL     = fifo
COCOTB_TEST_MODULES = test_fifo

include $(shell cocotb-config --makefiles)/Makefile.sim
