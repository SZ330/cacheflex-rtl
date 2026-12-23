// soc_port_shells.sv - port-accurate stand-ins of the exported SoC modules for lint / elaboration only.
//
// The real ChipTop and SerialRAM are firtool exports that are not committed (fpga/u50/scripts/soc_filelist.py
// collects them for a build).  These shells have the same port lists and the same instance paths that
// cf_u50_ocelot_guest taps, so run_tb.py lint can check the GUEST_KIND=1 wiring on any host.  They have no
// function and are in no synthesis file list; tests/fpga/test_u50_soc.py compares the port lists with a real
// export when one is present.
/* verilator lint_off DECLFILENAME */
/* verilator lint_off UNUSEDSIGNAL */
/* verilator lint_off UNDRIVEN */
/* verilator lint_off MULTITOP */
module ChipTop(
  output        serial_tl_clock,
                serial_tl_bits_in_ready,
  input         serial_tl_bits_in_valid,
  input  [31:0] serial_tl_bits_in_bits,
  input         serial_tl_bits_out_ready,
  output        serial_tl_bits_out_valid,
  output [31:0] serial_tl_bits_out_bits,
  input         custom_boot,
                clock_clock,
                reset,
  output        axi4_mem_0_clock,
                axi4_mem_0_reset,
  input         axi4_mem_0_bits_aw_ready,
  output        axi4_mem_0_bits_aw_valid,
  output [3:0]  axi4_mem_0_bits_aw_bits_id,
  output [31:0] axi4_mem_0_bits_aw_bits_addr,
  output [7:0]  axi4_mem_0_bits_aw_bits_len,
  output [2:0]  axi4_mem_0_bits_aw_bits_size,
  output [1:0]  axi4_mem_0_bits_aw_bits_burst,
  output        axi4_mem_0_bits_aw_bits_lock,
  output [3:0]  axi4_mem_0_bits_aw_bits_cache,
  output [2:0]  axi4_mem_0_bits_aw_bits_prot,
  output [3:0]  axi4_mem_0_bits_aw_bits_qos,
  input         axi4_mem_0_bits_w_ready,
  output        axi4_mem_0_bits_w_valid,
  output [63:0] axi4_mem_0_bits_w_bits_data,
  output [7:0]  axi4_mem_0_bits_w_bits_strb,
  output        axi4_mem_0_bits_w_bits_last,
                axi4_mem_0_bits_b_ready,
  input         axi4_mem_0_bits_b_valid,
  input  [3:0]  axi4_mem_0_bits_b_bits_id,
  input  [1:0]  axi4_mem_0_bits_b_bits_resp,
  input         axi4_mem_0_bits_ar_ready,
  output        axi4_mem_0_bits_ar_valid,
  output [3:0]  axi4_mem_0_bits_ar_bits_id,
  output [31:0] axi4_mem_0_bits_ar_bits_addr,
  output [7:0]  axi4_mem_0_bits_ar_bits_len,
  output [2:0]  axi4_mem_0_bits_ar_bits_size,
  output [1:0]  axi4_mem_0_bits_ar_bits_burst,
  output        axi4_mem_0_bits_ar_bits_lock,
  output [3:0]  axi4_mem_0_bits_ar_bits_cache,
  output [2:0]  axi4_mem_0_bits_ar_bits_prot,
  output [3:0]  axi4_mem_0_bits_ar_bits_qos,
  output        axi4_mem_0_bits_r_ready,
  input         axi4_mem_0_bits_r_valid,
  input  [3:0]  axi4_mem_0_bits_r_bits_id,
  input  [63:0] axi4_mem_0_bits_r_bits_data,
  input  [1:0]  axi4_mem_0_bits_r_bits_resp,
  input         axi4_mem_0_bits_r_bits_last,
                jtag_TCK,
                jtag_TMS,
                jtag_TDI,
  output        jtag_TDO,
                uart_0_txd,
  input         uart_0_rxd
);
  assign serial_tl_clock = '0;
  assign serial_tl_bits_in_ready = '0;
  assign serial_tl_bits_out_valid = '0;
  assign serial_tl_bits_out_bits = '0;
  assign axi4_mem_0_clock = '0;
  assign axi4_mem_0_reset = '0;
  assign axi4_mem_0_bits_aw_valid = '0;
  assign axi4_mem_0_bits_aw_bits_id = '0;
  assign axi4_mem_0_bits_aw_bits_addr = '0;
  assign axi4_mem_0_bits_aw_bits_len = '0;
  assign axi4_mem_0_bits_aw_bits_size = '0;
  assign axi4_mem_0_bits_aw_bits_burst = '0;
  assign axi4_mem_0_bits_aw_bits_lock = '0;
  assign axi4_mem_0_bits_aw_bits_cache = '0;
  assign axi4_mem_0_bits_aw_bits_prot = '0;
  assign axi4_mem_0_bits_aw_bits_qos = '0;
  assign axi4_mem_0_bits_w_valid = '0;
  assign axi4_mem_0_bits_w_bits_data = '0;
  assign axi4_mem_0_bits_w_bits_strb = '0;
  assign axi4_mem_0_bits_w_bits_last = '0;
  assign axi4_mem_0_bits_b_ready = '0;
  assign axi4_mem_0_bits_ar_valid = '0;
  assign axi4_mem_0_bits_ar_bits_id = '0;
  assign axi4_mem_0_bits_ar_bits_addr = '0;
  assign axi4_mem_0_bits_ar_bits_len = '0;
  assign axi4_mem_0_bits_ar_bits_size = '0;
  assign axi4_mem_0_bits_ar_bits_burst = '0;
  assign axi4_mem_0_bits_ar_bits_lock = '0;
  assign axi4_mem_0_bits_ar_bits_cache = '0;
  assign axi4_mem_0_bits_ar_bits_prot = '0;
  assign axi4_mem_0_bits_ar_bits_qos = '0;
  assign axi4_mem_0_bits_r_ready = '0;
  assign jtag_TDO = '0;
  assign uart_0_txd = '0;
  cf_shell_DigitalTop system ();
