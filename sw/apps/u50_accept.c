/*
 * u50_accept.c - U50 acceptance program (ENV=u50_board images only): the directed scalar and vector checks of
 * U50-C02, U50-V02..V06, U50-V09, U50-V09b, U50-W01 and U50-W05 as raw results in the host-configured result buffer.
 *
 * The program decides nothing about the numbers.  It computes, exports the bytes (cf_app_export) and exits 0
 * when everything ran; host/src/u50_oracle.c regenerates the operands from the seed, recomputes every section
 * and gives the verdict (HOST-ORACLE-01).  The section contents are defined in host/include/u50_result_fmt.h.
 *
 * Parameters (cf_app.h): CF_ACCEPT_TESTS (bit mask of the groups below, default T_ALL), CF_ACCEPT_N (elements of
 * the scalar / FMA / vector sections), CF_ACCEPT_COPY_N (64-bit elements of the load / store stream),
 * CF_INJECT_ERROR = k (flip one bit of the k-th exported section: the host must then reject the run),
 * CF_ACCEPT_FAULT = FAULT_* (after the selected sections, before the result image is closed, end the run the way a
 * broken program would: U50-C04, U50-P06, HOST-T08, HOST-T09; such a run must never pass).
 */
#include "cf_app.h"
#include "cf_kernels.h"
#include "cf_registry_gen.h"
#include "u50_result_fmt.h"

#define T_SCALAR 0x01u /* U50-C02, W01 */
#define T_FMA 0x02u    /* U50-V04, W01 */
#define T_REGS 0x04u   /* U50-V03 */
#define T_VEC 0x08u    /* U50-V05 */
#define T_LSU 0x10u    /* U50-V06 */
#define T_VSTART 0x20u /* stores with vstart != 0 (FPGA-BLCF-01) */
#define T_LAYER 0x40u  /* U50-W05: attention, then a dense layer on its output */
#define T_BEAT 0x80u   /* U50-V09b: stores that restart inside a 64-byte store beat, VLEN 128 and 256; not in T_ALL */
#define T_ALL 0x7Fu

#ifndef CF_PLATFORM_DRAM_SIZE
#define CF_PLATFORM_DRAM_SIZE CF_MM_DRAM_SIZE
#endif

enum {
  FAULT_NONE = 0,
  FAULT_ILLEGAL = 1, /* an instruction that does not exist: mcause 2 */
  FAULT_ACCESS = 2,  /* a load from the first address the build does not back: mcause 5 */
  FAULT_PRIV = 3,    /* mstatus read from U-mode: mcause 2 */
  FAULT_HANG = 4,    /* never ends and never sends a heartbeat: the host's or the shell's timeout ends it */
  FAULT_EXIT = 5     /* exit code 7 */
};

#define ALIGN 4096u
#define PRIME 0x9E3779B97F4A7C15ull

static unsigned g_sections;

static void *alloc(size_t bytes) {
  void *p = cf_heap_alloc(bytes, ALIGN);
  if (!p) {
    cf_printf("CFRES {\"kind\":\"error\",\"what\":\"heap\",\"bytes\":%lu}\n", (unsigned long)bytes);
    cf_exit(3);
  }
  return p;
}

static uint64_t stream(uint64_t i) { return cf_mix64(CF_SEED + i * PRIME); }

static void out(const char *name, uint32_t kind, uint32_t elem_bytes, void *p, size_t bytes, uint64_t d0, uint64_t d1,
                uint64_t d2, uint64_t d3, uint64_t d4, uint64_t d5) {
  const uint64_t dims[6] = {d0, d1, d2, d3, d4, d5};
  char sha[65];
  g_sections++;
  if (cf_app_param("CF_INJECT_ERROR", 0) == g_sections) ((uint8_t *)p)[1] ^= 0x04u;
  cf_app_export(name, kind, elem_bytes, p, 1u, bytes, bytes, dims);
  cf_sha256_hex(p, bytes, sha);
  cf_printf("CFRES {\"kind\":\"accept\",\"section\":\"%s\",\"bytes\":%lu,\"sha256\":\"%s\"}\n", name, (unsigned long)bytes, sha);
}

