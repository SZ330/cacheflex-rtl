# u50lv_A-U50-P00G-LV-G.xdc - board pin constraints, low-voltage Alveo U50LV.
# SKU: A-U50-P00G-LV-G    part: XCU50-FSVH2104-2LV-E   (U50_FPGA_HOST_SPEC.md BOARD-001)
#
# Flow B (board-aware Vivado top, UG1371) ONLY.  Under Flow A the XDMA/XRT static shell owns
# HBM_CATTRIP_LS: never apply this file to a Vitis kernel, never create a second driver.
# HBM_CATTRIP_LS (AMD UG1371, pin J18): the top must OR DRAM_0_STAT_CATTRIP | DRAM_1_STAT_CATTRIP onto it
# when HBM IP is instantiated, or drive it Low without HBM IP (cf_u50_cattrip_safe); never floating.
# Only the CATTRIP pin is listed: every other board pin must be merged from the official AMD U50 XDC of
# the installed U50LV board files (verify its checksum, BOARD-002..006).  U50 and U50LV shells, clocks
# and power limits are not interchangeable (BOARD-001).  IOSTANDARD / PULLDOWN follow the AMD
# Alveo master XDC convention for this pin (bank 68 is a 1.8 V HP bank) - re-check against the official
# XDC before sign-off.  fpga/u50/tcl/audit_board_xdc.tcl places it on the part; audit_xdc_cattrip.py
# checks it statically.
set_property PACKAGE_PIN J18 [get_ports HBM_CATTRIP_LS]
set_property IOSTANDARD LVCMOS18 [get_ports HBM_CATTRIP_LS]
set_property PULLDOWN TRUE [get_ports HBM_CATTRIP_LS]
