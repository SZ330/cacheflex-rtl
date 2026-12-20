// Phase-1 BL qualification: vector configuration (vlenb, vsetvl{i} rules).
// Raw vl/vtype results are dumped; oracle_hand.py applies the RVV 1.0 rules.
#include "p1_rt.h"

#define REC_ID 1u
#define REC_VSETVL 2u
#define REC_VSETIVLI 3u
#define REC_SPECIAL 4u
#define REC_RESERVED 5u
#define REC_SMOKE 6u

static inline void vsetvl_rr(uint64_t avl, uint64_t vt, uint64_t *vl, uint64_t *vto) {
  uint64_t a, b;
  __asm__ volatile("vsetvl %0, %2, %3\n\tcsrr %1, vtype" : "=&r"(a), "=&r"(b) : "r"(avl), "r"(vt) : "memory");
  *vl = a;
  *vto = b;
}

static void ident(void) {
  p1_rec_t *r = p1_out_rec(REC_ID, 0);
  uint64_t vlenb = p1_csrr(vlenb);
  r->meta[0] = vlenb;
  r->meta[1] = p1_csrr(misa);
  r->meta[2] = p1_csrr(mstatus);
  r->meta[3] = p1_csrr(marchid);
  P1_CHECK(vlenb == VLENB_EXP, "vlenb=%lu expected %d", vlenb, VLENB_EXP);
  P1_CHECK((p1_csrr(misa) >> 21) & 1, "misa.V clear");
}

// vsetvl over every vsew (0..3) x vlmul (all 7 legal codes) x AVL class,
// alternating vta/vma.  Entry: {vtype_in, avl, vl, vtype_out}.
static const uint8_t lmul_codes[7] = {5, 6, 7, 0, 1, 2, 3};

static void vsetvl_table(void) {
  const uint64_t vlenb = p1_csrr(vlenb);
  p1_rec_t *r = p1_out_rec(REC_VSETVL, 4 * 7 * 10 * 32);
  uint64_t *o = (uint64_t *)p1_rec_data(r);
  int n = 0;
  for (int sew = 0; sew < 4; sew++) {
    for (int li = 0; li < 7; li++) {
      int lm = lmul_codes[li];
      // VLMAX = LMUL * VLEN / SEW (fractional LMUL: lm 5,6,7 = 1/8,1/4,1/2)
      uint64_t vlmax = lm < 4 ? ((vlenb * 8) << lm) >> (3 + sew) : ((vlenb * 8) >> (8 - lm)) >> (3 + sew);
      uint64_t avls[10] = {0, 1, vlmax ? vlmax - 1 : 2, vlmax, vlmax + 1, 2 * vlmax - 1,
                           2 * vlmax, 3 * vlmax + 5, 0x7fffffffull, ~0ull};
      for (int ai = 0; ai < 10; ai++) {
        uint64_t vt = (uint64_t)((n & 1) << 6 | ((n >> 1) & 1) << 7 | sew << 3 | lm);
        uint64_t vl, vto;
        vsetvl_rr(avls[ai], vt, &vl, &vto);
        o[4 * n + 0] = vt;
        o[4 * n + 1] = avls[ai];
        o[4 * n + 2] = vl;
        o[4 * n + 3] = vto;
        n++;
      }
    }
  }
  r->meta[0] = n;
}