/* ---- scalar ------------------------------------------------------------------------------------- */
static double fmadd_d(double a, double b, double c) {
#if CF_TARGET_RVV
  double r;
  __asm__("fmadd.d %0, %1, %2, %3" : "=f"(r) : "f"(a), "f"(b), "f"(c));
  return r;
#else
  return __builtin_fma(a, b, c);
#endif
}

static uint64_t d_bits(double d) {
  uint64_t u;
  __builtin_memcpy(&u, &d, 8);
  return u;
}

static uint64_t scalar_op(unsigned op, uint64_t x, uint64_t y) {
  const double fx = (double)(int32_t)x, fy = (double)(int32_t)y;
  switch (op) {
  case U50_SCALAR_ADD: return x + y;
  case U50_SCALAR_SUB: return x - y;
  case U50_SCALAR_MUL: return x * y;
  case U50_SCALAR_MULHU: return (uint64_t)(((unsigned __int128)x * y) >> 64);
  case U50_SCALAR_DIVU: return (y >> 40) ? x / (y >> 40) : ~0ull;
  case U50_SCALAR_REMU: return (y >> 40) ? x % (y >> 40) : x;
  case U50_SCALAR_FMADD_D: return d_bits(fmadd_d(fx, fy, fx));
  default: return d_bits(fx / ((fy < 0 ? -fy : fy) + 1.0));
  }
}

static void test_scalar(size_t n) {
  uint64_t *r = (uint64_t *)alloc(n * 8u);
  size_t i;
  for (i = 0; i < n; i++) r[i] = scalar_op((unsigned)(i % U50_SCALAR_OPS), stream(2u * i), stream(2u * i + 1u));
  out("scalar", U50_RB_SCALAR_U64, 8u, r, n * 8u, n, 0, 0, 0, 0, 0);
}

/* ---- FP16 fused multiply-add ---------------------------------------------------------------------- */
#if CF_TARGET_RVV
#define FMA_LOOP(INSN)                                                                                       \
  __asm__ volatile(".option push\n\t.option arch, +zvfh\n"                                                  \
                   "1:\n\t"                                                                                  \
                   "vsetvli t0, %[n], e16, m1, ta, ma\n\t"                                                  \
                   "vle16.v v8, (%[a])\n\tvle16.v v9, (%[b])\n\tvle16.v v10, (%[c])\n\t" INSN " v10, v8, v9\n\t" \
                   "vse16.v v10, (%[r])\n\t"                                                                 \
                   "sub %[n], %[n], t0\n\tslli t0, t0, 1\n\t"                                                \
                   "add %[a], %[a], t0\n\tadd %[b], %[b], t0\n\tadd %[c], %[c], t0\n\tadd %[r], %[r], t0\n\t" \
                   "bnez %[n], 1b\n\t"                                                                       \
                   ".option pop"                                                                             \
                   : [a] "+r"(a), [b] "+r"(b), [c] "+r"(c), [r] "+r"(r), [n] "+r"(n)                         \
                   :                                                                                         \
                   : "t0", "v8", "v9", "v10", "vl", "vtype", "memory")
#else
#include "cf_fp16.h"
/* host-model twin: a, b, c are exact in FP64 and so is every sum that could reach a rounding boundary of FP16 */
#define FMA_LOOP(sp, sc)                                                                          \
  for (; n; n--, a++, b++, c++, r++) {                                                             \
    double v = (sp) * (cf_f16_to_f64(*a) * cf_f16_to_f64(*b)) + (sc) * cf_f16_to_f64(*c);          \
    *r = v != v ? 0x7E00u : cf_f64_to_f16(v);                                                      \
  }
#endif

static void fma_op(unsigned op, const uint16_t *a, const uint16_t *b, const uint16_t *c, uint16_t *r, size_t n) {
#if CF_TARGET_RVV
  switch (op) {
  case U50_FMA_MACC: FMA_LOOP("vfmacc.vv"); break;
  case U50_FMA_NMACC: FMA_LOOP("vfnmacc.vv"); break;
  case U50_FMA_MSAC: FMA_LOOP("vfmsac.vv"); break;
  default: FMA_LOOP("vfnmsac.vv"); break;
  }
#else
  switch (op) {
  case U50_FMA_MACC: FMA_LOOP(1.0, 1.0) break;
  case U50_FMA_NMACC: FMA_LOOP(-1.0, -1.0) break;
  case U50_FMA_MSAC: FMA_LOOP(1.0, -1.0) break;
  default: FMA_LOOP(-1.0, 1.0) break;
  }
#endif
}

