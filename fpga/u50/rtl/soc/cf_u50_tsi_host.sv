// cf_u50_tsi_host.sv - synthesizable run-control host of the Ocelot guest SoC (GUEST_KIND 1).
//
// In RTL simulation the Chipyard SoC is booted and watched by a C++ TSI host (SimSerial / p1_tsi.cc).
// This FSM does the same job in hardware with the same TSI word protocol (testchipip SerialAdapter:
// cmd 0 read / 1 write, addr[31:0], addr[63:32], nwords-1 [31:0], [63:32], data words), so the SoC RTL
// itself stays unmodified.  Every access goes through the coherent system bus.  After guest reset release:
//   1. clear mailbox state / exit_code (a stale DONE of an earlier run in HBM is never reported, HREG-05);
//   2. BOOT_ADDR_REG = ENTRY_PC, read it back (orders the write), then CLINT msip[0] = 1: the boot ROM
//      leaves its wfi loop and jumps to ENTRY_PC;
//   3. poll mailbox state every POLL_CYCLES cycles until DONE, TRAPPED or MISMATCH;
//   4. fetch mcause / mepc and, unless the state is DONE, raise fault_pend_o with the fault code (TRAPPED -> 0x04,
//      or 0x06 for the CacheFlex SPM fault cause, MISMATCH -> 0x08) and PC.  From here on the fault is known to
//      cf_u50_hreg_ctrl: a watchdog, HBM error or HALT during the flush below reports this fault, not its own;
//   5. wait until log_tail is stable over SETTLE_CYCLES (the monitor prints its last line after the state word);
//   6. clean the lines the non-coherent host DMA reads next out of L1 / L2 with the InclusiveCache Flush64
//      register (the L2 is inclusive: a flush probes the L1 D-cache first): the mailbox header page, the written part
//      of the log ring and, after DONE only, [RESULT_ADDR, RESULT_ADDR + RESULT_SIZE).  Each register write is acknowledged
//      only after its line was written back, and the SerialAdapter serves commands in order, so the final
//      read-back proves all of them reached the memory port (HREG-03 "guest cleans before DONE");
//   7. pulse done_o (state DONE; the exit code is in the mailbox, as with the host mock) or fault_o.
// Steps 4..6 are cycle-bounded (HOST-FLUSH-01): after FAULT_FLUSH_CYCLES a faulted run is reported with its code
// and PC although its log may be incomplete; after DONE_FLUSH_CYCLES a finished run is reported as TIMEOUT
// (0x05), never as DONE, because its results are not proven to be in HBM.  An HBM / AXI error or a lost HBM_READY
// bypasses the flush altogether: cf_u50_hreg_ctrl ends the run at once and resets this FSM, and it does the same
// when the watchdog stops a guest that never finishes.
module cf_u50_tsi_host
  import cf_u50_hreg_pkg::*;
