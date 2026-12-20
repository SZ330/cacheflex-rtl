# synth_u50.tcl - Vivado 2025.1 out-of-context synthesis of cf_u50_shell_top for the Alveo U50
# (BUILD_REPRO_SPEC.md u50-synth-{128..2048}, U50_FPGA_HOST_SPEC.md sections 1-2).
#
#   vivado -mode batch -source fpga/u50/tcl/synth_u50.tcl -tclargs root=<repo> out=<dir> vlen=<bits> \
#          cf=<0|1> part=xcu50-fsvh2104-2-e [threads=8]
#
# Reads the RTL of fpga/u50/rtl/cf_u50_files.f and the kernel timing + CDC XDCs, synthesizes with the
# VLEN_BITS / CF_ENABLE generics, applies the SLR pblocks, then writes reports (utilization overall / per
# pblock / hierarchical, timing summary, check_timing, clocks, CDC, DRC), the funcsim netlist, the
# checkpoint and facts_synth.json.  Driven by fpga/u50/scripts/run_u50_flow.py, which builds the receipts.
set script_dir [file dirname [file normalize [info script]]]
source "$script_dir/u50_common.tcl"
cf_parse_args $argv {root "" out "" vlen "" cf "" part "" threads 8}

set_param general.maxThreads $CF(threads)
file mkdir $CF(out)
set root $CF(root)

read_verilog -sv [cf_rtl_files $root]
read_xdc "$root/fpga/u50/xdc/u50_kernel_timing.xdc"
read_xdc "$root/fpga/u50/xdc/u50_cdc.xdc"

synth_design -top cf_u50_shell_top -part $CF(part) -mode out_of_context -flatten_hierarchy rebuilt \
  -generic VLEN_BITS=$CF(vlen) -generic CF_ENABLE=1'b$CF(cf)

source "$root/fpga/u50/xdc/u50_slr_pblocks.xdc"

cf_reports $CF(out) synth
write_verilog -mode funcsim -force "$CF(out)/cf_u50_shell_top_synth_funcsim.v"
write_checkpoint -force "$CF(out)/synth.dcp"

set facts [cf_facts]
lappend facts [list stage synth str] [list part $CF(part) str] [list top cf_u50_shell_top str] \
  [list vlen_bits $CF(vlen) num] [list cf_enable $CF(cf) num] [list vivado_version [version -short] str]
cf_write_json "$CF(out)/facts_synth.json" $facts
puts "CF_U50_SYNTH_DONE vlen=$CF(vlen)"
