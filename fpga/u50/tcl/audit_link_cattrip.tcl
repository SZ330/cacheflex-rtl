# audit_link_cattrip.tcl - who drives a package pin in the routed design of a v++ link, and how the pad is set up.
#
#   vivado -mode batch -source audit_link_cattrip.tcl -tclargs dcp=<final routed checkpoint> out=<dir> pin=<package pin> \
#          [kernel=cacheflex_top] [threads=2]
#
# Started by scripts/audit_link_cattrip.py for pin J18 (HBM_CATTRIP_LS), which the static shell owns under Flow A
# (U50_FPGA_HOST_SPEC.md section 1); board/cattrip_gate.py judges the facts, this one only reads the design.  It gets the pin as
# an argument: no file but the board XDCs may name J18 in a command (scripts/audit_xdc_cattrip.py, cattrip_single_owner).
source [file join [file dirname [file normalize [info script]]] u50_common.tcl]
cf_parse_args $argv {dcp "" out "" pin "" kernel cacheflex_top threads 2}
set_param general.maxThreads $CF(threads)

open_checkpoint $CF(dcp)
set k [get_cells -hierarchical -quiet -filter "REF_NAME == $CF(kernel) || ORIG_REF_NAME == $CF(kernel)"]
if {[llength $k] != 1} { error "expected one instance of $CF(kernel) in $CF(dcp), found [llength $k]: $k" }
set port [get_ports -quiet -filter "PACKAGE_PIN == $CF(pin)"]
if {[llength $port] != 1} { error "expected one port on $CF(pin), found [llength $port]: $port" }
set pp [get_package_pins $CF(pin)]
set site [get_property LOC $port]
set slr unknown
catch { set slr [get_property NAME [get_slrs -of_objects [get_sites $site]]] }

# the pad, the register before it, and what that register samples; `cells` also has the buffers and LUTs in between
set drv  [get_cells -quiet -of_objects [all_fanin -flat -startpoints_only -quiet $port]]
set regs [get_cells -quiet $drv -filter {REF_NAME =~ FD*}]
set d {}
if {[llength $regs]} { set d [get_pins -quiet -of_objects $regs -filter {DIRECTION == IN && !IS_CLOCK}] }
set src {}
set cells [get_cells -quiet -of_objects [all_fanin -flat -quiet $port]]
if {[llength $d]} {
  set src [get_cells -quiet -of_objects [all_fanin -flat -startpoints_only -quiet $d]]
  set cells [lsort -unique [concat $cells [get_cells -quiet -of_objects [all_fanin -flat -quiet $d]]]]
}
set in_kernel {}
foreach c $cells { if {[string first "$k/" $c] == 0} { lappend in_kernel $c } }
# what the register samples is one output of the HBM: its name tells which
set hbm {}
if {[llength $d]} {
  foreach p [all_fanin -flat -quiet $d] {
    if {[get_property DIRECTION $p] eq "OUT" && [string match "HBM_*" [get_property REF_NAME [get_cells -of_objects $p]]]} { lappend hbm $p }
  }
}

# every leaf cell that drives the pad net, and for each pin that could switch it off: the net on it and whether the pin inverts
set bufs {}
foreach p [get_pins -quiet -leaf -of_objects [get_nets -quiet -segments -of_objects $port] -filter {DIRECTION != IN}] {
  set c [get_cells -of_objects $p]
  set ts {}
  foreach t [get_pins -quiet -of_objects $c -filter {DIRECTION == IN && REF_PIN_NAME != I}] {
    set n [get_nets -quiet -of_objects $t]
    set type none
    if {[llength $n]} { set type [get_property TYPE $n] }
    set inv false
    if {[get_property IS_INVERTED $t] == 1} { set inv true }
    lappend ts "{\"pin\": \"[get_property REF_PIN_NAME $t]\", \"net_type\": \"$type\", \"inverted\": $inv}"
  }
  lappend bufs "{\"cell\": \"$c\", \"ref\": \"[get_property REF_NAME $c]\", \"tristate_pins\": \[[join $ts {, }]\]}"
}
proc cf_refs {cells} { set r {}; foreach c $cells { lappend r "[get_property REF_NAME $c] $c" }; return [cf_json_list $r] }

cf_write_json "$CF(out)/link_cattrip_facts.json" [list \
  [list part [get_property PART [current_design]] str] \
  [list kernel_cell $k str] \
  [list reconfigurable_cells [cf_json_list [get_cells -hierarchical -quiet -filter {HD.RECONFIGURABLE == 1}]] raw] \
  [list port [get_property NAME $port] str] \
  [list ports_on_pin [llength $port] num] \
  [list package_pin [get_property PACKAGE_PIN $port] str] \
  [list pin_name [get_property PIN_FUNC $pp] str] \
  [list bank [get_property BANK $pp] str] \
  [list site $site str] \
  [list slr $slr str] \
  [list direction [get_property DIRECTION $port] str] \
  [list iostandard [get_property IOSTANDARD $port] str] \
  [list pulltype [get_property PULLTYPE $port] str] \
  [list pad_buffers "\[[join $bufs {, }]\]" raw] \
  [list pad_drivers [cf_refs $drv] raw] \
  [list register_sources [cf_refs $src] raw] \
  [list hbm_output_pins [cf_json_list $hbm] raw] \
  [list cells_traced [llength $cells] num] \
  [list cells_in_kernel [cf_json_list $in_kernel] raw] \
  [list vivado_version [version -short] str]]
puts "CF_U50_LINK_CATTRIP_DONE"