endmodule

module SerialRAM(
  input         clock,
                reset,
                io_ser_in_ready,
  output        io_ser_in_valid,
  output [31:0] io_ser_in_bits,
  output        io_ser_out_ready,
  input         io_ser_out_valid,
  input  [31:0] io_ser_out_bits,
  output        io_tsi_ser_in_ready,
  input         io_tsi_ser_in_valid,
  input  [31:0] io_tsi_ser_in_bits,
  input         io_tsi_ser_out_ready,
  output        io_tsi_ser_out_valid,
  output [31:0] io_tsi_ser_out_bits
);
  assign io_ser_in_valid = '0;
  assign io_ser_in_bits = '0;
  assign io_ser_out_ready = '0;
  assign io_tsi_ser_in_ready = '0;
  assign io_tsi_ser_out_valid = '0;
  assign io_tsi_ser_out_bits = '0;
endmodule

module cf_shell_DigitalTop;
  cf_shell_tile_domain tile_prci_domain ();
  cf_shell_l2_wrapper  subsystem_l2_wrapper ();
endmodule
module cf_shell_tile_domain;
  cf_shell_tile tile_reset_domain_boom_tile ();
endmodule
module cf_shell_tile;
  cf_shell_core core ();
endmodule
module cf_shell_core;
  cf_shell_rob rob ();
  cf_shell_csr csr ();
`ifdef CF_U50_SOC_CF
  cf_shell_cfunit cfunit ();
`endif
endmodule
module cf_shell_rob;
  wire io_commit_arch_valids_0 = 1'b0;
endmodule
module cf_shell_csr;
  wire [39:0] io_pc = '0;
endmodule
module cf_shell_l2_wrapper;
  cf_shell_l2 l2 ();
endmodule
module cf_shell_l2;
  cf_shell_sched inclusive_cache_bank_sched ();
endmodule
module cf_shell_sched;
`ifdef CF_U50_SOC_CF
  cf_shell_engine engine ();
`endif
endmodule
`ifdef CF_U50_SOC_CF
module cf_shell_cfunit;
  wire enable = 1'b0;
endmodule
module cf_shell_engine;
  wire [63:0] cnt_line_reads  = '0;
  wire [63:0] cnt_line_writes = '0;
endmodule
`endif
