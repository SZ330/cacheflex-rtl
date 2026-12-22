// HW-SAFE-01 item 5 (MICROARCH_HW_SPEC.md section 3): one strided regular vector load whose elements lie on separate
// 64 B lines. The Ocelot / BOOM vector LSU serves such a load one line at a time (~23 cycles per element at VLEN 2048)
// and nothing younger commits meanwhile, so beyond ~350 elements it outlasts BoomCore's 8192-cycle no-commit watchdog
// assertion ("Pipeline has hung", simulation only). The load itself completes correctly: this image shows both, with the
// assertions on and off. No CacheFlex instruction is used, so the same ELF runs on the unmodified Phase-1 BL simulator
// and on the CacheFlex simulator. Not a qualification image (not in scripts/p2catalog.py);
// scripts/repro_long_strided_load.py builds, runs and publishes it.
#include "p1_rt.h"

#ifndef REPRO_VL
#error "compile with -DREPRO_VL=<elements>"
#endif
#define STRIDE 128u                                  // bytes: the K^T gather of the A2048 attention (d = 64, FP16)

static uint8_t src[REPRO_VL * STRIDE] __attribute__((section(".noinit"), aligned(4096)));
static uint16_t dst[REPRO_VL] __attribute__((aligned(64)));

static inline uint16_t pattern(uint64_t i) { return (uint16_t)(i * 0x9e37u + 0x1234u); }   // = repro_long_strided_load.py

int main(void) {
  p1_out_init(P1_TEST_ID);
  for (uint64_t i = 0; i < REPRO_VL; i++) *(volatile uint16_t *)(src + i * STRIDE) = pattern(i);
  __asm__ volatile("fence rw, rw" ::: "memory");
  uint64_t vl;
  __asm__ volatile("vsetvli %0, %1, e16, m4, ta, ma" : "=r"(vl) : "r"((uint64_t)REPRO_VL) : "vl", "vtype");
  P1_CHECK(vl == REPRO_VL, "vl %lu", vl);
  p1_printf("[repro] vlse16.v e16 m4 vl=%lu stride=%u: issued\n", vl, STRIDE);
  p1_set_progress(1);
  uint64_t c0 = p1_rdcycle();
  __asm__ volatile("vsetvli zero, %[vl], e16, m4, ta, ma\n\t"
                   "vlse16.v v8, (%[s]), %[st]\n\t"
                   "vse16.v v8, (%[d])\n\t"
                   "fence rw, rw"
                   :: [vl] "r"(vl), [s] "r"(src), [st] "r"((uint64_t)STRIDE), [d] "r"(dst)
                   : "v8", "v9", "v10", "v11", "vl", "vtype", "memory");
  uint64_t c1 = p1_rdcycle();
  p1_set_progress(2);
  uint64_t bad = 0;
  for (uint64_t i = 0; i < REPRO_VL; i++) bad += dst[i] != pattern(i);
  P1_CHECK(bad == 0, "%lu of %lu elements wrong", bad, vl);
  p1_rec_t *r = p1_out_rec(1, sizeof(dst));
  r->meta[0] = vl;
  r->meta[1] = STRIDE;
  r->meta[2] = c1 - c0;
  r->meta[3] = bad;
  p1_memcpy(p1_rec_data(r), dst, sizeof(dst));
  p1_printf("[repro] vlse16.v e16 m4 vl=%lu stride=%u: completed in %lu cycles\n", vl, STRIDE, c1 - c0);
  return p1_finish("vlse16_long_load");
}
