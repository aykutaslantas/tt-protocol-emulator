# Lockstep test: core.v (RTL) and tools/iss.py (ISS) are compared on every clock.
SIM ?= icarus
TOPLEVEL_LANG ?= verilog

SRC_DIR = $(PWD)/../../src
VERILOG_SOURCES += $(SRC_DIR)/core.v $(SRC_DIR)/sm.v $(SRC_DIR)/fifo.v $(SRC_DIR)/imem.v

COCOTB_TOPLEVEL     = core
COCOTB_TEST_MODULES = test_lockstep

# so that tools/iss.py and tools/asm.py can be imported
export PYTHONPATH := $(PWD)/../../tools:$(PYTHONPATH)

include $(shell cocotb-config --makefiles)/Makefile.sim