// vsetivli with every 5-bit immediate at e8/m1 and e64/m1.
#define VSI(i, sewtok, base)                                                           \
  __asm__ volatile("vsetivli %0, " #i ", " sewtok ", m1, ta, ma" : "=r"(o[base + i]) :: "memory");
#define VSI8(b, s, base) VSI(b##0, s, base) VSI(b##1, s, base) VSI(b##2, s, base) VSI(b##3, s, base) \
  VSI(b##4, s, base) VSI(b##5, s, base) VSI(b##6, s, base) VSI(b##7, s, base)

static void vsetivli_table(void) {
  p1_rec_t *r = p1_out_rec(REC_VSETIVLI, 64 * 8);
  uint64_t *o = (uint64_t *)p1_rec_data(r);
  // immediates 0..31 (written as 0..7, 10..17, 20..27, 30,31 to reuse token pasting)
  VSI(0, "e8", 0) VSI(1, "e8", 0) VSI(2, "e8", 0) VSI(3, "e8", 0) VSI(4, "e8", 0)
  VSI(5, "e8", 0) VSI(6, "e8", 0) VSI(7, "e8", 0) VSI(8, "e8", 0) VSI(9, "e8", 0)
  VSI8(1, "e8", 0) VSI(18, "e8", 0) VSI(19, "e8", 0)
  VSI8(2, "e8", 0) VSI(28, "e8", 0) VSI(29, "e8", 0) VSI(30, "e8", 0) VSI(31, "e8", 0)
  VSI(0, "e64", 32) VSI(1, "e64", 32) VSI(2, "e64", 32) VSI(3, "e64", 32) VSI(4, "e64", 32)
  VSI(5, "e64", 32) VSI(6, "e64", 32) VSI(7, "e64", 32) VSI(8, "e64", 32) VSI(9, "e64", 32)
  VSI8(1, "e64", 32) VSI(18, "e64", 32) VSI(19, "e64", 32)
  VSI8(2, "e64", 32) VSI(28, "e64", 32) VSI(29, "e64", 32) VSI(30, "e64", 32) VSI(31, "e64", 32)
  r->meta[0] = 64;
}

// x0 forms: rd!=x0,rs1=x0 -> VLMAX; rd=rs1=x0 keeps vl when SEW/LMUL ratio kept.
static void special_forms(void) {
  p1_rec_t *r = p1_out_rec(REC_SPECIAL, 0);
  uint64_t a, b, c, d;
  __asm__ volatile("vsetvli %0, zero, e8, m8, ta, ma" : "=r"(a) :: "memory");
  r->meta[0] = a;  // VLMAX(e8,m8) = VLEN
  __asm__ volatile("vsetivli zero, 3, e32, m1, ta, ma\n\t"
                   "vsetvli zero, zero, e16, mf2, ta, ma\n\t"
                   "csrr %0, vl\n\tcsrr %1, vtype"
                   : "=r"(b), "=r"(c) :: "memory");
  r->meta[1] = b;  // 3
  r->meta[2] = c;  // e16, mf2
  __asm__ volatile("vsetvli %0, zero, e64, m1, tu, mu" : "=r"(d) :: "memory");
  r->meta[3] = d;  // VLEN/64
  r->meta[4] = p1_csrr(vtype);
}

// Reserved vtype encodings must set vill (vtype = 1<<63, vl = 0).
static const uint64_t reserved_vt[6] = {
    0x4,              // vlmul = 100 (reserved)
    0x20,             // vsew = 100 (e128 > ELEN)
    0x28,             // vsew = 101
    0x38,             // vsew = 111
    0x100,            // reserved vtype[8]
    1ull << 62,       // reserved high bit
};

static void reserved_vtypes(void) {
  p1_rec_t *r = p1_out_rec(REC_RESERVED, 6 * 3 * 8);
  uint64_t *o = (uint64_t *)p1_rec_data(r);
  for (int i = 0; i < 6; i++) {
    uint64_t vl, vto;
    __asm__ volatile("vsetivli zero, 4, e8, m1, ta, ma" ::: "memory");
    vsetvl_rr(4, reserved_vt[i], &vl, &vto);
    o[3 * i + 0] = reserved_vt[i];
    o[3 * i + 1] = vl;
    o[3 * i + 2] = vto;
  }
  r->meta[0] = 6;
  __asm__ volatile("vsetivli zero, 4, e8, m1, ta, ma" ::: "memory");
}

// After all reconfiguration: vid/vadd at VLMAX e32m1 still computes.
static void smoke(void) {
  const uint64_t vlenb = p1_csrr(vlenb);
  p1_rec_t *r = p1_out_rec(REC_SMOKE, (uint32_t)vlenb);
  uint32_t *o = (uint32_t *)p1_rec_data(r);
  uint64_t vl;
  __asm__ volatile("vsetvli %0, zero, e32, m1, ta, ma\n\t"
                   "vid.v v8\n\t"
                   "vadd.vi v8, v8, 7\n\t"
                   "vse32.v v8, (%1)"
                   : "=&r"(vl) : "r"(o) : "memory");
  r->meta[0] = vl;
  uint64_t bad = 0;
  for (uint64_t i = 0; i < vl; i++) bad += o[i] != i + 7;
  P1_CHECK(vl == vlenb / 4 && bad == 0, "smoke vl=%lu bad=%lu", vl, bad);
}

int main(void) {
  p1_out_init(2);
  p1_trap_reset();
  p1_trap_mode = P1_TRAP_FATAL;
  p1_printf("[p1] vcfg VLEN=%d vlenb=%lu start\n", VLEN_BITS, p1_csrr(vlenb));
  p1_set_progress(1); ident();
  p1_set_progress(2); vsetvl_table();
  p1_set_progress(3); vsetivli_table();
  p1_set_progress(4); special_forms();
  p1_set_progress(5); reserved_vtypes();
  p1_set_progress(6); smoke();
  return p1_finish("vcfg");
}
