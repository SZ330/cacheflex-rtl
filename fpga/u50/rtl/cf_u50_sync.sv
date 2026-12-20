// cf_u50_sync.sv - multi-flop synchronizer for asynchronous level signals (HBM calibration done,
// CATTRIP) into the kernel clock.  ASYNC_REG keeps the stages in one slice; fpga/u50/xdc/u50_cdc.xdc
// constrains the first stage as the only asynchronous capture point.
module cf_u50_sync #(
  parameter int unsigned STAGES = 2,
  parameter bit          RESET_VALUE = 1'b0
) (
  input  logic clk,
  input  logic rst_n,
  input  logic d_async,
  output logic q
);

  if (STAGES < 2) begin : g_bad_stages
    $error("cf_u50_sync: STAGES=%0d must be >= 2", STAGES);
  end

  (* ASYNC_REG = "TRUE" *) logic [STAGES-1:0] sync_q;

  always_ff @(posedge clk) begin
    if (!rst_n) sync_q <= {STAGES{RESET_VALUE}};
    else        sync_q <= {sync_q[STAGES-2:0], d_async};
  end

  assign q = sync_q[STAGES-1];

endmodule
