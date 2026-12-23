/*
 * cf_vec.c - RVV FP16 microkernel and vector primitives (guest: scoped-Zvfh inline asm; host model:
 * bit-exact C twins).
 *
 * ISA policy (COMPILER_SW_SPEC.md CC-012..015): objects are compiled with -march=rv64imafdv; FP16
 * arithmetic is vector-only (.option arch, +zvfh scoped to each asm block), FP16 data is moved as
 * uint16_t through vle16/vse16/spm_ld/spm_st, and FP16 scalars are broadcast from integer registers
 * (lhu + vmv.v.x), so no scalar FP16 instruction (flh/fsh/fcvt.*.h/fmv.*.h) is ever emitted.
 *
 * Bit-exactness: every primitive is a fixed sequence of single-rounded IEEE operations.  The C twin
 * performs the same operations in the same order (host and guest compiled with -ffp-contract=off),
 * so host-model results are bit-identical to the RVV results and RVV_BL == RVV_CF exactly:
 *  - microkernel: acc_fp32 += a_fp16 * b_fp16 (vfwmacc: the FP16 x FP16 product is exact in FP32,
 *    so the fused multiply-add equals the twin's multiply then add), k in ascending order, one RNE
 *    narrowing (vfncvt.f.f.w, frm = RNE) per output;
 *  - exp: clamp, x*log2e, RNE split (vfcvt.x.f.v), degree-6 Horner polynomial (vfmul + vfadd),
 *    exponent add; sums use the ordered reduction vfredosum.
 */
#include <stddef.h>
#include <stdint.h>

#include "cf_fp16.h"
#include "cf_kernels.h"
#include "cf_util.h"
#include "perf_counters.h"

#define CF_NR_MAX 128u /* VLEN 2048: vlenb / 2 */

/* Scratch rows for microkernel rows beyond the valid ones (never read back). */
static float g_zero_row[CF_NR_MAX] __attribute__((aligned(64)));
static float g_dummy_row[CF_NR_MAX] __attribute__((aligned(64)));

const char *cf_mode_name(unsigned mode) {
  switch (mode & CF_ALGO_MODE_MASK) {
  case CF_ALGO_SCALAR_ORACLE: return "SCALAR_ORACLE";
  case CF_ALGO_RVV_BL: return "RVV_BL";
  case CF_ALGO_RVV_CF: return "RVV_CF";
  default: return "?";
  }
}

/* ---- exp core (shared scalar arithmetic; the RVV block below is its vector twin) ---------------- */
#define EXP_CLAMP (-80.0f)
#define EXP_LOG2E 1.44269502162933349609375f
#define EXP_C1 0.693147182464599609375f
#define EXP_C2 0.2402265071868896484375f
#define EXP_C3 0.0555041097104549407958984375f
#define EXP_C4 0.009618129394948482513427734375f
#define EXP_C5 0.001333355810493230819702148438f
#define EXP_C6 0.0001540353038581088185310363770f
#define EXP_RNE_MAGIC 12582912.0f /* 1.5 * 2^23 */

static inline float exp_core(float y) {
  float t, r, f, p;
  int32_t n;
  if (y < EXP_CLAMP) y = EXP_CLAMP;
  t = y * EXP_LOG2E;
  r = (t + EXP_RNE_MAGIC) - EXP_RNE_MAGIC; /* round to nearest even, |t| < 2^22 */
  n = (int32_t)r;
  f = t - r;
  p = EXP_C6;
  p = p * f + EXP_C5;
  p = p * f + EXP_C4;
  p = p * f + EXP_C3;
  p = p * f + EXP_C2;
  p = p * f + EXP_C1;
  p = p * f + 1.0f;
  return cf_bits_f32(cf_f32_bits(p) + ((uint32_t)n << 23));
}

float cf_expf(float x) { return exp_core(x); }

/* FP64 exp for the oracle: exp(x) = 2^k * e^r, |r| <= ln2/2, degree-13 Taylor (|err| < 1e-16). */
double cf_exp_f64(double x) {
  static const double ln2_hi = 6.93147180369123816490e-01, ln2_lo = 1.90821492927058770002e-10;
  double kd, r, p;
  int64_t k;
  int i;
  union { double d; uint64_t u; } s;
  if (x < -708.0) return 0.0;
  if (x > 709.0) x = 709.0;
  kd = x * 1.44269504088896338700;
  k = (int64_t)(kd < 0 ? kd - 0.5 : kd + 0.5);
  r = (x - (double)k * ln2_hi) - (double)k * ln2_lo;
  p = 1.0;
  for (i = 13; i >= 1; i--) p = 1.0 + p * r / (double)i;
  s.u = (uint64_t)(k + 1023) << 52;
  return p * s.d;
}

