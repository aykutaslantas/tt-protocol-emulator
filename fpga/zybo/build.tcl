# build.tcl - Vivado build of the Zybo Z7-20 demo: project, PS block design, synthesis,
# implementation, reports, bitstream and XSA (hardware platform for Vitis).
#
# Vivado Tcl console (GUI) or batch:
#   set argv [list C:/Users/benbe/zybo_build]        ;# output folder (on the Windows disk)
#   source //wsl.localhost/Ubuntu/home/aykut/projects/tt-protocol-emulator/fpga/zybo/build.tcl
# Sources are read from the repo; everything generated goes to the output folder.
# Needs the Zybo Z7-20 board files (Vivado Board Store).

set script_dir [file dirname [file normalize [info script]]]
set root       [file normalize $script_dir/../..]
if {[info exists argv] && [llength $argv] > 0} {
  set out [file normalize [lindex $argv 0]]
} else {
  set out $script_dir/build
}
puts "repo:   $root"
puts "output: $out"

# ---------------- project ----------------
create_project -force zybo $out -part xc7z020clg400-1
set bp [lindex [lsort [get_board_parts -quiet *zybo-z7-20*]] end]
if {$bp eq ""} { error "Zybo Z7-20 board files not found: install them from the Vivado Board Store" }
set_property board_part $bp [current_project]
puts "board:  $bp"

# ---------------- block design: PS7 with UART1 (USB) and 5 EMIO GPIO ----------------
create_bd_design design_1
set ps7_vlnv [lindex [lsort [get_ipdefs -all xilinx.com:ip:processing_system7:*]] end]
create_bd_cell -type ip -vlnv $ps7_vlnv processing_system7_0
apply_bd_automation -rule xilinx.com:bd_rule:processing_system7 \
    -config {make_external "FIXED_IO, DDR" apply_board_preset "1" Master "Disable" Slave "Disable"} \
    [get_bd_cells processing_system7_0]
set_property -dict [list \
    CONFIG.PCW_USE_M_AXI_GP0 {0} \
    CONFIG.PCW_GPIO_EMIO_GPIO_ENABLE {1} \
    CONFIG.PCW_GPIO_EMIO_GPIO_IO {5} \
] [get_bd_cells processing_system7_0]
create_bd_intf_port -mode Master -vlnv xilinx.com:interface:gpio_rtl:1.0 GPIO_0
connect_bd_intf_net [get_bd_intf_ports GPIO_0] [get_bd_intf_pins processing_system7_0/GPIO_0]
validate_bd_design
save_bd_design
generate_target all [get_files design_1.bd]

# ---------------- sources ----------------
add_files -norecurse [glob $root/src/*.v]
add_files -norecurse $root/fpga/zybo/zybo_top.v
add_files -fileset constrs_1 -norecurse $root/fpga/zybo/zybo.xdc
set_property top zybo_top [current_fileset]
update_compile_order -fileset sources_1

# ---------------- synthesis, implementation, bitstream ----------------
launch_runs impl_1 -to_step write_bitstream -jobs 4
wait_on_run impl_1
if {[get_property PROGRESS [get_runs impl_1]] ne "100%"} {
  error "implementation did not finish: see $out/zybo.runs/impl_1/runme.log"
}

# ---------------- reports and outputs ----------------
open_run impl_1
file mkdir $out/reports
report_timing_summary -max_paths 10 -file $out/reports/timing_summary.rpt
report_utilization                  -file $out/reports/utilization.rpt
report_methodology                  -file $out/reports/methodology.rpt
report_cdc                          -file $out/reports/cdc.rpt
file copy -force [glob $out/zybo.runs/impl_1/*.bit] $out/zybo_top.bit
write_hw_platform -fixed -include_bit -force -file $out/zybo_top.xsa

set wns [get_property SLACK [get_timing_paths -max_paths 1 -nworst 1 -setup]]
set whs [get_property SLACK [get_timing_paths -max_paths 1 -nworst 1 -hold]]
puts "================================================================"
puts "setup WNS: $wns ns   hold WHS: $whs ns"
puts "bitstream: $out/zybo_top.bit"
puts "XSA:       $out/zybo_top.xsa"
puts "reports:   $out/reports"
puts "================================================================"
