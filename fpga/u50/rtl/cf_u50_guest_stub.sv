// cf_u50_guest_stub.sv - synthesizable stand-in for the Ocelot guest SoC (GUEST_KIND 0).
//
// This is NOT a RISC-V core: it has no RVV unit, no CacheFlex SPM and no precise vector traps, and the
// shell top advertises none of them in CAPABILITIES.  It executes the CFMG scripted guest programs of
// host/include/u50_mock_guest.h (the same scripts the host mock backend runs) with real AXI4 traffic
// through the HBM guard, so the host register protocol, the range guard, the watchdog and every
// ERROR_CODE path can be exercised in RTL simulation and on the card before the Phase 1-2 Ocelot SoC
// is attached to the same guest port (cf_u50_shell_top GUEST_KIND).
//
// Behaviour after reset release (mirrors host/src/u50_mock.c):
//   1. publish the boot identity in the MEM-MAP-1 mailbox (magic, version, state RUNNING, vlen_bits,
//      vlenb, hardware_profile_code, spm_isa_version = 0, project_abi_version; boot_mode untouched);
//   2. read the 64-byte CFMG header at ENTRY_PC (the stub needs ENTRY_PC 64-byte aligned, else it traps
//      with mcause 0 - a stub limitation that fails closed);
//   3. bad magic / version -> GUEST_TRAP (mcause 2); vlen_bits / profile_code mismatch -> ABI_VLEN_MISMATCH;
//      USE_SPM / ENABLE_SPM -> GUEST_TRAP at ENTRY_PC + 64 (no CacheFlex on the stub);
//   4. NOP: work_cycles then DONE (exit code = arg); TRAP: work_cycles then GUEST_TRAP at ENTRY_PC + aux
//      (mcause = arg); HANG: no forward progress; XOR_COPY: result[i] = input[i] ^ key[i % 4] for
//      min(in_size, RESULT_SIZE) bytes in 64-byte lines (in_gpa must be 64-byte aligned, else mcause 4),
//      RESULT_CHECKSUM = CRC-32 (IEEE) of the written bytes; AXI_ERROR: a write just above the guest DRAM
//      window (host BAR space) that the guard must block (HBM_AXI_ERROR); SPM_FAULT: SPM_OWNER_FAULT;
//      SELFCHECK_FAIL: OUTPUT_CHECK_FAIL; CONSOLE and unknown ops: GUEST_TRAP (mcause 2);
//   5. write the final mailbox words (state, exit code or mcause / mepc / mtval), wait for the write
//      response, then pulse done_o or fault_o (the guest cleans before DONE, HREG-03).
// Boot modes other than bare metal are not interpreted (the stub cannot boot Linux).
module cf_u50_guest_stub
  import cf_u50_hreg_pkg::*;
