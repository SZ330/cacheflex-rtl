// cf_u50_shell_top.sv - AMD Alveo U50 platform wrapper for the Ocelot/CacheFlex guest
// (U50_FPGA_HOST_SPEC.md sections 1-3, MICROARCH_HW_SPEC.md section 4 MEM-012..017).
//
// Flow A (preferred, BOARD-002..006): a Vitis RTL kernel with ap_ctrl_none control
// (HOST_REG_BASE = 0x0000), one AXI4-Lite control slave (s_axi_control, HREG-MAP-1) and one AXI4 HBM
// master (m_axi_hbm) - port names follow the Vitis RTL kernel conventions (ap_clk, ap_rst_n
// synchronous active-low, interrupt).  The sideband ports serve Flow B / board integration:
//   hbm_cal_done            asynchronous HBM calibration-complete level (Flow A: tie 1, the shell
//                           calibrates HBM before a kernel can be started);
//   dram_{0,1}_stat_cattrip asynchronous HBM catastrophic-temperature flags from the HBM IP;
//   hbm_cattrip_ls          board pin HBM_CATTRIP_LS (J18) driver, see cf_u50_cattrip_safe.  With
//                           HAS_HBM_IP = 0 it is driven low; under Flow A it stays unconnected because
//                           the XDMA static shell owns the pin (never a second driver).
// Inside: cf_u50_hreg_ctrl (registers, START validation, watchdog, quiesce), cf_u50_hbm_guard (range /
// 4 KiB guard and AXI isolation in front of HBM), cf_u50_cattrip_safe, two cf_u50_axi_slice register
// slices for the SLR1 -> SLR0 crossing (guest side u_slr_guest, HBM side u_slr_hbm), the run-control
// crossing registers (u_xreg_to_guest in SLR1, u_xreg_from_guest in SLR0), and the guest
// attached through the guest port (run control + one AXI4 master in guest physical addresses):
//   GUEST_KIND 0: cf_u50_guest_stub, the CFMG scripted guest (no RISC-V core: CAPABILITIES advertise no
//                 RVV, no CacheFlex SPM and no precise vector traps, whatever VLEN_BITS / CF_ENABLE say);
//   GUEST_KIND 1: cf_u50_ocelot_guest, the Phase 1-2 Ocelot BL/CF SoC (Chipyard export).  Needs the SoC file
//                 list (fpga/u50/scripts/soc_filelist.py), the define CF_U50_SOC_GUEST, a 64-bit HBM data
//                 width, an ID width of at least 4 and DRAM_SIZE = 256 MiB (what the export decodes);
//                 without the define elaboration fails instead of producing a black box.
// HBM_READY = synchronized hbm_cal_done and no CATTRIP; the guest is held in reset until a START is
// accepted, which requires HBM_READY (HREG-01).
module cf_u50_shell_top
  import cf_u50_hreg_pkg::*;
#(
  parameter int unsigned VLEN_BITS                  = 512,
  parameter bit          CF_ENABLE                  = 1'b1,
  parameter int unsigned GUEST_KIND                 = 0,
  parameter int unsigned HOST_REG_BASE              = HOST_REG_BASE_FLOW_A_AP_CTRL_NONE,
  parameter bit          HAS_HBM_IP                 = 1'b0,
  parameter int unsigned C_S_AXI_CONTROL_ADDR_WIDTH = 12,
  parameter int unsigned C_M_AXI_HBM_ADDR_WIDTH     = 64,
  parameter int unsigned C_M_AXI_HBM_DATA_WIDTH     = 256,
  parameter int unsigned C_M_AXI_HBM_ID_WIDTH       = 1,
  parameter logic [63:0] DRAM_SIZE                  = MM_DRAM_SIZE_U50_BOARD_BARE_METAL,
  parameter logic [63:0] HBM_BASE                   = 64'h0,
  parameter int unsigned HBM_MAX_OUTSTANDING        = 16,
  parameter int unsigned HBM_RESP_TIMEOUT           = 1 << 20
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
  output logic                                m_axi_hbm_rready,
  /* verilator lint_off SYMRSVDWORD */  // Vitis RTL kernel interrupt port name
  output logic                                interrupt,
  /* verilator lint_on SYMRSVDWORD */
  // board / HBM sideband (asynchronous)
  input  logic                                hbm_cal_done,
  input  logic                                dram_0_stat_cattrip,
  input  logic                                dram_1_stat_cattrip,
  output logic                                hbm_cattrip_ls
);

  localparam bit GUEST_IS_STUB = (GUEST_KIND == 0);

  if (!vlen_bits_legal(VLEN_BITS)) begin : g_bad_vlen
    $error("cf_u50_shell_top: VLEN_BITS=%0d is not one of 128/256/512/1024/2048", VLEN_BITS);
  end
  if (GUEST_KIND > 1) begin : g_bad_guest
    $error("cf_u50_shell_top: GUEST_KIND=%0d is not one of 0 (CFMG stub) / 1 (Ocelot SoC)", GUEST_KIND);
  end
