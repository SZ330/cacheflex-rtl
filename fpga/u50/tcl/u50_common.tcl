# u50_common.tcl - shared helpers of the U50 Vivado batch scripts (sourced, not run directly).
#   vivado -mode batch -source <script>.tcl -tclargs key=value ...

# parse key=value -tclargs into the global array CF
proc cf_parse_args {argv defaults} {
  global CF
  array set CF $defaults
  foreach a $argv {
    set i [string first "=" $a]
    if {$i < 1} { error "argument '$a' is not key=value" }
    set CF([string range $a 0 [expr {$i - 1}]]) [string range $a [expr {$i + 1}] end]
  }
  foreach {k v} $defaults {
    if {$CF($k) eq ""} { error "missing required argument $k=" }
  }
}

# RTL file list of the shell (fpga/u50/rtl/cf_u50_files.f, one file per line)
proc cf_rtl_files {root} {
  set fh [open "$root/fpga/u50/rtl/cf_u50_files.f" r]
  set files {}
  foreach line [split [read $fh] "\n"] {
    set line [string trim $line]
    if {$line ne "" && [string index $line 0] ne "#"} { lappend files "$root/fpga/u50/rtl/$line" }
  }
  close $fh
  return $files
}

proc cf_json_str {s} {
  return "\"[string map {"\\" "\\\\" "\"" "\\\"" "\n" "\\n"} $s]\""
}

# write a flat JSON object from a list of {key value kind} triples (kind: str | num | raw)
proc cf_write_json {path items} {
  set fh [open $path w]
  puts $fh "\{"
  set n [llength $items]
  set i 0
  foreach it $items {
    lassign $it k v kind
    incr i
    switch -- $kind {
      str     { set val [cf_json_str $v] }
      default { set val $v }
    }
    puts -nonewline $fh "  [cf_json_str $k]: $val"
    if {$i < $n} { puts $fh "," } else { puts $fh "" }
  }
  puts $fh "\}"
  close $fh
}

proc cf_json_list {items} {
  set out {}
  foreach it $items { lappend out [cf_json_str $it] }
  return "\[[join $out ", "]\]"
}

# common reports of an open design (stage: synth | routed)
proc cf_reports {out stage} {
  report_utilization -file "$out/utilization_${stage}.rpt"
  foreach pb [get_pblocks -quiet] {
    report_utilization -pblocks $pb -file "$out/utilization_[get_property NAME $pb]_${stage}.rpt"
  }
  report_utilization -hierarchical -file "$out/utilization_hier_${stage}.rpt"
  report_timing_summary -max_paths 10 -report_unconstrained -file "$out/timing_summary_${stage}.rpt"
  check_timing -verbose -file "$out/check_timing_${stage}.rpt"
  report_clocks -file "$out/clocks_${stage}.rpt"
  report_clock_interaction -file "$out/clock_interaction_${stage}.rpt"
  report_cdc -details -file "$out/cdc_${stage}.rpt"
  report_drc -file "$out/drc_${stage}.rpt"
}

# reports and facts of the synthesized SoC netlist that is open (synth_soc.tcl, or impl_soc.tcl step synth_report)
proc cf_soc_synth_reports {out vlen cf} {
  cf_reports $out synth
  report_ram_utilization -file "$out/ram_utilization_synth.rpt"
  set facts [cf_facts]
  lappend facts [list stage synth str] [list part [get_property PART [current_design]] str] [list top cf_u50_shell_top str] \
    [list vlen_bits $vlen num] [list cf_enable $cf num] [list guest_kind 1 num] \
    [list soc_cells [llength [get_cells -hierarchical -quiet -filter {REF_NAME =~ "ChipTop*" || ORIG_REF_NAME =~ "ChipTop*"}]] num] \
    [list vivado_version [version -short] str]
  cf_write_json "$out/facts_synth.json" $facts
}

# the primitive that drives the kernel's interrupt output, "" without one.  Out of context nothing samples the output, so
# report_cdc is silent about a gate there; in the linked design the same gate is a critical CDC-10.
proc cf_interrupt_driver {} {
  set net [get_nets -quiet -segments -of_objects [get_ports -quiet interrupt]]
  set pin [get_pins -quiet -leaf -of_objects $net -filter {DIRECTION == OUT}]
  return [get_property -quiet REF_NAME [get_cells -quiet -of_objects $pin]]
}

# design facts every stage records: black boxes, clocks, worst setup / hold slack
proc cf_facts {} {
  set bb [get_cells -hierarchical -quiet -filter {IS_BLACKBOX == 1}]
  set clocks [get_clocks -quiet]
  set setup [get_timing_paths -quiet -max_paths 1 -nworst 1 -setup]
  set hold  [get_timing_paths -quiet -max_paths 1 -nworst 1 -hold]
  set wns [expr {[llength $setup] ? [get_property SLACK $setup] : "null"}]
  set whs [expr {[llength $hold] ? [get_property SLACK $hold] : "null"}]
  if {$wns eq ""} { set wns null }
  if {$whs eq ""} { set whs null }
  set periods {}
  foreach c $clocks { lappend periods "[get_property NAME $c]=[get_property PERIOD $c]" }
  set pb {}
  foreach p [get_pblocks -quiet] { lappend pb "[get_property NAME $p]:[llength [get_cells -quiet -of_objects $p]]" }
  return [list \
    [list black_boxes [llength $bb] num] \
    [list black_box_cells [cf_json_list $bb] raw] \
    [list clocks [cf_json_list $periods] raw] \
    [list pblock_cells [cf_json_list $pb] raw] \
    [list interrupt_driver [cf_interrupt_driver] str] \
    [list wns_ns $wns num] \
    [list whs_ns $whs num] \
    [list leaf_cells [llength [get_cells -hierarchical -quiet -filter {IS_PRIMITIVE == 1}]] num]]
}
