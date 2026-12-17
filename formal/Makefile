# formal/Makefile - run every formal job: make -C formal
# Needs the OSS CAD Suite (yosys, sby, yices, abc) in PATH.
.RECIPEPREFIX = >

JOBS = fifo/fifo spi/spi_slave spi/spi_host sm/sm sm/sm_isa

.PHONY: all clean $(JOBS)

all: $(JOBS)

$(JOBS):
> cd $(dir $@) && sby -f $(notdir $@).sby

clean:
> rm -rf fifo/fifo fifo/fifo_prove fifo/fifo_cover
> rm -rf spi/spi_slave spi/spi_slave_prove spi/spi_slave_cover
> rm -rf spi/spi_host spi/spi_host_prove spi/spi_host_cover
> rm -rf sm/sm sm/sm_prove sm/sm_cover sm/sm_isa sm/sm_isa_prove sm/sm_isa_cover
> rm -rf eqy/protoemu eqy/protoemu.eqy
