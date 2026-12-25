# link_kernel_clock.tcl - the clock constraint of the kernel in a v++ link, corrected and checked before opt_design.
#
#   cf_link_kernel_clock <MHz>      (called by the OPT_DESIGN pre hook that link_u50.py gives to v++)
#
# --kernel_frequency makes v++ 2025.1 redefine the generated clock at the output of the platform's kernel MMCM.  It asks the
# clocking wizard for the ratio and gives it the name of the project where this version of the wizard takes the part ("ERROR:
# [Ip 78-110] Invalid part string Project").  v++ goes on, and the ratio it writes is 1/1: the kernel would be implemented at the
# input clock of the MMCM, 100 MHz.  The ratio is set again here.  Only the constraint changes: XRT programs the MMCM with the
# clock listed in the .xclbin.  An error here stops the link.
proc cf_link_kernel_clock {mhz} {
  set k [get_cells -hierarchical -quiet -filter {REF_NAME == cacheflex_top || ORIG_REF_NAME == cacheflex_top}]
  if {[llength $k] != 1} { error "expected one instance of cacheflex_top, found [llength $k]: $k" }
  set cells [get_cells -hierarchical -quiet -filter "IS_PRIMITIVE && NAME =~ $k/*"]
  set clk [get_clocks -of_objects [get_pins -of_objects $cells -filter {IS_CLOCK}]]
  if {[llength $clk] != 1} { error "expected one clock in $k, found [llength $clk]: $clk" }
  set name [get_property NAME $clk]
  set want [expr {1000.0 / $mhz}]
  set was [get_property PERIOD $clk]
  if {abs($was - $want) > 0.001} {
    set from [get_property SOURCE $clk]
    set at [get_property SOURCE_PINS $clk]
    set in [expr {round(1000.0 / [get_property PERIOD [get_clocks -of_objects [get_pins $from]]])}]
    lassign [list $in $mhz] a b
    while {$b} { lassign [list $b [expr {$a % $b}]] a b }
    create_generated_clock -name $name -divide_by [expr {$in / $a}] -multiply_by [expr {$mhz / $a}] -source [get_pins $from] [get_pins $at]
  }
  set is [get_property PERIOD [get_clocks $name]]
  if {abs($is - $want) > 0.001} { error "$name of $k has a period of $is ns, $mhz MHz needs $want ns" }
  puts "INFO: \[cacheflex\] $name of $k: $is ns ($mhz MHz), was $was ns"
}