static void test_fma(size_t n) {
  uint16_t *v[3], *r = (uint16_t *)alloc(n * U50_FMA_OPS * 2u);
  size_t i;
  unsigned k;
  for (k = 0; k < 3u; k++) {
    v[k] = (uint16_t *)alloc(n * 2u);
    for (i = 0; i < n; i++) v[k][i] = (uint16_t)stream(3u * i + k);
  }
  for (k = 0; k < U50_FMA_OPS; k++) fma_op(k, v[0], v[1], v[2], r + k * n, n);
  out("fp16_fma", U50_RB_FP16_FMA, 2u, r, n * U50_FMA_OPS * 2u, n, U50_FMA_OPS, 0, 0, 0, 0);
}

/* ---- register file and load / store streams -------------------------------------------------------- */
static void test_regs(size_t vlenb) {
  const size_t n = 4u * vlenb; /* 32 registers of vlenb bytes */
  uint64_t *s = (uint64_t *)alloc(n * 8u), *r = (uint64_t *)alloc(n * 8u);
  size_t i;
  for (i = 0; i < n; i++) {
    s[i] = stream(i);
    r[i] = ~s[i];
  }
#if CF_TARGET_RVV
  {
    const uint64_t *p = s;
    uint64_t *q = r;
    __asm__ volatile("vl8re64.v v0, (%[p])\n\tadd %[p], %[p], %[g]\n\t"
                     "vl8re64.v v8, (%[p])\n\tadd %[p], %[p], %[g]\n\t"
                     "vl8re64.v v16, (%[p])\n\tadd %[p], %[p], %[g]\n\t"
                     "vl8re64.v v24, (%[p])\n\t"
                     "vs8r.v v0, (%[q])\n\tadd %[q], %[q], %[g]\n\t"
                     "vs8r.v v8, (%[q])\n\tadd %[q], %[q], %[g]\n\t"
                     "vs8r.v v16, (%[q])\n\tadd %[q], %[q], %[g]\n\t"
                     "vs8r.v v24, (%[q])\n\t"
                     : [p] "+r"(p), [q] "+r"(q)
                     : [g] "r"(8u * vlenb)
                     : "v0", "v1", "v2", "v3", "v4", "v5", "v6", "v7", "v8", "v9", "v10", "v11", "v12", "v13", "v14",
                       "v15", "v16", "v17", "v18", "v19", "v20", "v21", "v22", "v23", "v24", "v25", "v26", "v27", "v28",
                       "v29", "v30", "v31", "memory");
  }
#else
  __builtin_memcpy(r, s, n * 8u);
#endif
  out("vector_registers", U50_RB_COPY_U64, 8u, r, n * 8u, n, 0, 0, 0, 0, 0);
}

static void test_lsu(size_t n) {
  /* more bytes than the L1 and the store queues hold, back to back at LMUL 8 */
  uint64_t *s = (uint64_t *)alloc(n * 8u), *r = (uint64_t *)alloc(n * 8u);
  size_t i;
  for (i = 0; i < n; i++) {
    s[i] = stream(n + i);
    r[i] = ~s[i];
  }
#if CF_TARGET_RVV
  {
    const uint64_t *p = s;
    uint64_t *q = r;
    size_t left = n;
    __asm__ volatile("1:\n\t"
                     "vsetvli t0, %[n], e64, m8, ta, ma\n\t"
                     "vle64.v v8, (%[p])\n\tvse64.v v8, (%[q])\n\t"
                     "sub %[n], %[n], t0\n\tslli t0, t0, 3\n\t"
                     "add %[p], %[p], t0\n\tadd %[q], %[q], t0\n\t"
                     "bnez %[n], 1b"
                     : [p] "+r"(p), [q] "+r"(q), [n] "+r"(left)
                     :
                     : "t0", "v8", "v9", "v10", "v11", "v12", "v13", "v14", "v15", "vl", "vtype", "memory");
  }
#else
  __builtin_memcpy(r, s, n * 8u);
#endif
  out("load_store_stream", U50_RB_COPY_U64, 8u, r, n * 8u, n, n, 0, 0, 0, 0);
}

