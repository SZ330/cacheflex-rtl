// cf_u50_hbm_guard.sv - guest -> HBM2 AXI4 range guard, 4 KiB burst checker and AXI isolator
// (MICROARCH_HW_SPEC.md section 4 MEM-012..017, U50_FPGA_HOST_SPEC.md HREG-07/HREG-10).
//
// Every guest AW / AR is checked before it reaches the HBM master port:
//   * burst INCR, or WRAP with 2/4/8/16 beats and a size-aligned address (FIXED and reserved -> reject);
//   * AxSIZE no wider than the data bus;
//   * every byte of the burst inside the guest DRAM window [DRAM_BASE, DRAM_BASE + DRAM_SIZE) (no
//     64-bit wrap): the boot ROM / MMIO windows, host BARs and the shell control fabric are never
//     reachable from the guest;
//   * the burst does not cross a 4 KiB boundary.
// A rejected request is never issued: the guard stops accepting guest requests and pulses violation_o /
// axi_err_o (the control block reports ERROR_CODE 0x03 and isolates the guest).  Accepted requests are
// translated to HBM device addresses (HBM_BASE + guest_pa - DRAM_BASE, MEM-MAP-1 u50_hbm_mapping).
// W beats are forwarded only for bursts already issued downstream (no orphan W data); the guard drives
// WLAST from the issued AxLEN and flags a guest WLAST mismatch as a violation.  SLVERR / DECERR
// responses and a response stall of RESP_TIMEOUT cycles also pulse axi_err_o.
// isolate_i (guest held in reset): new guest requests are refused, requests not yet presented to HBM
// are dropped, every issued write burst is completed with zero-strobe beats (WSTRB = 0, memory
// unchanged) and B / R responses are absorbed; idle_o rises once nothing is outstanding, so HALT /
// SOFT_RESET quiesce AXI cleanly (HREG-05).  bytes_o counts HBM bytes per cycle: enabled write strobes
// plus requested read bytes.
module cf_u50_hbm_guard
  import cf_u50_hreg_pkg::*;
