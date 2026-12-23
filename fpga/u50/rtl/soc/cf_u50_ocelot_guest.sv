// cf_u50_ocelot_guest.sv - Ocelot BL / CacheFlex SoC on the guest port of cf_u50_shell_top (GUEST_KIND 1).
//
// Contents: the unmodified firtool export of the qualified Phase 1 (BL) or Phase 2 (CF) Chipyard profile
// (ChipTop: SmallBOOM + Ocelot VPU + InclusiveCache L2, plus the CfUnit / SpmEngine in CF), the SerialRAM
// TLSerdes / TSI bridge of the same export (synthesizable; in simulation it sits in the test harness) and
// cf_u50_tsi_host, which boots the core at ENTRY_PC, watches the mailbox and flushes the result lines.
// One clock (ap_clk) and one reset; no DPI, no simulation model, no host-only module.
//
//   * reset: guest_rst_n from the control block is stretched to RESET_CYCLES so every reset synchronizer of
//     the export sees it; while the SoC is in reset its AXI valids are masked.  Reset clears the L1 / L2
//     directories, so nothing cached survives into the next run.
//   * memory: ChipTop has one AXI4 master, 64-bit data, 4-bit ID, 32-bit guest physical addresses, 64-byte
//     INCR bursts (one L2 line).  DATA_W must be 64 and ID_W at least 4; the Vitis linker inserts the width
//     converter to the 256-bit HBM port.  The export decodes 256 MiB of DRAM (DTS memory@80000000), so
//     cf_u50_shell_top uses that as its guest DRAM window for GUEST_KIND 1.
//   * telemetry: registered hierarchical taps, observation only.  heartbeat = ROB commit; pc = PC of the ROB
//     head (after a watchdog timeout: the instruction that is stuck); spm_reads / spm_writes = increments of
//     the SpmEngine 64-byte line counters; spm_enabled = CfUnit enable.  All SPM values are 0 in BL.
//   * JTAG is tied off, custom_boot is 0 (its hardware always writes 0x8000_0000, the TSI host sets
//     ENTRY_PC instead), UART TX is not routed: the console is the mailbox log ring (MEM-MAP-1).
//   * checksum_o is 0: the SoC has no result CRC engine and the host oracle decides (HOST-005).
module cf_u50_ocelot_guest
  import cf_u50_hreg_pkg::*;
