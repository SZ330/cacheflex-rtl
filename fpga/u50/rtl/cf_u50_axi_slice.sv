// cf_u50_axi_slice.sv - fully registered AXI4 register slice for the SLR0 <-> SLR1 crossing
// (U50_FPGA_HOST_SPEC.md BOARD-007..010: explicit SLR0 <-> SLR1 constraints).
//
// Each of the five channels goes through cf_u50_axi_pipe (cf_u50_axi_pipe.sv), a two-entry skid buffer
// whose outputs (VALID, payload and READY) all come straight from flip-flops, so a slice placed on each
// side of the SLR boundary (u50_slr_pblocks.xdc) leaves only short flop -> SLL -> flop paths across the
// crossing.
// AXI4 handshake rules hold (VALID never depends on READY, payload stable while VALID && !READY).
// Synchronous active-low reset drops whatever the slice holds: the shell resets the slices together
// with the guest, while the HBM guard isolates and completes anything already issued to HBM.
module cf_u50_axi_slice #(
  parameter int unsigned ADDR_W = 64,
  parameter int unsigned DATA_W = 256,
  parameter int unsigned ID_W   = 1
) (
  input  logic              clk,
  input  logic              rst_n,
  // slave side (from the AXI4 master)
  input  logic [ID_W-1:0]   s_awid,
  input  logic [ADDR_W-1:0] s_awaddr,
  input  logic [7:0]        s_awlen,
  input  logic [2:0]        s_awsize,
  input  logic [1:0]        s_awburst,
  input  logic [3:0]        s_awcache,
  input  logic [2:0]        s_awprot,
  input  logic              s_awvalid,
  output logic              s_awready,
  input  logic [DATA_W-1:0] s_wdata,
  input  logic [DATA_W/8-1:0] s_wstrb,
  input  logic              s_wlast,
  input  logic              s_wvalid,
  output logic              s_wready,
  output logic [ID_W-1:0]   s_bid,
  output logic [1:0]        s_bresp,
  output logic              s_bvalid,
  input  logic              s_bready,
  input  logic [ID_W-1:0]   s_arid,
  input  logic [ADDR_W-1:0] s_araddr,
  input  logic [7:0]        s_arlen,
  input  logic [2:0]        s_arsize,
  input  logic [1:0]        s_arburst,
  input  logic [3:0]        s_arcache,
  input  logic [2:0]        s_arprot,
  input  logic              s_arvalid,
  output logic              s_arready,
  output logic [ID_W-1:0]   s_rid,
  output logic [DATA_W-1:0] s_rdata,
  output logic [1:0]        s_rresp,
  output logic              s_rlast,
  output logic              s_rvalid,
  input  logic              s_rready,
  // master side (to the AXI4 slave)
  output logic [ID_W-1:0]   m_awid,
  output logic [ADDR_W-1:0] m_awaddr,
  output logic [7:0]        m_awlen,
  output logic [2:0]        m_awsize,
  output logic [1:0]        m_awburst,
  output logic [3:0]        m_awcache,
  output logic [2:0]        m_awprot,
  output logic              m_awvalid,
  input  logic              m_awready,
  output logic [DATA_W-1:0] m_wdata,
  output logic [DATA_W/8-1:0] m_wstrb,
  output logic              m_wlast,
  output logic              m_wvalid,
  input  logic              m_wready,
  input  logic [ID_W-1:0]   m_bid,
  input  logic [1:0]        m_bresp,
  input  logic              m_bvalid,
  output logic              m_bready,
  output logic [ID_W-1:0]   m_arid,
  output logic [ADDR_W-1:0] m_araddr,
  output logic [7:0]        m_arlen,
  output logic [2:0]        m_arsize,
  output logic [1:0]        m_arburst,
  output logic [3:0]        m_arcache,
  output logic [2:0]        m_arprot,
  output logic              m_arvalid,
  input  logic              m_arready,
  input  logic [ID_W-1:0]   m_rid,
  input  logic [DATA_W-1:0] m_rdata,
  input  logic [1:0]        m_rresp,
  input  logic              m_rlast,
  input  logic              m_rvalid,
  output logic              m_rready
);
  localparam int unsigned AX_W = ID_W + ADDR_W + 8 + 3 + 2 + 4 + 3;
  localparam int unsigned W_W  = DATA_W + DATA_W / 8 + 1;
  localparam int unsigned B_W  = ID_W + 2;
  localparam int unsigned R_W  = ID_W + DATA_W + 2 + 1;

  cf_u50_axi_pipe #(.W(AX_W)) u_aw (
    .clk, .rst_n,
    .s_valid (s_awvalid), .s_ready (s_awready),
    .s_data  ({s_awid, s_awaddr, s_awlen, s_awsize, s_awburst, s_awcache, s_awprot}),
    .m_valid (m_awvalid), .m_ready (m_awready),
    .m_data  ({m_awid, m_awaddr, m_awlen, m_awsize, m_awburst, m_awcache, m_awprot})
  );
  cf_u50_axi_pipe #(.W(W_W)) u_w (
    .clk, .rst_n,
    .s_valid (s_wvalid), .s_ready (s_wready), .s_data ({s_wdata, s_wstrb, s_wlast}),
    .m_valid (m_wvalid), .m_ready (m_wready), .m_data ({m_wdata, m_wstrb, m_wlast})
  );
  cf_u50_axi_pipe #(.W(B_W)) u_b (
    .clk, .rst_n,
    .s_valid (m_bvalid), .s_ready (m_bready), .s_data ({m_bid, m_bresp}),
    .m_valid (s_bvalid), .m_ready (s_bready), .m_data ({s_bid, s_bresp})
  );
  cf_u50_axi_pipe #(.W(AX_W)) u_ar (
    .clk, .rst_n,
    .s_valid (s_arvalid), .s_ready (s_arready),
    .s_data  ({s_arid, s_araddr, s_arlen, s_arsize, s_arburst, s_arcache, s_arprot}),
    .m_valid (m_arvalid), .m_ready (m_arready),
    .m_data  ({m_arid, m_araddr, m_arlen, m_arsize, m_arburst, m_arcache, m_arprot})
  );
  cf_u50_axi_pipe #(.W(R_W)) u_r (
    .clk, .rst_n,
    .s_valid (m_rvalid), .s_ready (m_rready), .s_data ({m_rid, m_rdata, m_rresp, m_rlast}),
    .m_valid (s_rvalid), .m_ready (s_rready), .m_data ({s_rid, s_rdata, s_rresp, s_rlast})
  );
endmodule