#(
  parameter int unsigned ADDR_W          = 64,
  parameter int unsigned DATA_W          = 256,
  parameter int unsigned ID_W            = 1,
  parameter logic [63:0] DRAM_BASE       = MM_DRAM_BASE,
  parameter logic [63:0] DRAM_SIZE       = MM_DRAM_SIZE_U50_BOARD_BARE_METAL,
  parameter logic [63:0] HBM_BASE        = 64'h0,
  parameter int unsigned MAX_OUTSTANDING = 16,
  parameter int unsigned RESP_TIMEOUT    = 1 << 20
) (
  input  logic              clk,
  input  logic              rst_n,
  input  logic              isolate_i,
  // guest-side AXI4 slave (guest physical addresses)
  input  logic [ID_W-1:0]   s_axi_awid,
  input  logic [63:0]       s_axi_awaddr,
  input  logic [7:0]        s_axi_awlen,
  input  logic [2:0]        s_axi_awsize,
  input  logic [1:0]        s_axi_awburst,
  input  logic [3:0]        s_axi_awcache,
  input  logic [2:0]        s_axi_awprot,
  input  logic              s_axi_awvalid,
  output logic              s_axi_awready,
  input  logic [DATA_W-1:0] s_axi_wdata,
  input  logic [DATA_W/8-1:0] s_axi_wstrb,
  input  logic              s_axi_wlast,
  input  logic              s_axi_wvalid,
  output logic              s_axi_wready,
  output logic [ID_W-1:0]   s_axi_bid,
  output logic [1:0]        s_axi_bresp,
  output logic              s_axi_bvalid,
  input  logic              s_axi_bready,
  input  logic [ID_W-1:0]   s_axi_arid,
  input  logic [63:0]       s_axi_araddr,
  input  logic [7:0]        s_axi_arlen,
  input  logic [2:0]        s_axi_arsize,
  input  logic [1:0]        s_axi_arburst,
  input  logic [3:0]        s_axi_arcache,
  input  logic [2:0]        s_axi_arprot,
  input  logic              s_axi_arvalid,
  output logic              s_axi_arready,
  output logic [ID_W-1:0]   s_axi_rid,
  output logic [DATA_W-1:0] s_axi_rdata,
  output logic [1:0]        s_axi_rresp,
  output logic              s_axi_rlast,
  output logic              s_axi_rvalid,
  input  logic              s_axi_rready,
  // HBM-side AXI4 master (HBM device addresses)
  output logic [ID_W-1:0]   m_axi_awid,
  output logic [ADDR_W-1:0] m_axi_awaddr,
  output logic [7:0]        m_axi_awlen,
  output logic [2:0]        m_axi_awsize,
  output logic [1:0]        m_axi_awburst,
  output logic [3:0]        m_axi_awcache,
  output logic [2:0]        m_axi_awprot,
  output logic              m_axi_awvalid,
  input  logic              m_axi_awready,
  output logic [DATA_W-1:0] m_axi_wdata,
  output logic [DATA_W/8-1:0] m_axi_wstrb,
  output logic              m_axi_wlast,
  output logic              m_axi_wvalid,
  input  logic              m_axi_wready,
  input  logic [ID_W-1:0]   m_axi_bid,
  input  logic [1:0]        m_axi_bresp,
  input  logic              m_axi_bvalid,
  output logic              m_axi_bready,
  output logic [ID_W-1:0]   m_axi_arid,
  output logic [ADDR_W-1:0] m_axi_araddr,
  output logic [7:0]        m_axi_arlen,
  output logic [2:0]        m_axi_arsize,
  output logic [1:0]        m_axi_arburst,
  output logic [3:0]        m_axi_arcache,
  output logic [2:0]        m_axi_arprot,
  output logic              m_axi_arvalid,
  input  logic              m_axi_arready,
  input  logic [ID_W-1:0]   m_axi_rid,
  input  logic [DATA_W-1:0] m_axi_rdata,
  input  logic [1:0]        m_axi_rresp,
  input  logic              m_axi_rlast,
  input  logic              m_axi_rvalid,
  output logic              m_axi_rready,
  // status
  output logic              idle_o,
  output logic              violation_o,
  output logic              axi_err_o,
  output logic [31:0]       bytes_o
);

  localparam int unsigned DB      = DATA_W / 8;
  localparam int unsigned MAXSIZE = $clog2(DB);
  localparam int unsigned OST_W   = $clog2(MAX_OUTSTANDING + 1);
  localparam int unsigned WQ_AW   = $clog2(MAX_OUTSTANDING);
  localparam int unsigned TMO_W   = (RESP_TIMEOUT > 1) ? $clog2(RESP_TIMEOUT + 1) : 1;
  localparam logic [64:0] WIN_END = {1'b0, DRAM_BASE} + {1'b0, DRAM_SIZE};

  if (DATA_W < 32 || DATA_W > 1024 || (DATA_W & (DATA_W - 1)) != 0) begin : g_bad_dw
    $error("cf_u50_hbm_guard: DATA_W=%0d must be a power of two in 32..1024", DATA_W);
  end
  if (MAX_OUTSTANDING < 2 || (MAX_OUTSTANDING & (MAX_OUTSTANDING - 1)) != 0) begin : g_bad_ost
    $error("cf_u50_hbm_guard: MAX_OUTSTANDING=%0d must be a power of two >= 2", MAX_OUTSTANDING);
  end
  if (ADDR_W < 33 || ADDR_W > 64) begin : g_bad_aw
    $error("cf_u50_hbm_guard: ADDR_W=%0d must be 33..64", ADDR_W);
  end

  // ------------------------------------------------------------------ request checks
  typedef struct packed {
    logic [ID_W-1:0] id;
    logic [7:0]      len;
    logic [2:0]      size;
    logic [1:0]      burst;
    logic [3:0]      cache;
    logic [2:0]      prot;
  } attr_t;

  typedef struct packed {
    attr_t       a;
    logic [63:0] addr;
  } req_t;

  typedef struct packed {
    req_t        r;
    logic        fmt_ok;
    logic [64:0] lo;    // first byte touched by the burst
    logic [64:0] hi;    // last byte touched by the burst
  } chk_t;

  function automatic chk_t precheck(input req_t r);
    chk_t        c;
    logic [16:0] nbytes;
    logic [63:0] smask, bmask;
    nbytes = 17'(({9'b0, r.a.len} + 17'd1) << r.a.size);
    smask  = (64'd1 << r.a.size) - 64'd1;
    bmask  = 64'(nbytes) - 64'd1;
    c.r      = r;
    c.fmt_ok = (32'(r.a.size) <= MAXSIZE)
               && ((r.a.burst == 2'b01)
                   || ((r.a.burst == 2'b10)
                       && (r.a.len == 8'd1 || r.a.len == 8'd3 || r.a.len == 8'd7 || r.a.len == 8'd15)
                       && ((r.addr & smask) == 64'd0)));
    if (r.a.burst == 2'b10) begin
      c.lo = {1'b0, r.addr & ~bmask};
      c.hi = {1'b0, r.addr & ~bmask} + 65'(nbytes) - 65'd1;
    end else begin
      c.lo = {1'b0, r.addr};
      c.hi = {1'b0, r.addr & ~smask} + 65'(nbytes) - 65'd1;
    end
    return c;
  endfunction

  function automatic logic range_ok(input logic fmt_ok, input logic [64:0] lo, input logic [64:0] hi);
    return fmt_ok && (lo >= {1'b0, DRAM_BASE}) && (hi < WIN_END) && (lo[64:12] == hi[64:12]);
  endfunction

  function automatic logic [ADDR_W-1:0] xlate(input logic [63:0] gpa);
    logic [63:0] d;
    d = HBM_BASE + (gpa - DRAM_BASE);
    return d[ADDR_W-1:0];
  endfunction

  // ------------------------------------------------------------------ bookkeeping
  logic [OST_W-1:0] wr_ost_q, rd_ost_q;
  logic [7:0]       wq_len [MAX_OUTSTANDING];
  logic [WQ_AW-1:0] wq_rd_q, wq_wr_q;
  logic [OST_W-1:0] wq_cnt_q;
  logic [7:0]       wbeat_q;
  logic             blocked_q;        // a violation was seen: refuse guest requests until isolated

  // ------------------------------------------------------------------ AW pipeline: s1 (precheck) -> s2 (issue)
  chk_t        aw1_q, ar1_q;
  logic        aw1_v, ar1_v;
  attr_t       aw2_q, ar2_q;
  logic        aw2_v, ar2_v, aw2_ok, ar2_ok, aw2_shown, ar2_shown;
  logic [ADDR_W-1:0] aw2_m, ar2_m;

  wire wq_full   = (wq_cnt_q == OST_W'(MAX_OUTSTANDING));
  wire wr_ost_ok = (wr_ost_q != OST_W'(MAX_OUTSTANDING));
  wire rd_ost_ok = (rd_ost_q != OST_W'(MAX_OUTSTANDING));

  // once presented (shown) a request stays valid until accepted; isolation only drops unshown ones
  assign m_axi_awvalid = aw2_v && aw2_ok && !wq_full && wr_ost_ok && (aw2_shown || !isolate_i);
  assign m_axi_arvalid = ar2_v && ar2_ok && rd_ost_ok && (ar2_shown || !isolate_i);
  wire aw_issue = m_axi_awvalid && m_axi_awready;
  wire ar_issue = m_axi_arvalid && m_axi_arready;

  wire aw2_adv = aw2_v && aw2_ok && aw_issue;
  wire ar2_adv = ar2_v && ar2_ok && ar_issue;
  wire aw1_adv = aw1_v && (!aw2_v || aw2_adv);
  wire ar1_adv = ar1_v && (!ar2_v || ar2_adv);
  assign s_axi_awready = !isolate_i && !blocked_q && (!aw1_v || aw1_adv);
  assign s_axi_arready = !isolate_i && !blocked_q && (!ar1_v || ar1_adv);
  wire aw_acc = s_axi_awvalid && s_axi_awready;
  wire ar_acc = s_axi_arvalid && s_axi_arready;
  req_t aw_in, ar_in;
  assign aw_in.a.id = s_axi_awid;     assign ar_in.a.id = s_axi_arid;
  assign aw_in.addr = s_axi_awaddr; assign ar_in.addr = s_axi_araddr;
  assign aw_in.a.len = s_axi_awlen;   assign ar_in.a.len = s_axi_arlen;
  assign aw_in.a.size = s_axi_awsize; assign ar_in.a.size = s_axi_arsize;
  assign aw_in.a.burst = s_axi_awburst; assign ar_in.a.burst = s_axi_arburst;
  assign aw_in.a.cache = s_axi_awcache; assign ar_in.a.cache = s_axi_arcache;
  assign aw_in.a.prot = s_axi_awprot; assign ar_in.a.prot = s_axi_arprot;

  assign m_axi_awid    = aw2_q.id;
  assign m_axi_awaddr  = aw2_m;
  assign m_axi_awlen   = aw2_q.len;
  assign m_axi_awsize  = aw2_q.size;
  assign m_axi_awburst = aw2_q.burst;
  assign m_axi_awcache = aw2_q.cache;
  assign m_axi_awprot  = aw2_q.prot;
  assign m_axi_arid    = ar2_q.id;
  assign m_axi_araddr  = ar2_m;
  assign m_axi_arlen   = ar2_q.len;
  assign m_axi_arsize  = ar2_q.size;
  assign m_axi_arburst = ar2_q.burst;
  assign m_axi_arcache = ar2_q.cache;
  assign m_axi_arprot  = ar2_q.prot;

  // ------------------------------------------------------------------ W path (registered output stage)
  logic              w_v_q, w_last_q;
  logic [DATA_W-1:0] w_data_q;
  logic [DB-1:0]     w_strb_q;
  wire wq_empty  = (wq_cnt_q == '0);
  wire w_load_ok = !w_v_q || m_axi_wready;
  wire w_last    = (wbeat_q == wq_len[wq_rd_q]);
  assign s_axi_wready = !isolate_i && !wq_empty && w_load_ok;
  wire w_take_g  = s_axi_wvalid && s_axi_wready;              // forward a guest beat
  wire w_take_z  = isolate_i && !wq_empty && w_load_ok;        // complete an issued burst, WSTRB = 0
  wire w_load    = w_take_g || w_take_z;
  assign m_axi_wvalid = w_v_q;
  assign m_axi_wdata  = w_data_q;
  assign m_axi_wstrb  = w_strb_q;
  assign m_axi_wlast  = w_last_q;
  wire w_fire = m_axi_wvalid && m_axi_wready;

  // ------------------------------------------------------------------ B / R (absorbed while isolated)
  assign s_axi_bid    = m_axi_bid;
  assign s_axi_bresp  = m_axi_bresp;
  assign s_axi_bvalid = m_axi_bvalid && !isolate_i;
  assign m_axi_bready = isolate_i || s_axi_bready;
  assign s_axi_rid    = m_axi_rid;
  assign s_axi_rdata  = m_axi_rdata;
  assign s_axi_rresp  = m_axi_rresp;
  assign s_axi_rlast  = m_axi_rlast;
  assign s_axi_rvalid = m_axi_rvalid && !isolate_i;
  assign m_axi_rready = isolate_i || s_axi_rready;
  wire b_fire  = m_axi_bvalid && m_axi_bready;
  wire r_fire  = m_axi_rvalid && m_axi_rready;
  wire r_done  = r_fire && m_axi_rlast;

  // ------------------------------------------------------------------ response watchdog
  logic [TMO_W-1:0] tmo_q;
  logic             tmo_hit_q;
  wire waiting  = (wr_ost_q != '0) || (rd_ost_q != '0) || m_axi_awvalid || m_axi_arvalid || w_v_q;
  wire progress = aw_issue || ar_issue || w_fire || b_fire || r_fire;

  logic [31:0] wbytes;
  always_comb begin
    wbytes = '0;
    for (int i = 0; i < DB; i++) wbytes = wbytes + 32'(w_strb_q[i]);
  end

  always_ff @(posedge clk) begin
    if (!rst_n) begin
      aw1_v <= 1'b0; ar1_v <= 1'b0; aw2_v <= 1'b0; ar2_v <= 1'b0;
      aw2_ok <= 1'b0; ar2_ok <= 1'b0; aw2_shown <= 1'b0; ar2_shown <= 1'b0;
      aw1_q <= '0; ar1_q <= '0; aw2_q <= '0; ar2_q <= '0; aw2_m <= '0; ar2_m <= '0;
      wr_ost_q <= '0; rd_ost_q <= '0; wq_rd_q <= '0; wq_wr_q <= '0; wq_cnt_q <= '0; wbeat_q <= '0;
      w_v_q <= 1'b0; w_last_q <= 1'b0; w_data_q <= '0; w_strb_q <= '0;
      blocked_q <= 1'b0; violation_o <= 1'b0; axi_err_o <= 1'b0; bytes_o <= '0;
      tmo_q <= '0; tmo_hit_q <= 1'b0;
      for (int i = 0; i < MAX_OUTSTANDING; i++) wq_len[i] <= '0;
    end else begin
      // ---- AW stage 1 / 2
      if (aw_acc) begin
        aw1_q <= precheck(aw_in);
        aw1_v <= 1'b1;
      end else if (aw1_adv || isolate_i) begin
        aw1_v <= 1'b0;
      end
      if (aw1_adv && !isolate_i) begin
        aw2_q <= aw1_q.r.a; aw2_ok <= range_ok(aw1_q.fmt_ok, aw1_q.lo, aw1_q.hi); aw2_m <= xlate(aw1_q.r.addr); aw2_v <= 1'b1;
        aw2_shown <= 1'b0;
      end else if (aw2_adv || (isolate_i && !aw2_shown)) begin
        aw2_v <= 1'b0; aw2_shown <= 1'b0;
      end else if (m_axi_awvalid) begin
        aw2_shown <= 1'b1;   // presented to HBM: must stay until accepted
      end
      // ---- AR stage 1 / 2
      if (ar_acc) begin
        ar1_q <= precheck(ar_in);
        ar1_v <= 1'b1;
      end else if (ar1_adv || isolate_i) begin
        ar1_v <= 1'b0;
      end
      if (ar1_adv && !isolate_i) begin
        ar2_q <= ar1_q.r.a; ar2_ok <= range_ok(ar1_q.fmt_ok, ar1_q.lo, ar1_q.hi); ar2_m <= xlate(ar1_q.r.addr); ar2_v <= 1'b1;
        ar2_shown <= 1'b0;
      end else if (ar2_adv || (isolate_i && !ar2_shown)) begin
        ar2_v <= 1'b0; ar2_shown <= 1'b0;
      end else if (m_axi_arvalid) begin
        ar2_shown <= 1'b1;
      end

      // ---- outstanding bookkeeping
      if (aw_issue) begin
        wq_len[wq_wr_q] <= aw2_q.len;
        wq_wr_q <= wq_wr_q + WQ_AW'(1);
      end
      if (w_load && w_last) begin
        wq_rd_q <= wq_rd_q + WQ_AW'(1);
        wbeat_q <= '0;
      end else if (w_load) begin
        wbeat_q <= wbeat_q + 8'd1;
      end
      wq_cnt_q <= wq_cnt_q + OST_W'(aw_issue) - OST_W'(w_load && w_last);
      wr_ost_q <= wr_ost_q + OST_W'(aw_issue) - OST_W'(b_fire);
      rd_ost_q <= rd_ost_q + OST_W'(ar_issue) - OST_W'(r_done);

      // ---- W output register
      if (w_load) begin
        w_v_q    <= 1'b1;
        w_last_q <= w_last;
        w_data_q <= w_take_g ? s_axi_wdata : '0;
        w_strb_q <= w_take_g ? s_axi_wstrb : '0;
      end else if (w_fire) begin
        w_v_q <= 1'b0;
      end

      // ---- violations / errors
      violation_o <= (aw1_adv && !isolate_i && !range_ok(aw1_q.fmt_ok, aw1_q.lo, aw1_q.hi))
                     || (ar1_adv && !isolate_i && !range_ok(ar1_q.fmt_ok, ar1_q.lo, ar1_q.hi))
                     || (w_take_g && (s_axi_wlast != w_last));
      if (isolate_i) blocked_q <= 1'b0;
      else if ((aw1_adv && !range_ok(aw1_q.fmt_ok, aw1_q.lo, aw1_q.hi)) || (ar1_adv && !range_ok(ar1_q.fmt_ok, ar1_q.lo, ar1_q.hi)) || (w_take_g && (s_axi_wlast != w_last)))
        blocked_q <= 1'b1;

      if (!waiting || progress) begin
        tmo_q <= '0; tmo_hit_q <= 1'b0;
      end else if (RESP_TIMEOUT != 0 && !tmo_hit_q) begin
        tmo_q <= tmo_q + TMO_W'(1);
        if (32'(tmo_q) + 32'd1 >= RESP_TIMEOUT) tmo_hit_q <= 1'b1;
      end
      axi_err_o <= (aw1_adv && !isolate_i && !range_ok(aw1_q.fmt_ok, aw1_q.lo, aw1_q.hi))
                   || (ar1_adv && !isolate_i && !range_ok(ar1_q.fmt_ok, ar1_q.lo, ar1_q.hi))
                   || (w_take_g && (s_axi_wlast != w_last))
                   || (b_fire && m_axi_bresp[1]) || (r_fire && m_axi_rresp[1])
                   || (waiting && !progress && RESP_TIMEOUT != 0 && !tmo_hit_q
                       && 32'(tmo_q) + 32'd1 >= RESP_TIMEOUT);

      // ---- HBM byte accounting: enabled write strobes + requested read bytes
      bytes_o <= (w_fire ? wbytes : 32'd0)
                 + (ar_issue ? (32'({24'b0, ar2_q.len} + 32'd1) << ar2_q.size) : 32'd0);
    end
  end

  assign idle_o = !aw1_v && !ar1_v && !(aw2_v && aw2_shown) && !(ar2_v && ar2_shown)
                  && !(aw2_v && !isolate_i) && !(ar2_v && !isolate_i)
                  && wq_empty && !w_v_q && (wr_ost_q == '0) && (rd_ost_q == '0);

endmodule
