// Phase-1 BL qualification harness: idle debug-transport DPI models.
//
// The TestHarness instantiates SimJTAG (WithJtagDTM) and, depending on the
// config, SimDTM. The Phase-1 flow never uses the debug module, so both are
// held idle (TRSTn deasserted, TCK low; no DMI requests). Return value 0
// means "keep running" for both models.
#include <svdpi.h>

extern "C" int jtag_tick(unsigned char *jtag_TCK, unsigned char *jtag_TMS,
                         unsigned char *jtag_TDI, unsigned char *jtag_TRSTn,
                         unsigned char jtag_TDO) {
  (void)jtag_TDO;
  *jtag_TCK = 0;
  *jtag_TMS = 0;
  *jtag_TDI = 0;
  *jtag_TRSTn = 1;
  return 0;
}

extern "C" int debug_tick(unsigned char *debug_req_valid, unsigned char debug_req_ready,
                          int *debug_req_bits_addr, int *debug_req_bits_op,
                          int *debug_req_bits_data, unsigned char debug_resp_valid,
                          unsigned char *debug_resp_ready, int debug_resp_bits_resp,
                          int debug_resp_bits_data) {
  (void)debug_req_ready;
  (void)debug_resp_valid;
  (void)debug_resp_bits_resp;
  (void)debug_resp_bits_data;
  *debug_req_valid = 0;
  *debug_req_bits_addr = 0;
  *debug_req_bits_op = 0;
  *debug_req_bits_data = 0;
  *debug_resp_ready = 1;
  return 0;
}