/* ---- LMUL, masks, tails, strides and indices --------------------------------------------------------- */
typedef struct {
  uint32_t *x, *y, *xy, *idx, *r;
  size_t n;
} vec_t;

#if CF_TARGET_RVV
#define VEC_ADD(LMUL)                                                                                   \
  __asm__ volatile("1:\n\t"                                                                             \
                   "vsetvli t0, %[n], e32, " LMUL ", ta, ma\n\t"                                       \
                   "vle32.v v8, (%[x])\n\tvle32.v v16, (%[y])\n\tvadd.vv v24, v8, v16\n\t"              \
                   "vse32.v v24, (%[r])\n\t"                                                            \
                   "sub %[n], %[n], t0\n\tslli t0, t0, 2\n\t"                                           \
                   "add %[x], %[x], t0\n\tadd %[y], %[y], t0\n\tadd %[r], %[r], t0\n\t"                 \
                   "bnez %[n], 1b"                                                                      \
                   : [x] "+r"(x), [y] "+r"(y), [r] "+r"(r), [n] "+r"(n)                                 \
                   :                                                                                    \
                   : "t0", "v8", "v9", "v10", "v11", "v12", "v13", "v14", "v15", "v16", "v17", "v18", "v19", "v20", \
                     "v21", "v22", "v23", "v24", "v25", "v26", "v27", "v28", "v29", "v30", "v31", "vl", "vtype", "memory")
/* one strip after another at LMUL 1; BODY sees x in v8, y in v9, p (the old r) in v10 and vl = the strip */
#define VEC_STRIPS(BODY)                                                                                \
  while (n) {                                                                                           \
    size_t vl;                                                                                          \
    __asm__ volatile("vsetvli %[vl], %[n], e32, m1, ta, ma\n\t"                                        \
                     "vle32.v v8, (%[x])\n\tvle32.v v9, (%[y])\n\tvle32.v v10, (%[r])\n\t" BODY         \
                     : [vl] "=&r"(vl)                                                                   \
                     : [n] "r"(n), [x] "r"(x), [y] "r"(y), [r] "r"(r), [half] "r"(half)                 \
                     : "t0", "v0", "v8", "v9", "v10", "vl", "vtype", "memory");                         \
    n -= vl, x += vl, y += vl, r += vl;                                                                 \
  }
#endif

