/*
 * gemm_bench.c - W1-W7 + edge-shape FP16 GEMM benchmark and numerical check (SW-T03, SW-T07,
 * SW-T08, CD-T03, CC-T07).
 *
 * For every case: deterministic seeded inputs (GEMM range from the registry), RVV_BL (and RVV_CF in
 * CF builds, the same binary) with ROI cycles reported separately from pack/stage cycles and from
 * the verification, then
 *  - every RVV output checked against the independent FP64 oracle (SW-009 fp32_widening_or_small_k:
 *    FP32 accumulation of exact FP16 products);
 *  - RVV_BL vs RVV_CF bit-exact (identical operation order, exact_bitwise);
 *  - C padding / unsampled blocks still hold the sentinel (no pad-data bleed, no stray writes).
 * Parameters (cf_app.h): CF_GEMM_FULL (0: one Mc x Nc block per mode with full K, keeping the true
 * M/N/K; 1: whole matrices), CF_GEMM_CASES (bitmask, default all), CF_CHECK_MAX (elements checked
 * against the oracle per case, deterministic sample beyond it), CF_SPM_WAYS, CF_INJECT_ERROR
 * (SW-T08: corrupt one checked output element; the run must then FAIL).
 */
#include "cf_app.h"
#include "cf_fp16.h"
#include "cf_kernels.h"
#include "cf_registry_gen.h"
#include "cf_workloads.h"
#include "perf_counters.h"

#ifndef CF_GEMM_FULL
#define CF_GEMM_FULL 0
#endif
#ifndef CF_CHECK_MAX
#define CF_CHECK_MAX 64
#endif
#ifndef CF_INJECT_ERROR
#define CF_INJECT_ERROR 0
#endif
#ifndef CF_SPM_WAYS
#define CF_SPM_WAYS 2
#endif

#define SENTINEL 0x7C01u /* signalling-NaN pattern: never produced by the kernels */

typedef struct {
  const char *id;
  size_t M, K, N, lda_pad, ldb_pad, ldc_pad, misalign;
  int edge;
} gcase_t;

#define W_ROW(id, op, M, K, N) {#id, M, K, N, 0, 0, 0, 0, 0},
static const gcase_t g_cases[] = {
    CF_GEMM_WORKLOADS(W_ROW)
    {"E-M1", 1, 64, 37, 0, 0, 0, 0, 1},
    {"E-N1", 33, 70, 1, 0, 0, 0, 0, 1},
    {"E-K1", 17, 1, 45, 0, 0, 0, 0, 1},
    {"E-1x1x1", 1, 1, 1, 0, 0, 0, 0, 1},
    {"E-odd", 37, 129, 91, 0, 0, 0, 0, 1},
    {"E-ntail", 19, 40, 131, 0, 0, 0, 0, 1},
    {"E-ktail", 21, 515, 40, 0, 0, 0, 0, 1},
    {"E-stride", 20, 50, 30, 7, 5, 3, 0, 1},
    {"E-misalign", 13, 77, 51, 1, 3, 1, 1, 1},
};
#define NCASES (sizeof(g_cases) / sizeof(g_cases[0]))

typedef struct {
  size_t r0, r1, c0, c1;
} region_t;

static region_t mode_region(const gcase_t *c, const cf_gemm_tiles_t *t, int full) {
  region_t r = {0, c->M, 0, c->N};
  if (!full) {
    r.r1 = CF_MIN(c->M, t->mc);
    r.c1 = CF_MIN(c->N, t->nc);
  }
  return r;
}

static void fill_sentinel(uint16_t *C, size_t n) {
  size_t i;
  for (i = 0; i < n; i++) C[i] = SENTINEL;
}

/* untouched outside the computed region (incl. ldc padding) */
static uint64_t stray_writes(const uint16_t *C, const gcase_t *c, size_t ldc, const region_t *r) {
  uint64_t bad = 0;
  size_t i, j;
  for (i = 0; i < c->M; i++)
    for (j = 0; j < ldc; j++) {
      int inside = i >= r->r0 && i < r->r1 && j >= r->c0 && j < r->c1;
      if (!inside && C[i * ldc + j] != SENTINEL) bad++;
      if (inside && C[i * ldc + j] == SENTINEL) bad++;
    }
  return bad;
}

