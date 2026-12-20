// cf_u50_cattrip_safe.sv - mandatory HBM_CATTRIP_LS drive (U50_FPGA_HOST_SPEC.md BOARD-007..010,
// ALV-001..009; AMD UG1371).
//
// HAS_HBM_IP = 1: the design instantiates the HBM IP, so HBM_CATTRIP_LS = DRAM_0_STAT_CATTRIP |
//                 DRAM_1_STAT_CATTRIP (either HBM stack over its catastrophic temperature trips the
//                 card's power-down logic).
// HAS_HBM_IP = 0: no HBM IP in this design: HBM_CATTRIP_LS is explicitly driven low.
// The output is driven by exactly one continuous assignment in every configuration (never floating,
// never multiply driven).  It is a pure combinational, clockless safety path: no register, reset or
// enable may gate it.  Under Flow A (Vitis kernel in the XDMA static shell) the static shell owns the
// HBM IP and the HBM_CATTRIP_LS pin, so the kernel must not connect this output to the pin; under
// Flow B the board top maps it to package pin J18 (fpga/u50/xdc/*_board.xdc).
// fpga/u50/scripts/audit_xdc_cattrip.py checks this file, the XDC pin constraint and single ownership.
module cf_u50_cattrip_safe #(
  parameter bit HAS_HBM_IP = 1'b1
) (
  input  logic dram_0_stat_cattrip,
  input  logic dram_1_stat_cattrip,
  output logic hbm_cattrip_ls
);

  if (HAS_HBM_IP) begin : g_hbm_ip
    assign hbm_cattrip_ls = dram_0_stat_cattrip | dram_1_stat_cattrip;
  end else begin : g_no_hbm_ip
    assign hbm_cattrip_ls = 1'b0;
    // HBM stack status inputs are not connected without the HBM IP
    wire unused_stat = dram_0_stat_cattrip ^ dram_1_stat_cattrip;
  end

endmodule