/* ===================================== microkernel ============================================= */
static void ukr_rows(const cf_ukr_args_t *u, const float *cinp[CF_UKR_MR], void *outp[CF_UKR_MR]) {
  size_t i;
  for (i = 0; i < CF_UKR_MR; i++) {
    cinp[i] = u->cin ? (i < u->rows ? (const float *)((const char *)u->cin + i * u->cin_ld) : g_zero_row) : 0;
    outp[i] = i < u->rows ? (void *)((char *)u->out + i * u->out_ld) : (void *)g_dummy_row;
  }
}

#if CF_TARGET_RVV
/* Accumulators v8..v22 (8 x e32/m2), B row v24 (e16/m1), A broadcasts v0..v7 (e16/m1). */
#define UKR_BCAST(i, acc) \
  "lhu t1, " #i "*2(%[a])\n\tvmv.v.x v" #i ", t1\n\tvfwmacc.vv v" #acc ", v" #i ", v24\n\t"
#define UKR_CIN(i, acc) "ld t1, " #i "*8(%[cinp])\n\tvle32.v v" #acc ", (t1)\n\t"
#define UKR_ZERO(acc) "vmv.v.i v" #acc ", 0\n\t"
#define UKR_ST16(i, acc) "vfncvt.f.f.w v24, v" #acc "\n\tld t1, " #i "*8(%[outp])\n\tvse16.v v24, (t1)\n\t"
#define UKR_ST32(i, acc) "ld t1, " #i "*8(%[outp])\n\tvse32.v v" #acc ", (t1)\n\t"

#define UKR_ASM(LOADB, ...)                                                                              \
  __asm__ volatile(".option push\n\t.option arch, +zvfh\n\t"                                            \
                   "vsetvli zero, %[nr], e32, m2, ta, ma\n\t"                                           \
                   "beqz %[cinp], 1f\n\t" UKR_CIN(0, 8) UKR_CIN(1, 10) UKR_CIN(2, 12) UKR_CIN(3, 14)     \
                       UKR_CIN(4, 16) UKR_CIN(5, 18) UKR_CIN(6, 20) UKR_CIN(7, 22)                       \
                   "j 2f\n"                                                                              \
                   "1:\n\t" UKR_ZERO(8) UKR_ZERO(10) UKR_ZERO(12) UKR_ZERO(14) UKR_ZERO(16) UKR_ZERO(18) \
                       UKR_ZERO(20) UKR_ZERO(22)                                                         \
                   "2:\n\t"                                                                              \
                   "vsetvli zero, %[nr], e16, m1, ta, ma\n\t"                                           \
                   "beqz %[k], 4f\n"                                                                     \
                   "3:\n\t" LOADB UKR_BCAST(0, 8) UKR_BCAST(1, 10) UKR_BCAST(2, 12) UKR_BCAST(3, 14)    \
                       UKR_BCAST(4, 16) UKR_BCAST(5, 18) UKR_BCAST(6, 20) UKR_BCAST(7, 22)               \
                   "addi %[a], %[a], 16\n\t"                                                             \
                   "add %[b], %[b], %[vlenb]\n\t"                                                        \
                   "addi %[k], %[k], -1\n\t"                                                             \
                   "bnez %[k], 3b\n"                                                                     \
                   "4:\n\t"                                                                              \
                   "beqz %[f16], 5f\n\t"                                                                 \
                   "vsetvli zero, %[cols], e16, m1, ta, ma\n\t" UKR_ST16(0, 8) UKR_ST16(1, 10)           \
                       UKR_ST16(2, 12) UKR_ST16(3, 14) UKR_ST16(4, 16) UKR_ST16(5, 18) UKR_ST16(6, 20)   \
                           UKR_ST16(7, 22)                                                               \
                   "j 6f\n"                                                                              \
                   "5:\n\t"                                                                              \
                   "vsetvli zero, %[nr], e32, m2, ta, ma\n\t" UKR_ST32(0, 8) UKR_ST32(1, 10)             \
                       UKR_ST32(2, 12) UKR_ST32(3, 14) UKR_ST32(4, 16) UKR_ST32(5, 18) UKR_ST32(6, 20)   \
                           UKR_ST32(7, 22)                                                               \
                   "6:\n\t"                                                                              \
                   ".option pop"                                                                         \
                   : [a] "+r"(a), [b] "+r"(b), [k] "+r"(k)                                               \
                   : [nr] "r"(nr), [cols] "r"(cols), [cinp] "r"(cinp_arg), [outp] "r"(outp),             \
                     [vlenb] "r"(vlenb), [f16] "r"(f16)__VA_ARGS__                                       \
                   : "t1", "v0", "v1", "v2", "v3", "v4", "v5", "v6", "v7", "v8", "v9", "v10", "v11",    \
                     "v12", "v13", "v14", "v15", "v16", "v17", "v18", "v19", "v20", "v21", "v22", "v23", \
                     "v24", "vl", "vtype", "memory")

