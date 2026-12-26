// cacheflex_top.sv - the Vitis RTL kernel of the U50 build (Flow A, U50_FPGA_HOST_SPEC.md BOARD-002..006).
//
// This is the kernel name the host library opens (host/src/u50_xrt_impl.cpp).  It exposes only what a Vitis
// platform can connect - ap_clk, ap_rst_n, s_axi_control, m_axi_hbm - and ties off the board
// sideband of cf_u50_shell_top:
//   hbm_cal_done = 1         the platform calibrates HBM before a kernel can be started;
//   dram_*_stat_cattrip = 0  the platform's static shell watches the HBM temperature and owns the
//                            HBM_CATTRIP_LS pin; the kernel has no HBM IP and must not drive that pin.
// It has no interrupt pin, which Vitis leaves optional: the host polls STATUS and IRQ_STATUS, and in the locked part of
// the U50 platform the first flip-flop that samples the pin has no ASYNC_REG, so report_cdc finds a CDC-2 there whatever
// the kernel does (BUILD-07b accepts none).
// The defaults are those of the packaged SoC kernel; run_u50_soc.py package sets VLEN_BITS / CF_ENABLE.
module cacheflex_top #(
  parameter int unsigned VLEN_BITS                  = 128,
  parameter bit          CF_ENABLE                  = 1'b0,
  parameter int unsigned GUEST_KIND                 = 1,
  parameter int unsigned C_S_AXI_CONTROL_ADDR_WIDTH = 12,
  parameter int unsigned C_M_AXI_HBM_ADDR_WIDTH     = 64,
  parameter int unsigned C_M_AXI_HBM_DATA_WIDTH     = 64,
  parameter int unsigned C_M_AXI_HBM_ID_WIDTH       = 4,
  parameter logic [63:0] DRAM_SIZE                  = 64'h1000_0000
) (
  input  logic                                ap_clk,
  input  logic                                ap_rst_n,
  // AXI4-Lite control slave (HREG-MAP-1 at HOST_REG_BASE)
  input  logic                                s_axi_control_awvalid,
  output logic                                s_axi_control_awready,
  input  logic [C_S_AXI_CONTROL_ADDR_WIDTH-1:0] s_axi_control_awaddr,
  input  logic                                s_axi_control_wvalid,
  output logic                                s_axi_control_wready,
  input  logic [31:0]                         s_axi_control_wdata,
  input  logic [3:0]                          s_axi_control_wstrb,
  output logic                                s_axi_control_bvalid,
  input  logic                                s_axi_control_bready,
  output logic [1:0]                          s_axi_control_bresp,
  input  logic                                s_axi_control_arvalid,
  output logic                                s_axi_control_arready,
  input  logic [C_S_AXI_CONTROL_ADDR_WIDTH-1:0] s_axi_control_araddr,
  output logic                                s_axi_control_rvalid,
  input  logic                                s_axi_control_rready,
  output logic [31:0]                         s_axi_control_rdata,
  output logic [1:0]                          s_axi_control_rresp,
  // AXI4 HBM master (HBM device addresses)
  output logic [C_M_AXI_HBM_ID_WIDTH-1:0]     m_axi_hbm_awid,
  output logic [C_M_AXI_HBM_ADDR_WIDTH-1:0]   m_axi_hbm_awaddr,
  output logic [7:0]                          m_axi_hbm_awlen,
  output logic [2:0]                          m_axi_hbm_awsize,
  output logic [1:0]                          m_axi_hbm_awburst,
  output logic [3:0]                          m_axi_hbm_awcache,
  output logic [2:0]                          m_axi_hbm_awprot,
  output logic                                m_axi_hbm_awvalid,
  input  logic                                m_axi_hbm_awready,
  output logic [C_M_AXI_HBM_DATA_WIDTH-1:0]   m_axi_hbm_wdata,
  output logic [C_M_AXI_HBM_DATA_WIDTH/8-1:0] m_axi_hbm_wstrb,
  output logic                                m_axi_hbm_wlast,
  output logic                                m_axi_hbm_wvalid,
  input  logic                                m_axi_hbm_wready,
  input  logic [C_M_AXI_HBM_ID_WIDTH-1:0]     m_axi_hbm_bid,
  input  logic [1:0]                          m_axi_hbm_bresp,
  input  logic                                m_axi_hbm_bvalid,
  output logic                                m_axi_hbm_bready,
  output logic [C_M_AXI_HBM_ID_WIDTH-1:0]     m_axi_hbm_arid,
  output logic [C_M_AXI_HBM_ADDR_WIDTH-1:0]   m_axi_hbm_araddr,
  output logic [7:0]                          m_axi_hbm_arlen,
  output logic [2:0]                          m_axi_hbm_arsize,
  output logic [1:0]                          m_axi_hbm_arburst,
  output logic [3:0]                          m_axi_hbm_arcache,
  output logic [2:0]                          m_axi_hbm_arprot,
  output logic                                m_axi_hbm_arvalid,
  input  logic                                m_axi_hbm_arready,
  input  logic [C_M_AXI_HBM_ID_WIDTH-1:0]     m_axi_hbm_rid,
  input  logic [C_M_AXI_HBM_DATA_WIDTH-1:0]   m_axi_hbm_rdata,
  input  logic [1:0]                          m_axi_hbm_rresp,
  input  logic                                m_axi_hbm_rlast,
  input  logic                                m_axi_hbm_rvalid,
  output logic                                m_axi_hbm_rready
);

  cf_u50_shell_top #(
    .VLEN_BITS                  (VLEN_BITS),
    .CF_ENABLE                  (CF_ENABLE),
    .GUEST_KIND                 (GUEST_KIND),
    .HAS_HBM_IP                 (1'b0),
    .C_S_AXI_CONTROL_ADDR_WIDTH (C_S_AXI_CONTROL_ADDR_WIDTH),
    .C_M_AXI_HBM_ADDR_WIDTH     (C_M_AXI_HBM_ADDR_WIDTH),
    .C_M_AXI_HBM_DATA_WIDTH     (C_M_AXI_HBM_DATA_WIDTH),
    .C_M_AXI_HBM_ID_WIDTH       (C_M_AXI_HBM_ID_WIDTH),
    .DRAM_SIZE                  (DRAM_SIZE)
  ) u_shell (
    .ap_clk                (ap_clk),
    .ap_rst_n              (ap_rst_n),
    .s_axi_control_awvalid (s_axi_control_awvalid),
    .s_axi_control_awready (s_axi_control_awready),
    .s_axi_control_awaddr  (s_axi_control_awaddr),
    .s_axi_control_wvalid  (s_axi_control_wvalid),
    .s_axi_control_wready  (s_axi_control_wready),
    .s_axi_control_wdata   (s_axi_control_wdata),
    .s_axi_control_wstrb   (s_axi_control_wstrb),
    .s_axi_control_bvalid  (s_axi_control_bvalid),
    .s_axi_control_bready  (s_axi_control_bready),
    .s_axi_control_bresp   (s_axi_control_bresp),
    .s_axi_control_arvalid (s_axi_control_arvalid),
    .s_axi_control_arready (s_axi_control_arready),
    .s_axi_control_araddr  (s_axi_control_araddr),
    .s_axi_control_rvalid  (s_axi_control_rvalid),
    .s_axi_control_rready  (s_axi_control_rready),
    .s_axi_control_rdata   (s_axi_control_rdata),
    .s_axi_control_rresp   (s_axi_control_rresp),
    .m_axi_hbm_awid        (m_axi_hbm_awid),
    .m_axi_hbm_awaddr      (m_axi_hbm_awaddr),
    .m_axi_hbm_awlen       (m_axi_hbm_awlen),
    .m_axi_hbm_awsize      (m_axi_hbm_awsize),
    .m_axi_hbm_awburst     (m_axi_hbm_awburst),
    .m_axi_hbm_awcache     (m_axi_hbm_awcache),
    .m_axi_hbm_awprot      (m_axi_hbm_awprot),
    .m_axi_hbm_awvalid     (m_axi_hbm_awvalid),
    .m_axi_hbm_awready     (m_axi_hbm_awready),
    .m_axi_hbm_wdata       (m_axi_hbm_wdata),
    .m_axi_hbm_wstrb       (m_axi_hbm_wstrb),
    .m_axi_hbm_wlast       (m_axi_hbm_wlast),
    .m_axi_hbm_wvalid      (m_axi_hbm_wvalid),
    .m_axi_hbm_wready      (m_axi_hbm_wready),
    .m_axi_hbm_bid         (m_axi_hbm_bid),
    .m_axi_hbm_bresp       (m_axi_hbm_bresp),
    .m_axi_hbm_bvalid      (m_axi_hbm_bvalid),
    .m_axi_hbm_bready      (m_axi_hbm_bready),
    .m_axi_hbm_arid        (m_axi_hbm_arid),
    .m_axi_hbm_araddr      (m_axi_hbm_araddr),
    .m_axi_hbm_arlen       (m_axi_hbm_arlen),
    .m_axi_hbm_arsize      (m_axi_hbm_arsize),
    .m_axi_hbm_arburst     (m_axi_hbm_arburst),
    .m_axi_hbm_arcache     (m_axi_hbm_arcache),
    .m_axi_hbm_arprot      (m_axi_hbm_arprot),
    .m_axi_hbm_arvalid     (m_axi_hbm_arvalid),
    .m_axi_hbm_arready     (m_axi_hbm_arready),
    .m_axi_hbm_rid         (m_axi_hbm_rid),
    .m_axi_hbm_rdata       (m_axi_hbm_rdata),
    .m_axi_hbm_rresp       (m_axi_hbm_rresp),
    .m_axi_hbm_rlast       (m_axi_hbm_rlast),
    .m_axi_hbm_rvalid      (m_axi_hbm_rvalid),
    .m_axi_hbm_rready      (m_axi_hbm_rready),
    /* verilator lint_off SYMRSVDWORD */ /* verilator lint_off PINCONNECTEMPTY */
    .interrupt             (),
    /* verilator lint_on PINCONNECTEMPTY */ /* verilator lint_on SYMRSVDWORD */
    .hbm_cal_done               (1'b1),
    .dram_0_stat_cattrip        (1'b0),
    .dram_1_stat_cattrip        (1'b0),
    /* verilator lint_off PINCONNECTEMPTY */
    .hbm_cattrip_ls             ()
    /* verilator lint_on PINCONNECTEMPTY */
  );

endmodule