static void vec_case(const vec_t *v, unsigned op, size_t vlenb) {
  const uint32_t *x = v->x, *y = v->y;
  const size_t half = vlenb / 8u + 1u; /* m / 2 + 1 of m = vlenb / 4 elements */
  uint32_t *r = v->r + op * v->n;
  size_t n = v->n, i;
  for (i = 0; i < n; i++) r[i] = ~x[i];
#if CF_TARGET_RVV
  switch (op) {
  case U50_VEC_ADD_M1: VEC_ADD("m1"); break;
  case U50_VEC_ADD_M2: VEC_ADD("m2"); break;
  case U50_VEC_ADD_M4: VEC_ADD("m4"); break;
  case U50_VEC_ADD_M8: VEC_ADD("m8"); break;
  case U50_VEC_MASKED:
    VEC_STRIPS("vsetvli zero, zero, e32, m1, ta, mu\n\t"
               "vmsltu.vv v0, v8, v9\n\tvadd.vv v10, v8, v9, v0.t\n\tvse32.v v10, (%[r])")
    break;
  case U50_VEC_TAIL: /* the strip is loaded whole, only its first min(half, vl) elements are computed */
    VEC_STRIPS("mv t0, %[half]\n\tbleu t0, %[vl], 1f\n\tmv t0, %[vl]\n1:\n\t"
               "vsetvli zero, t0, e32, m1, tu, ma\n\tvadd.vv v10, v8, v9\n\t"
               "vsetvli zero, %[vl], e32, m1, ta, ma\n\tvse32.v v10, (%[r])")
    break;
  case U50_VEC_STRIDED: {
    const uint32_t *p = v->xy + 1;
    while (n) {
      size_t vl;
      __asm__ volatile("vsetvli %[vl], %[n], e32, m1, ta, ma\n\tvlse32.v v8, (%[p]), %[s]\n\tvse32.v v8, (%[r])"
                       : [vl] "=&r"(vl)
                       : [n] "r"(n), [p] "r"(p), [s] "r"((size_t)8), [r] "r"(r)
                       : "v8", "vl", "vtype", "memory");
      n -= vl, p += 2u * vl, r += vl;
    }
    break;
  }
  case U50_VEC_INDEXED: {
    const uint32_t *ix = v->idx;
    while (n) {
      size_t vl;
      __asm__ volatile("vsetvli %[vl], %[n], e32, m1, ta, ma\n\tvle32.v v8, (%[ix])\n\t"
                       "vluxei32.v v9, (%[x]), v8\n\tvse32.v v9, (%[r])"
                       : [vl] "=&r"(vl)
                       : [n] "r"(n), [ix] "r"(ix), [x] "r"(x), [r] "r"(r)
                       : "v8", "v9", "vl", "vtype", "memory");
      n -= vl, ix += vl, r += vl;
    }
    break;
  }
  case U50_VEC_SCATTER: {
    const uint32_t *ix = v->idx;
    while (n) {
      size_t vl;
      __asm__ volatile("vsetvli %[vl], %[n], e32, m1, ta, ma\n\tvle32.v v8, (%[ix])\n\tvle32.v v9, (%[y])\n\t"
                       "vsuxei32.v v9, (%[r]), v8"
                       : [vl] "=&r"(vl)
                       : [n] "r"(n), [ix] "r"(ix), [y] "r"(y), [r] "r"(r)
                       : "v8", "v9", "vl", "vtype", "memory");
      n -= vl, ix += vl, y += vl;
    }
    break;
  }
  default: VEC_STRIPS("vmsltu.vv v0, v8, v9\n\tvse32.v v8, (%[r]), v0.t") break;
  }
#else
  for (i = 0; i < n; i++) {
    const uint32_t p = r[i], sum = x[i] + y[i];
    switch (op) {
    case U50_VEC_MASKED: r[i] = x[i] < y[i] ? sum : p; break;
    case U50_VEC_TAIL: r[i] = i % (vlenb / 4u) < half ? sum : p; break;
    case U50_VEC_STRIDED: r[i] = v->xy[2u * i + 1u]; break;
    case U50_VEC_INDEXED: r[i] = x[v->idx[i] / 4u]; break;
    case U50_VEC_SCATTER: r[v->idx[i] / 4u] = y[i]; break;
    case U50_VEC_MSTORE: r[i] = x[i] < y[i] ? x[i] : p; break;
    default: r[i] = sum; break;
    }
  }
#endif
}

static void test_vec(size_t n, size_t vlenb) {
  vec_t v;
  size_t i;
  unsigned op;
  v.n = n;
  v.x = (uint32_t *)alloc(n * 4u);
  v.y = (uint32_t *)alloc(n * 4u);
  v.xy = (uint32_t *)alloc(n * 8u);
  v.idx = (uint32_t *)alloc(n * 4u);
  v.r = (uint32_t *)alloc(n * 4u * U50_VEC_CASES);
  for (i = 0; i < n; i++) {
    const uint64_t s = stream(i);
    v.x[i] = v.xy[2u * i] = (uint32_t)s;
    v.y[i] = v.xy[2u * i + 1u] = (uint32_t)(s >> 32);
    v.idx[i] = (uint32_t)((n - 1u - i) * 4u);
  }
  for (op = 0; op < U50_VEC_CASES; op++) vec_case(&v, op, vlenb);
  out("vector_ops", U50_RB_VEC_U32, 4u, v.r, n * 4u * U50_VEC_CASES, n, U50_VEC_CASES, 0, 0, 0, 0);
}

/* ---- stores that start inside a register group -------------------------------------------------------
 * Restarts at a register that does not start a 64-byte store beat (possible at VLEN 128 and 256 only) have their own
 * section, test_beat: a vector unit without the fix waits for ever there and would take these results with it. */