void cf_ukr_fp16(const cf_ukr_args_t *u) {
  const float *cinp[CF_UKR_MR];
  void *outp[CF_UKR_MR];
  const void *cinp_arg;
  const uint16_t *a = u->a;
  size_t k = u->kc, nr = cf_read_vlenb() / 2u, cols = u->cols, vlenb = nr * 2u;
  long f16 = u->out_f16;
  ukr_rows(u, cinp, outp);
  cinp_arg = u->cin ? (const void *)cinp : (const void *)0;
  if (u->b_mem) {
    const uint16_t *b = u->b_mem;
    UKR_ASM("vle16.v v24, (%[b])\n\t", );
  } else {
#if CF_VARIANT_CF
    uint64_t b = u->b_spm;
    UKR_ASM(CF_ASM_SPM_LD(24, "%[b]"), , CF_ASM_SPM_LD_OPERANDS);
    CF_SPM_COUNT(spm_ld, u->kc);
#endif
  }
}
#else /* host model twin */
void cf_ukr_fp16(const cf_ukr_args_t *u) {
  const float *cinp[CF_UKR_MR];
  void *outp[CF_UKR_MR];
  float acc[CF_UKR_MR][CF_NR_MAX], brow[CF_NR_MAX];
  uint16_t braw[CF_NR_MAX];
  size_t nr = cf_read_vlenb() / 2u, i, j, k;
  ukr_rows(u, cinp, outp);
  for (i = 0; i < CF_UKR_MR; i++)
    for (j = 0; j < nr; j++) acc[i][j] = u->cin ? cinp[i][j] : 0.0f;
  for (k = 0; k < u->kc; k++) {
    if (u->b_mem) {
      for (j = 0; j < nr; j++) braw[j] = u->b_mem[k * nr + j];
    } else {
#if CF_VARIANT_CF
      cf_spm_ld_bytes(braw, u->b_spm + k * nr * 2u, nr * 2u);
#endif
    }
    for (j = 0; j < nr; j++) brow[j] = cf_f16_to_f32(braw[j]);
    for (i = 0; i < CF_UKR_MR; i++) {
      float av = cf_f16_to_f32(u->a[k * CF_UKR_MR + i]);
      for (j = 0; j < nr; j++) acc[i][j] = acc[i][j] + av * brow[j];
    }
  }
#if CF_VARIANT_CF
  if (!u->b_mem) CF_SPM_COUNT(spm_ld, u->kc);
#endif
  for (i = 0; i < CF_UKR_MR; i++) {
    if (u->out_f16) {
      uint16_t *o = (uint16_t *)outp[i];
      if (outp[i] == (void *)g_dummy_row) continue;
      for (j = 0; j < u->cols; j++) o[j] = cf_f32_to_f16(acc[i][j]);
    } else {
      float *o = (float *)outp[i];
      for (j = 0; j < nr; j++) o[j] = acc[i][j];
    }
  }
}
#endif

