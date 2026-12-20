// Phase-1 diagnostic (not a qualification test): isolates the VLEN=2048 vmem
// case-34 corruption (vlse8.v e8 m1 vl=256 stride -2: elements 131..255 held
// the data loaded by case 32, a vlse8 stride-64 two instructions earlier).
// Every record is one strided load: preload the destination with a known
// pattern, vlse, read vl, store the register (vs1r). "Prime" loads are run
// before targets so stale data can be attributed to them.
// scripts/diag_vlse.py builds, runs and checks it.
#include "p1_rt.h"

// Raw DRAM window outside the image (link.ld RAM is the first 16 MiB of the
// 256 MiB DRAM): only the bytes a load touches are written, so filling it is
// cheap even for stride 4160.
#define WIN ((volatile uint8_t *)0x81800000ul)
#define WIN_MID (4ul << 20)
static uint8_t old[VLENB_EXP] __attribute__((aligned(64)));

// Same patterns in diag_vlse.py (j = offset into the window).
static inline uint8_t src_byte(uint64_t j) { return (uint8_t)(j * 0x9e + (j >> 8) * 0x3d + 0x5a); }
static inline uint8_t old_byte(uint64_t j) { return (uint8_t)(0xc3 ^ (j * 7) ^ (j >> 7)); }

static uint32_t rec_id;

// role: 0 prime, 1 target
static void vlse(int role, int eew, uint64_t base_off, int64_t stride, uint64_t avl) {
  uint64_t eb = eew / 8;
  for (uint64_t i = 0; i < avl; i++)
    for (uint64_t b = 0; b < eb; b++) {
      uint64_t j = base_off + (uint64_t)((int64_t)i * stride) + b;
      WIN[j] = src_byte(j);
    }
  __asm__ volatile("fence rw, rw" ::: "memory");
  p1_set_progress(rec_id + 1);
  p1_rec_t *r = p1_out_rec(rec_id, VLENB_EXP);
  uint64_t vlo = 0, tc0 = p1_trap.count;
  const volatile uint8_t *p = WIN + base_off;
#define VLSE(EW)                                                                                   \
  __asm__ volatile("vl1re8.v v8, (%[old])\n\t"                                                    \
                   "vsetvli t0, %[avl], e" #EW ", m1, tu, mu\n\t"                                 \
                   "vlse" #EW ".v v8, (%[p]), %[st]\n\t"                                         \
                   "csrr %[vl], vl\n\t"                                                          \
                   "vs1r.v v8, (%[out])\n\t"                                                     \
                   : [vl] "=&r"(vlo)                                                            \
                   : [old] "r"(old), [avl] "r"(avl), [p] "r"(p), [st] "r"(stride), [out] "r"(p1_rec_data(r)) \
                   : "t0", "memory")
  switch (eew) {
    case 8: VLSE(8); break;
    case 16: VLSE(16); break;
    case 32: VLSE(32); break;
    default: VLSE(64); break;
  }
  r->meta[0] = vlo; r->meta[1] = (uint64_t)stride; r->meta[2] = base_off; r->meta[3] = role;
  r->meta[4] = eew; r->meta[5] = avl; r->meta[6] = p1_trap.count - tc0;
  rec_id++;
}

int main(void) {
  p1_out_init(10);
  p1_trap_reset();
  p1_trap_mode = P1_TRAP_FATAL;
  p1_printf("[p1] diag_vlse VLEN=%d vlenb=%lu start\n", VLEN_BITS, p1_csrr(vlenb));
  for (uint64_t j = 0; j < sizeof old; j++) old[j] = old_byte(j);
  const uint64_t vmax8 = VLENB_EXP, vmax16 = VLENB_EXP / 2;
  const uint64_t T = WIN_MID + 52, P1 = WIN_MID / 2 + 8, P2 = 64 * 1024 + 18;  // suite line offsets
  // 1. cold target (no strided load before it)
  vlse(1, 8, T, -2, vmax8);
  // 2. exact replay of suite cases 32 -> 33 -> 34
  vlse(0, 8, P1, 64, vmax8);
  vlse(0, 8, P2, 4160, vmax8);
  vlse(1, 8, T, -2, vmax8);
  // 3. each target preceded by a fresh stride-64 prime
  static const int64_t strides[] = {-2, 2, -1, 1, -4, 4, -64, 64};
  for (unsigned s = 0; s < sizeof strides / sizeof strides[0]; s++) {
    vlse(0, 8, P1 + 64 * s, 64, vmax8);
    vlse(1, 8, T, strides[s], vmax8);
  }
  static const uint64_t vls[] = {128, 129, 130, 131, 132, 192};
  for (unsigned k = 0; k < sizeof vls / sizeof vls[0]; k++) {
    if (vls[k] > vmax8) continue;
    vlse(0, 8, P1 + 4096 + 64 * k, 64, vmax8);
    vlse(1, 8, T, -2, vls[k]);
  }
  vlse(0, 8, P1 + 8192, 64, vmax8);
  vlse(1, 8, T - 52, -2, vmax8);  // line-aligned base
  vlse(0, 8, P1 + 8192 + 64, 64, vmax8);
  vlse(1, 16, T, -4, vmax16);
  // |stride| around the 64 B line size, and other EEWs at stride -64
  static const int64_t big[] = {-32, -63, -65, -128};
  for (unsigned s = 0; s < sizeof big / sizeof big[0]; s++) {
    vlse(0, 8, P1 + 12288 + 64 * s, 64, vmax8);
    vlse(1, 8, T, big[s], vmax8);
  }
  static const int eews[] = {16, 32, 64};
  for (unsigned e = 0; e < 3; e++) {
    vlse(0, 8, P1 + 16384 + 64 * e, 64, vmax8);
    vlse(1, eews[e], T - 52, -64, VLENB_EXP * 8 / eews[e]);
  }
  return p1_finish("diag_vlse");
}