`ifndef CF_U50_SOC_GUEST
  if (GUEST_KIND == 1) begin : g_no_guest
    $error("cf_u50_shell_top: GUEST_KIND=1 (Ocelot SoC) needs the SoC file list and CF_U50_SOC_GUEST defined");
  end
`endif

  // CAPABILITIES describe the hardware actually present behind the guest port
  localparam logic [31:0] CAPABILITIES =
      (32'(!GUEST_IS_STUB) << HREG_CAP_RVV)
    | (32'(!GUEST_IS_STUB && CF_ENABLE) << HREG_CAP_CACHEFLEX_SPM)
    | (32'd1 << HREG_CAP_HBM)
    | (32'd1 << HREG_CAP_COUNTERS)
    | (32'd1 << HREG_CAP_GUEST_RESET)
    | (32'(!GUEST_IS_STUB) << HREG_CAP_PRECISE_VECTOR_TRAPS);

  // ------------------------------------------------------------------ reset, sideband synchronizers
  logic rst_n_q;
  always_ff @(posedge ap_clk) rst_n_q <= ap_rst_n;

  logic cattrip_any, cal_done_s, cattrip_s;
  cf_u50_cattrip_safe #(.HAS_HBM_IP(HAS_HBM_IP)) u_cattrip (
    .dram_0_stat_cattrip (dram_0_stat_cattrip),
    .dram_1_stat_cattrip (dram_1_stat_cattrip),
    .hbm_cattrip_ls      (cattrip_any)
  );
  assign hbm_cattrip_ls = cattrip_any;

  cf_u50_sync #(.STAGES(2), .RESET_VALUE(1'b0)) u_sync_cal (
    .clk (ap_clk), .rst_n (rst_n_q), .d_async (hbm_cal_done), .q (cal_done_s)
  );
  cf_u50_sync #(.STAGES(2), .RESET_VALUE(1'b1)) u_sync_cattrip (
    .clk (ap_clk), .rst_n (rst_n_q), .d_async (cattrip_any), .q (cattrip_s)
  );
  logic hbm_ready_q;
  always_ff @(posedge ap_clk) hbm_ready_q <= rst_n_q && cal_done_s && !cattrip_s;

  // ------------------------------------------------------------------ control block
  logic        guest_rst_n, guest_done, guest_fault, guest_fault_pend, guest_hb, guest_spm_en;
  logic [63:0] g_entry, g_img_addr, g_img_size, g_res_addr, g_fault_pc, g_pc;
  logic [31:0] g_res_size, g_run_id, g_sum;
  logic [7:0]  g_fault_code, g_spm_rd, g_spm_wr;
  logic        axi_isolate, axi_idle, axi_err, axi_violation_unused;  // violations also pulse axi_err
  logic [31:0] hbm_bytes;

  cf_u50_hreg_ctrl #(
    .VLEN_BITS (VLEN_BITS), .CAPABILITIES (CAPABILITIES), .HOST_REG_BASE (HOST_REG_BASE),
    .CTRL_ADDR_W (C_S_AXI_CONTROL_ADDR_WIDTH), .DRAM_BASE (MM_DRAM_BASE), .DRAM_SIZE (DRAM_SIZE),
    .ADDR_ALIGN_LOG2 (12), .SPM_INC_W (8), .BYTES_INC_W (32)
  ) u_hreg (
    .clk (ap_clk), .rst_n (rst_n_q),
    .s_axil_awaddr (s_axi_control_awaddr), .s_axil_awvalid (s_axi_control_awvalid),
    .s_axil_awready (s_axi_control_awready), .s_axil_wdata (s_axi_control_wdata),
    .s_axil_wstrb (s_axi_control_wstrb), .s_axil_wvalid (s_axi_control_wvalid),
    .s_axil_wready (s_axi_control_wready), .s_axil_bresp (s_axi_control_bresp),
    .s_axil_bvalid (s_axi_control_bvalid), .s_axil_bready (s_axi_control_bready),
    .s_axil_araddr (s_axi_control_araddr), .s_axil_arvalid (s_axi_control_arvalid),
    .s_axil_arready (s_axi_control_arready), .s_axil_rdata (s_axi_control_rdata),
    .s_axil_rresp (s_axi_control_rresp), .s_axil_rvalid (s_axi_control_rvalid),
    .s_axil_rready (s_axi_control_rready), .irq_o (interrupt),
    .hbm_ready_i (hbm_ready_q),
    .guest_rst_n_o (guest_rst_n), .guest_entry_pc_o (g_entry), .guest_image_addr_o (g_img_addr),
    .guest_image_size_o (g_img_size), .guest_result_addr_o (g_res_addr), .guest_result_size_o (g_res_size),
    .guest_run_id_o (g_run_id), .guest_done_i (guest_done), .guest_checksum_i (g_sum),
    .guest_fault_i (guest_fault), .guest_fault_pend_i (guest_fault_pend), .guest_fault_code_i (g_fault_code), .guest_fault_pc_i (g_fault_pc),
    .guest_pc_i (g_pc), .guest_heartbeat_i (guest_hb), .guest_spm_enabled_i (guest_spm_en),
    .guest_spm_reads_i (g_spm_rd), .guest_spm_writes_i (g_spm_wr),
    .axi_isolate_o (axi_isolate), .axi_idle_i (axi_idle), .axi_err_i (axi_err), .hbm_bytes_i (hbm_bytes)
  );

  // ------------------------------------------------------------------ guest run control across the SLRs
  // u_xreg_to_guest (SLR1) and u_xreg_from_guest (SLR0) terminate every run-control net on the receiving
  // side, one cycle each way.  The guest therefore leaves / enters reset one cycle after the guard isolates
  // / opens; anything it emits in that cycle dies in the SLR0 slice, which is reset with the undelayed
  // guest_rst_n.
  localparam int unsigned TO_GUEST_W   = 1 + 4 * 64 + 2 * 32;
  localparam int unsigned FROM_GUEST_W = 1 + 32 + 1 + 1 + 8 + 64 + 64 + 1 + 1 + 8 + 8;
  logic        gx_rst_n;                                  // guest reset, SLR1 copy
  logic [63:0] gx_entry, gx_img_addr, gx_img_size, gx_res_addr;
  logic [31:0] gx_res_size, gx_run_id;
  logic        gs_done, gs_fault, gs_fault_pend, gs_hb, gs_spm_en;       // guest outputs before the crossing
  logic [63:0] gs_fault_pc, gs_pc;
  logic [31:0] gs_sum;
  logic [7:0]  gs_fault_code, gs_spm_rd, gs_spm_wr;

  cf_u50_xreg #(.W (TO_GUEST_W)) u_xreg_to_guest (
    .clk (ap_clk),
    .d   ({guest_rst_n, g_entry, g_img_addr, g_img_size, g_res_addr, g_res_size, g_run_id}),
    .q   ({gx_rst_n, gx_entry, gx_img_addr, gx_img_size, gx_res_addr, gx_res_size, gx_run_id})
  );
  cf_u50_xreg #(.W (FROM_GUEST_W)) u_xreg_from_guest (
    .clk (ap_clk),
    .d   ({gs_done, gs_sum, gs_fault, gs_fault_pend, gs_fault_code, gs_fault_pc, gs_pc, gs_hb, gs_spm_en, gs_spm_rd, gs_spm_wr}),
    .q   ({guest_done, g_sum, guest_fault, guest_fault_pend, g_fault_code, g_fault_pc, g_pc, guest_hb, guest_spm_en, g_spm_rd, g_spm_wr})
  );

  // ------------------------------------------------------------------ guest AXI master -> SLR crossing -> guard -> HBM
  // The guest (SLR1, next to the future Ocelot core) reaches the guard (SLR0, next to HBM) through two
  // fully registered slices, one on each side of the SLR boundary (u50_slr_pblocks.xdc).  Both slices are
  // reset with the guest: anything they hold when a run stops is dropped, while the guard isolates and
  // completes whatever was already issued to HBM.
  localparam int unsigned DW = C_M_AXI_HBM_DATA_WIDTH;
  localparam int unsigned IW = C_M_AXI_HBM_ID_WIDTH;
  // g_*: guest <-> SLR1 slice, x_*: SLR1 slice <-> SLR0 slice, h_*: SLR0 slice <-> guard
  logic [IW-1:0] g_awid; logic [64-1:0] g_awaddr; logic [8-1:0] g_awlen; logic [3-1:0] g_awsize;
  logic [2-1:0] g_awburst; logic [4-1:0] g_awcache; logic [3-1:0] g_awprot; logic g_awvalid;
  logic g_awready; logic [DW-1:0] g_wdata; logic [DW/8-1:0] g_wstrb; logic g_wlast;
  logic g_wvalid; logic g_wready; logic [IW-1:0] g_bid; logic [2-1:0] g_bresp;
  logic g_bvalid; logic g_bready; logic [IW-1:0] g_arid; logic [64-1:0] g_araddr;
  logic [8-1:0] g_arlen; logic [3-1:0] g_arsize; logic [2-1:0] g_arburst; logic [4-1:0] g_arcache;
  logic [3-1:0] g_arprot; logic g_arvalid; logic g_arready; logic [IW-1:0] g_rid;
  logic [DW-1:0] g_rdata; logic [2-1:0] g_rresp; logic g_rlast; logic g_rvalid;
  logic g_rready;
  logic [IW-1:0] x_awid; logic [64-1:0] x_awaddr; logic [8-1:0] x_awlen; logic [3-1:0] x_awsize;
  logic [2-1:0] x_awburst; logic [4-1:0] x_awcache; logic [3-1:0] x_awprot; logic x_awvalid;
  logic x_awready; logic [DW-1:0] x_wdata; logic [DW/8-1:0] x_wstrb; logic x_wlast;
  logic x_wvalid; logic x_wready; logic [IW-1:0] x_bid; logic [2-1:0] x_bresp;
  logic x_bvalid; logic x_bready; logic [IW-1:0] x_arid; logic [64-1:0] x_araddr;
  logic [8-1:0] x_arlen; logic [3-1:0] x_arsize; logic [2-1:0] x_arburst; logic [4-1:0] x_arcache;
  logic [3-1:0] x_arprot; logic x_arvalid; logic x_arready; logic [IW-1:0] x_rid;
  logic [DW-1:0] x_rdata; logic [2-1:0] x_rresp; logic x_rlast; logic x_rvalid;
  logic x_rready;
  logic [IW-1:0] h_awid; logic [64-1:0] h_awaddr; logic [8-1:0] h_awlen; logic [3-1:0] h_awsize;
  logic [2-1:0] h_awburst; logic [4-1:0] h_awcache; logic [3-1:0] h_awprot; logic h_awvalid;
  logic h_awready; logic [DW-1:0] h_wdata; logic [DW/8-1:0] h_wstrb; logic h_wlast;
  logic h_wvalid; logic h_wready; logic [IW-1:0] h_bid; logic [2-1:0] h_bresp;
  logic h_bvalid; logic h_bready; logic [IW-1:0] h_arid; logic [64-1:0] h_araddr;
  logic [8-1:0] h_arlen; logic [3-1:0] h_arsize; logic [2-1:0] h_arburst; logic [4-1:0] h_arcache;
  logic [3-1:0] h_arprot; logic h_arvalid; logic h_arready; logic [IW-1:0] h_rid;
  logic [DW-1:0] h_rdata; logic [2-1:0] h_rresp; logic h_rlast; logic h_rvalid;
  logic h_rready;

  cf_u50_axi_slice #(.ADDR_W (64), .DATA_W (DW), .ID_W (IW)) u_slr_guest (
    .clk (ap_clk), .rst_n (gx_rst_n),
    .s_awid (g_awid), .s_awaddr (g_awaddr), .s_awlen (g_awlen), .s_awsize (g_awsize),
    .s_awburst (g_awburst), .s_awcache (g_awcache), .s_awprot (g_awprot), .s_awvalid (g_awvalid),
    .s_awready (g_awready), .s_wdata (g_wdata), .s_wstrb (g_wstrb), .s_wlast (g_wlast),
    .s_wvalid (g_wvalid), .s_wready (g_wready), .s_bid (g_bid), .s_bresp (g_bresp),
    .s_bvalid (g_bvalid), .s_bready (g_bready), .s_arid (g_arid), .s_araddr (g_araddr),
    .s_arlen (g_arlen), .s_arsize (g_arsize), .s_arburst (g_arburst), .s_arcache (g_arcache),
    .s_arprot (g_arprot), .s_arvalid (g_arvalid), .s_arready (g_arready), .s_rid (g_rid),
    .s_rdata (g_rdata), .s_rresp (g_rresp), .s_rlast (g_rlast), .s_rvalid (g_rvalid),
    .s_rready (g_rready),
    .m_awid (x_awid), .m_awaddr (x_awaddr), .m_awlen (x_awlen), .m_awsize (x_awsize),
    .m_awburst (x_awburst), .m_awcache (x_awcache), .m_awprot (x_awprot), .m_awvalid (x_awvalid),
    .m_awready (x_awready), .m_wdata (x_wdata), .m_wstrb (x_wstrb), .m_wlast (x_wlast),
    .m_wvalid (x_wvalid), .m_wready (x_wready), .m_bid (x_bid), .m_bresp (x_bresp),
    .m_bvalid (x_bvalid), .m_bready (x_bready), .m_arid (x_arid), .m_araddr (x_araddr),
    .m_arlen (x_arlen), .m_arsize (x_arsize), .m_arburst (x_arburst), .m_arcache (x_arcache),
    .m_arprot (x_arprot), .m_arvalid (x_arvalid), .m_arready (x_arready), .m_rid (x_rid),
    .m_rdata (x_rdata), .m_rresp (x_rresp), .m_rlast (x_rlast), .m_rvalid (x_rvalid),
    .m_rready (x_rready)
  );

  cf_u50_axi_slice #(.ADDR_W (64), .DATA_W (DW), .ID_W (IW)) u_slr_hbm (
    .clk (ap_clk), .rst_n (guest_rst_n),
    .s_awid (x_awid), .s_awaddr (x_awaddr), .s_awlen (x_awlen), .s_awsize (x_awsize),
    .s_awburst (x_awburst), .s_awcache (x_awcache), .s_awprot (x_awprot), .s_awvalid (x_awvalid),
    .s_awready (x_awready), .s_wdata (x_wdata), .s_wstrb (x_wstrb), .s_wlast (x_wlast),
    .s_wvalid (x_wvalid), .s_wready (x_wready), .s_bid (x_bid), .s_bresp (x_bresp),
    .s_bvalid (x_bvalid), .s_bready (x_bready), .s_arid (x_arid), .s_araddr (x_araddr),
    .s_arlen (x_arlen), .s_arsize (x_arsize), .s_arburst (x_arburst), .s_arcache (x_arcache),
    .s_arprot (x_arprot), .s_arvalid (x_arvalid), .s_arready (x_arready), .s_rid (x_rid),
    .s_rdata (x_rdata), .s_rresp (x_rresp), .s_rlast (x_rlast), .s_rvalid (x_rvalid),
    .s_rready (x_rready),
    .m_awid (h_awid), .m_awaddr (h_awaddr), .m_awlen (h_awlen), .m_awsize (h_awsize),
    .m_awburst (h_awburst), .m_awcache (h_awcache), .m_awprot (h_awprot), .m_awvalid (h_awvalid),
    .m_awready (h_awready), .m_wdata (h_wdata), .m_wstrb (h_wstrb), .m_wlast (h_wlast),
    .m_wvalid (h_wvalid), .m_wready (h_wready), .m_bid (h_bid), .m_bresp (h_bresp),
    .m_bvalid (h_bvalid), .m_bready (h_bready), .m_arid (h_arid), .m_araddr (h_araddr),
    .m_arlen (h_arlen), .m_arsize (h_arsize), .m_arburst (h_arburst), .m_arcache (h_arcache),
    .m_arprot (h_arprot), .m_arvalid (h_arvalid), .m_arready (h_arready), .m_rid (h_rid),
    .m_rdata (h_rdata), .m_rresp (h_rresp), .m_rlast (h_rlast), .m_rvalid (h_rvalid),
    .m_rready (h_rready)
  );

  cf_u50_hbm_guard #(
    .ADDR_W (C_M_AXI_HBM_ADDR_WIDTH), .DATA_W (DW), .ID_W (IW), .DRAM_BASE (MM_DRAM_BASE),
    .DRAM_SIZE (DRAM_SIZE), .HBM_BASE (HBM_BASE), .MAX_OUTSTANDING (HBM_MAX_OUTSTANDING),
    .RESP_TIMEOUT (HBM_RESP_TIMEOUT)
  ) u_guard (
    .clk (ap_clk), .rst_n (rst_n_q), .isolate_i (axi_isolate),
    .s_axi_awid (h_awid), .s_axi_awaddr (h_awaddr), .s_axi_awlen (h_awlen), .s_axi_awsize (h_awsize),
    .s_axi_awburst (h_awburst), .s_axi_awcache (h_awcache), .s_axi_awprot (h_awprot), .s_axi_awvalid (h_awvalid),
    .s_axi_awready (h_awready), .s_axi_wdata (h_wdata), .s_axi_wstrb (h_wstrb), .s_axi_wlast (h_wlast),
    .s_axi_wvalid (h_wvalid), .s_axi_wready (h_wready), .s_axi_bid (h_bid), .s_axi_bresp (h_bresp),
    .s_axi_bvalid (h_bvalid), .s_axi_bready (h_bready), .s_axi_arid (h_arid), .s_axi_araddr (h_araddr),
    .s_axi_arlen (h_arlen), .s_axi_arsize (h_arsize), .s_axi_arburst (h_arburst), .s_axi_arcache (h_arcache),
    .s_axi_arprot (h_arprot), .s_axi_arvalid (h_arvalid), .s_axi_arready (h_arready), .s_axi_rid (h_rid),
    .s_axi_rdata (h_rdata), .s_axi_rresp (h_rresp), .s_axi_rlast (h_rlast), .s_axi_rvalid (h_rvalid),
    .s_axi_rready (h_rready),
    .m_axi_awid (m_axi_hbm_awid), .m_axi_awaddr (m_axi_hbm_awaddr), .m_axi_awlen (m_axi_hbm_awlen), .m_axi_awsize (m_axi_hbm_awsize),
    .m_axi_awburst (m_axi_hbm_awburst), .m_axi_awcache (m_axi_hbm_awcache), .m_axi_awprot (m_axi_hbm_awprot), .m_axi_awvalid (m_axi_hbm_awvalid),
    .m_axi_awready (m_axi_hbm_awready), .m_axi_wdata (m_axi_hbm_wdata), .m_axi_wstrb (m_axi_hbm_wstrb), .m_axi_wlast (m_axi_hbm_wlast),
    .m_axi_wvalid (m_axi_hbm_wvalid), .m_axi_wready (m_axi_hbm_wready), .m_axi_bid (m_axi_hbm_bid), .m_axi_bresp (m_axi_hbm_bresp),
    .m_axi_bvalid (m_axi_hbm_bvalid), .m_axi_bready (m_axi_hbm_bready), .m_axi_arid (m_axi_hbm_arid), .m_axi_araddr (m_axi_hbm_araddr),
    .m_axi_arlen (m_axi_hbm_arlen), .m_axi_arsize (m_axi_hbm_arsize), .m_axi_arburst (m_axi_hbm_arburst), .m_axi_arcache (m_axi_hbm_arcache),
    .m_axi_arprot (m_axi_hbm_arprot), .m_axi_arvalid (m_axi_hbm_arvalid), .m_axi_arready (m_axi_hbm_arready), .m_axi_rid (m_axi_hbm_rid),
    .m_axi_rdata (m_axi_hbm_rdata), .m_axi_rresp (m_axi_hbm_rresp), .m_axi_rlast (m_axi_hbm_rlast), .m_axi_rvalid (m_axi_hbm_rvalid),
    .m_axi_rready (m_axi_hbm_rready),
    .idle_o (axi_idle), .violation_o (axi_violation_unused), .axi_err_o (axi_err), .bytes_o (hbm_bytes)
  );

  // ------------------------------------------------------------------ guest attachment point
  if (GUEST_IS_STUB) begin : g_guest_stub
    cf_u50_guest_stub #(.VLEN_BITS (VLEN_BITS), .DATA_W (DW), .ID_W (IW)) u_guest (
      .clk (ap_clk), .rst_n (gx_rst_n),
      .entry_pc_i (gx_entry), .image_addr_i (gx_img_addr), .image_size_i (gx_img_size),
      .result_addr_i (gx_res_addr), .result_size_i (gx_res_size), .run_id_i (gx_run_id),
      .done_o (gs_done), .checksum_o (gs_sum), .fault_o (gs_fault), .fault_code_o (gs_fault_code),
      .fault_pc_o (gs_fault_pc), .pc_o (gs_pc), .heartbeat_o (gs_hb), .spm_enabled_o (gs_spm_en),
      .spm_reads_o (gs_spm_rd), .spm_writes_o (gs_spm_wr),
    .m_axi_awid (g_awid), .m_axi_awaddr (g_awaddr), .m_axi_awlen (g_awlen), .m_axi_awsize (g_awsize),
    .m_axi_awburst (g_awburst), .m_axi_awcache (g_awcache), .m_axi_awprot (g_awprot), .m_axi_awvalid (g_awvalid),
    .m_axi_awready (g_awready), .m_axi_wdata (g_wdata), .m_axi_wstrb (g_wstrb), .m_axi_wlast (g_wlast),
    .m_axi_wvalid (g_wvalid), .m_axi_wready (g_wready), .m_axi_bid (g_bid), .m_axi_bresp (g_bresp),
    .m_axi_bvalid (g_bvalid), .m_axi_bready (g_bready), .m_axi_arid (g_arid), .m_axi_araddr (g_araddr),
    .m_axi_arlen (g_arlen), .m_axi_arsize (g_arsize), .m_axi_arburst (g_arburst), .m_axi_arcache (g_arcache),
    .m_axi_arprot (g_arprot), .m_axi_arvalid (g_arvalid), .m_axi_arready (g_arready), .m_axi_rid (g_rid),
    .m_axi_rdata (g_rdata), .m_axi_rresp (g_rresp), .m_axi_rlast (g_rlast), .m_axi_rvalid (g_rvalid),
    .m_axi_rready (g_rready)
    );
    assign gs_fault_pend = 1'b0;   // the stub reports a fault at once: it has no flush
  end