/* ================================ packing / staging ============================================ */
void cf_vec_pack_rows(const uint16_t *src, size_t src_ld, size_t rows, size_t cols, uint16_t *dst, size_t dst_stride) {
  size_t r, nr = cf_read_vlenb() / 2u;
  for (r = 0; r < rows; r++) {
    const uint16_t *s = src + r * src_ld;
    uint16_t *d = (uint16_t *)((char *)dst + r * dst_stride);
#if CF_TARGET_RVV
    __asm__ volatile("vsetvli zero, %[nr], e16, m1, ta, ma\n\t"
                     "vmv.v.i v1, 0\n\t"
                     "vsetvli zero, %[cols], e16, m1, tu, ma\n\t"
                     "vle16.v v1, (%[s])\n\t"
                     "vsetvli zero, %[nr], e16, m1, ta, ma\n\t"
                     "vse16.v v1, (%[d])"
                     :
                     : [nr] "r"(nr), [cols] "r"(cols), [s] "r"(s), [d] "r"(d)
                     : "v1", "vl", "vtype", "memory");
#else
    size_t j;
    for (j = 0; j < nr; j++) d[j] = j < cols ? s[j] : 0u;
#endif
  }
}

#if CF_VARIANT_CF
void cf_vec_stage_rows_spm(const uint16_t *src, size_t src_ld, size_t rows, size_t cols, uint64_t spm_off,
                           size_t dst_stride) {
  size_t r, nr = cf_read_vlenb() / 2u;
  for (r = 0; r < rows; r++) {
    const uint16_t *s = src + r * src_ld;
    uint64_t off = spm_off + r * dst_stride;
#if CF_TARGET_RVV
    __asm__ volatile("vsetvli zero, %[nr], e16, m1, ta, ma\n\t"
                     "vmv.v.i v1, 0\n\t"
                     "vsetvli zero, %[cols], e16, m1, tu, ma\n\t"
                     "vle16.v v1, (%[s])\n\t"
                     "vsetvli zero, %[nr], e16, m1, ta, ma\n\t"
                     CF_ASM_SPM_ST(1, "%[off]")
                     :
                     : [nr] "r"(nr), [cols] "r"(cols), [s] "r"(s), [off] "r"(off), CF_ASM_SPM_ST_OPERANDS
                     : "v1", "vl", "vtype", "memory");
#else
    uint16_t row[CF_NR_MAX];
    size_t j;
    for (j = 0; j < nr; j++) row[j] = j < cols ? s[j] : 0u;
    cf_spm_st_bytes(off, row, nr * 2u);
#endif
  }
  CF_SPM_COUNT(spm_st, rows);
}

void cf_vec_bridge_in(const void *src, size_t bytes, uint64_t spm_off) {
  size_t o;
  for (o = 0; o < bytes; o += CF_BRIDGE_BYTES) cf_spm_cp((const char *)src + o, spm_off + o);
  CF_SPM_COUNT(spm_cp, bytes / CF_BRIDGE_BYTES);
}
#endif

/* ================================ FP32 row primitives ========================================== */
float cf_vec_max_f32(const float *x, size_t n) {
#if CF_TARGET_RVV
  float m = -__builtin_inff();
  if (!n) return m;
  __asm__ volatile("vsetivli zero, 1, e32, m1, ta, ma\n\t"
                   "vfmv.s.f v4, %[m]\n"
                   "1:\n\t"
                   "vsetvli t0, %[n], e32, m8, ta, ma\n\t"
                   "vle32.v v8, (%[x])\n\t"
                   "vfredmax.vs v4, v8, v4\n\t"
                   "sub %[n], %[n], t0\n\t"
                   "slli t0, t0, 2\n\t"
                   "add %[x], %[x], t0\n\t"
                   "bnez %[n], 1b\n\t"
                   "vsetivli zero, 1, e32, m1, ta, ma\n\t"
                   "vfmv.f.s %[m], v4"
                   : [m] "+f"(m), [x] "+r"(x), [n] "+r"(n)
                   :
                   : "t0", "v4", "v8", "v9", "v10", "v11", "v12", "v13", "v14", "v15", "vl", "vtype", "memory");
  return m;
#else
  float m = -__builtin_inff();
  size_t i;
  for (i = 0; i < n; i++)
    if (x[i] > m || (x[i] == m && cf_f32_bits(m) == 0x80000000u)) m = x[i]; /* +0 > -0 like vfredmax */
  return m;
#endif
}

