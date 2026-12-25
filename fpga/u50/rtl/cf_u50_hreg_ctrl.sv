// cf_u50_hreg_ctrl.sv - HREG-MAP-1 host control block (U50_FPGA_HOST_SPEC.md section 3, HREG-01..13).
//
// AXI4-Lite slave (32-bit little-endian word accesses) at HOST_REG_BASE + 0x00..0x7C plus the guest run
// controller.  Offsets, bits and error codes come from cf_u50_hreg_pkg (generated from
// contracts/interface_registry.json); the semantics follow the registry control_rules and the
// register-accurate host model host/src/u50_mock.c:
//   * CONTROL is write-one-pulse and reads 0.  0 is a no-op; more than one command bit or any bit [31:4]
//     is rejected with ERROR_CODE 0x01 and no state change.  The B response of a CONTROL write is
//     returned only after the command has been evaluated, so a STATUS / ERROR_CODE read issued after B
//     observes its effect (the host model applies commands instantaneously).
//   * START needs BUSY, DONE and FAULT clear and HBM_READY (else 0x01), then ENTRY_PC 4-byte aligned and
//     inside [IMAGE_ADDR, IMAGE_ADDR + IMAGE_SIZE), IMAGE_ADDR / RESULT_ADDR aligned to
//     2^ADDR_ALIGN_LOG2 (4 KiB), IMAGE_SIZE / RESULT_SIZE non-zero, both ranges inside the guest DRAM
//     window without 64-bit wrap and not overlapping (HREG v1 has no in-place declaration), else 0x02.
//     An accepted START clears ERROR_CODE and latches ENTRY_PC, IMAGE_*, RESULT_*, TIMEOUT_CYCLES and
//     RUN_ID for the guest; later host writes do not change the running guest's view.
//   * A rejected command writes its code to ERROR_CODE unless sticky FAULT holds the root cause, which
//     (with FAULT_PC) is preserved until CLEAR_DONE_ERROR or SOFT_RESET.
//   * The guest is held in reset unless a run is active (HREG-01: never released before HBM_READY).
//     Every terminal event - guest DONE, guest fault, HBM/AXI error or HBM_READY loss (0x03), watchdog
//     (0x05, TIMEOUT_CYCLES run cycles without DONE; 0 disables it), HALT, SOFT_RESET - puts the guest
//     back into reset, isolates its AXI master and waits until the HBM guard has drained every
//     outstanding transaction before BUSY drops and DONE / FAULT / IRQ_STATUS are updated.  That wait never
//     hides a fault: after DRAIN_CYCLES FAULT / ERROR_CODE / FAULT_PC (and the interrupt) are published with BUSY
//     still set, a DONE whose transactions never drained becomes an HBM/AXI fault (0x03), and a SOFT_RESET write
//     gets its response although BUSY stays set until the HBM side answers.  Only the
//     first event of a run is reported; HALT / SOFT_RESET discard a pending DONE (no stale DONE), keep a
//     pending fault (HALT) or clear everything (SOFT_RESET, HBM_READY preserved).  guest_fault_pend_i says that
//     the guest already faulted and only its log is still being flushed: HALT, an HBM/AXI error or the watchdog
//     then end the run with the guest's own fault code and PC (HOST-FLUSH-01).
//   * Reading a counter _LO latches its _HI word for an atomic 64-bit read (CYCLE counts run cycles).
// Accesses outside the window, unaligned addresses and partial-strobe writes get SLVERR (writes ignored);
// writes to RO / RESERVED registers are ignored with OKAY.  Synchronous active-low reset.
module cf_u50_hreg_ctrl
  import cf_u50_hreg_pkg::*;
