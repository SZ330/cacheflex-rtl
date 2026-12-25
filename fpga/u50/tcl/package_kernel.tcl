# package_kernel.tcl - package cacheflex_top (shell + staged Ocelot SoC) as a user-managed Vitis RTL kernel (.xo).
#
#   vivado -mode batch -source fpga/u50/tcl/package_kernel.tcl -tclargs src=<dir> out=<dir> part=<part> \
#          xo=<file.xo> regs=<name:offset:bits:description;...>
#
# src holds every source and header of the kernel in one directory, written by run_u50_soc.py package (Verilog
# defines are not kept by an IP, so that script puts them into the sources), and src/../files.txt the compile
# order: some exported files use macros that an earlier file defines, so the order must be the one of the build.
# The packaged IP is then instantiated from its repository and elaborated, which must give no black box.  No
# platform is needed here; it is needed by v++ --link, which implements the kernel inside the shell.
set script_dir [file dirname [file normalize [info script]]]
source "$script_dir/u50_common.tcl"
cf_parse_args $argv {src "" out "" part "" xo "" regs "" threads 8}
set_param general.maxThreads $CF(threads)

create_project -force kernel_pack "$CF(out)/project" -part $CF(part)
set fh [open "$CF(out)/files.txt" r]
set files {}
foreach f [split [string trim [read $fh]] "\n"] { lappend files "$CF(src)/$f" }
close $fh
add_files -norecurse $files
set_property file_type SystemVerilog [get_files -filter {FILE_TYPE == Verilog}]   ;# read_verilog -sv in the build
set headers [get_files -quiet -filter {NAME =~ "*.vi" || NAME =~ "*.vh" || NAME =~ "*.svh"}]
if {[llength $headers]} { set_property file_type "Verilog Header" $headers }
set_property top cacheflex_top [current_fileset]
set_property source_mgmt_mode None [current_project]

ipx::package_project -root_dir "$CF(out)/ip" -vendor cacheflex -library kernel -taxonomy /KernelIP -import_files -set_current true
set core [ipx::current_core]
foreach p [ipx::get_user_parameters -of_objects $core] { ipx::remove_user_parameter [get_property NAME $p] $core }
set_property sdx_kernel true $core
set_property sdx_kernel_type rtl $core
set_property supported_families {} $core
set_property auto_family_support_level level_2 $core
foreach b {s_axi_control m_axi_hbm} {
  if {[llength [ipx::get_bus_interfaces $b -of_objects $core]] != 1} { error "bus interface $b was not inferred" }
  ipx::associate_bus_interfaces -busif $b -clock ap_clk $core
}
# the platform chooses the kernel clock: a fixed FREQ_HZ would make the link fail
set clk [ipx::get_bus_interfaces ap_clk -of_objects $core]
foreach p [ipx::get_bus_parameters -quiet FREQ_HZ -of_objects $clk] { ipx::remove_bus_parameter FREQ_HZ $clk }

set map [ipx::get_memory_maps s_axi_control -of_objects $core]
set blk [lindex [ipx::get_address_blocks -of_objects $map] 0]
foreach r [split $CF(regs) ";"] {
  lassign [split $r ":"] name offset bits desc
  set reg [ipx::add_register $name $blk]
  set_property description $desc $reg
  set_property address_offset $offset $reg
  set_property size $bits $reg
  if {$name in {IMAGE_ADDR RESULT_ADDR}} {
    set_property value m_axi_hbm [ipx::add_register_parameter ASSOCIATED_BUSIF $reg]
  }
}
ipx::update_checksums $core
set errors [ipx::check_integrity -kernel -xrt $core]
ipx::save_core $core

file delete -force $CF(xo)
package_xo -xo_path $CF(xo) -kernel_name cacheflex_top -ip_directory "$CF(out)/ip" -ctrl_protocol user_managed
set buses {}
foreach b [ipx::get_bus_interfaces -of_objects $core] { lappend buses [get_property NAME $b] }
close_project

create_project -force kernel_check "$CF(out)/check" -part $CF(part)
set_property ip_repo_paths "$CF(out)/ip" [current_project]
update_ip_catalog
create_ip -vendor cacheflex -library kernel -name cacheflex_top -module_name kernel_check
generate_target synthesis [get_ips kernel_check]
synth_design -rtl -top kernel_check -mode out_of_context -name kernel_rtl
# an input-only checker (store_buffer_debug) is empty after elaboration and counts as a black box although nothing
# is missing: only a cell that should drive something is one (a module that is not found is an error anyway)
set bb {}
set sinks {}
foreach c [get_cells -hierarchical -quiet -filter {IS_BLACKBOX == 1}] {
  if {[llength [get_pins -quiet -of_objects $c -filter {DIRECTION != IN}]]} { lappend bb $c } else { lappend sinks $c }
}
cf_write_json "$CF(out)/facts_xo.json" [list \
  [list integrity $errors str] [list vivado_version [version -short] str] [list bus_interfaces [cf_json_list $buses] raw] \
  [list elaborated_cells [llength [get_cells -hierarchical]] num] \
  [list chip_top [llength [get_cells -hierarchical -quiet -filter {REF_NAME =~ "ChipTop*" || ORIG_REF_NAME =~ "ChipTop*"}]] num] \
  [list black_boxes [llength $bb] num] [list black_box_cells [cf_json_list $bb] raw] \
  [list empty_input_only_cells [cf_json_list $sinks] raw]]
if {[llength $bb]} { error "the packaged kernel elaborates with [llength $bb] black boxes" }
close_project
puts "CF_U50_PACKAGE_DONE"