`ifdef CF_U50_SOC_GUEST
  else begin : g_guest_soc
    cf_u50_ocelot_guest #(.CF_ENABLE (CF_ENABLE), .DATA_W (DW), .ID_W (IW)) u_guest (
      .clk (ap_clk), .rst_n (gx_rst_n),
      .entry_pc_i (gx_entry), .image_addr_i (gx_img_addr), .image_size_i (gx_img_size),
      .result_addr_i (gx_res_addr), .result_size_i (gx_res_size), .run_id_i (gx_run_id),
      .done_o (gs_done), .checksum_o (gs_sum), .fault_o (gs_fault), .fault_pend_o (gs_fault_pend), .fault_code_o (gs_fault_code),
      .fault_pc_o (gs_fault_pc), .pc_o (gs_pc), .heartbeat_o (gs_hb), .spm_enabled_o (gs_spm_en),
      .spm_reads_o (gs_spm_rd), .spm_writes_o (gs_spm_wr),
    .m_axi_awid (g_awid), .m_axi_awaddr (g_awaddr), .m_axi_awlen (g_awlen), .m_axi_awsize (g_awsize),
    .m_axi_awburst (g_awburst), .m_axi_awcache (g_awcache), .m_axi_awprot (g_awprot), .m_axi_awvalid (g_awvalid),
    .m_axi_awready (g_awready), .m_axi_wdata (g_wdata), .m_axi_wstrb (g_wstrb), .m_axi_wlast (g_wlast),
    .m_axi_wvalid (g_wvalid), .m_axi_wready (g_wready), .m_axi_bid (g_bid), .m_axi_bresp (g_bresp),
    .m_axi_bvalid (g_bvalid), .m_axi_bready (g_bready), .m_axi_arid (g_arid), .m_axi_araddr (g_araddr),
    .m_axi_arlen (g_arlen), .m_axi_arsize (g_arsize), .m_axi_arburst (g_arburst), .m_axi_arcache (g_arcache),
    .m_axi_arprot (g_arprot), .m_axi_arvalid (g_arvalid), .m_axi_arready (g_arready), .m_axi_rid (g_rid),
    .m_axi_rdata (g_rdata), .m_axi_rresp (g_rresp), .m_axi_rlast (g_rlast), .m_axi_rvalid (g_rvalid),
    .m_axi_rready (g_rready)
    );
  end
`endif

endmodule
