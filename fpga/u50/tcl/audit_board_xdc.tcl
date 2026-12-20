# audit_board_xdc.tcl - place the Flow B CATTRIP-safe top (rtl/board/cf_u50_flowb_safe_top.sv) with a
# board XDC on its Vivado part and record the HBM_CATTRIP_LS facts from the part database
# (VERIFICATION_SPEC.md U50-B02/B03 static half, U50-P01..P07 CATTRIP/XDC audit).
#
#   vivado -mode batch -source fpga/u50/tcl/audit_board_xdc.tcl -tclargs root=<repo> out=<dir> \
#          part=<xcu50-fsvh2104-2-e|xcu50-fsvh2104-2lv-e> xdc=<board xdc> [threads=8]
set script_dir [file dirname [file normalize [info script]]]
source "$script_dir/u50_common.tcl"
cf_parse_args $argv {root "" out "" part "" xdc "" threads 8}

set_param general.maxThreads $CF(threads)
file mkdir $CF(out)
read_verilog -sv [list "$CF(root)/fpga/u50/rtl/cf_u50_cattrip_safe.sv" "$CF(root)/fpga/u50/rtl/board/cf_u50_flowb_safe_top.sv"]
read_xdc $CF(xdc)
synth_design -top cf_u50_flowb_safe_top -part $CF(part)
opt_design
place_design
report_io -file "$CF(out)/io_placed.rpt"
report_drc -file "$CF(out)/drc_placed.rpt"

set port [get_ports HBM_CATTRIP_LS]
set pin  [get_property PACKAGE_PIN $port]
set pp   [get_package_pins $pin]
set bank [get_property BANK $pp]
set bank_type [get_property BANK_TYPE [get_iobanks $bank]]
set site [get_property LOC $port]
# the driver of the pad: an output buffer whose input is the constant 0 of cf_u50_cattrip_safe
set obuf [get_cells -quiet -of_objects [get_nets -of_objects $port] -filter {REF_NAME =~ OBUF*}]
set obuf_in "unknown"
if {[llength $obuf] == 1} {
  set drv [get_cells -quiet -of_objects [get_pins -leaf -of_objects [get_nets -of_objects [get_pins $obuf/I]] -filter {DIRECTION == OUT}]]
  set obuf_in [expr {[llength $drv] ? [get_property REF_NAME $drv] : "none"}]
}
set slr "unknown"
catch { set slr [get_property NAME [get_slrs -of_objects [get_sites $site]]] }
set drc_err 0
foreach v [get_drc_violations -quiet] { if {[get_property SEVERITY $v] in {Error {Critical Warning}}} { incr drc_err } }
cf_write_json "$CF(out)/board_xdc_facts.json" [list \
  [list part [get_property PART [current_design]] str] \
  [list xdc [file tail $CF(xdc)] str] \
  [list port HBM_CATTRIP_LS str] \
  [list package_pin $pin str] \
  [list pin_name [get_property PIN_FUNC $pp] str] \
  [list bank $bank str] \
  [list bank_type $bank_type str] \
  [list diff_pair_pin [get_property DIFF_PAIR_PIN $pp] str] \
  [list site $site str] \
  [list slr $slr str] \
  [list iostandard [get_property IOSTANDARD $port] str] \
  [list pulltype [get_property PULLTYPE $port] str] \
  [list is_fixed [get_property IS_LOC_FIXED $port] str] \
  [list driver_buffers [llength $obuf] num] \
  [list driver_input $obuf_in str] \
  [list drc_errors_or_critical $drc_err num] \
  [list vivado_version [version -short] str]]
puts "CF_U50_BOARD_XDC_DONE part=$CF(part)"