float cf_vec_exp_shift_f32(float *x, size_t n, float scale, float m) {
#if CF_TARGET_RVV
  float sum = 0.0f;
  const float clamp = EXP_CLAMP, log2e = EXP_LOG2E, c6 = EXP_C6, c5 = EXP_C5, c4 = EXP_C4, c3 = EXP_C3, c2 = EXP_C2,
              c1 = EXP_C1, one = 1.0f;
  if (!n) return sum;
  __asm__ volatile("vsetivli zero, 1, e32, m1, ta, ma\n\t"
                   "vfmv.s.f v4, %[sum]\n"
                   "1:\n\t"
                   "vsetvli t0, %[n], e32, m4, ta, ma\n\t"
                   "vle32.v v8, (%[x])\n\t"
                   "vfmul.vf v8, v8, %[scale]\n\t"
                   "vfsub.vf v8, v8, %[m]\n\t"
                   "vfmax.vf v8, v8, %[clamp]\n\t"
                   "vfmul.vf v12, v8, %[log2e]\n\t"
                   "vfcvt.x.f.v v16, v12\n\t"
                   "vfcvt.f.x.v v20, v16\n\t"
                   "vfsub.vv v12, v12, v20\n\t"
                   "vfmv.v.f v8, %[c6]\n\t"
                   "vfmul.vv v8, v8, v12\n\tvfadd.vf v8, v8, %[c5]\n\t"
                   "vfmul.vv v8, v8, v12\n\tvfadd.vf v8, v8, %[c4]\n\t"
                   "vfmul.vv v8, v8, v12\n\tvfadd.vf v8, v8, %[c3]\n\t"
                   "vfmul.vv v8, v8, v12\n\tvfadd.vf v8, v8, %[c2]\n\t"
                   "vfmul.vv v8, v8, v12\n\tvfadd.vf v8, v8, %[c1]\n\t"
                   "vfmul.vv v8, v8, v12\n\tvfadd.vf v8, v8, %[one]\n\t"
                   "vsll.vi v16, v16, 23\n\t"
                   "vadd.vv v8, v8, v16\n\t"
                   "vse32.v v8, (%[x])\n\t"
                   "vfredosum.vs v4, v8, v4\n\t"
                   "sub %[n], %[n], t0\n\t"
                   "slli t0, t0, 2\n\t"
                   "add %[x], %[x], t0\n\t"
                   "bnez %[n], 1b\n\t"
                   "vsetivli zero, 1, e32, m1, ta, ma\n\t"
                   "vfmv.f.s %[sum], v4"
                   : [sum] "+f"(sum), [x] "+r"(x), [n] "+r"(n)
                   : [scale] "f"(scale), [m] "f"(m), [clamp] "f"(clamp), [log2e] "f"(log2e), [c6] "f"(c6),
                     [c5] "f"(c5), [c4] "f"(c4), [c3] "f"(c3), [c2] "f"(c2), [c1] "f"(c1), [one] "f"(one)
                   : "t0", "v4", "v8", "v9", "v10", "v11", "v12", "v13", "v14", "v15", "v16", "v17", "v18", "v19",
                     "v20", "v21", "v22", "v23", "vl", "vtype", "memory");
  return sum;
#else
  float sum = 0.0f;
  size_t i;
  for (i = 0; i < n; i++) {
    float y = x[i] * scale;
    y = y - m;
    x[i] = exp_core(y);
    sum = sum + x[i];
  }
  return sum;
#endif
}

void cf_vec_scale_f32(float *x, size_t n, float a) {
#if CF_TARGET_RVV
  __asm__ volatile("beqz %[n], 2f\n"
                   "1:\n\t"
                   "vsetvli t0, %[n], e32, m8, ta, ma\n\t"
                   "vle32.v v8, (%[x])\n\t"
                   "vfmul.vf v8, v8, %[a]\n\t"
                   "vse32.v v8, (%[x])\n\t"
                   "sub %[n], %[n], t0\n\t"
                   "slli t0, t0, 2\n\t"
                   "add %[x], %[x], t0\n\t"
                   "bnez %[n], 1b\n"
                   "2:"
                   : [x] "+r"(x), [n] "+r"(n)
                   : [a] "f"(a)
                   : "t0", "v8", "v9", "v10", "v11", "v12", "v13", "v14", "v15", "vl", "vtype", "memory");
#else
  size_t i;
  for (i = 0; i < n; i++) x[i] = x[i] * a;
#endif
}

