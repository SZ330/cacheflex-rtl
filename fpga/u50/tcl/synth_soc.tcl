# synth_soc.tcl - Vivado 2025.1 out-of-context synthesis of cf_u50_shell_top with the real Ocelot BL / CacheFlex
# SoC in the guest slot (GUEST_KIND=1; BUILD_REPRO_SPEC.md u50-synth-{128..2048}, BUILD-06).
#
#   vivado -mode batch -source fpga/u50/tcl/synth_soc.tcl -tclargs root=<repo> out=<dir> vlen=<bits> cf=<0|1> \
#          part=xcu50-fsvh2104-2-e files=<out/soc_files.txt> xdc=<out/soc_timing.xdc> [threads=8] \
#          [directive=<synth_design directive>]
#
# files: one "kind value" pair per line (source PATH | include DIR | define NAME), written by run_u50_soc.py from
# the staged SoC closure (soc_filelist.py).  xdc: u50_kernel_timing.xdc with the stated ap_clk period of this
# profile.  Writes the checkpoint synth.dcp, the pre-route reports and facts_synth.json.
set script_dir [file dirname [file normalize [info script]]]
source "$script_dir/u50_common.tcl"
cf_parse_args $argv {root "" out "" vlen "" cf "" part "" files "" xdc "" threads 8 directive ""}

set_param general.maxThreads $CF(threads)
# the scoreboard read mux of the VPU (tt_ffs data_mux) exceeds the default 1,000,000 bits per variable from VLEN 1024
set_param synth.elaboration.rodinMoreOptions "rt::set_parameter var_size_limit 33554432"
file mkdir $CF(out)
set root $CF(root)

set sources {}
set includes {}
set defines {}
set fh [open $CF(files) r]
foreach line [split [read $fh] "\n"] {
  set line [string trim $line]
  if {$line eq ""} { continue }
  set kind [lindex $line 0]
  set val [lindex $line 1]
  switch -- $kind {
    source  { lappend sources $val }
    include { lappend includes $val }
    define  { lappend defines $val }
    default { error "unknown line in $CF(files): $line" }
  }
}
close $fh

read_verilog -sv [concat [cf_rtl_files $root] $sources]
read_xdc $CF(xdc)
read_xdc "$root/fpga/u50/xdc/u50_cdc.xdc"

synth_design {*}[expr {$CF(directive) eq "" ? {} : [list -directive $CF(directive)]}] -top cf_u50_shell_top -part $CF(part) -mode out_of_context -flatten_hierarchy rebuilt \
  -include_dirs $includes -verilog_define $defines \
  -generic VLEN_BITS=$CF(vlen) -generic CF_ENABLE=1'b$CF(cf) -generic GUEST_KIND=1 \
  -generic C_M_AXI_HBM_DATA_WIDTH=64 -generic C_M_AXI_HBM_ID_WIDTH=4 -generic DRAM_SIZE=64'h10000000

report_utilization -file "$CF(out)/utilization_synth.rpt"   ;# first: the size is known even if a later report is cut off
write_checkpoint -force "$CF(out)/synth.dcp"
cf_reports $CF(out) synth
report_ram_utilization -file "$CF(out)/ram_utilization_synth.rpt"

set facts [cf_facts]
lappend facts [list stage synth str] [list part $CF(part) str] [list top cf_u50_shell_top str] \
  [list vlen_bits $CF(vlen) num] [list cf_enable $CF(cf) num] [list guest_kind 1 num] \
  [list soc_cells [llength [get_cells -hierarchical -quiet -filter {REF_NAME =~ "ChipTop*" || ORIG_REF_NAME =~ "ChipTop*"}]] num] \
  [list vivado_version [version -short] str]
cf_write_json "$CF(out)/facts_synth.json" $facts
puts "CF_U50_SOC_SYNTH_DONE vlen=$CF(vlen) cf=$CF(cf)"
