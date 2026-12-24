# SPDX-License-Identifier: Apache-2.0
"""
Protocol device models: the behavior of the devices on the other side of the chip (LED, sensor,
bus target...). The core of each model is framework-independent (it only receives "the line
went to this level at this time"); the same model is used in both the cocotb tests (RTL) and
the ISS tests (tools/tests). The thin cocotb-specific wrappers live in each model's own
file.
"""
