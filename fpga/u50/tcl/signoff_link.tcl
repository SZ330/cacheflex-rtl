# signoff_link.tcl - reports of the routed design that v++ --link left behind: the kernel inside the shell (BUILD-07b).
#
#   vivado -mode batch -source signoff_link.tcl -tclargs dcp=<final routed checkpoint of the link> out=<dir>
#          [kernel=cacheflex_top] [threads=8]
#
# Timing, route status and black boxes are those of the whole design, shell included.  CDC, check_timing, utilization, the
# clocks and the netlist are those of the kernel instance; report_cdc of the whole design is archived beside it, because the
# crossings inside the platform's own IP are not ours to sign off.  The clocks are looked up at the clock pins of the kernel's
# own cells: synthesis may rename the pins of a hierarchical cell, ap_clk included.  Nothing is changed in the design.
source [file join [file dirname [file normalize [info script]]] u50_common.tcl]
cf_parse_args $argv {dcp "" out "" kernel cacheflex_top threads 8}
set_param general.maxThreads $CF(threads)
set out $CF(out)

open_checkpoint $CF(dcp)
set k [get_cells -hierarchical -quiet -filter "REF_NAME == $CF(kernel) || ORIG_REF_NAME == $CF(kernel)"]
if {[llength $k] != 1} { error "expected one instance of $CF(kernel) in $CF(dcp), found [llength $k]: $k" }
set clk [get_clocks -of_objects [get_pins -of_objects [get_cells -hierarchical -filter "IS_PRIMITIVE && NAME =~ $k/*"] -filter {IS_CLOCK}]]

report_timing_summary -max_paths 10 -report_unconstrained -file "$out/timing_summary_routed.rpt"
report_timing_summary -cells $k -max_paths 10 -file "$out/timing_summary_kernel_routed.rpt"
check_timing -verbose -cells $k -file "$out/check_timing_routed.rpt"
# the number of findings is also asked for: for a cell without a crossing the report is an empty table, like a cut-off one
report_cdc -details -cells $k -file "$out/cdc_routed.rpt"
set cdc_kernel [llength [get_cdc_violations -quiet]]
report_cdc -details -file "$out/cdc_design_routed.rpt"
set cdc_design [llength [get_cdc_violations -quiet]]
report_clocks -file "$out/clocks_routed.rpt"
report_route_status -file "$out/route_status_routed.rpt"
report_drc -file "$out/drc_routed.rpt"
report_utilization -file "$out/utilization_routed.rpt"
report_utilization -slr -file "$out/utilization_slr_design_routed.rpt"
report_utilization -cells $k -file "$out/utilization_kernel_routed.rpt"
report_utilization -slr -cells $k -file "$out/utilization_slr_routed.rpt"
write_verilog -force -mode funcsim -cell $k "$out/${CF(kernel)}_routed_funcsim.v"

set unrouted [llength [get_nets -hierarchical -quiet -filter {ROUTE_STATUS == UNROUTED || ROUTE_STATUS == CONFLICTS || ROUTE_STATUS == PARTIAL || ROUTE_STATUS == ANTENNAS}]]
set names {}
set periods {}
foreach c $clk {
  lappend names [get_property NAME $c]
  lappend periods [get_property PERIOD $c]
}
set facts [cf_facts]
lappend facts [list stage link_routed str] [list part [get_property PART [current_design]] str] \
  [list kernel_cell $k str] [list kernel_clocks [cf_json_list $names] raw] \
  [list kernel_clock_periods_ns "\[[join $periods ", "]\]" raw] [list unrouted_nets $unrouted num] \
  [list cdc_findings $cdc_kernel num] [list cdc_design_findings $cdc_design num] \
  [list vivado_version [version -short] str]
cf_write_json "$out/facts_routed.json" $facts     ;# written last: without it the sign-off did not finish
