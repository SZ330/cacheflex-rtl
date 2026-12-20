// cf_u50_axi_pipe.sv - one fully registered valid/ready channel stage (two-entry skid buffer) used by
// cf_u50_axi_slice.  VALID, payload and READY outputs all come straight from flip-flops; VALID never
// depends on READY and the payload is stable while VALID && !READY (AXI4 handshake rules).
module cf_u50_axi_pipe #(
  parameter int unsigned W = 8
) (
  input  logic         clk,
  input  logic         rst_n,
  input  logic         s_valid,
  output logic         s_ready,
  input  logic [W-1:0] s_data,
  output logic         m_valid,
  input  logic         m_ready,
  output logic [W-1:0] m_data
);
  logic         skid_v;
  logic [W-1:0] skid_q;

  assign s_ready = !skid_v;

  always_ff @(posedge clk) begin
    if (!rst_n) begin
      m_valid <= 1'b0;
      skid_v  <= 1'b0;
    end else if (m_valid && !m_ready) begin
      if (s_valid && !skid_v) begin       // output stalled: park the incoming beat
        skid_v <= 1'b1;
        skid_q <= s_data;
      end
    end else if (skid_v) begin            // output free: drain the parked beat first
      m_valid <= 1'b1;
      m_data  <= skid_q;
      skid_v  <= 1'b0;
    end else begin
      m_valid <= s_valid;
      if (s_valid) m_data <= s_data;
    end
  end
endmodule
