// cf_u50_flowb_safe_top.sv - minimal Flow B (board-aware Vivado top, UG1371) image that instantiates no
// HBM IP and therefore drives HBM_CATTRIP_LS (pin J18) Low through cf_u50_cattrip_safe
// (U50_FPGA_HOST_SPEC.md BOARD-007..010).  It is the reference for how any Flow B top must own the pin
// and is the design fpga/u50/tcl/audit_board_xdc.tcl places on XCU50-FSVH2104-2-E and -2LV-E to check
// the board XDCs (fpga/u50/xdc/board/) against the Vivado part database.  Under Flow A the XDMA static
// shell owns HBM_CATTRIP_LS and this top / those XDCs must not be used (never a second driver).
module cf_u50_flowb_safe_top (
  output logic HBM_CATTRIP_LS
);
  cf_u50_cattrip_safe #(.HAS_HBM_IP(1'b0)) u_cattrip (
    .dram_0_stat_cattrip (1'b0),
    .dram_1_stat_cattrip (1'b0),
    .hbm_cattrip_ls      (HBM_CATTRIP_LS)
  );
endmodule
