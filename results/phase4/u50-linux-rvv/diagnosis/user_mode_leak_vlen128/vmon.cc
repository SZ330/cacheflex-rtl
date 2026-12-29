// replay plugin: args "<seed> [all]".  Perturbs like perturb.cc and logs what enters the vector unit's load queue and is killed:
//  I cycle prv vs inst sb   issue to the vector unit
//  K cycle entry state      an entry of the load queue becomes KILL / DISCARDABLE
//  S cycle entry            an entry has been in KILL for 2000 cycles (never released)
//  HANG since               8192 cycles without a commit
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <unistd.h>
#define CC2(a, b) a##b
#define CC(a, b) CC2(a, b)
#define TILE(n) CC(TestHarness__DOT__chiptop__DOT__system__DOT__tile_prci_domain__DOT__tile_reset_domain_boom_tile__DOT__, n)
#define OVI(n) CC(TestHarness__DOT__chiptop__DOT__system__DOT__tile_prci_domain__DOT__tile_reset_domain_boom_tile__DOT__core__DOT__vec_exe_unit__DOT__iresp_fu_units_0__DOT__sv_pipeline__DOT__ovi_wrapper__DOT__, n)
extern "C" void dbg_trace(void *root, uint64_t cycle, FILE *o, const char *args) {
  static uint64_t first = 0, maxidle = 0, since[8]; static uint32_t old = 0; static uint32_t inst[8]; static int prv[8];
  VTestHarness___024root *r = (VTestHarness___024root *)root;
  if (!first) {
    first = cycle; unsigned long seed = strtoul(args, NULL, 0);
    if (seed) {
      r->TILE(dcache__DOT__lfsr_prng__DOT__state_0) ^= seed & 1; r->TILE(dcache__DOT__lfsr_prng__DOT__state_1) ^= seed >> 1 & 1;
      r->TILE(dcache__DOT__lfsr_prng__DOT__state_2) ^= seed >> 2 & 1; r->TILE(dcache__DOT__lfsr_prng__DOT__state_3) ^= seed >> 3 & 1;
      r->TestHarness__DOT__chiptop__DOT__system__DOT__clint__DOT__time_0 += seed & 15;
    }
    fprintf(o, "start %lu seed %lu\n", cycle, seed); old = r->OVI(vpu__DOT__lq_fifo__DOT__lq_state_vec);
  }
  static uint32_t li = 0; static int lp = 0, lv = 0;
  int p = r->TILE(core__DOT__csr__DOT__reg_mstatus_prv), vs = r->TILE(core__DOT__csr__DOT__reg_mstatus_vs);
  if (r->OVI(_vpu_io_issue_valid_T)) { li = r->OVI(__Vcellinp__vpu__issue_inst); lp = p; fprintf(o, "I %lu %d %d %08x\n", cycle, p, vs, li); }
  uint32_t s = r->OVI(vpu__DOT__lq_fifo__DOT__lq_state_vec);
  if (s != old) {
    for (int i = 0; i < 8; i++) {
      int a = old >> 3 * i & 7, b = s >> 3 * i & 7;
      if (a != b) { if (strstr(args, "all") || (b && a)) fprintf(o, "L %lu %d %d>%d\n", cycle, i, a, b); since[i] = cycle; }
    }
    old = s;
  }
  for (int i = 0; i < 8; i++) if ((s >> 3 * i & 7) && cycle - since[i] == 2000) { fprintf(o, "S %lu entry %d state %u\n", cycle, i, s >> 3 * i & 7); fflush(o); }
  unsigned idle = (unsigned)r->TILE(core__DOT__large_0) << 5 | r->TILE(core__DOT__small_0);
  if (idle > maxidle) maxidle = idle;
  if (idle >= 8192) { fprintf(o, "HANG since %lu prv %d vs %d lq %06x\n", cycle - idle, p, vs, s); fflush(NULL); _exit(0); }
  if ((cycle - first) % 50000 == 0) { fprintf(o, "at %lu maxidle %lu\n", cycle, maxidle); fflush(o); }
}