#if CF_TARGET_RVV
#define VSTART_STORE(EEW, MASK)                                                                           \
  __asm__ volatile("vsetvli zero, %[m], e8, m1, ta, ma\n\tvle8.v v0, (%[p])\n\t"                         \
                   "vsetvli zero, %[vl], e" #EEW ", m8, ta, ma\n\tvle" #EEW ".v v8, (%[p])\n\t"          \
                   "csrw vstart, %[s]\n\tvse" #EEW ".v v8, (%[q])" MASK                                  \
                   :                                                                                      \
                   : [vl] "r"(g / (EEW / 8u)), [m] "r"(vlenb), [p] "r"(s + o), [q] "r"(r + o),            \
                     [s] "r"(b / (EEW / 8u) + U50_VSTART_ELEM)                                            \
                   : "v0", "v8", "v9", "v10", "v11", "v12", "v13", "v14", "v15", "vl", "vtype", "memory")
#define VSTART_CASE(EEW)                                                                                  \
  if (k % U50_VSTART_GROUPS < 2u) VSTART_STORE(EEW, "");                                                  \
  else VSTART_STORE(EEW, ", v0.t")
#else
#define VSTART_CASE(EEW)                                                                                  \
  for (i = b / (EEW / 8u) + U50_VSTART_ELEM; i < g / (EEW / 8u); i++)                                     \
    if (k % U50_VSTART_GROUPS < 2u || (s[o + i / 8u] >> (i % 8u) & 1u))                                   \
      __builtin_memcpy(r + o + i * (EEW / 8u), s + o + i * (EEW / 8u), EEW / 8u)
#endif

static void test_vstart(size_t vlenb) {
  const size_t g = 8u * vlenb, n = U50_VSTART_GROUPS * g;
  uint8_t *s = (uint8_t *)alloc(n), *all = (uint8_t *)alloc(4u * n);
  size_t i, k;
  unsigned e;
  for (i = 0; i < n; i += 8u) *(uint64_t *)(void *)(s + i) = stream(i / 8u);
  for (e = 0; e < 4u; e++) {
    uint8_t *r = all + e * n;
    for (i = 0; i < n; i++) r[i] = (uint8_t)~s[i];
    for (k = 0; k < U50_VSTART_GROUPS; k++) {
      const size_t o = k * g, b = U50_VSTART_BYTE(k, vlenb);
      switch (e) {
      case 0: VSTART_CASE(8); break;
      case 1: VSTART_CASE(16); break;
      case 2: VSTART_CASE(32); break;
      default: VSTART_CASE(64); break;
      }
    }
  }
  out("vstart_store", U50_RB_VSTART, 1u, all, 4u * n, n, 0, 0, 0, 0, 0);
}

/* ---- stores that start inside a 64-byte beat (U50-V09b) ------------------------------------------------
 * The cases are defined at VSTART_BEAT in u50_result_fmt.h.  Before Ocelot feb6947c the vector unit dropped the leading
 * registers of the first beat and then waited for ever for the last one: this section ends in the host's timeout there. */
#if CF_TARGET_RVV
#define BEAT_ASM(STORE)                                                                                    \
  __asm__ volatile("vsetvli zero, %[m], e8, m1, ta, ma\n\tvle8.v v0, (%[p])\n\t"                         \
                   "vsetvli zero, %[g], e8, m8, ta, ma\n\tvle8.v v8, (%[p])\n\tvle8.v v16, (%[x])\n\t"  \
                   "vsetvl zero, %[vl], %[vt]\n\tcsrw vstart, %[k]\n\t" STORE                            \
                   :                                                                                       \
                   : [m] "r"(vlenb), [g] "r"(g), [p] "r"(s), [x] "r"(idx), [vl] "r"(vl), [k] "r"(start),   \
                     [vt] "r"((size_t)(0xC0u | e << 3 | lm)), [q] "r"(r), [st] "r"((size_t)1 << e)         \
                   : "v0", "v8", "v9", "v10", "v11", "v12", "v13", "v14", "v15", "v16", "v17", "v18", "v19", \
                     "v20", "v21", "v22", "v23", "vl", "vtype", "memory")
#define BEAT_MASK(STORE)                  \
  if (masked) BEAT_ASM(STORE ", v0.t");   \
  else BEAT_ASM(STORE)