#(
  parameter bit          CF_ENABLE    = 1'b1,
  parameter int unsigned DATA_W       = 64,
  parameter int unsigned ID_W         = 4,
  parameter int unsigned RESET_CYCLES = 64
) (
  input  logic                clk,
  input  logic                rst_n,
  input  logic [63:0]         entry_pc_i,
  input  logic [63:0]         image_addr_i,
  input  logic [63:0]         image_size_i,
  input  logic [63:0]         result_addr_i,
  input  logic [31:0]         result_size_i,
  input  logic [31:0]         run_id_i,
  output logic                done_o,
  output logic [31:0]         checksum_o,
  output logic                fault_o,
  output logic                fault_pend_o,
  output logic [7:0]          fault_code_o,
  output logic [63:0]         fault_pc_o,
  output logic [63:0]         pc_o,
  output logic                heartbeat_o,
  output logic                spm_enabled_o,
  output logic [7:0]          spm_reads_o,
  output logic [7:0]          spm_writes_o,
  output logic [ID_W-1:0]     m_axi_awid,
  output logic [63:0]         m_axi_awaddr,
  output logic [7:0]          m_axi_awlen,
  output logic [2:0]          m_axi_awsize,
  output logic [1:0]          m_axi_awburst,
  output logic [3:0]          m_axi_awcache,
  output logic [2:0]          m_axi_awprot,
  output logic                m_axi_awvalid,
  input  logic                m_axi_awready,
  output logic [DATA_W-1:0]   m_axi_wdata,
  output logic [DATA_W/8-1:0] m_axi_wstrb,
  output logic                m_axi_wlast,
  output logic                m_axi_wvalid,
  input  logic                m_axi_wready,
  input  logic [ID_W-1:0]     m_axi_bid,
  input  logic [1:0]          m_axi_bresp,
  input  logic                m_axi_bvalid,
  output logic                m_axi_bready,
  output logic [ID_W-1:0]     m_axi_arid,
  output logic [63:0]         m_axi_araddr,
  output logic [7:0]          m_axi_arlen,
  output logic [2:0]          m_axi_arsize,
  output logic [1:0]          m_axi_arburst,
  output logic [3:0]          m_axi_arcache,
  output logic [2:0]          m_axi_arprot,
  output logic                m_axi_arvalid,
  input  logic                m_axi_arready,
  input  logic [ID_W-1:0]     m_axi_rid,
  input  logic [DATA_W-1:0]   m_axi_rdata,
  input  logic [1:0]          m_axi_rresp,
  input  logic                m_axi_rlast,
  input  logic                m_axi_rvalid,
  output logic                m_axi_rready
);

  if (DATA_W != 64) begin : g_bad_data_w
    $error("cf_u50_ocelot_guest: DATA_W=%0d, the Chipyard export has a 64-bit AXI4 memory port", DATA_W);
  end
  if (ID_W < 4) begin : g_bad_id_w
    $error("cf_u50_ocelot_guest: ID_W=%0d, the Chipyard export uses 4-bit AXI IDs", ID_W);
  end

  wire unused_in = &{1'b0, image_addr_i, image_size_i, run_id_i, m_axi_bid, m_axi_rid};
  assign checksum_o = 32'b0;

  // ------------------------------------------------------------------ reset
  localparam int unsigned RW = $clog2(RESET_CYCLES + 1);
  // Configuration values: the SoC powers up in reset, before the first ap_clk edge samples rst_n.  Without
  // them the serial bridge would leave configuration with reset low and decode one all-zero message.
  logic [RW-1:0] rst_cnt_q = '0;
  logic          soc_rst_q = 1'b1;
  always_ff @(posedge clk) begin
    if (!rst_n) begin
      rst_cnt_q <= '0;
      soc_rst_q <= 1'b1;
    end else if (rst_cnt_q != RW'(RESET_CYCLES)) begin
      rst_cnt_q <= rst_cnt_q + 1'b1;
      soc_rst_q <= 1'b1;
    end else begin
      soc_rst_q <= 1'b0;
    end
  end

  // ------------------------------------------------------------------ run-control host and TSI bridge
  logic        tsi_i_v, tsi_i_r, tsi_o_v, tsi_o_r;
  logic [31:0] tsi_i_d, tsi_o_d;
  cf_u50_tsi_host u_tsi_host (
    .clk (clk), .rst_n (!soc_rst_q),
    .entry_pc_i (entry_pc_i), .result_addr_i (result_addr_i), .result_size_i (result_size_i),
    .done_o (done_o), .fault_o (fault_o), .fault_pend_o (fault_pend_o), .fault_code_o (fault_code_o), .fault_pc_o (fault_pc_o),
    .tsi_in_valid (tsi_i_v), .tsi_in_bits (tsi_i_d), .tsi_in_ready (tsi_i_r),
    .tsi_out_valid (tsi_o_v), .tsi_out_bits (tsi_o_d), .tsi_out_ready (tsi_o_r)
  );

  logic        ser_i_v, ser_i_r, ser_o_v, ser_o_r;      // _i: into the chip, _o: out of the chip
  logic [31:0] ser_i_d, ser_o_d;
  SerialRAM u_serial (
    .clock (clk), .reset (soc_rst_q),
    .io_ser_in_ready (ser_i_r), .io_ser_in_valid (ser_i_v), .io_ser_in_bits (ser_i_d),
    .io_ser_out_ready (ser_o_r), .io_ser_out_valid (ser_o_v), .io_ser_out_bits (ser_o_d),
    .io_tsi_ser_in_ready (tsi_i_r), .io_tsi_ser_in_valid (tsi_i_v), .io_tsi_ser_in_bits (tsi_i_d),
    .io_tsi_ser_out_ready (tsi_o_r), .io_tsi_ser_out_valid (tsi_o_v), .io_tsi_ser_out_bits (tsi_o_d)
  );

  // ------------------------------------------------------------------ SoC
  logic        c_awvalid, c_wvalid, c_arvalid, c_bready, c_rready;
  logic [3:0]  c_awid, c_arid, unused_awqos, unused_arqos;
  logic [31:0] c_awaddr, c_araddr;
  logic        unused_awlock, unused_arlock, unused_tdo, unused_txd, unused_mem_clk, unused_mem_rst, unused_ser_clk;

  ChipTop u_chip (
    .serial_tl_clock (unused_ser_clk),
    .serial_tl_bits_in_ready (ser_i_r), .serial_tl_bits_in_valid (ser_i_v), .serial_tl_bits_in_bits (ser_i_d),
    .serial_tl_bits_out_ready (ser_o_r), .serial_tl_bits_out_valid (ser_o_v), .serial_tl_bits_out_bits (ser_o_d),
    .custom_boot (1'b0), .clock_clock (clk), .reset (soc_rst_q),
    .axi4_mem_0_clock (unused_mem_clk), .axi4_mem_0_reset (unused_mem_rst),
    .axi4_mem_0_bits_aw_ready (m_axi_awready), .axi4_mem_0_bits_aw_valid (c_awvalid),
    .axi4_mem_0_bits_aw_bits_id (c_awid), .axi4_mem_0_bits_aw_bits_addr (c_awaddr),
    .axi4_mem_0_bits_aw_bits_len (m_axi_awlen), .axi4_mem_0_bits_aw_bits_size (m_axi_awsize),
    .axi4_mem_0_bits_aw_bits_burst (m_axi_awburst), .axi4_mem_0_bits_aw_bits_lock (unused_awlock),
    .axi4_mem_0_bits_aw_bits_cache (m_axi_awcache), .axi4_mem_0_bits_aw_bits_prot (m_axi_awprot),
    .axi4_mem_0_bits_aw_bits_qos (unused_awqos),
    .axi4_mem_0_bits_w_ready (m_axi_wready), .axi4_mem_0_bits_w_valid (c_wvalid),
    .axi4_mem_0_bits_w_bits_data (m_axi_wdata), .axi4_mem_0_bits_w_bits_strb (m_axi_wstrb),
    .axi4_mem_0_bits_w_bits_last (m_axi_wlast),
    .axi4_mem_0_bits_b_ready (c_bready), .axi4_mem_0_bits_b_valid (m_axi_bvalid),
    .axi4_mem_0_bits_b_bits_id (m_axi_bid[3:0]), .axi4_mem_0_bits_b_bits_resp (m_axi_bresp),
    .axi4_mem_0_bits_ar_ready (m_axi_arready), .axi4_mem_0_bits_ar_valid (c_arvalid),
    .axi4_mem_0_bits_ar_bits_id (c_arid), .axi4_mem_0_bits_ar_bits_addr (c_araddr),
    .axi4_mem_0_bits_ar_bits_len (m_axi_arlen), .axi4_mem_0_bits_ar_bits_size (m_axi_arsize),
    .axi4_mem_0_bits_ar_bits_burst (m_axi_arburst), .axi4_mem_0_bits_ar_bits_lock (unused_arlock),
    .axi4_mem_0_bits_ar_bits_cache (m_axi_arcache), .axi4_mem_0_bits_ar_bits_prot (m_axi_arprot),
    .axi4_mem_0_bits_ar_bits_qos (unused_arqos),
    .axi4_mem_0_bits_r_ready (c_rready), .axi4_mem_0_bits_r_valid (m_axi_rvalid),
    .axi4_mem_0_bits_r_bits_id (m_axi_rid[3:0]), .axi4_mem_0_bits_r_bits_data (m_axi_rdata),
    .axi4_mem_0_bits_r_bits_resp (m_axi_rresp), .axi4_mem_0_bits_r_bits_last (m_axi_rlast),
    .jtag_TCK (1'b0), .jtag_TMS (1'b1), .jtag_TDI (1'b1), .jtag_TDO (unused_tdo),
    .uart_0_txd (unused_txd), .uart_0_rxd (1'b1)
  );

  assign m_axi_awvalid = c_awvalid && !soc_rst_q;
  assign m_axi_wvalid  = c_wvalid  && !soc_rst_q;
  assign m_axi_arvalid = c_arvalid && !soc_rst_q;
  assign m_axi_bready  = c_bready  && !soc_rst_q;
  assign m_axi_rready  = c_rready  && !soc_rst_q;
  assign m_axi_awid    = ID_W'(c_awid);
  assign m_axi_arid    = ID_W'(c_arid);
  assign m_axi_awaddr  = {32'b0, c_awaddr};
  assign m_axi_araddr  = {32'b0, c_araddr};

  // ------------------------------------------------------------------ telemetry taps
  `define CF_U50_CORE u_chip.system.tile_prci_domain.tile_reset_domain_boom_tile.core
  `define CF_U50_SPM  u_chip.system.subsystem_l2_wrapper.l2.inclusive_cache_bank_sched.engine
  logic [39:0] pc_q;
  always_ff @(posedge clk) begin
    heartbeat_o <= !soc_rst_q && `CF_U50_CORE.rob.io_commit_arch_valids_0;
    pc_q        <= `CF_U50_CORE.csr.io_pc;
  end
  assign pc_o = {{24{pc_q[39]}}, pc_q};

  // The CF instances exist only in the CF export, so the taps are selected by the define that
  // soc_filelist.py sets with the file list; CF_ENABLE must agree with it.
`ifdef CF_U50_SOC_CF
  if (!CF_ENABLE) begin : g_bad_mode
    $error("cf_u50_ocelot_guest: CF_ENABLE=0 with a CacheFlex SoC export");
  end else begin : g_cf_tap
    logic rd_lsb_q, wr_lsb_q;       // each counter advances by at most one line per cycle: the LSB is enough
    logic rd_q, wr_q, en_q;
    always_ff @(posedge clk) begin
      rd_lsb_q <= !soc_rst_q && `CF_U50_SPM.cnt_line_reads[0];
      wr_lsb_q <= !soc_rst_q && `CF_U50_SPM.cnt_line_writes[0];
      rd_q     <= !soc_rst_q && (rd_lsb_q != `CF_U50_SPM.cnt_line_reads[0]);
      wr_q     <= !soc_rst_q && (wr_lsb_q != `CF_U50_SPM.cnt_line_writes[0]);
      en_q     <= !soc_rst_q && `CF_U50_CORE.cfunit.enable;
    end
    assign spm_reads_o   = {7'b0, rd_q};
    assign spm_writes_o  = {7'b0, wr_q};
    assign spm_enabled_o = en_q;
  end
`else
  if (CF_ENABLE) begin : g_bad_mode
    $error("cf_u50_ocelot_guest: CF_ENABLE=1 with a baseline SoC export");
  end else begin : g_bl_tap
    assign spm_reads_o   = 8'b0;
    assign spm_writes_o  = 8'b0;
    assign spm_enabled_o = 1'b0;
  end
`endif
  `undef CF_U50_CORE
  `undef CF_U50_SPM

endmodule
