SIM ?= icarus
TOPLEVEL_LANG ?= verilog

SRC_DIR := $(CURDIR)/../../src
VERILOG_SOURCES += $(SRC_DIR)/host_ctrl.v

COCOTB_TOPLEVEL = host_ctrl
COCOTB_TEST_MODULES = test_host_ctrl

include $(shell cocotb-config --makefiles)/Makefile.sim