#(
  parameter int unsigned POLL_CYCLES   = 1024,
  parameter int unsigned SETTLE_CYCLES = 4096,
  parameter int unsigned BOOT_WAIT     = 64,
  parameter int unsigned FAULT_FLUSH_CYCLES = 1 << 22,   // mailbox + 1 MiB log ring at ~100 cycles a line: 1.6 M
  parameter int unsigned DONE_FLUSH_CYCLES  = 1 << 28,   // ... + the largest result buffer (256 MiB window): 4 M lines
  parameter logic [63:0] BOOT_ADDR_REG = 64'h0000_4000,
  parameter logic [63:0] CLINT_MSIP0   = 64'h0200_0000,
  parameter logic [63:0] L2_FLUSH64    = 64'h0201_0200,
  parameter logic [63:0] SPM_CAUSE     = 64'd24
) (
  input  logic        clk,
  input  logic        rst_n,
  input  logic [63:0] entry_pc_i,
  input  logic [63:0] result_addr_i,
  input  logic [31:0] result_size_i,
  output logic        done_o,
  output logic        fault_o,
  output logic        fault_pend_o,   // fault_code_o / fault_pc_o are final, the flush is still running
  output logic [7:0]  fault_code_o,
  output logic [63:0] fault_pc_o,
  // TSI word stream to / from the SerialAdapter
  output logic        tsi_in_valid,
  output logic [31:0] tsi_in_bits,
  input  logic        tsi_in_ready,
  input  logic        tsi_out_valid,
  input  logic [31:0] tsi_out_bits,
  output logic        tsi_out_ready
);

  localparam logic [63:0] LOG_BASE  = MM_MAILBOX_BASE + 64'h1000;      // sw/firmware/mailbox.h CF_MB_LOG_RING_OFFSET
  localparam logic [63:0] LOG_BYTES = MM_MAILBOX_SIZE - 64'h1000;
  localparam int unsigned CW = $clog2(((SETTLE_CYCLES > POLL_CYCLES) ? SETTLE_CYCLES : POLL_CYCLES) + BOOT_WAIT + 1);

  // ------------------------------------------------------------------ one TSI transaction (1 or 2 words)
  logic        x_start, x_busy_q, x_done, x_write_q, x_two_q, x_rx_q;
  logic        rq_write, rq_two;
  logic [63:0] rq_addr, rq_data;
  logic [63:0] x_addr_q, x_data_q, x_rdata_q;
  logic [2:0]  x_tx_q;     // next word to send: 0 cmd, 1-2 addr, 3-4 len, 5-6 data
  logic        x_rx_idx_q;
  wire  [2:0]  x_last = x_write_q ? (x_two_q ? 3'd6 : 3'd5) : 3'd4;

  always_comb begin
    unique case (x_tx_q)
      3'd0:    tsi_in_bits = {31'b0, x_write_q};
      3'd1:    tsi_in_bits = x_addr_q[31:0];
      3'd2:    tsi_in_bits = x_addr_q[63:32];
      3'd3:    tsi_in_bits = {31'b0, x_two_q};
      3'd4:    tsi_in_bits = 32'b0;
      3'd5:    tsi_in_bits = x_data_q[31:0];
      default: tsi_in_bits = x_data_q[63:32];
    endcase
  end
  assign tsi_in_valid  = x_busy_q && !x_rx_q;
  assign tsi_out_ready = x_busy_q && x_rx_q;
  // a write completes when its last word is accepted; the adapter holds the next command until the ack
  wire tx_last = tsi_in_valid && tsi_in_ready && (x_tx_q == x_last);
  wire rx_last = tsi_out_ready && tsi_out_valid && (x_rx_idx_q == x_two_q);
  assign x_done = (tx_last && x_write_q) || rx_last;

  always_ff @(posedge clk) begin
    if (!rst_n) begin
      x_busy_q <= 1'b0; x_write_q <= 1'b0; x_two_q <= 1'b0; x_rx_q <= 1'b0; x_tx_q <= '0; x_rx_idx_q <= 1'b0;
      x_addr_q <= '0; x_data_q <= '0; x_rdata_q <= '0;
    end else if (x_start) begin
      x_busy_q <= 1'b1; x_write_q <= rq_write; x_two_q <= rq_two; x_rx_q <= 1'b0; x_tx_q <= '0; x_rx_idx_q <= 1'b0;
      x_addr_q <= rq_addr; x_data_q <= rq_data; x_rdata_q <= '0;
    end else begin
      if (tsi_in_valid && tsi_in_ready) begin
        if (tx_last) begin
          if (x_write_q) x_busy_q <= 1'b0;
          else x_rx_q <= 1'b1;
        end else begin
          x_tx_q <= x_tx_q + 3'd1;
        end
      end
      if (tsi_out_ready && tsi_out_valid) begin
        if (x_rx_idx_q) x_rdata_q[63:32] <= tsi_out_bits;
        else            x_rdata_q[31:0]  <= tsi_out_bits;
        x_rx_idx_q <= 1'b1;
        if (rx_last) x_busy_q <= 1'b0;
      end
    end
  end

  // ------------------------------------------------------------------ run sequence
  typedef enum logic [3:0] {
    Q_BOOT_WAIT, Q_CLR_MB, Q_BOOT_REG, Q_BOOT_RB, Q_MSIP, Q_POLL_WAIT, Q_POLL, Q_CAUSE, Q_EPC, Q_SETTLE,
    Q_TAIL, Q_FL_MB, Q_FL_LOG, Q_FL_RES, Q_SYNC, Q_END
  } seq_t;
  seq_t        seq_q;
  logic        issued_q;                 // the transaction of the current state was started
  logic        eval_q;                   // its read data are in x_rdata_q
  logic [CW-1:0] cnt_q;
  logic [31:0] state_q;
  logic [63:0] tail_q, cause_q, line_q, line_end_q;
  logic        tail_seen_q;
  logic        term_q;                   // a terminal mailbox state was read: the bound below is running
  logic [31:0] term_cnt_q;
  logic        late_q;                   // the bound expired
  wire         is_done = (state_q == MB_STATE_DONE);

  wire is_xact = (seq_q != Q_BOOT_WAIT) && (seq_q != Q_POLL_WAIT) && (seq_q != Q_SETTLE) && (seq_q != Q_END);
  assign x_start = is_xact && !issued_q && !eval_q
                   && !((seq_q == Q_FL_LOG || seq_q == Q_FL_RES) && line_q >= line_end_q);

  wire [63:0] res_end = result_addr_i + {32'b0, result_size_i};
  wire [63:0] log_used = (tail_q > LOG_BYTES) ? LOG_BYTES : tail_q;

  always_comb begin
    rq_write = 1'b0; rq_two = 1'b1; rq_addr = '0; rq_data = '0;
    unique case (seq_q)
      Q_CLR_MB:   begin rq_write = 1'b1; rq_addr = MM_MAILBOX_BASE + 64'(MB_STATE_OFFSET); end
      Q_BOOT_REG: begin rq_write = 1'b1; rq_addr = BOOT_ADDR_REG; rq_data = entry_pc_i; end
      Q_BOOT_RB:  rq_addr = BOOT_ADDR_REG;
      Q_MSIP:     begin rq_write = 1'b1; rq_two = 1'b0; rq_addr = CLINT_MSIP0; rq_data = 64'd1; end
      Q_POLL:     rq_addr = MM_MAILBOX_BASE + 64'(MB_STATE_OFFSET);
      Q_TAIL:     rq_addr = MM_MAILBOX_BASE + 64'(MB_LOG_TAIL_OFFSET);
      Q_CAUSE:    rq_addr = MM_MAILBOX_BASE + 64'(MB_MCAUSE_OFFSET);
      Q_EPC:      rq_addr = MM_MAILBOX_BASE + 64'(MB_MEPC_OFFSET);
      Q_FL_MB, Q_FL_LOG, Q_FL_RES: begin rq_write = 1'b1; rq_addr = L2_FLUSH64; rq_data = line_q; end
      Q_SYNC:     rq_addr = BOOT_ADDR_REG;
      default: ;
    endcase
  end

  always_ff @(posedge clk) begin
    if (!rst_n) begin
      seq_q <= Q_BOOT_WAIT; issued_q <= 1'b0; eval_q <= 1'b0; cnt_q <= '0; state_q <= '0; tail_q <= '0;
      cause_q <= '0; line_q <= '0; line_end_q <= '0; tail_seen_q <= 1'b0;
      term_q <= 1'b0; term_cnt_q <= '0; late_q <= 1'b0;
      done_o <= 1'b0; fault_o <= 1'b0; fault_pend_o <= 1'b0; fault_code_o <= '0; fault_pc_o <= '0;
    end else begin
      done_o <= 1'b0; fault_o <= 1'b0;
      if (x_start) issued_q <= 1'b1;
      if (x_done) begin issued_q <= 1'b0; eval_q <= 1'b1; end
      if (eval_q) eval_q <= 1'b0;
      if (term_q) begin
        term_cnt_q <= term_cnt_q + 32'd1;
        late_q     <= late_q || (term_cnt_q == (is_done ? 32'(DONE_FLUSH_CYCLES) : 32'(FAULT_FLUSH_CYCLES)));
      end
      unique case (seq_q)
        Q_BOOT_WAIT: begin
          cnt_q <= cnt_q + 1'b1;
          if (cnt_q == CW'(BOOT_WAIT)) seq_q <= Q_CLR_MB;
        end
        Q_CLR_MB:   if (eval_q) seq_q <= Q_BOOT_REG;
        Q_BOOT_REG: if (eval_q) seq_q <= Q_BOOT_RB;
        Q_BOOT_RB:  if (eval_q) seq_q <= Q_MSIP;
        Q_MSIP:     if (eval_q) begin seq_q <= Q_POLL_WAIT; cnt_q <= '0; end
        Q_POLL_WAIT: begin
          cnt_q <= cnt_q + 1'b1;
          if (cnt_q == CW'(POLL_CYCLES)) seq_q <= Q_POLL;
        end
        Q_POLL: if (eval_q) begin
          state_q <= x_rdata_q[31:0];
          cnt_q   <= '0;
          if (x_rdata_q[31:0] == MB_STATE_DONE || x_rdata_q[31:0] == MB_STATE_TRAPPED
              || x_rdata_q[31:0] == MB_STATE_MISMATCH) begin
            seq_q        <= Q_CAUSE;
            term_q       <= 1'b1;
            fault_code_o <= (x_rdata_q[31:0] == MB_STATE_MISMATCH) ? HREG_ERR_ABI_VLEN_MISMATCH : HREG_ERR_GUEST_TRAP;
            fault_pc_o   <= entry_pc_i;
          end else seq_q <= Q_POLL_WAIT;
        end
        Q_CAUSE: if (eval_q) begin cause_q <= x_rdata_q; seq_q <= Q_EPC; end
        Q_EPC: if (eval_q) begin
          if (state_q == MB_STATE_TRAPPED) begin
            fault_pc_o <= x_rdata_q;
            if (cause_q == SPM_CAUSE) fault_code_o <= HREG_ERR_SPM_OWNER_FAULT;
          end
          fault_pend_o <= !is_done;
          cnt_q        <= '0;
          seq_q        <= Q_SETTLE;
        end
        Q_SETTLE: begin
          cnt_q <= cnt_q + 1'b1;
          if (cnt_q == CW'(SETTLE_CYCLES)) seq_q <= Q_TAIL;
        end
        Q_TAIL: if (eval_q) begin
          tail_q      <= x_rdata_q;
          tail_seen_q <= 1'b1;
          cnt_q       <= '0;
          line_q      <= MM_MAILBOX_BASE;
          line_end_q  <= LOG_BASE;   // the whole header page: guest telemetry is at 0xF80 (u50_mailbox_ext.h)
          seq_q       <= (tail_seen_q && x_rdata_q == tail_q) ? Q_FL_MB : Q_SETTLE;
        end
        Q_FL_MB: if (eval_q) begin
          if (line_q + 64'd64 >= line_end_q) begin
            line_q <= LOG_BASE; line_end_q <= LOG_BASE + log_used; seq_q <= Q_FL_LOG;
          end else line_q <= line_q + 64'd64;
        end
        Q_FL_LOG: begin
          if (line_q >= line_end_q && !issued_q && !eval_q) begin
            // a faulted run has no results to hand over
            line_q <= {result_addr_i[63:6], 6'b0}; line_end_q <= res_end; seq_q <= is_done ? Q_FL_RES : Q_SYNC;
          end else if (eval_q) line_q <= line_q + 64'd64;
        end
        Q_FL_RES: begin
          if (line_q >= line_end_q && !issued_q && !eval_q) seq_q <= Q_SYNC;
          else if (eval_q) line_q <= line_q + 64'd64;
        end
        Q_SYNC: if (eval_q) begin
          seq_q <= Q_END;
          if (is_done) done_o <= 1'b1;
          else fault_o <= 1'b1;
        end
        Q_END: ;
        default: seq_q <= Q_END;
      endcase
      if (late_q && seq_q != Q_END && !(seq_q == Q_SYNC && eval_q)) begin   // the bound: report without waiting
        seq_q   <= Q_END;
        fault_o <= 1'b1;
        if (is_done) fault_code_o <= HREG_ERR_TIMEOUT;
      end
    end
  end

endmodule