void cf_vec_f32_to_f16_scaled(const float *x, size_t n, float a, uint16_t *out) {
#if CF_TARGET_RVV
  __asm__ volatile(".option push\n\t.option arch, +zvfh\n\t"
                   "beqz %[n], 2f\n"
                   "1:\n\t"
                   "vsetvli t0, %[n], e32, m4, ta, ma\n\t"
                   "vle32.v v8, (%[x])\n\t"
                   "vfmul.vf v8, v8, %[a]\n\t"
                   "vsetvli zero, t0, e16, m2, ta, ma\n\t"
                   "vfncvt.f.f.w v16, v8\n\t"
                   "vse16.v v16, (%[o])\n\t"
                   "sub %[n], %[n], t0\n\t"
                   "slli t1, t0, 2\n\t"
                   "add %[x], %[x], t1\n\t"
                   "slli t1, t0, 1\n\t"
                   "add %[o], %[o], t1\n\t"
                   "bnez %[n], 1b\n"
                   "2:\n\t"
                   ".option pop"
                   : [x] "+r"(x), [n] "+r"(n), [o] "+r"(out)
                   : [a] "f"(a)
                   : "t0", "t1", "v8", "v9", "v10", "v11", "v16", "v17", "vl", "vtype", "memory");
#else
  size_t i;
  for (i = 0; i < n; i++) out[i] = cf_f32_to_f16(x[i] * a);
#endif
}

/* Elements per strided vector load. The Ocelot / BOOM vector LSU serves one 64 B line at a time (~23 cycles per element
 * at VLEN = 2048, BL and CacheFlex alike), so ~350+ elements of one load outlast BoomCore's 8192-cycle no-commit
 * watchdog assertion in RTL simulation (the load itself completes). 256 = vlmax(e16, m4) at VLEN = 1024, so every
 * VLEN <= 1024 strip-mines exactly as without the cap. */
#define CF_VEC_STRIDED_MAX_VL 256u

void cf_vec_gather_u16(const uint16_t *src, size_t stride, size_t n, uint16_t *dst) {
#if CF_TARGET_RVV
  size_t sb = stride * 2u, cap = CF_VEC_STRIDED_MAX_VL;
  __asm__ volatile("beqz %[n], 2f\n"
                   "1:\n\t"
                   "mv t2, %[n]\n\t"
                   "bleu t2, %[cap], 3f\n\t"
                   "mv t2, %[cap]\n"
                   "3:\n\t"
                   "vsetvli t0, t2, e16, m4, ta, ma\n\t"
                   "vlse16.v v8, (%[s]), %[sb]\n\t"
                   "vse16.v v8, (%[d])\n\t"
                   "sub %[n], %[n], t0\n\t"
                   "mul t1, t0, %[sb]\n\t"
                   "add %[s], %[s], t1\n\t"
                   "slli t1, t0, 1\n\t"
                   "add %[d], %[d], t1\n\t"
                   "bnez %[n], 1b\n"
                   "2:"
                   : [s] "+r"(src), [n] "+r"(n), [d] "+r"(dst)
                   : [sb] "r"(sb), [cap] "r"(cap)
                   : "t0", "t1", "t2", "v8", "v9", "v10", "v11", "vl", "vtype", "memory");
#else
  size_t i;
  for (i = 0; i < n; i++) dst[i] = src[i * stride];
#endif
}

void cf_vec_f16_to_f32(const uint16_t *in, size_t n, float *out) {
#if CF_TARGET_RVV
  __asm__ volatile(".option push\n\t.option arch, +zvfh\n\t"
                   "beqz %[n], 2f\n"
                   "1:\n\t"
                   "vsetvli t0, %[n], e16, m2, ta, ma\n\t"
                   "vle16.v v8, (%[i])\n\t"
                   "vfwcvt.f.f.v v16, v8\n\t"
                   "vsetvli zero, t0, e32, m4, ta, ma\n\t"
                   "vse32.v v16, (%[o])\n\t"
                   "sub %[n], %[n], t0\n\t"
                   "slli t1, t0, 1\n\t"
                   "add %[i], %[i], t1\n\t"
                   "slli t1, t0, 2\n\t"
                   "add %[o], %[o], t1\n\t"
                   "bnez %[n], 1b\n"
                   "2:\n\t"
                   ".option pop"
                   : [i] "+r"(in), [n] "+r"(n), [o] "+r"(out)
                   :
                   : "t0", "t1", "v8", "v9", "v16", "v17", "v18", "v19", "vl", "vtype", "memory");
#else
  size_t i;
  for (i = 0; i < n; i++) out[i] = cf_f16_to_f32(in[i]);
#endif
}
