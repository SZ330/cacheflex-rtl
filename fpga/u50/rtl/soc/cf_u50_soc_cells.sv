// cf_u50_soc_cells.sv - FPGA versions of the two simulation-only clock cells of the Chipyard export.
//
// The generated EICG_wrapper.v is a latch-based clock-gate model and ClockDividerN.sv drives its output
// from an "always @(clk_in)" block with a declaration initializer; both are left out of the FPGA file list
// (fpga/u50/scripts/soc_filelist.py) and replaced by the modules below.  Nothing else of the export is
// replaced.
//   EICG_wrapper   the only instance is ChipTop.gated_clock_debug_clock_gate (debug module clock; JTAG is
//                  tied off in this wrapper): the clock is passed through ungated, which is functionally
//                  equivalent because the gate only saves power.
//   ClockDividerN  every instance of the U50 profiles divides by 1 (one clock domain); other ratios fail
//                  elaboration.
module EICG_wrapper (
  output logic out,
  input  logic en,
  input  logic test_en,
  input  logic in
);
  wire unused_en = &{1'b0, en, test_en};
  assign out = in;
endmodule

module ClockDividerN #(
  parameter DIV = 1
) (
  output logic clk_out,
  input  logic clk_in
);
  if (DIV != 1) begin : g_bad_div
    $error("ClockDividerN: DIV=%0d is not supported by the U50 build (single clock domain)", DIV);
  end
  assign clk_out = clk_in;
endmodule
