# zybo.xdc - Zybo Z7-20 pins and constraints for fpga/zybo/zybo_top.v.
# Pin numbers from Digilent's Zybo-Z7-Master.xdc. All I/O 3.3 V (LVCMOS33).

# ---------------- clock and controls ----------------
set_property -dict {PACKAGE_PIN K17 IOSTANDARD LVCMOS33} [get_ports sysclk]
create_clock -period 8.000 -name sysclk [get_ports sysclk]

set_property -dict {PACKAGE_PIN K18 IOSTANDARD LVCMOS33} [get_ports btn0]
set_property -dict {PACKAGE_PIN M14 IOSTANDARD LVCMOS33} [get_ports {led[0]}]
set_property -dict {PACKAGE_PIN M15 IOSTANDARD LVCMOS33} [get_ports {led[1]}]
set_property -dict {PACKAGE_PIN G14 IOSTANDARD LVCMOS33} [get_ports {led[2]}]
set_property -dict {PACKAGE_PIN D18 IOSTANDARD LVCMOS33} [get_ports {led[3]}]

# ---------------- JB: host SPI monitor (logic analyzer) ----------------
# JB1 CS_n, JB2 SCK, JB3 MOSI, JB4 MISO, JB7 rst_n
set_property -dict {PACKAGE_PIN V8 IOSTANDARD LVCMOS33} [get_ports {jb[0]}]
set_property -dict {PACKAGE_PIN W8 IOSTANDARD LVCMOS33} [get_ports {jb[1]}]
set_property -dict {PACKAGE_PIN U7 IOSTANDARD LVCMOS33} [get_ports {jb[2]}]
set_property -dict {PACKAGE_PIN V7 IOSTANDARD LVCMOS33} [get_ports {jb[3]}]
set_property -dict {PACKAGE_PIN Y7 IOSTANDARD LVCMOS33} [get_ports {jb[4]}]

# ---------------- JC: uio[7:0] = SM pins 8..15, bidirectional ----------------
# JC1..4 = uio[0..3], JC7..10 = uio[4..7]. Internal pull-ups so released lines read 1;
# I2C needs external 4.7 kOhm pull-ups as well (the internal ones are too weak for 400 kHz).
set_property -dict {PACKAGE_PIN V15 IOSTANDARD LVCMOS33 PULLUP TRUE} [get_ports {jc[0]}]
set_property -dict {PACKAGE_PIN W15 IOSTANDARD LVCMOS33 PULLUP TRUE} [get_ports {jc[1]}]
set_property -dict {PACKAGE_PIN T11 IOSTANDARD LVCMOS33 PULLUP TRUE} [get_ports {jc[2]}]
set_property -dict {PACKAGE_PIN T10 IOSTANDARD LVCMOS33 PULLUP TRUE} [get_ports {jc[3]}]
set_property -dict {PACKAGE_PIN W14 IOSTANDARD LVCMOS33 PULLUP TRUE} [get_ports {jc[4]}]
set_property -dict {PACKAGE_PIN Y14 IOSTANDARD LVCMOS33 PULLUP TRUE} [get_ports {jc[5]}]
set_property -dict {PACKAGE_PIN T12 IOSTANDARD LVCMOS33 PULLUP TRUE} [get_ports {jc[6]}]
set_property -dict {PACKAGE_PIN U12 IOSTANDARD LVCMOS33 PULLUP TRUE} [get_ports {jc[7]}]

# ---------------- JD: uo_out[6:0] = SM pins 0..6, outputs ----------------
# JD1..4 = pins 0..3, JD7..9 = pins 4..6
set_property -dict {PACKAGE_PIN T14 IOSTANDARD LVCMOS33} [get_ports {jd[0]}]
set_property -dict {PACKAGE_PIN T15 IOSTANDARD LVCMOS33} [get_ports {jd[1]}]
set_property -dict {PACKAGE_PIN P14 IOSTANDARD LVCMOS33} [get_ports {jd[2]}]
set_property -dict {PACKAGE_PIN R14 IOSTANDARD LVCMOS33} [get_ports {jd[3]}]
set_property -dict {PACKAGE_PIN U14 IOSTANDARD LVCMOS33} [get_ports {jd[4]}]
set_property -dict {PACKAGE_PIN U15 IOSTANDARD LVCMOS33} [get_ports {jd[5]}]
set_property -dict {PACKAGE_PIN V17 IOSTANDARD LVCMOS33} [get_ports {jd[6]}]

# ---------------- JE: ui_in[3:0], ui_in[7] = SM pins 0..3, 7, inputs ----------------
# JE1..4 = pins 0..3, JE7 = pin 7. Pull-ups so an unconnected input reads 1.
set_property -dict {PACKAGE_PIN V12 IOSTANDARD LVCMOS33 PULLUP TRUE} [get_ports {je[0]}]
set_property -dict {PACKAGE_PIN W16 IOSTANDARD LVCMOS33 PULLUP TRUE} [get_ports {je[1]}]
set_property -dict {PACKAGE_PIN J15 IOSTANDARD LVCMOS33 PULLUP TRUE} [get_ports {je[2]}]
set_property -dict {PACKAGE_PIN H15 IOSTANDARD LVCMOS33 PULLUP TRUE} [get_ports {je[3]}]
set_property -dict {PACKAGE_PIN V13 IOSTANDARD LVCMOS33 PULLUP TRUE} [get_ports {je[4]}]

# ---------------- asynchronous inputs ----------------
# Everything that enters the chip is asynchronous to clk40 and passes a 2-flop
# synchronizer inside the chip: SM inputs (pins_ff1/2 in project.v), host SPI
# (sck_s/cs_s/mosi_s in spi_slave.v, driven by PS EMIO GPIO), reset (rst_ff1/2).
# No timing check into the first stage; keep both stages together and unoptimized.
set sync_first  [get_cells -hier -regexp -filter {NAME =~ ".*u_chip/(pins_ff1_reg.*|rst_ff1_reg|u_spi/(sck_s|cs_s|mosi_s)_reg\[0\])"}]
set sync_all    [get_cells -hier -regexp -filter {NAME =~ ".*u_chip/(pins_ff[12]_reg.*|rst_ff[12]_reg|u_spi/(sck_s|cs_s|mosi_s)_reg\[[01]\])"}]
set_false_path -to $sync_first
set_property ASYNC_REG TRUE $sync_all

# ---------------- outputs to pins: no external timing requirement ----------------
set_false_path -to [get_ports {jb[*] jc[*] jd[*] led[*]}]
set_false_path -from [get_ports {btn0 je[*] jc[*]}]
