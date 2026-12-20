// cf_u50_xreg.sv - SLR crossing register: one flop stage that terminates an SLR0 <-> SLR1 net of the
// guest run-control interface (u50_slr_pblocks.xdc places it on the receiving side), so every crossing
// is a flop -> SLL -> flop path.  No reset (a reset net would itself cross the SLR): the stage starts from
// its power-up INIT value (FPGA configuration) and follows its input one cycle later.
module cf_u50_xreg #(
  parameter int unsigned W    = 1,
  parameter logic [W-1:0] INIT = '0
) (
  input  logic         clk,
  input  logic [W-1:0] d,
  output logic [W-1:0] q
);
  (* SHREG_EXTRACT = "NO" *) logic [W-1:0] q_q = INIT;
  always_ff @(posedge clk) q_q <= d;
  assign q = q_q;
endmodule
