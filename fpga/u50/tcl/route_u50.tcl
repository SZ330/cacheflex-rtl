# route_u50.tcl - Vivado 2025.1 out-of-context implementation (opt / place / phys_opt / route) of the
# synthesized cf_u50_shell_top checkpoint (BUILD_REPRO_SPEC.md u50-route-{128..2048}).
#
#   vivado -mode batch -source fpga/u50/tcl/route_u50.tcl -tclargs out=<dir of synth.dcp> [threads=8]
#
# Writes post-route reports (utilization overall / per SLR / per pblock, timing summary incl. unconstrained
# paths, check_timing, CDC, DRC, route status, congestion, SLR-crossing paths), the funcsim netlist, the
# routed checkpoint and facts_routed.json.  No bitstream: an out-of-context kernel needs the installed U50
# platform (.xpfm / .xsa) and v++ --link to become an .xclbin (Flow A), which this host does not have.
set script_dir [file dirname [file normalize [info script]]]
source "$script_dir/u50_common.tcl"
cf_parse_args $argv {out "" threads 8}

set_param general.maxThreads $CF(threads)
open_checkpoint "$CF(out)/synth.dcp"

opt_design
place_design
phys_opt_design
route_design

cf_reports $CF(out) routed
report_utilization -slr -file "$CF(out)/utilization_slr_routed.rpt"
report_route_status -file "$CF(out)/route_status_routed.rpt"
report_design_analysis -congestion -file "$CF(out)/congestion_routed.rpt"
# SLR crossing: worst paths between the two halves of the register-slice pair, both directions
report_timing -from [get_cells -hierarchical -filter {NAME =~ "u_slr_guest/*" && IS_SEQUENTIAL}] \
  -to [get_cells -hierarchical -filter {NAME =~ "u_slr_hbm/*" && IS_SEQUENTIAL}] -max_paths 5 \
  -file "$CF(out)/slr_crossing_routed.rpt"
report_timing -from [get_cells -hierarchical -filter {NAME =~ "u_slr_hbm/*" && IS_SEQUENTIAL}] \
  -to [get_cells -hierarchical -filter {NAME =~ "u_slr_guest/*" && IS_SEQUENTIAL}] -max_paths 5 \
  -append -file "$CF(out)/slr_crossing_routed.rpt"
write_verilog -mode funcsim -force "$CF(out)/cf_u50_shell_top_routed_funcsim.v"
write_checkpoint -force "$CF(out)/routed.dcp"

set facts [cf_facts]
set unrouted [llength [get_nets -quiet -hierarchical -filter {ROUTE_STATUS == UNROUTED || ROUTE_STATUS == CONFLICTS}]]
lappend facts [list stage routed str] [list part [get_property PART [current_design]] str] \
  [list unrouted_nets $unrouted num] [list vivado_version [version -short] str]
cf_write_json "$CF(out)/facts_routed.json" $facts
puts "CF_U50_ROUTE_DONE"