/* deterministic check positions inside region: all when small, else corners + hashed sample */
static size_t check_positions(const region_t *r, size_t max, size_t idx, size_t *i, size_t *j) {
  size_t rows = r->r1 - r->r0, cols = r->c1 - r->c0, n = rows * cols;
  if (n <= max) {
    *i = r->r0 + idx / cols;
    *j = r->c0 + idx % cols;
    return n;
  }
  switch (idx) {
  case 0: *i = r->r0; *j = r->c0; break;
  case 1: *i = r->r1 - 1u; *j = r->c1 - 1u; break;
  case 2: *i = r->r0; *j = r->c1 - 1u; break;
  case 3: *i = r->r1 - 1u; *j = r->c0; break;
  default: {
    uint64_t h = cf_mix64(0xC4EC4ull + idx);
    *i = r->r0 + (size_t)(h % rows);
    *j = r->c0 + (size_t)((h >> 32) % cols);
  }
  }
  return max;
}

static void print_result(const gcase_t *c, size_t lda, size_t ldb, size_t ldc, const char *mode, const cf_gemm_stats_t *s,
                         const region_t *r, const cf_check_t *ck, uint64_t stray, const char *in_sha, const char *out_sha,
                         int rc, int pass) {
  cf_printf("CFRES {\"kind\":\"gemm\",\"id\":\"%s\",\"M\":%lu,\"N\":%lu,\"K\":%lu,\"lda\":%lu,\"ldb\":%lu,\"ldc\":%lu,"
            "\"misalign\":%lu,\"mode\":\"%s\",\"rc\":%d,\"vlen\":%u,\"env\":\"%s\","
            "\"tiles\":{\"mc\":%lu,\"nc\":%lu,\"kc\":%lu,\"mr\":%lu,\"nr\":%lu,\"spm_ways\":%u},"
            "\"region\":[%lu,%lu,%lu,%lu],\"roi_cycles\":%lu,\"pack_a_cycles\":%lu,\"stage_b_cycles\":%lu,"
            "\"blocks\":%lu,\"ukr_calls\":%lu,\"b_pack_rows\":%lu,\"b_stage_rows_vec\":%lu,\"b_bridge_slots\":%lu,"
            "\"fences\":%lu,\"policy\":\"%s\",\"checked\":%lu,\"abs_err\":%.6e,\"rel_err\":%.6e,\"frob\":%.6e,"
            "\"failing\":%lu,\"nan_inf\":%lu,\"stray_writes\":%lu,\"input_sha256\":\"%s\",\"output_sha256\":\"%s\","
            "\"pass\":%d}\n",
            c->id, (unsigned long)c->M, (unsigned long)c->N, (unsigned long)c->K, (unsigned long)lda, (unsigned long)ldb,
            (unsigned long)ldc, (unsigned long)c->misalign, mode, rc, cf_app_vlen_bits(), cf_app_env(),
            (unsigned long)s->tiles.mc, (unsigned long)s->tiles.nc, (unsigned long)s->tiles.kc,
            (unsigned long)s->tiles.mr, (unsigned long)s->tiles.nr, s->spm_ways_used, (unsigned long)r->r0,
            (unsigned long)r->r1, (unsigned long)r->c0, (unsigned long)r->c1, (unsigned long)s->cyc_total,
            (unsigned long)s->cyc_pack_a, (unsigned long)s->cyc_stage_b, (unsigned long)s->blocks,
            (unsigned long)s->ukr_calls, (unsigned long)s->b_pack_rows, (unsigned long)s->b_stage_rows_vec,
            (unsigned long)s->b_stage_slots_bridge, (unsigned long)s->fences, cf_tol_policy_name(ck->policy),
            (unsigned long)ck->n, ck->abs_err, ck->rel_err, ck->frob, (unsigned long)ck->failing,
            (unsigned long)ck->nan_inf, (unsigned long)stray, in_sha, out_sha, pass);
}

