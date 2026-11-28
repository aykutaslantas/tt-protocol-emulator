# sm.v unit testleri (cocotb + Icarus)
SIM ?= icarus
TOPLEVEL_LANG ?= verilog

SRC_DIR = $(PWD)/../../src
VERILOG_SOURCES += $(SRC_DIR)/sm.v

COCOTB_TOPLEVEL     = sm
COCOTB_TEST_MODULES = test_sm,test_sm_isa1

include $(shell cocotb-config --makefiles)/Makefile.sim