#(
  parameter int unsigned VLEN_BITS = 512,
  parameter int unsigned DATA_W    = 256,
  parameter int unsigned ID_W      = 1
) (
  input  logic              clk,
  input  logic              rst_n,            // guest reset from cf_u50_hreg_ctrl (low = held)
  input  logic [63:0]       entry_pc_i,
  input  logic [63:0]       image_addr_i,
  input  logic [63:0]       image_size_i,
  input  logic [63:0]       result_addr_i,
  input  logic [31:0]       result_size_i,
  input  logic [31:0]       run_id_i,
  output logic              done_o,
  output logic [31:0]       checksum_o,
  output logic              fault_o,
  output logic [7:0]        fault_code_o,
  output logic [63:0]       fault_pc_o,
  output logic [63:0]       pc_o,
  output logic              heartbeat_o,
  output logic              spm_enabled_o,
  output logic [7:0]        spm_reads_o,
  output logic [7:0]        spm_writes_o,
  // AXI4 master (guest physical addresses)
  output logic [ID_W-1:0]   m_axi_awid,
  output logic [63:0]       m_axi_awaddr,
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
  output logic [63:0]       m_axi_araddr,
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
  output logic              m_axi_rready
);

  // CFMG scripted guest (host/include/u50_mock_guest.h; tests/fpga cross-checks these values)
  localparam logic [31:0] MG_MAGIC       = 32'h474D4643;   // "CFMG"
  localparam logic [15:0] MG_VERSION     = 16'd1;
  localparam logic [15:0] MG_OP_NOP      = 16'd0;
  localparam logic [15:0] MG_OP_XOR_COPY = 16'd1;
  localparam logic [15:0] MG_OP_TRAP     = 16'd2;
  localparam logic [15:0] MG_OP_HANG     = 16'd3;
  localparam logic [15:0] MG_OP_AXI_ERROR = 16'd5;
  localparam logic [15:0] MG_OP_SPM_FAULT = 16'd6;
  localparam logic [15:0] MG_OP_SELFCHECK_FAIL = 16'd7;
  localparam logic [31:0] MG_F_SPM_MASK  = 32'h0000_0005;  // USE_SPM | ENABLE_SPM
  localparam logic [63:0] MG_HEADER_BYTES = 64'd64;

  localparam int unsigned LINE_BITS = 512;
  localparam int unsigned DB        = DATA_W / 8;
  localparam int unsigned BEATS     = LINE_BITS / DATA_W;
  localparam int unsigned BW        = (BEATS > 1) ? $clog2(BEATS) : 1;
  localparam logic [7:0]  AXLEN     = 8'(BEATS - 1);
  localparam logic [2:0]  AXSIZE    = 3'($clog2(DB));
  localparam logic [31:0] PROFILE   = profile_code(VLEN_BITS, 1'b0);   // the stub has no CacheFlex
  localparam logic [63:0] BAR_PROBE = MM_DRAM_LIMIT + 64'd1;           // first byte above guest DRAM

  if (DATA_W != 128 && DATA_W != 256 && DATA_W != 512) begin : g_bad_dw
    $error("cf_u50_guest_stub: DATA_W=%0d must be 128, 256 or 512", DATA_W);
  end

  typedef enum logic [4:0] {
    S_BOOT, S_HDR, S_DEC, S_WORK, S_XRD, S_XX, S_XCRC, S_AXIERR, S_FIN, S_SIG, S_END, S_HANG,
    S_RREQ, S_RDAT, S_WREQ, S_WRESP
  } st_t;

  st_t             st_q, ret_q;
  logic [LINE_BITS-1:0]   line_q;
  logic [LINE_BITS/8-1:0] strb_q;
  logic [63:0]     addr_q;
  logic [7:0]      beat_q;
  logic            aw_done_q, w_done_q;
  // decoded header
  logic [15:0]     op_q;
  logic [31:0]     arg_q;
  logic [63:0]     in_gpa_q, work_q, aux_q, n_q, off_q, wcnt_q;
  logic [31:0]     crc_q;
  logic [6:0]      nb_q, idx_q;
  // completion
  logic            fin_done_q, fin_exit_wr_q, fin_cause_wr_q;
  logic [31:0]     fin_state_q, fin_exit_q;
  logic [63:0]     fin_cause_q, fin_pc_q;
  logic [7:0]      fin_code_q;

  // header fields (CFMG layout) from the line buffer
  wire [31:0] h_magic   = line_q[31:0];
  wire [15:0] h_version = line_q[47:32];
  wire [15:0] h_op      = line_q[63:48];
  wire [31:0] h_flags   = line_q[95:64];
  wire [31:0] h_vlen    = line_q[127:96];
  wire [63:0] h_in_gpa  = line_q[191:128];
  wire [63:0] h_in_size = line_q[255:192];
  wire [63:0] h_work    = line_q[319:256];
  wire [31:0] h_arg     = line_q[351:320];
  wire [31:0] h_profile = line_q[383:352];
  wire [63:0] h_aux     = line_q[447:384];
  wire [63:0] res_size64 = {32'b0, result_size_i};

  function automatic logic [31:0] crc32_byte(input logic [31:0] c, input logic [7:0] d);
    logic [31:0] x;
    x = c ^ {24'b0, d};
    for (int k = 0; k < 8; k++) x = x[0] ? ((x >> 1) ^ 32'hEDB8_8320) : (x >> 1);
    return x;
  endfunction

  // byte-lane helpers for the 64-byte line buffer
  function automatic logic [LINE_BITS-1:0] put32(input logic [LINE_BITS-1:0] l, input int unsigned off,
                                                 input logic [31:0] v);
    logic [LINE_BITS-1:0] r;
    r = l;
    r[off*8 +: 32] = v;
    return r;
  endfunction
  function automatic logic [LINE_BITS-1:0] put64(input logic [LINE_BITS-1:0] l, input int unsigned off,
                                                 input logic [63:0] v);
    logic [LINE_BITS-1:0] r;
    r = l;
    r[off*8 +: 64] = v;
    return r;
  endfunction
  function automatic logic [LINE_BITS/8-1:0] strb_range(input int unsigned off, input int unsigned n);
    logic [LINE_BITS/8-1:0] s;
    s = '0;
    for (int i = 0; i < LINE_BITS / 8; i++) if (i >= off && i < off + n) s[i] = 1'b1;
    return s;
  endfunction

  // AXI master constant fields: one outstanding 64-byte INCR burst at a time, never crossing 4 KiB
  assign m_axi_awid = '0;      assign m_axi_arid = '0;
  assign m_axi_awlen = AXLEN;  assign m_axi_arlen = AXLEN;
  assign m_axi_awsize = AXSIZE; assign m_axi_arsize = AXSIZE;
  assign m_axi_awburst = 2'b01; assign m_axi_arburst = 2'b01;
  assign m_axi_awcache = 4'b0011; assign m_axi_arcache = 4'b0011;
  assign m_axi_awprot = 3'b000; assign m_axi_arprot = 3'b000;
  assign m_axi_awaddr = addr_q; assign m_axi_araddr = addr_q;
  assign m_axi_awvalid = (st_q == S_WREQ) && !aw_done_q;
  assign m_axi_wvalid  = (st_q == S_WREQ) && !w_done_q;
  assign m_axi_wdata   = line_q[beat_q[BW-1:0]*DATA_W +: DATA_W];
  assign m_axi_wstrb   = strb_q[beat_q[BW-1:0]*DB +: DB];
  assign m_axi_wlast   = (beat_q == AXLEN);
  assign m_axi_bready  = (st_q == S_WRESP);
  assign m_axi_arvalid = (st_q == S_RREQ);
  assign m_axi_rready  = (st_q == S_RDAT);

  assign pc_o          = entry_pc_i;
  assign spm_enabled_o = 1'b0;
  assign spm_reads_o   = '0;
  assign spm_writes_o  = '0;
  assign checksum_o    = ~crc_q;

  // run parameters the stub does not interpret (image bounds are validated by the control block)
  wire unused_ok = ^{image_addr_i, image_size_i, run_id_i, m_axi_bid, m_axi_bresp, m_axi_rid, m_axi_rresp};

  always_ff @(posedge clk) begin
    if (!rst_n) begin
      st_q <= S_BOOT; ret_q <= S_END; line_q <= '0; strb_q <= '0; addr_q <= '0; beat_q <= '0;
      aw_done_q <= 1'b0; w_done_q <= 1'b0;
      op_q <= '0; arg_q <= '0; in_gpa_q <= '0; work_q <= '0; aux_q <= '0; n_q <= '0; off_q <= '0;
      wcnt_q <= '0; crc_q <= 32'hFFFF_FFFF; nb_q <= '0; idx_q <= '0;
      fin_done_q <= 1'b0; fin_exit_wr_q <= 1'b0; fin_cause_wr_q <= 1'b0; fin_state_q <= '0;
      fin_exit_q <= '0; fin_cause_q <= '0; fin_pc_q <= '0; fin_code_q <= '0;
      done_o <= 1'b0; fault_o <= 1'b0; fault_code_o <= '0; fault_pc_o <= '0; heartbeat_o <= 1'b0;
    end else begin
      done_o <= 1'b0; fault_o <= 1'b0; heartbeat_o <= 1'b0;
      unique case (st_q)
        // ---------------------------------------------------------------- boot identity
        S_BOOT: begin
          line_q <= put32(put32(put32(put32(put32(put32(put32(put32('0,
                      MB_MAGIC_OFFSET, MB_MAGIC_VALUE), MB_VERSION_OFFSET, 32'd1),
                      MB_STATE_OFFSET, MB_STATE_RUNNING), MB_VLEN_BITS_OFFSET, 32'(VLEN_BITS)),
                      MB_VLENB_OFFSET, 32'(VLEN_BITS / 8)), MB_HARDWARE_PROFILE_CODE_OFFSET, PROFILE),
                      MB_SPM_ISA_VERSION_OFFSET, 32'd0), MB_PROJECT_ABI_VERSION_OFFSET, PROJECT_ABI_VERSION);
          strb_q <= strb_range(MB_MAGIC_OFFSET, 12) | strb_range(MB_VLEN_BITS_OFFSET, 20);
          addr_q <= MM_MAILBOX_BASE; ret_q <= S_HDR; st_q <= S_WREQ;
        end
        S_HDR: begin
          if (entry_pc_i[5:0] != 6'd0) begin
            fin_state_q <= MB_STATE_TRAPPED; fin_cause_wr_q <= 1'b1; fin_cause_q <= 64'd0;
            fin_pc_q <= entry_pc_i; fin_code_q <= HREG_ERR_GUEST_TRAP; st_q <= S_FIN;
          end else begin
            addr_q <= entry_pc_i; ret_q <= S_DEC; st_q <= S_RREQ;
          end
        end
        // ---------------------------------------------------------------- header decode
        S_DEC: begin
          op_q <= h_op; arg_q <= h_arg; in_gpa_q <= h_in_gpa; work_q <= h_work; aux_q <= h_aux;
          n_q <= (h_in_size < res_size64) ? h_in_size : res_size64;
          wcnt_q <= '0; off_q <= '0; crc_q <= 32'hFFFF_FFFF;
          fin_pc_q <= entry_pc_i;
          if (h_magic != MG_MAGIC || h_version != MG_VERSION) begin
            fin_state_q <= MB_STATE_TRAPPED; fin_cause_wr_q <= 1'b1; fin_cause_q <= 64'd2;
            fin_code_q <= HREG_ERR_GUEST_TRAP; st_q <= S_FIN;
          end else if ((h_vlen != 32'd0 && h_vlen != 32'(VLEN_BITS)) || (h_profile != 32'd0 && h_profile != PROFILE)) begin
            fin_state_q <= MB_STATE_MISMATCH; fin_code_q <= HREG_ERR_ABI_VLEN_MISMATCH; st_q <= S_FIN;
          end else if ((h_flags & MG_F_SPM_MASK) != 32'd0) begin
            fin_state_q <= MB_STATE_TRAPPED; fin_cause_wr_q <= 1'b1; fin_cause_q <= 64'd2;
            fin_pc_q <= entry_pc_i + MG_HEADER_BYTES; fin_code_q <= HREG_ERR_GUEST_TRAP; st_q <= S_FIN;
          end else begin
            unique case (h_op)
              MG_OP_NOP, MG_OP_TRAP: st_q <= S_WORK;
              MG_OP_HANG:            st_q <= S_HANG;
              MG_OP_XOR_COPY: begin
                if (h_in_gpa[5:0] != 6'd0) begin
                  fin_state_q <= MB_STATE_TRAPPED; fin_cause_wr_q <= 1'b1; fin_cause_q <= 64'd4;
                  fin_code_q <= HREG_ERR_GUEST_TRAP; st_q <= S_FIN;
                end else if (h_in_size == 64'd0 || result_size_i == 32'd0) begin
                  fin_done_q <= 1'b1; fin_state_q <= MB_STATE_DONE; fin_exit_wr_q <= 1'b1; fin_exit_q <= 32'd0;
                  st_q <= S_FIN;
                end else begin
                  st_q <= S_XRD;
                end
              end
              MG_OP_AXI_ERROR: st_q <= S_AXIERR;
              MG_OP_SPM_FAULT: begin
                fin_state_q <= MB_STATE_TRAPPED; fin_cause_wr_q <= 1'b1; fin_cause_q <= 64'd24;
                fin_code_q <= HREG_ERR_SPM_OWNER_FAULT; st_q <= S_FIN;
              end
              MG_OP_SELFCHECK_FAIL: begin
                fin_state_q <= MB_STATE_DONE; fin_code_q <= HREG_ERR_OUTPUT_CHECK_FAIL; st_q <= S_FIN;
              end
              default: begin   // CONSOLE (not implemented by the stub) and unknown ops
                fin_state_q <= MB_STATE_TRAPPED; fin_cause_wr_q <= 1'b1; fin_cause_q <= 64'd2;
                fin_code_q <= HREG_ERR_GUEST_TRAP; st_q <= S_FIN;
              end
            endcase
          end
        end
        // ---------------------------------------------------------------- modelled compute
        S_WORK: begin
          if (wcnt_q >= work_q) begin
            if (op_q == MG_OP_TRAP) begin
              fin_state_q <= MB_STATE_TRAPPED; fin_cause_wr_q <= 1'b1; fin_cause_q <= {32'b0, arg_q};
              fin_pc_q <= entry_pc_i + aux_q; fin_code_q <= HREG_ERR_GUEST_TRAP;
            end else begin
              fin_done_q <= 1'b1; fin_state_q <= MB_STATE_DONE; fin_exit_wr_q <= 1'b1; fin_exit_q <= arg_q;
            end
            st_q <= S_FIN;
          end else begin
            wcnt_q <= wcnt_q + 64'd1;
            heartbeat_o <= (wcnt_q[9:0] == 10'h3FF);
          end
        end
        // ---------------------------------------------------------------- XOR_COPY line loop
        S_XRD: begin
          addr_q <= in_gpa_q + off_q; ret_q <= S_XX; st_q <= S_RREQ;
          nb_q <= (n_q - off_q >= 64'd64) ? 7'd64 : 7'(n_q - off_q);
        end
        S_XX: begin
          line_q <= line_q ^ {(LINE_BITS / 32){arg_q}};
          strb_q <= (nb_q == 7'd64) ? '1 : ((64'd1 << nb_q) - 64'd1);
          addr_q <= result_addr_i + off_q; idx_q <= '0; ret_q <= S_XCRC; st_q <= S_WREQ;
        end
        S_XCRC: begin
          if (idx_q == nb_q) begin
            off_q <= off_q + 64'd64;
            heartbeat_o <= 1'b1;
            if (off_q + 64'd64 >= n_q) begin
              fin_done_q <= 1'b1; fin_state_q <= MB_STATE_DONE; fin_exit_wr_q <= 1'b1; fin_exit_q <= 32'd0;
              st_q <= S_FIN;
            end else begin
              st_q <= S_XRD;
            end
          end else begin
            crc_q <= crc32_byte(crc_q, line_q[idx_q[5:0]*8 +: 8]);
            idx_q <= idx_q + 7'd1;
          end
        end
        // ---------------------------------------------------------------- forbidden request
        S_AXIERR: begin
          line_q <= '0; strb_q <= '0; addr_q <= BAR_PROBE; ret_q <= S_HANG; st_q <= S_WREQ;
        end
        // ---------------------------------------------------------------- final mailbox words
        S_FIN: begin
          line_q <= put64(put64(put64(put32(put32('0, MB_STATE_OFFSET, fin_state_q), MB_EXIT_CODE_OFFSET, fin_exit_q),
                      MB_MCAUSE_OFFSET, fin_cause_q), MB_MEPC_OFFSET, fin_pc_q), MB_MTVAL_OFFSET, 64'd0);
          strb_q <= strb_range(MB_STATE_OFFSET, 4) | (fin_exit_wr_q ? strb_range(MB_EXIT_CODE_OFFSET, 4) : '0)
                    | (fin_cause_wr_q ? strb_range(MB_MCAUSE_OFFSET, 24) : '0);
          addr_q <= MM_MAILBOX_BASE; ret_q <= S_SIG; st_q <= S_WREQ;
        end
        S_SIG: begin
          if (fin_done_q) done_o <= 1'b1;
          else begin
            fault_o <= 1'b1; fault_code_o <= fin_code_q; fault_pc_o <= fin_pc_q;
          end
          st_q <= S_END;
        end
        S_END, S_HANG: ;
        // ---------------------------------------------------------------- AXI line read
        S_RREQ: if (m_axi_arready) begin
          beat_q <= '0; st_q <= S_RDAT;
        end
        S_RDAT: if (m_axi_rvalid) begin
          line_q[beat_q[BW-1:0]*DATA_W +: DATA_W] <= m_axi_rdata;
          beat_q <= m_axi_rlast ? 8'd0 : beat_q + 8'd1;
          if (m_axi_rlast) st_q <= ret_q;
        end
        // ---------------------------------------------------------------- AXI line write
        S_WREQ: begin
          if (m_axi_awvalid && m_axi_awready) aw_done_q <= 1'b1;
          if (m_axi_wvalid && m_axi_wready) begin
            if (m_axi_wlast) w_done_q <= 1'b1;
            else beat_q <= beat_q + 8'd1;
          end
          if ((aw_done_q || (m_axi_awvalid && m_axi_awready)) && (w_done_q || (m_axi_wvalid && m_axi_wready && m_axi_wlast)))
            st_q <= S_WRESP;
        end
        S_WRESP: if (m_axi_bvalid) begin
          aw_done_q <= 1'b0; w_done_q <= 1'b0; beat_q <= '0; st_q <= ret_q;
        end
        default: st_q <= S_END;
      endcase
    end
  end

endmodule