static int run_case(size_t ci, unsigned modes_mask) {
  const gcase_t *c = &g_cases[ci];
  const int full = c->edge || cf_app_param("CF_GEMM_FULL", CF_GEMM_FULL) != 0;
  const size_t check_max = (size_t)cf_app_param("CF_CHECK_MAX", CF_CHECK_MAX);
  const unsigned ways = (unsigned)cf_app_param("CF_SPM_WAYS", CF_SPM_WAYS);
  const size_t lda = c->K + c->lda_pad, ldb = c->N + c->ldb_pad, ldc = c->N + c->ldc_pad;
  const uint32_t denom = cf_gen_denominator(CF_INPUT_RANGE_GEMM_HI);
  const unsigned vlenb = (unsigned)cf_read_vlenb();
  static const unsigned all_modes[2] = {CF_ALGO_RVV_BL, CF_ALGO_RVV_CF};
  uint16_t *A, *B, *Cm[2] = {0, 0};
  cf_gemm_tiles_t t[2];
  region_t reg[2], gen, chk;
  cf_gemm_stats_t st[2];
  char in_sha[65], out_sha[65], tmp[65];
  cf_sha256_t sh;
  uint8_t dg[32];
  size_t mark = cf_heap_mark(), m, nm = 0;
  int ok = 1;
  unsigned mode_list[2];

  for (m = 0; m < 2; m++) {
    if (!(modes_mask & (1u << m))) continue;
    if (all_modes[m] == CF_ALGO_RVV_CF && !CF_VARIANT_CF) continue;
    mode_list[nm] = all_modes[m];
    if (cf_gemm_default_tiles(all_modes[m], vlenb, ways, c->M, c->N, c->K, &t[nm]) != CF_OK) {
      cf_printf("CFRES {\"kind\":\"error\",\"id\":\"%s\",\"what\":\"tiles\"}\n", c->id);
      return 0;
    }
    reg[nm] = mode_region(c, &t[nm], full);
    nm++;
  }
  if (!nm) return 1;
  gen = reg[0];
  chk = reg[0];
  for (m = 1; m < nm; m++) {
    gen.r1 = CF_MAX(gen.r1, reg[m].r1);
    gen.c1 = CF_MAX(gen.c1, reg[m].c1);
    chk.r1 = CF_MIN(chk.r1, reg[m].r1);
    chk.c1 = CF_MIN(chk.c1, reg[m].c1);
  }
  /* inputs: rows of A and columns of B that the computed regions read (all of K) */
  A = (uint16_t *)cf_app_alloc((c->M * lda + 64u) * 2u) + c->misalign;
  B = (uint16_t *)cf_app_alloc((c->K * ldb + 64u) * 2u) + c->misalign;
  cf_gen_fill_f16(A, gen.r1, c->K, lda, CF_SEED, CF_TENSOR_A, 0, 0, c->K, denom);
  cf_gen_fill_f16(B, c->K, gen.c1, ldb, CF_SEED, CF_TENSOR_B, 0, 0, c->N, denom);
  cf_sha256_init(&sh);
  cf_sha256_hex_2d_u16(A, gen.r1, c->K, lda, tmp);
  cf_sha256_update(&sh, tmp, 64);
  cf_sha256_hex_2d_u16(B, c->K, gen.c1, ldb, tmp);
  cf_sha256_update(&sh, tmp, 64);
  cf_sha256_final(&sh, dg);
  cf_hex32(dg, in_sha);

  for (m = 0; m < nm; m++) {
    cf_gemm_args_t ga;
    cf_check_t ck;
    uint64_t stray;
    size_t k, n, i, j;
    int rc, pass;
    Cm[m] = (uint16_t *)cf_app_alloc((c->M * ldc + 64u) * 2u) + c->misalign;
    fill_sentinel(Cm[m], c->M * ldc);
    __builtin_memset(&ga, 0, sizeof(ga));
    ga.A = A;
    ga.B = B;
    ga.C = Cm[m];
    ga.M = c->M;
    ga.N = c->N;
    ga.K = c->K;
    ga.lda = lda;
    ga.ldb = ldb;
    ga.ldc = ldc;
    ga.mode = mode_list[m];
    ga.tiles = &t[m];
    ga.spm_ways = ways;
    if (!full) {
      ga.ic_count = 1;
      ga.jc_count = 1;
    }
    rc = cf_gemm_run(&ga, &st[m]); /* ROI: cycles measured inside, verification below */
    if (rc == CF_OK && cf_app_param("CF_INJECT_ERROR", CF_INJECT_ERROR) && m == nm - 1u)
      Cm[m][chk.r0 * ldc + chk.c0] ^= 0x0400u; /* SW-T08: corrupt one checked element */
    cf_check_init(&ck, CF_TOL_FP32_WIDENING, c->K);
    if (rc == CF_OK) {
      n = check_positions(&chk, check_max, 0, &i, &j);
      for (k = 0; k < n; k++) {
        check_positions(&chk, check_max, k, &i, &j);
        cf_check_add(&ck, Cm[m][i * ldc + j], cf_gemm_ref_elem(A, B, lda, ldb, c->K, i, j));
      }
    }
    cf_check_finish(&ck);
    stray = rc == CF_OK ? stray_writes(Cm[m], c, ldc, &reg[m]) : 0u;
    cf_sha256_hex_2d_u16(Cm[m] + chk.r0 * ldc + chk.c0, chk.r1 - chk.r0, chk.c1 - chk.c0, ldc, out_sha);
    pass = rc == CF_OK && ck.pass && stray == 0;
    print_result(c, lda, ldb, ldc, cf_mode_name(mode_list[m]), &st[m], &reg[m], &ck, stray, in_sha, out_sha, rc, pass);
    {
      char nm_buf[64];
      cf_snprintf(nm_buf, sizeof(nm_buf), "gemm_%s_%s_C", c->id, cf_mode_name(mode_list[m]));
      if (full) cf_app_dump(nm_buf, Cm[m], c->M * ldc * 2u);
    }
    ok &= pass;
  }
  if (nm == 2) { /* RVV_BL vs RVV_CF: identical operation order -> exact_bitwise */
    cf_check_t ex;
    size_t i, j;
    cf_check_init(&ex, CF_TOL_EXACT_BITWISE, c->K);
    for (i = chk.r0; i < chk.r1; i++)
      for (j = chk.c0; j < chk.c1; j++) cf_check_add_exact(&ex, Cm[1][i * ldc + j], Cm[0][i * ldc + j]);
    cf_check_finish(&ex);
    cf_printf("CFRES {\"kind\":\"gemm_blcf\",\"id\":\"%s\",\"policy\":\"%s\",\"compared\":%lu,\"mismatches\":%lu,"
              "\"pass\":%d}\n",
              c->id, cf_tol_policy_name(ex.policy), (unsigned long)ex.n, (unsigned long)ex.failing, ex.pass);
    ok &= ex.pass;
  }
  if (c->edge) { /* SCALAR_ORACLE mode: FP64 reference rounded once to FP16 */
    cf_gemm_args_t ga;
    cf_gemm_stats_t so;
    uint16_t *Co = (uint16_t *)cf_app_alloc((c->M * ldc + 64u) * 2u);
    size_t i, j;
    uint64_t bad = 0;
    int rc;
    __builtin_memset(&ga, 0, sizeof(ga));
    ga.A = A;
    ga.B = B;
    ga.C = Co;
    ga.M = c->M;
    ga.N = c->N;
    ga.K = c->K;
    ga.lda = lda;
    ga.ldb = ldb;
    ga.ldc = ldc;
    ga.mode = CF_ALGO_SCALAR_ORACLE;
    rc = cf_gemm_run(&ga, &so);
    for (i = 0; i < c->M && rc == CF_OK; i++)
      for (j = 0; j < c->N; j++)
        if (Co[i * ldc + j] != cf_f64_to_f16(cf_gemm_ref_elem(A, B, lda, ldb, c->K, i, j))) bad++;
    cf_printf("CFRES {\"kind\":\"gemm_oracle\",\"id\":\"%s\",\"mode\":\"SCALAR_ORACLE\",\"rc\":%d,\"mismatches\":%lu,"
              "\"pass\":%d}\n",
              c->id, rc, (unsigned long)bad, rc == CF_OK && bad == 0);
    ok &= rc == CF_OK && bad == 0;
  }
  cf_heap_release(mark);
  return ok;
}

int main(void) {
  uint64_t mask = cf_app_param("CF_GEMM_CASES", ~0ull);
  unsigned modes = (unsigned)cf_app_param("CF_GEMM_MODES", 3u);
  size_t i;
  int ok = 1, n = 0;
  cf_app_banner("gemm_bench");
  for (i = 0; i < NCASES; i++) {
    if (!(mask & (1ull << i))) continue;
    ok &= run_case(i, modes);
    n++;
  }
  cf_printf("CFRES {\"kind\":\"summary\",\"prog\":\"gemm_bench\",\"cases\":%d,\"pass\":%d}\n", n, ok);
  cf_printf("%s\n", ok ? "PASS" : "FAIL");
  return ok ? 0 : 1;
}
