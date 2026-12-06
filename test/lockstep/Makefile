# Lockstep testi: core.v (RTL) ile tools/iss.py (ISS) her clock karsilastirilir.
SIM ?= icarus
TOPLEVEL_LANG ?= verilog

SRC_DIR = $(PWD)/../../src
VERILOG_SOURCES += $(SRC_DIR)/core.v $(SRC_DIR)/sm.v $(SRC_DIR)/fifo.v $(SRC_DIR)/imem.v

COCOTB_TOPLEVEL     = core
COCOTB_TEST_MODULES = test_lockstep

# tools/iss.py ve tools/asm.py'yi import edebilmek icin
export PYTHONPATH := $(PWD)/../../tools:$(PYTHONPATH)

include $(shell cocotb-config --makefiles)/Makefile.sim