#define BEAT_EEW(INSN, ARGS)                              \
  switch (e) {                                            \
  case 0: BEAT_MASK(INSN "8.v v8, (%[q])" ARGS); break;   \
  case 1: BEAT_MASK(INSN "16.v v8, (%[q])" ARGS); break;  \
  case 2: BEAT_MASK(INSN "32.v v8, (%[q])" ARGS); break;  \
  default: BEAT_MASK(INSN "64.v v8, (%[q])" ARGS); break; \
  }
#endif

/* one store: elements of 2^e bytes, LMUL 2^lm, from element start to vl - 1, from s to r; the indices are as wide as the
 * data, because the vector unit has an erratum with narrower ones (HW-SAFE-01) */
static void beat_store(unsigned op, unsigned e, unsigned lm, size_t start, size_t vl, int masked, const uint8_t *s,
                       uint8_t *r, const uint8_t *idx, size_t vlenb) {
#if CF_TARGET_RVV
  const size_t g = 8u * vlenb;
  switch (op) {
  case U50_BEAT_UNIT: BEAT_EEW("vse", ""); break;
  case U50_BEAT_STRIDED: BEAT_EEW("vsse", ", %[st]"); break;
  default: BEAT_EEW("vsuxei", ", v16"); break;
  }
#else
  size_t i;
  (void)op, (void)lm, (void)idx, (void)vlenb;
  for (i = start; i < vl; i++)
    if (!masked || (s[i / 8u] >> (i % 8u) & 1u)) __builtin_memcpy(r + (i << e), s + (i << e), (size_t)1 << e);
#endif
}

static void test_beat(size_t vlenb) {
  const size_t g = 8u * vlenb, n = U50_BEAT_CASES * g;
  uint8_t *s = (uint8_t *)alloc(n), *r = (uint8_t *)alloc(n), *idx = (uint8_t *)alloc(g);
  size_t i, c = 0;
  unsigned op, e, lm, q, v;
  for (i = 0; i < n; i += 8u) *(uint64_t *)(void *)(s + i) = stream(i / 8u);
  for (i = 0; i < n; i++) r[i] = (uint8_t)~s[i];
  for (op = 0; op < U50_BEAT_OPS; op++)
    for (e = 0; e < 4u; e++) {
      const size_t m = vlenb >> e;
      for (i = 0; i < g; i++) idx[i] = i & (((size_t)1 << e) - 1u) ? 0u : (uint8_t)i; /* element k: offset k * 2^e < 256 */
      for (lm = op == U50_BEAT_UNIT ? 1u : 3u; lm <= 3u; lm++)
        for (q = 1; q < 1u << lm; q++)
          for (v = 0; v < 4u; v++) {
            const size_t later = v & 1u;
            if (op != U50_BEAT_UNIT && v != q % 4u) continue;
            beat_store(op, e, lm, q * m + later, (m << lm) - later * (m / 4u), (v & 2u) != 0u, s + c * g, r + c * g, idx, vlenb);
            c++;
          }
    }
  out("vstart_in_beat", U50_RB_VSTART_BEAT, 1u, r, n, c, g, 0, 0, 0, 0);
}