#(
  parameter int unsigned VLEN_BITS       = 512,
  parameter logic [31:0] CAPABILITIES    = 32'h0000_003F,
  parameter int unsigned HOST_REG_BASE   = 0,
  parameter int unsigned CTRL_ADDR_W     = 12,
  parameter logic [63:0] DRAM_BASE       = MM_DRAM_BASE,
  parameter logic [63:0] DRAM_SIZE       = MM_DRAM_SIZE_U50_BOARD_BARE_METAL,
  parameter int unsigned ADDR_ALIGN_LOG2 = 12,
  parameter int unsigned DRAIN_CYCLES    = 1 << 16,
  parameter int unsigned SPM_INC_W       = 8,
  parameter int unsigned BYTES_INC_W     = 32
) (
  input  logic                   clk,
  input  logic                   rst_n,
  // AXI4-Lite control slave
  input  logic [CTRL_ADDR_W-1:0] s_axil_awaddr,
  input  logic                   s_axil_awvalid,
  output logic                   s_axil_awready,
  input  logic [31:0]            s_axil_wdata,
  input  logic [3:0]             s_axil_wstrb,
  input  logic                   s_axil_wvalid,
  output logic                   s_axil_wready,
  output logic [1:0]             s_axil_bresp,
  output logic                   s_axil_bvalid,
  input  logic                   s_axil_bready,
  input  logic [CTRL_ADDR_W-1:0] s_axil_araddr,
  input  logic                   s_axil_arvalid,
  output logic                   s_axil_arready,
  output logic [31:0]            s_axil_rdata,
  output logic [1:0]             s_axil_rresp,
  output logic                   s_axil_rvalid,
  input  logic                   s_axil_rready,
  output logic                   irq_o,
  // platform: HBM calibrated and no catastrophic-temperature trip (synchronous to clk)
  input  logic                   hbm_ready_i,
  // guest run control (values latched on an accepted START)
  output logic                   guest_rst_n_o,
  output logic [63:0]            guest_entry_pc_o,
  output logic [63:0]            guest_image_addr_o,
  output logic [63:0]            guest_image_size_o,
  output logic [63:0]            guest_result_addr_o,
  output logic [31:0]            guest_result_size_o,
  output logic [31:0]            guest_run_id_o,
  input  logic                   guest_done_i,
  input  logic [31:0]            guest_checksum_i,
  input  logic                   guest_fault_i,
  input  logic                   guest_fault_pend_i,
  input  logic [7:0]             guest_fault_code_i,
  input  logic [63:0]            guest_fault_pc_i,
  input  logic [63:0]            guest_pc_i,
  input  logic                   guest_heartbeat_i,
  input  logic                   guest_spm_enabled_i,
  input  logic [SPM_INC_W-1:0]   guest_spm_reads_i,
  input  logic [SPM_INC_W-1:0]   guest_spm_writes_i,
  // HBM range guard
  output logic                   axi_isolate_o,
  input  logic                   axi_idle_i,
  input  logic                   axi_err_i,
  input  logic [BYTES_INC_W-1:0] hbm_bytes_i
);

  // ---------------------------------------------------------------- elaboration checks
  if (!vlen_bits_legal(VLEN_BITS)) begin : g_bad_vlen
    $error("cf_u50_hreg_ctrl: VLEN_BITS=%0d is not one of 128/256/512/1024/2048", VLEN_BITS);
  end
  if (HOST_REG_BASE % HREG_APERTURE_BYTES != 0 || HOST_REG_BASE + HREG_APERTURE_BYTES > (1 << CTRL_ADDR_W))
  begin : g_bad_base
    $error("cf_u50_hreg_ctrl: HOST_REG_BASE 0x%0h does not fit CTRL_ADDR_W=%0d", HOST_REG_BASE, CTRL_ADDR_W);
  end
  if (ADDR_ALIGN_LOG2 < 2 || ADDR_ALIGN_LOG2 > 21) begin : g_bad_align
    $error("cf_u50_hreg_ctrl: ADDR_ALIGN_LOG2=%0d out of range", ADDR_ALIGN_LOG2);
  end

  localparam logic [1:0] RESP_OKAY   = 2'b00;
  localparam logic [1:0] RESP_SLVERR = 2'b10;
  localparam logic [CTRL_ADDR_W:0] WIN_LO = (CTRL_ADDR_W + 1)'(HOST_REG_BASE);
  localparam logic [CTRL_ADDR_W:0] WIN_HI = (CTRL_ADDR_W + 1)'(HOST_REG_BASE + HREG_APERTURE_BYTES);
  localparam int unsigned STOP_DWELL = 3;   // cycles before trusting axi_idle_i after isolating
  localparam int unsigned CMD_SETTLE = 2;   // validation pipeline depth

  typedef enum logic [1:0] { R_IDLE = 2'd0, R_RUN = 2'd1, R_STOP = 2'd2 } run_state_t;
  typedef enum logic [1:0] { P_HALT = 2'd0, P_DONE = 2'd1, P_FAULT = 2'd2, P_RESET = 2'd3 } pend_t;

  // ---------------------------------------------------------------- registers
  run_state_t  state_q;
  pend_t       pend_q;
  logic [7:0]  pend_code_q;
  logic [63:0] pend_pc_q;
  logic [31:0] pend_sum_q;
  logic [1:0]  dwell_q;
  logic [31:0] drain_q;         // cycles spent in R_STOP
  logic        drain_late_q;    // ... reached DRAIN_CYCLES
  logic        published_q;     // the fault of this run was published before the drain finished

  logic        done_q, fault_q;
  logic [7:0]  error_q;
  logic [1:0]  irq_q;
  logic [63:0] entry_pc_q, image_addr_q, image_size_q, result_addr_q, fault_pc_q;
  logic [31:0] result_size_q, timeout_q, run_id_q, heartbeat_q, checksum_q;
  logic [63:0] cnt_q [4];      // CYCLE, SPM_READS, SPM_WRITES, HBM_BYTES
  logic [31:0] hi_q  [4];      // _HI words latched by _LO reads
  logic [31:0] wd_left_q;     // watchdog: run cycles left before TIMEOUT (0 = disabled / expired)
  logic        wd_q;          // watchdog expired (registered)

  // AXI4-Lite
  logic                   aw_q, w_q, bvalid_q, rvalid_q;
  logic [CTRL_ADDR_W-1:0] awaddr_q;
  logic [31:0]            wdata_q, rdata_q;
  logic [3:0]             wstrb_q;
  logic [1:0]             bresp_q, rresp_q;
  logic                   cmd_pend_q;
  logic [3:0]             cmd_bits_q;   // decoded one-hot command (0 = no-op)
  logic                   cmd_bad_q;    // more than one command bit, or any bit [31:4]
  logic [1:0]             cmd_wait_q;

  // ---------------------------------------------------------------- address decode
  /* verilator lint_off UNSIGNED */  // WIN_LO is 0 for HOST_REG_BASE 0x0000
  function automatic logic win_hit(input logic [CTRL_ADDR_W-1:0] a);
    return ({1'b0, a} >= WIN_LO) && ({1'b0, a} < WIN_HI) && (a[1:0] == 2'b00);
  endfunction
  /* verilator lint_on UNSIGNED */
  function automatic logic [6:0] win_rel(input logic [CTRL_ADDR_W-1:0] a);
    return 7'(a - CTRL_ADDR_W'(HOST_REG_BASE));
  endfunction

  assign s_axil_awready = !aw_q && !bvalid_q && !cmd_pend_q;
  assign s_axil_wready  = !w_q && !bvalid_q && !cmd_pend_q;
  assign s_axil_bvalid  = bvalid_q;
  assign s_axil_bresp   = bresp_q;
  assign s_axil_arready = !rvalid_q;
  assign s_axil_rvalid  = rvalid_q;
  assign s_axil_rdata   = rdata_q;
  assign s_axil_rresp   = rresp_q;

  wire wr_fire = aw_q && w_q;
  wire wr_hit  = win_hit(awaddr_q) && (wstrb_q == 4'hF);
  wire [6:0] wr_rel = win_rel(awaddr_q);
  wire rd_fire = s_axil_arvalid && !rvalid_q;
  wire rd_hit  = win_hit(s_axil_araddr);
  wire [6:0] rd_rel = win_rel(s_axil_araddr);

  // ---------------------------------------------------------------- STATUS
  wire running = (state_q == R_RUN);
  wire hbm_ready = hbm_ready_i;
  logic [31:0] status;
  always_comb begin
    status = '0;
    status[HREG_STATUS_BUSY]        = (state_q != R_IDLE);
    status[HREG_STATUS_HALTED]      = (state_q == R_IDLE);
    status[HREG_STATUS_DONE]        = done_q;
    status[HREG_STATUS_FAULT]       = fault_q;
    status[HREG_STATUS_HBM_READY]   = hbm_ready;
    status[HREG_STATUS_SPM_ENABLED] = running && guest_spm_enabled_i && CAPABILITIES[HREG_CAP_CACHEFLEX_SPM];
  end

  // ---------------------------------------------------------------- read mux
  logic [31:0] rd_data;
  always_comb begin
    rd_data = '0;
    unique case (rd_rel)
      HREG_DEVICE_ID:       rd_data = HREG_DEVICE_ID_MAGIC;
      HREG_ABI_VERSION:     rd_data = HREG_ABI_VERSION_VALUE;
      HREG_CAPABILITIES:    rd_data = CAPABILITIES;
      HREG_VLEN_BITS:       rd_data = 32'(VLEN_BITS);
      HREG_STATUS:          rd_data = status;
      HREG_ERROR_CODE:      rd_data = {24'b0, error_q};
      HREG_IRQ_STATUS:      rd_data = {30'b0, irq_q};
      HREG_ENTRY_PC_LO:     rd_data = entry_pc_q[31:0];
      HREG_ENTRY_PC_HI:     rd_data = entry_pc_q[63:32];
      HREG_IMAGE_ADDR_LO:   rd_data = image_addr_q[31:0];
      HREG_IMAGE_ADDR_HI:   rd_data = image_addr_q[63:32];
      HREG_IMAGE_SIZE_LO:   rd_data = image_size_q[31:0];
      HREG_IMAGE_SIZE_HI:   rd_data = image_size_q[63:32];
      HREG_RESULT_ADDR_LO:  rd_data = result_addr_q[31:0];
      HREG_RESULT_ADDR_HI:  rd_data = result_addr_q[63:32];
      HREG_RESULT_SIZE:     rd_data = result_size_q;
      HREG_TIMEOUT_CYCLES:  rd_data = timeout_q;
      HREG_CYCLE_LO:        rd_data = cnt_q[0][31:0];
      HREG_CYCLE_HI:        rd_data = hi_q[0];
      HREG_SPM_READS_LO:    rd_data = cnt_q[1][31:0];
      HREG_SPM_READS_HI:    rd_data = hi_q[1];
      HREG_SPM_WRITES_LO:   rd_data = cnt_q[2][31:0];
      HREG_SPM_WRITES_HI:   rd_data = hi_q[2];
      HREG_HBM_BYTES_LO:    rd_data = cnt_q[3][31:0];
      HREG_HBM_BYTES_HI:    rd_data = hi_q[3];
      HREG_HEARTBEAT:       rd_data = heartbeat_q;
      HREG_FAULT_PC_LO:     rd_data = fault_pc_q[31:0];
      HREG_FAULT_PC_HI:     rd_data = fault_pc_q[63:32];
      HREG_RUN_ID:          rd_data = run_id_q;
      HREG_RESULT_CHECKSUM: rd_data = checksum_q;
      default:              rd_data = '0;   // CONTROL (W1P) and RESERVED read 0
    endcase
  end

  // ---------------------------------------------------------------- START bounds validation (2 stages)
  logic        v1_mis, v1_zero, v1_img_ge, v1_img_szok, v1_res_ge, v1_res_szok, v1_ent_ge;
  logic [63:0] v1_img_off, v1_img_lim, v1_res_off, v1_res_lim, v1_ent_off, v1_img_sz;
  logic [64:0] v1_img_lo, v1_img_end, v1_res_lo, v1_res_end;
  localparam logic [64:0] PB_LO  = {1'b0, MM_RUN_PARAMS_BASE};              // reserved run-parameter page (CFPB)
  localparam logic [64:0] PB_END = {1'b0, MM_RUN_PARAMS_BASE + MM_RUN_PARAMS_SIZE};
  logic        bounds_bad_q;
  wire  [63:0] res_size64 = {32'b0, result_size_q};
  always_ff @(posedge clk) begin
    v1_mis      <= (entry_pc_q[1:0] != 2'b00) || (image_addr_q[ADDR_ALIGN_LOG2-1:0] != '0)
                   || (result_addr_q[ADDR_ALIGN_LOG2-1:0] != '0);
    v1_zero     <= (image_size_q == '0) || (result_size_q == '0);
    v1_img_ge   <= image_addr_q >= DRAM_BASE;
    v1_img_off  <= image_addr_q - DRAM_BASE;
    v1_img_szok <= image_size_q <= DRAM_SIZE;
    v1_img_lim  <= DRAM_SIZE - image_size_q;
    v1_res_ge   <= result_addr_q >= DRAM_BASE;
    v1_res_off  <= result_addr_q - DRAM_BASE;
    v1_res_szok <= res_size64 <= DRAM_SIZE;
    v1_res_lim  <= DRAM_SIZE - res_size64;
    v1_ent_ge   <= entry_pc_q >= image_addr_q;
    v1_ent_off  <= entry_pc_q - image_addr_q;
    v1_img_sz   <= image_size_q;
    v1_img_lo   <= {1'b0, image_addr_q};
    v1_img_end  <= {1'b0, image_addr_q} + {1'b0, image_size_q};
    v1_res_lo   <= {1'b0, result_addr_q};
    v1_res_end  <= {1'b0, result_addr_q} + {1'b0, res_size64};
    bounds_bad_q <= v1_mis || v1_zero
                    || !(v1_img_ge && v1_img_szok && (v1_img_off <= v1_img_lim))
                    || !(v1_res_ge && v1_res_szok && (v1_res_off <= v1_res_lim))
                    || !(v1_ent_ge && (v1_ent_off < v1_img_sz))
                    || ((v1_img_lo < v1_res_end) && (v1_res_lo < v1_img_end))
                    || ((v1_img_lo < PB_END) && (PB_LO < v1_img_end))
                    || ((v1_res_lo < PB_END) && (PB_LO < v1_res_end));
  end

  // ---------------------------------------------------------------- command decode
  wire        cmd_go      = cmd_pend_q && (cmd_wait_q == 2'd0);
  // the CONTROL word is decoded when the write is captured (cmd_bits_q / cmd_bad_q are registered)
  wire [3:0]  wr_cmd_lo   = wdata_q[3:0];
  wire        wr_cmd_bad  = (wdata_q[31:4] != '0) || ((wr_cmd_lo & (wr_cmd_lo - 4'd1)) != 4'd0);
  wire        cmd_illegal = cmd_bad_q;
  wire        c_start     = cmd_go && cmd_bits_q[HREG_CONTROL_START];
  wire        c_halt      = cmd_go && cmd_bits_q[HREG_CONTROL_HALT];
  wire        c_sreset    = cmd_go && cmd_bits_q[HREG_CONTROL_SOFT_RESET];
  wire        c_clear     = cmd_go && cmd_bits_q[HREG_CONTROL_CLEAR_DONE_ERROR];
  wire        start_state_ok = (state_q == R_IDLE) && !done_q && !fault_q && hbm_ready;
  wire        start_accept   = c_start && start_state_ok && !bounds_bad_q;
  logic       reject;
  logic [7:0] reject_code;
  always_comb begin
    reject      = 1'b0;
    reject_code = HREG_ERR_OK;
    if (cmd_go && cmd_illegal) begin
      reject = 1'b1; reject_code = HREG_ERR_ILLEGAL_CMD_STATE;
    end else if (c_start && !start_state_ok) begin
      reject = 1'b1; reject_code = HREG_ERR_ILLEGAL_CMD_STATE;
    end else if (c_start && bounds_bad_q) begin
      reject = 1'b1; reject_code = HREG_ERR_BAD_IMAGE_BOUNDS;
    end
  end

  // ---------------------------------------------------------------- run events (first event wins)
  logic        ev;
  pend_t       ev_kind;
  logic [7:0]  ev_code;
  logic [63:0] ev_pc;
  wire         wd_expired = wd_q;   // TIMEOUT_CYCLES run cycles elapsed without DONE
  wire  [7:0]  g_code = (guest_fault_code_i == HREG_ERR_OK || guest_fault_code_i > HREG_ERR_ABI_VLEN_MISMATCH)
                        ? HREG_ERR_GUEST_TRAP : guest_fault_code_i;
  always_comb begin
    ev = 1'b0; ev_kind = P_HALT; ev_code = HREG_ERR_OK; ev_pc = guest_pc_i;
    if (c_sreset) begin
      ev = 1'b1; ev_kind = P_RESET;
    end else if (guest_fault_pend_i && (c_halt || !hbm_ready || axi_err_i || guest_fault_i || wd_expired)) begin
      ev = 1'b1; ev_kind = P_FAULT; ev_pc = guest_fault_pc_i; ev_code = g_code;
    end else if (c_halt) begin
      ev = 1'b1; ev_kind = P_HALT;
    end else if (!hbm_ready || axi_err_i) begin
      ev = 1'b1; ev_kind = P_FAULT; ev_code = HREG_ERR_HBM_AXI_ERROR;
    end else if (guest_fault_i) begin
      ev = 1'b1; ev_kind = P_FAULT; ev_code = g_code;
      ev_pc = (g_code == HREG_ERR_TIMEOUT) ? guest_pc_i : guest_fault_pc_i;   // flush bound of a finished guest
    end else if (guest_done_i) begin
      ev = 1'b1; ev_kind = P_DONE;
    end else if (wd_expired) begin
      ev = 1'b1; ev_kind = P_FAULT; ev_code = HREG_ERR_TIMEOUT;
    end
  end
  wire stop_complete = (state_q == R_STOP) && (dwell_q == 2'd0) && axi_idle_i;
  wire sreset_now    = c_sreset && (state_q == R_IDLE);
  wire publish       = (state_q == R_STOP) && drain_late_q && !stop_complete && (pend_q == P_FAULT) && !published_q
                       && !c_sreset;

  // IRQ_STATUS RW1C clear mask and completion set mask; irq_d: its next value
  logic [1:0] irq_clr, irq_set, irq_d;
  always_comb begin
    irq_clr = (wr_fire && wr_hit && wr_rel == HREG_IRQ_STATUS) ? wdata_q[1:0] : 2'b00;
    irq_set = 2'b00;
    irq_set[HREG_IRQ_DONE_IRQ]  = stop_complete && (pend_q == P_DONE);
    irq_set[HREG_IRQ_FAULT_IRQ] = (stop_complete && (pend_q == P_FAULT) && !published_q) || publish;
    irq_d = (irq_q & ~irq_clr) | irq_set;
  end

  // ---------------------------------------------------------------- state
  always_ff @(posedge clk) begin
    if (!rst_n || sreset_now || (stop_complete && pend_q == P_RESET)) begin
      // power-on reset, or SOFT_RESET (guest + register state; HBM contents and HBM_READY preserved)
      state_q <= R_IDLE; pend_q <= P_HALT; pend_code_q <= HREG_ERR_OK; pend_pc_q <= '0; pend_sum_q <= '0;
      dwell_q <= '0; drain_q <= '0; drain_late_q <= 1'b0; published_q <= 1'b0;
      done_q <= 1'b0; fault_q <= 1'b0; error_q <= HREG_ERR_OK; irq_q <= '0; irq_o <= 1'b0;
      entry_pc_q <= '0; image_addr_q <= '0; image_size_q <= '0; result_addr_q <= '0; fault_pc_q <= '0;
      result_size_q <= '0; timeout_q <= '0; run_id_q <= '0; heartbeat_q <= '0; checksum_q <= '0;
      for (int k = 0; k < 4; k++) begin
        cnt_q[k] <= '0;
        hi_q[k]  <= '0;
      end
      wd_left_q <= '0; wd_q <= 1'b0;
      guest_entry_pc_o <= '0; guest_image_addr_o <= '0; guest_image_size_o <= '0;
      guest_result_addr_o <= '0; guest_result_size_o <= '0; guest_run_id_o <= '0;
      if (!rst_n) begin
        aw_q <= 1'b0; w_q <= 1'b0; bvalid_q <= 1'b0; rvalid_q <= 1'b0; cmd_pend_q <= 1'b0;
        awaddr_q <= '0; wdata_q <= '0; wstrb_q <= '0; rdata_q <= '0; bresp_q <= RESP_OKAY;
        rresp_q <= RESP_OKAY; cmd_bits_q <= '0; cmd_bad_q <= 1'b0; cmd_wait_q <= '0;
      end else begin
        // the SOFT_RESET CONTROL write completes now (immediately when idle, after the drain otherwise)
        if (cmd_go) begin
          cmd_pend_q <= 1'b0; bvalid_q <= 1'b1; bresp_q <= RESP_OKAY;
        end
        if (s_axil_bvalid && s_axil_bready) bvalid_q <= 1'b0;
        if (rd_fire) begin
          rvalid_q <= 1'b1; rdata_q <= rd_hit ? rd_data : 32'd0; rresp_q <= rd_hit ? RESP_OKAY : RESP_SLVERR;
        end else if (rvalid_q && s_axil_rready) begin
          rvalid_q <= 1'b0;
        end
      end
    end else begin
      // ---------------- counters (64-bit, wrap)
      if (running) begin
        cnt_q[0] <= cnt_q[0] + 64'd1;
        cnt_q[1] <= cnt_q[1] + 64'(guest_spm_reads_i);
        cnt_q[2] <= cnt_q[2] + 64'(guest_spm_writes_i);
        if (guest_heartbeat_i) heartbeat_q <= heartbeat_q + 32'd1;
        // watchdog: expires in the run cycle that follows TIMEOUT_CYCLES run cycles (0 disables it)
        if (wd_left_q != 32'd0) wd_left_q <= wd_left_q - 32'd1;
        if (wd_left_q == 32'd1) wd_q <= 1'b1;
      end
      cnt_q[3] <= cnt_q[3] + 64'(hbm_bytes_i);

      // ---------------- AXI4-Lite read (a _LO read latches the matching _HI word)
      if (rd_fire) begin
        rvalid_q <= 1'b1;
        rdata_q  <= rd_hit ? rd_data : 32'd0;
        rresp_q  <= rd_hit ? RESP_OKAY : RESP_SLVERR;
        if (rd_hit) begin
          unique case (rd_rel)
            HREG_CYCLE_LO:      hi_q[0] <= cnt_q[0][63:32];
            HREG_SPM_READS_LO:  hi_q[1] <= cnt_q[1][63:32];
            HREG_SPM_WRITES_LO: hi_q[2] <= cnt_q[2][63:32];
            HREG_HBM_BYTES_LO:  hi_q[3] <= cnt_q[3][63:32];
            default: ;
          endcase
        end
      end else if (rvalid_q && s_axil_rready) begin
        rvalid_q <= 1'b0;
      end

      // ---------------- AXI4-Lite write
      if (s_axil_awvalid && s_axil_awready) begin
        aw_q <= 1'b1; awaddr_q <= s_axil_awaddr;
      end
      if (s_axil_wvalid && s_axil_wready) begin
        w_q <= 1'b1; wdata_q <= s_axil_wdata; wstrb_q <= s_axil_wstrb;
      end
      if (s_axil_bvalid && s_axil_bready) bvalid_q <= 1'b0;
      if (wr_fire) begin
        aw_q <= 1'b0; w_q <= 1'b0;
        if (!wr_hit) begin
          bvalid_q <= 1'b1; bresp_q <= RESP_SLVERR;
        end else if (wr_rel == HREG_CONTROL) begin
          cmd_pend_q <= 1'b1; cmd_wait_q <= 2'(CMD_SETTLE);
          cmd_bad_q  <= wr_cmd_bad;
          cmd_bits_q <= wr_cmd_bad ? 4'd0 : wr_cmd_lo;
        end else begin
          bvalid_q <= 1'b1; bresp_q <= RESP_OKAY;
          unique case (wr_rel)
            HREG_ENTRY_PC_LO:    entry_pc_q[31:0]     <= wdata_q;
            HREG_ENTRY_PC_HI:    entry_pc_q[63:32]    <= wdata_q;
            HREG_IMAGE_ADDR_LO:  image_addr_q[31:0]   <= wdata_q;
            HREG_IMAGE_ADDR_HI:  image_addr_q[63:32]  <= wdata_q;
            HREG_IMAGE_SIZE_LO:  image_size_q[31:0]   <= wdata_q;
            HREG_IMAGE_SIZE_HI:  image_size_q[63:32]  <= wdata_q;
            HREG_RESULT_ADDR_LO: result_addr_q[31:0]  <= wdata_q;
            HREG_RESULT_ADDR_HI: result_addr_q[63:32] <= wdata_q;
            HREG_RESULT_SIZE:    result_size_q        <= wdata_q;
            HREG_TIMEOUT_CYCLES: timeout_q            <= wdata_q;
            HREG_RUN_ID:         run_id_q             <= wdata_q;
            default: ;   // RO / RESERVED: ignored; IRQ_STATUS handled below
          endcase
        end
      end
      if (cmd_pend_q && cmd_wait_q != 2'd0) cmd_wait_q <= cmd_wait_q - 2'd1;
      if (cmd_go && !(c_sreset && state_q != R_IDLE && !drain_late_q)) begin
        cmd_pend_q <= 1'b0; bvalid_q <= 1'b1; bresp_q <= RESP_OKAY;
      end

      // ---------------- IRQ_STATUS: RW1C, a same-cycle completion wins.  The line is a register of its own, equal to
      // |irq_q in every cycle: the platform samples it on another clock, where a gate after irq_q could glitch (CDC-10)
      irq_q <= irq_d;
      irq_o <= |irq_d;

      // ---------------- commands
      if (reject && !fault_q) error_q <= reject_code;
      if (c_clear) begin
        done_q <= 1'b0; fault_q <= 1'b0; error_q <= HREG_ERR_OK; fault_pc_q <= '0;
      end
      if (start_accept) begin
        error_q <= HREG_ERR_OK;
        guest_entry_pc_o    <= entry_pc_q;
        guest_image_addr_o  <= image_addr_q;
        guest_image_size_o  <= image_size_q;
        guest_result_addr_o <= result_addr_q;
        guest_result_size_o <= result_size_q;
        guest_run_id_o      <= run_id_q;
        wd_left_q           <= timeout_q;
        wd_q                <= 1'b0;
        state_q             <= R_RUN;
      end

      // ---------------- run / stop
      unique case (state_q)
        R_IDLE: ;
        R_RUN: if (ev) begin
          state_q <= R_STOP; pend_q <= ev_kind; pend_code_q <= ev_code; pend_pc_q <= ev_pc;
          pend_sum_q <= guest_checksum_i; dwell_q <= 2'(STOP_DWELL);
          drain_q <= '0; drain_late_q <= 1'b0; published_q <= 1'b0;
        end
        R_STOP: begin
          if (dwell_q != 2'd0) dwell_q <= dwell_q - 2'd1;
          if (!drain_late_q) begin
            drain_q      <= drain_q + 32'd1;
            drain_late_q <= (drain_q == 32'(DRAIN_CYCLES - 1));
          end
          if (drain_late_q && !stop_complete && pend_q == P_DONE) begin
            pend_q <= P_FAULT; pend_code_q <= HREG_ERR_HBM_AXI_ERROR;
          end
          if (publish) begin
            published_q <= 1'b1; fault_q <= 1'b1; error_q <= pend_code_q; fault_pc_q <= pend_pc_q;
          end
          // commands while draining: SOFT_RESET wins; HALT discards a pending DONE, keeps a fault
          if (c_sreset) pend_q <= P_RESET;
          else if (c_halt && pend_q == P_DONE) pend_q <= P_HALT;
          if (stop_complete) begin
            state_q <= R_IDLE;
            unique case (pend_q)
              P_DONE:  begin done_q <= 1'b1; checksum_q <= pend_sum_q; end
              P_FAULT: if (!published_q) begin
                fault_q <= 1'b1; error_q <= pend_code_q; fault_pc_q <= pend_pc_q;
              end
              default: ;
            endcase
          end
        end
        default: state_q <= R_IDLE;
      endcase
    end
  end

  // guest reset / AXI isolation are registered: the guest only runs in R_RUN
  always_ff @(posedge clk) begin
    if (!rst_n) begin
      guest_rst_n_o <= 1'b0;
      axi_isolate_o <= 1'b1;
    end else begin
      guest_rst_n_o <= (state_q == R_RUN) && !ev;
      axi_isolate_o <= !((state_q == R_RUN) && !ev);
    end
  end

endmodule
