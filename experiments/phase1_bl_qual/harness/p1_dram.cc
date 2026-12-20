// Phase-1 BL qualification harness: SimDRAM DPI backed by testchipip mm_magic_t.
//
// Same DPI contract as testchipip SimDRAM.cc (vsrc/SimDRAM.v), minus the
// DRAMSim2 timing model (the harness only needs a functional, fixed-latency
// AXI4 backing store; +loadmem preloading is identical).
#include <vpi_user.h>
#include <svdpi.h>
#include <stdint.h>
#include <string>
#include <cstring>
#include <cstdlib>
#include <cstdio>
#include "mm.h"

static unsigned long p1_loadmem_addr = 0;
static std::string p1_loadmem_file;
static bool p1_args_parsed = false;

extern "C" void *memory_init(long long int mem_size, long long int word_size,
                             long long int line_size, long long int id_bits,
                             long long int clock_hz) {
  (void)id_bits;
  (void)clock_hz;
  if (!p1_args_parsed) {
    s_vpi_vlog_info info;
    if (!vpi_get_vlog_info(&info)) abort();
    for (int i = 1; i < info.argc; i++) {
      std::string arg(info.argv[i]);
      if (arg.find("+loadmem_addr=") == 0)
        p1_loadmem_addr = strtoul(arg.substr(strlen("+loadmem_addr=")).c_str(), NULL, 16);
      else if (arg.find("+loadmem=") == 0)
        p1_loadmem_file = arg.substr(strlen("+loadmem="));
    }
    p1_args_parsed = true;
  }
  mm_t *mm = (mm_t *)(new mm_magic_t);
  mm->init(mem_size, word_size, line_size);
  if (!p1_loadmem_file.empty()) {
    fprintf(stderr, "[p1] loadmem %s @0x%lx (mem_size=0x%llx)\n", p1_loadmem_file.c_str(),
            p1_loadmem_addr, mem_size);
    mm->load_mem(p1_loadmem_addr, p1_loadmem_file.c_str());
  }
  return mm;
}

extern "C" void memory_tick(void *channel, unsigned char reset,
                            unsigned char ar_valid, unsigned char *ar_ready, int ar_addr,
                            int ar_id, int ar_size, int ar_len,
                            unsigned char aw_valid, unsigned char *aw_ready, int aw_addr,
                            int aw_id, int aw_size, int aw_len,
                            unsigned char w_valid, unsigned char *w_ready, int w_strb,
                            long long w_data, unsigned char w_last,
                            unsigned char *r_valid, unsigned char r_ready, int *r_id,
                            int *r_resp, long long *r_data, unsigned char *r_last,
                            unsigned char *b_valid, unsigned char b_ready, int *b_id,
                            int *b_resp) {
  mm_t *mm = (mm_t *)channel;
  mm->tick(reset, ar_valid, ar_addr, ar_id, ar_size, ar_len, aw_valid, aw_addr, aw_id,
           aw_size, aw_len, w_valid, w_strb, &w_data, w_last, r_ready, b_ready);
  *ar_ready = mm->ar_ready();
  *aw_ready = mm->aw_ready();
  *w_ready = mm->w_ready();
  *r_valid = mm->r_valid();
  *r_id = mm->r_id();
  *r_resp = mm->r_resp();
  *r_data = *((long *)mm->r_data());
  *r_last = mm->r_last();
  *b_valid = mm->b_valid();
  *b_id = mm->b_id();
  *b_resp = mm->b_resp();
}