/* ---- attention followed by a dense layer --------------------------------------------------------------- */
static int test_layer(void) {
  enum { T = 64, H = 2, D = 32, N = 48 };
  const size_t n = (size_t)T * H * D;
  uint16_t *q = (uint16_t *)alloc(n * 2u * 3u), *o = (uint16_t *)alloc(n * 2u), *a = (uint16_t *)alloc(n * 2u);
  uint16_t *w = (uint16_t *)alloc((size_t)H * D * N * 2u), *c = (uint16_t *)alloc((size_t)T * N * 2u);
  const unsigned mode = CF_VARIANT_CF ? CF_ALGO_RVV_CF : CF_ALGO_RVV_BL;
  cf_attn_args_t at;
  cf_gemm_args_t ga;
  size_t h, t, k;
  int rc;
  cf_gen_fill_f16(q, 3u * H * T, D, D, CF_SEED, 0, 0, 0, D, CF_INPUT_RANGE_ATTENTION_LO, CF_INPUT_RANGE_ATTENTION_HI);
  cf_gen_fill_f16(w, (size_t)H * D, N, N, CF_SEED, 0, 0, 0, N, CF_INPUT_RANGE_GEMM_LO, CF_INPUT_RANGE_GEMM_HI);
  __builtin_memset(o, 0xFF, n * 2u);
  __builtin_memset(c, 0xFF, (size_t)T * N * 2u);
  __builtin_memset(&at, 0, sizeof(at));
  at.Q = q;
  at.K = q + n;
  at.V = q + 2u * n;
  at.O = o;
  at.T = T;
  at.H = H;
  at.d = D;
  at.mode = mode;
  at.fused = 1u;
  rc = cf_attn_run(&at, 0);
  if (rc == CF_OK) {
    for (h = 0; h < H; h++)
      for (t = 0; t < T; t++)
        for (k = 0; k < D; k++) a[t * H * D + h * D + k] = o[(h * T + t) * D + k];
    __builtin_memset(&ga, 0, sizeof(ga));
    ga.A = a;
    ga.B = w;
    ga.C = c;
    ga.M = T;
    ga.N = N;
    ga.K = (size_t)H * D;
    ga.lda = ga.K;
    ga.ldb = N;
    ga.ldc = N;
    ga.mode = mode;
    rc = cf_gemm_run(&ga, 0);
  }
  if (rc != CF_OK) {
    cf_printf("CFRES {\"kind\":\"error\",\"what\":\"layer\",\"rc\":\"%s\"}\n", cf_strerror(rc));
    return 0;
  }
  out("layer_attention", U50_RB_ATTENTION_FP16, 2u, o, n * 2u, T, H, D, CF_ATTN_BR_DEFAULT, 0, 0);
  out("layer_dense", U50_RB_LAYER_FP16, 2u, c, (size_t)T * N * 2u, T, H * D, N, g_sections - 1u, 0, 0);
  return 1;
}

static void end_badly(uint64_t how) {
  cf_printf("CFRES {\"kind\":\"accept_fault\",\"fault\":%lu}\n", (unsigned long)how);
#if CF_TARGET_RVV
  switch (how) {
  case FAULT_ILLEGAL: __asm__ volatile(".word 0"); break;
  case FAULT_ACCESS: (void)*(volatile uint64_t *)(uintptr_t)(CF_MM_DRAM_BASE + CF_PLATFORM_DRAM_SIZE); break;
  case FAULT_PRIV: {
    uint64_t v;
    __asm__ volatile("csrr %0, mstatus" : "=r"(v));
    break;
  }
  case FAULT_HANG:
    for (;;) __asm__ volatile("" ::: "memory");
  default: break;
  }
#endif
  cf_exit(7); /* also when a fault above did not trap */
}

int main(void) {
  const uint64_t tests = cf_app_param("CF_ACCEPT_TESTS", T_ALL);
  const size_t n = CF_MAX((size_t)cf_app_param("CF_ACCEPT_N", 1021u), (size_t)8);
  const size_t copy_n = CF_MAX((size_t)cf_app_param("CF_ACCEPT_COPY_N", 16384u), (size_t)8);
  const size_t vlenb = cf_read_vlenb();
  const uint64_t fault = cf_app_param("CF_ACCEPT_FAULT", FAULT_NONE);
  int ok = 1;
  cf_app_banner("u50_accept");
  cf_app_export_begin();
  if (tests & T_SCALAR) test_scalar(n);
  if (tests & T_FMA) test_fma(n);
  if (tests & T_REGS) test_regs(vlenb);
  if (tests & T_VEC) test_vec(n, vlenb);
  if (tests & T_LSU) test_lsu(copy_n);
  if (tests & T_VSTART) test_vstart(vlenb);
  if (tests & T_LAYER) ok = test_layer();
  if (tests & T_BEAT) test_beat(vlenb);
  if (fault) end_badly(fault);
  if (ok) cf_app_export_end();
  cf_printf("CFRES {\"kind\":\"summary\",\"prog\":\"u50_accept\",\"sections\":%u,\"computed\":%d}\n", g_sections, ok);
  cf_printf("%s\n", ok ? "PASS" : "FAIL");
  return ok ? 0 : 1;
}
