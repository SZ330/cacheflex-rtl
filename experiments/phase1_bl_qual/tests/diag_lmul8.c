// Phase-1 diagnostic (not a qualification test): isolates the VLEN=1024
// vmem case-10 corruption (vle16.v e16 m8 vl=VLMAX, source at line offset 2;
// first 6 B of the last three group registers wrong). Each record loads a
// full LMUL group from src+off and reads it back either with the whole-
// register store (vs8r/vs4r, as the suite does) or register by register with
// vse8.v at e8 m1, so a load-side fault and a store-side fault look different.
// scripts/diag_lmul8.py builds, runs and checks it.
#include "p1_rt.h"

#define NB8 (8 * VLENB_EXP)
static uint8_t src[2 * NB8 + 128] __attribute__((aligned(64)));
static uint8_t old[NB8] __attribute__((aligned(64)));

// Same patterns in diag_lmul8.py.
static inline uint8_t src_byte(uint64_t j) { return (uint8_t)(j * 0x9e + (j >> 8) * 0x3d + 0x5a); }
static inline uint8_t old_byte(uint64_t j) { return (uint8_t)(0xc3 ^ (j * 7) ^ (j >> 7)); }

#define RB_SPLIT8(a, b, c, d, e, f, g, h)                                       \
  "vsetvli t1, %[nb], e8, m1, ta, ma\n\t"                                       \
  "mv t2, %[out]\n\t"                                                           \
  "vse8.v " a ", (t2)\n\tadd t2, t2, %[nb]\n\t"                                 \
  "vse8.v " b ", (t2)\n\tadd t2, t2, %[nb]\n\t"                                 \
  "vse8.v " c ", (t2)\n\tadd t2, t2, %[nb]\n\t"                                 \
  "vse8.v " d ", (t2)\n\tadd t2, t2, %[nb]\n\t"                                 \
  "vse8.v " e ", (t2)\n\tadd t2, t2, %[nb]\n\t"                                 \
  "vse8.v " f ", (t2)\n\tadd t2, t2, %[nb]\n\t"                                 \
  "vse8.v " g ", (t2)\n\tadd t2, t2, %[nb]\n\t"                                 \
  "vse8.v " h ", (t2)\n\t"
#define RB_SPLIT4(a, b, c, d)                                                   \
  "vsetvli t1, %[nb], e8, m1, ta, ma\n\t"                                       \
  "mv t2, %[out]\n\t"                                                           \
  "vse8.v " a ", (t2)\n\tadd t2, t2, %[nb]\n\t"                                 \
  "vse8.v " b ", (t2)\n\tadd t2, t2, %[nb]\n\t"                                 \
  "vse8.v " c ", (t2)\n\tadd t2, t2, %[nb]\n\t"                                 \
  "vse8.v " d ", (t2)\n\t"

// One load + readback; the whole sequence is a single asm block so nothing
// the compiler emits can touch the vector registers in between.
#define SEQ(LD, VD, NR, RB)                                                     \
  __asm__ volatile("vl" #NR "re8.v " VD ", (%[old])\n\t"                       \
                   "vsetvl t0, %[avl], %[vt]\n\t"                               \
                   LD " " VD ", (%[src])\n\t"                                   \
                   "csrr %[vlo], vl\n\t" RB                                     \
                   : [vlo] "=&r"(vlo)                                           \
                   : [old] "r"(old), [avl] "r"(avl), [vt] "r"(vt), [src] "r"(p), \
                     [out] "r"(out), [nb] "r"((uint64_t)VLENB_EXP)              \
                   : "t0", "t1", "t2", "memory")

#define EEW_SWITCH(VD, NR, RB)                                                  \
  switch (eew) {                                                                \
    case 8: SEQ("vle8.v", VD, NR, RB); break;                                   \
    case 16: SEQ("vle16.v", VD, NR, RB); break;                                 \
    case 32: SEQ("vle32.v", VD, NR, RB); break;                                 \
    default: SEQ("vle64.v", VD, NR, RB); break;                                 \
  }

enum { G_V8M8 = 0, G_V16M8 = 1, G_V12M4 = 2 };
static uint32_t rec_id;

static void one(int eew, int off, int vl_minus, int split, int grp) {
  int nr = grp == G_V12M4 ? 4 : 8;
  uint64_t vmax = (uint64_t)nr * VLENB_EXP * 8 / eew;
  uint64_t avl = vmax - vl_minus;
  uint64_t vsew = eew == 8 ? 0 : eew == 16 ? 1 : eew == 32 ? 2 : 3;
  uint64_t vt = (vsew << 3) | (nr == 8 ? 3 : 2);  // tu, mu
  const uint8_t *p = src + off;
  p1_set_progress(rec_id + 1);
  p1_rec_t *r = p1_out_rec(rec_id, (uint32_t)nr * VLENB_EXP);
  uint8_t *out = p1_rec_data(r);
  uint64_t vlo = 0, tc0 = p1_trap.count;
  if (grp == G_V8M8) {
    if (split) { EEW_SWITCH("v8", 8, RB_SPLIT8("v8", "v9", "v10", "v11", "v12", "v13", "v14", "v15")) }
    else { EEW_SWITCH("v8", 8, "vs8r.v v8, (%[out])\n\t") }
  } else if (grp == G_V16M8) {
    if (split) { EEW_SWITCH("v16", 8, RB_SPLIT8("v16", "v17", "v18", "v19", "v20", "v21", "v22", "v23")) }
    else { EEW_SWITCH("v16", 8, "vs8r.v v16, (%[out])\n\t") }
  } else {
    if (split) { EEW_SWITCH("v12", 4, RB_SPLIT4("v12", "v13", "v14", "v15")) }
    else { EEW_SWITCH("v12", 4, "vs4r.v v12, (%[out])\n\t") }
  }
  r->meta[0] = eew; r->meta[1] = off; r->meta[2] = avl; r->meta[3] = vlo;
  r->meta[4] = split; r->meta[5] = grp; r->meta[6] = p1_trap.count - tc0;
  rec_id++;
}

int main(void) {
  p1_out_init(9);
  p1_trap_reset();
  p1_trap_mode = P1_TRAP_FATAL;
  p1_printf("[p1] diag_lmul8 VLEN=%d vlenb=%lu start\n", VLEN_BITS, p1_csrr(vlenb));
  for (uint64_t j = 0; j < sizeof src; j++) src[j] = src_byte(j);
  for (uint64_t j = 0; j < sizeof old; j++) old[j] = old_byte(j);
  __asm__ volatile("fence rw, rw" ::: "memory");
  static const int eews[4] = {8, 16, 32, 64};
  static const int offs[4] = {0, 2, 8, 64};
  for (int e = 0; e < 4; e++)
    for (int o = 0; o < 4; o++) {
      if (offs[o] % (eews[e] / 8)) continue;  // misaligned elements: not this probe
      for (int m = 0; m < 2; m++)
        for (int s = 0; s < 2; s++) one(eews[e], offs[o], m, s, G_V8M8);
    }
  for (int s = 0; s < 2; s++) {
    one(16, 2, 0, s, G_V16M8);
    one(16, 2, 0, s, G_V12M4);
    one(8, 2, 0, s, G_V12M4);
  }
  return p1_finish("diag_lmul8");
}
