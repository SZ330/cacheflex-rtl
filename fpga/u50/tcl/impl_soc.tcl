# impl_soc.tcl - one resumable implementation step of the SoC build (BUILD_REPRO_SPEC.md u50-route-{128..2048}).
#
#   vivado -mode batch -source fpga/u50/tcl/impl_soc.tcl -tclargs out=<dir> step=<synth_report|floorplan|opt|place|congestion|route|report> \
#          root=<repo> [span=<0|1>] [from_opt=<0|1>] [vlen=<bits> cf=<0|1>] [threads=8]
#
#   synth_report synth.dcp -> the reports and facts that synth_soc.tcl leaves out with size_only=1
#   floorplan synth.dcp -> per-pblock (SLR) utilization of the synthesized netlist, facts, netlist (BUILD-06)
#   opt     synth.dcp  -> opt_design: utilization_opt.rpt, the size that decides capacity (FPGA-CAP-01) -> opt.dcp
#   place   synth.dcp  -> opt_design, place_design, phys_opt_design          -> placed.dcp; from_opt=1 starts at opt.dcp
#   congestion placed.dcp -> per-SLR utilization and congestion of a placed design that is not routed
#   route   placed.dcp -> route_design (+ phys_opt_design when WNS < 0)      -> routed.dcp
#   report  routed.dcp -> reports, facts_routed.json, netlist
#
# Each step is one Vivado process, so a long build can be split over several bounded jobs and resumed.
# Floorplan: shell control, HBM guard and the HBM-side slice in SLR0 (next to HBM).  span=0 keeps the guest in
# SLR1 like the shell-only build; span=1 leaves the guest unconstrained, for profiles that do not fit one SLR
# (Vivado then crosses SLRs inside the SoC, which the stated clock must absorb).
# span=1 also selects the directives of Vivado's Congestion_SSI_SpreadLogic_high strategy: with the default ones the
# router did not converge on BL VLEN 512 (congestion level 6-7, 256K overlapping nodes after 50 minutes).
set script_dir [file dirname [file normalize [info script]]]
source "$script_dir/u50_common.tcl"
cf_parse_args $argv {out "" step "" root "" span 0 from_opt 0 vlen 0 cf 0 threads 8}
set_param general.maxThreads $CF(threads)
set out $CF(out)

proc cf_soc_floorplan {span} {
  create_pblock pblock_slr0
  resize_pblock [get_pblocks pblock_slr0] -add SLR0
  add_cells_to_pblock [get_pblocks pblock_slr0] [get_cells {u_hreg u_guard u_slr_hbm u_xreg_from_guest u_sync_cal u_sync_cattrip}]
  add_cells_to_pblock [get_pblocks pblock_slr0] [get_cells -quiet {rst_n_q_reg hbm_ready_q_reg}]
  if {!$span} {
    create_pblock pblock_slr1
    resize_pblock [get_pblocks pblock_slr1] -add SLR1
    add_cells_to_pblock [get_pblocks pblock_slr1] [get_cells {u_slr_guest u_xreg_to_guest g_guest_soc.u_guest}]
  }
}

# opt_design as every profile gets it; over 85% of the LUTs it trades logic depth for area.
proc cf_soc_opt {out} {
  set luts [llength [get_cells -quiet -hierarchical -filter {REF_NAME =~ LUT* && IS_PRIMITIVE}]]
  set have [llength [get_bels -quiet -filter {TYPE =~ *6LUT}]]
  puts "CF_U50_SOC_LUT cells=$luts sites=$have"
  if {$luts > 0.85 * $have} { opt_design -directive ExploreArea } else { opt_design }
  report_utilization -file "$out/utilization_opt.rpt"
}

proc cf_soc_congestion {out} {
  report_utilization -slr -file "$out/utilization_slr_placed.rpt"
  report_design_analysis -congestion -file "$out/congestion_placed.rpt"
}

switch -- $CF(step) {
  synth_report {
    open_checkpoint "$out/synth.dcp"
    cf_soc_synth_reports $out $CF(vlen) $CF(cf)
  }
  floorplan {
    open_checkpoint "$out/synth.dcp"
    cf_soc_floorplan $CF(span)
    foreach pb [get_pblocks] {
      report_utilization -pblocks $pb -file "$out/utilization_[get_property NAME $pb]_synth.rpt"
    }
    write_verilog -mode funcsim -force "$out/cf_u50_shell_top_synth_funcsim.v"
    set facts [cf_facts]
    lappend facts [list span_slrs $CF(span) num] [list vivado_version [version -short] str]
    cf_write_json "$out/facts_floorplan.json" $facts
  }
  opt {
    open_checkpoint "$out/synth.dcp"
    cf_soc_floorplan $CF(span)
    cf_soc_opt $out
    write_checkpoint -force "$out/opt.dcp"
  }
  place {
    if {$CF(from_opt)} {
      open_checkpoint "$out/opt.dcp"
    } else {
      open_checkpoint "$out/synth.dcp"
      cf_soc_floorplan $CF(span)
      cf_soc_opt $out
    }
    if {$CF(span)} {
      place_design -directive SSI_SpreadLogic_high
      phys_opt_design -directive AggressiveExplore
    } else {
      place_design
      phys_opt_design
    }
    write_checkpoint -force "$out/placed.dcp"
    report_timing_summary -max_paths 10 -file "$out/timing_summary_placed.rpt"
    cf_soc_congestion $out
  }
  congestion {
    open_checkpoint "$out/placed.dcp"
    cf_soc_congestion $out
  }
  route {
    open_checkpoint "$out/placed.dcp"
    if {$CF(span)} { route_design -directive AlternateCLBRouting } else { route_design }
    set p [get_timing_paths -quiet -max_paths 1 -nworst 1 -setup]
    if {[llength $p] && [get_property SLACK $p] < 0} { phys_opt_design }
    write_checkpoint -force "$out/routed.dcp"
  }
  report {
    open_checkpoint "$out/routed.dcp"
    cf_reports $out routed
    report_utilization -slr -file "$out/utilization_slr_routed.rpt"
    report_route_status -file "$out/route_status_routed.rpt"
    report_design_analysis -congestion -file "$out/congestion_routed.rpt"
    report_design_analysis -logic_level_distribution -file "$out/logic_levels_routed.rpt"
    report_power -file "$out/power_routed.rpt"
    set facts [cf_facts]
    set unrouted [llength [get_nets -quiet -hierarchical -filter {ROUTE_STATUS == UNROUTED || ROUTE_STATUS == CONFLICTS}]]
    lappend facts [list stage routed str] [list part [get_property PART [current_design]] str] \
      [list unrouted_nets $unrouted num] [list span_slrs $CF(span) num] [list vivado_version [version -short] str]
    write_verilog -mode funcsim -force "$out/cf_u50_shell_top_routed_funcsim.v"
    cf_write_json "$out/facts_routed.json" $facts
  }
  default { error "unknown step $CF(step)" }
}
puts "CF_U50_SOC_[string toupper $CF(step)]_DONE"
