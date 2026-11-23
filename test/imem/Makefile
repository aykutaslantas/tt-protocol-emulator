SIM ?= icarus
TOPLEVEL_LANG ?= verilog

SRC_DIR = $(PWD)/../../src
VERILOG_SOURCES += $(SRC_DIR)/imem.v

COCOTB_TOPLEVEL     = imem
COCOTB_TEST_MODULES = test_imem

include $(shell cocotb-config --makefiles)/Makefile.sim
