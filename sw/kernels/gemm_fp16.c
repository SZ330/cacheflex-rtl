/*
 * gemm_fp16.c - FP16 GEMM C[M,N] = A[M,K] x B[K,N] (row-major, BLIS convention, SW-005..008,
 * CC-012..015, CD-012).
 *
 * Loop nest (BLIS): jc (Nc block) -> pc (Kc block: stage B) -> ic (Mc block: pack A) -> jr (nr
 * panel) -> ir (mr panel) -> output-stationary 8 x nr microkernel (cf_vec.c).  Partial sums across
 * Kc blocks are carried in FP32 (M x Nc workspace) and narrowed to FP16 once, so the result equals
 * the sequential FP32 sum over k = 0..K-1 for every tiling: BL and CF tilings are tuned
 * independently yet produce bit-identical C (registry exact_bitwise for identical operation order).
 *
 *  RVV_BL: the B block is packed into a regular-memory buffer (nr-wide rows, vlenb apart) and read
 *          with vle16 (L1/L2 cached).
 *  RVV_CF: the B block lives in this thread's SPM window: full, 64 B-aligned nr-wide row segments
 *          (vlenb >= 64) are bridged straight from B with spm_cp; other panels (tails, VLEN < 512,
 *          misaligned/odd ldb) are staged with vle16 + spm_st (zero-padded, so no pad-data bleed
 *          across slots); a fence orders the staging before the microkernels' spm_ld.
 *
 * Tiles are VLEN-aware (nr = vlenb / 2 FP16 lanes, mr = 8) and validated against the RVV register
 * file and the SPM window (CD-001..011); workloads are never clamped (CD-012).
 */
#include "cf_fp16.h"
#include "cf_kernels.h"
#include "cf_util.h"
#include "perf_counters.h"

#define GEMM_KC_DEFAULT 256u
#define GEMM_MC_BL 64u
#define GEMM_MC_CF 128u
#define GEMM_BL_B_BUDGET (CF_SPM_L2_BYTES / 2u) /* BL: B block sized to half of the private L2 */

static size_t round_up(size_t x, size_t a) { return (x + a - 1u) / a * a; }

int cf_gemm_block_selected(size_t b, size_t first, size_t count, size_t step) {
  if (count == 0) return 1;
  if (step == 0) step = 1;
  return b >= first && (b - first) % step == 0 && (b - first) / step < count;
}

int cf_gemm_default_tiles(unsigned mode, unsigned vlenb, unsigned spm_ways, size_t M, size_t N, size_t K,
                          cf_gemm_tiles_t *t) {
  size_t budget, nr = vlenb / 2u;
  if (!t || vlenb < 16u || vlenb > 256u || (vlenb & (vlenb - 1u))) return CF_ERR_INVAL;
  mode &= CF_ALGO_MODE_MASK;
  t->vlenb = vlenb;
  t->mr = CF_UKR_MR;
  t->nr = nr;
  t->spm_ways = 0;
  if (mode == CF_ALGO_RVV_CF) {
    t->spm_ways = spm_ways ? spm_ways : CF_GEMM_DEFAULT_SPM_WAYS;
    budget = (size_t)t->spm_ways * CF_SPM_WAY_BYTES;
  } else {
    budget = GEMM_BL_B_BUDGET;
  }
  t->kc = K < GEMM_KC_DEFAULT ? (K ? K : 1u) : GEMM_KC_DEFAULT;
  t->nc = budget / (t->kc * 2u) / nr * nr;
  if (t->nc < nr) {
    t->nc = nr;
    t->kc = budget / (nr * 2u);
  }
  if (t->nc > round_up(N ? N : 1u, nr)) t->nc = round_up(N ? N : 1u, nr);
  t->mc = mode == CF_ALGO_RVV_CF ? GEMM_MC_CF : GEMM_MC_BL;
  if (t->mc > round_up(M ? M : 1u, CF_UKR_MR)) t->mc = round_up(M ? M : 1u, CF_UKR_MR);
  return cf_gemm_check_tiles(mode, t);
}

int cf_gemm_check_tiles(unsigned mode, const cf_gemm_tiles_t *t) {
  mode &= CF_ALGO_MODE_MASK;
  if (!t || t->vlenb < 16u || t->vlenb > 256u || (t->vlenb & (t->vlenb - 1u))) return CF_ERR_INVAL;
  /* register file: 8 accumulators x LMUL 2 + B row + 8 broadcasts = 25 of 32 vector registers */
  if (t->mr != CF_UKR_MR || t->nr != t->vlenb / 2u) return CF_ERR_INVAL;
  if (t->kc == 0 || t->mc == 0 || t->mc % CF_UKR_MR || t->nc == 0 || t->nc % t->nr) return CF_ERR_INVAL;
  if (mode == CF_ALGO_RVV_CF) {
    if (t->spm_ways == 0 || t->spm_ways > CF_SPM_MAX_SPM_WAYS) return CF_ERR_INVAL;
    if ((uint64_t)t->kc * t->nc * 2u > (uint64_t)t->spm_ways * CF_SPM_WAY_BYTES) return CF_ERR_INVAL;
  }
  return CF_OK;
}

typedef struct {
  uint16_t *apack, *bpack;
  float *acc;
} gemm_ws_t;

static size_t ws_layout(const cf_gemm_tiles_t *t, size_t M, size_t K, unsigned mode, char *base, gemm_ws_t *w) {
  size_t off = 0, a_bytes = t->mc * t->kc * 2u, b_bytes = mode == CF_ALGO_RVV_BL ? t->nc * t->kc * 2u : 0u,
         acc_bytes = K > t->kc ? M * t->nc * 4u : 0u;
  uintptr_t b0 = base ? CF_ALIGN_UP(base, 64u) : 0u;
  if (w) {
    w->apack = (uint16_t *)(b0 + off);
    off += round_up(a_bytes, 64u);
    w->bpack = b_bytes ? (uint16_t *)(b0 + off) : (uint16_t *)0;
    off += round_up(b_bytes, 64u);
    w->acc = acc_bytes ? (float *)(b0 + off) : (float *)0;
    off += round_up(acc_bytes, 64u);
  } else {
    off = round_up(a_bytes, 64u) + round_up(b_bytes, 64u) + round_up(acc_bytes, 64u);
  }
  return off + 64u;
}

size_t cf_gemm_workspace_bytes(const cf_gemm_tiles_t *t, size_t M, size_t N, size_t K, unsigned mode) {
  (void)N;
  if (!t) return 0;
  return ws_layout(t, M, K, mode & CF_ALGO_MODE_MASK, (char *)0, (gemm_ws_t *)0);
}

void cf_pack_a_panel(const uint16_t *A, size_t lda, size_t rows, size_t kc, uint16_t *dst) {
  size_t i, k;
  for (i = 0; i < CF_UKR_MR; i++) {
    if (i < rows) {
      const uint16_t *r = A + i * lda;
      for (k = 0; k < kc; k++) dst[k * CF_UKR_MR + i] = r[k];
    } else {
      for (k = 0; k < kc; k++) dst[k * CF_UKR_MR + i] = 0u;
    }
  }
}

double cf_gemm_ref_elem(const uint16_t *A, const uint16_t *B, size_t lda, size_t ldb, size_t K, size_t i, size_t j) {
  /* FP16 x FP16 products are exact in FP64.  The pinned generator grid (multiples of 2^-12 for
   * GEMM, 2^-11 for attention, |x| <= 0.5) puts every product on a 2^-24 grid below 2^-2, so the
   * FP64 running sum is exact for K < 2^29: an exact, order-independent reference. */
  double s = 0.0;
  size_t k;
  for (k = 0; k < K; k++) s += cf_f16_to_f64(A[i * lda + k]) * cf_f16_to_f64(B[k * ldb + j]);
  return s;
}

static int gemm_oracle(const cf_gemm_args_t *a, const cf_gemm_tiles_t *t) {
  size_t ib, jb, i, j;
  for (jb = 0; jb * t->nc < a->N; jb++) {
    size_t j0 = jb * t->nc, j1 = CF_MIN(a->N, j0 + t->nc);
    if (!cf_gemm_block_selected(jb, a->jc_first, a->jc_count, a->jc_step)) continue;
    for (ib = 0; ib * t->mc < a->M; ib++) {
      size_t i0 = ib * t->mc, i1 = CF_MIN(a->M, i0 + t->mc);
      if (!cf_gemm_block_selected(ib, a->ic_first, a->ic_count, a->ic_step)) continue;
      for (i = i0; i < i1; i++)
        for (j = j0; j < j1; j++)
          a->C[i * a->ldc + j] = cf_f64_to_f16(cf_gemm_ref_elem(a->A, a->B, a->lda, a->ldb, a->K, i, j));
    }
  }
  return CF_OK;
}

#if CF_VARIANT_CF
static int cf_acquire(const cf_gemm_args_t *a, cf_gemm_tiles_t *t, int own_tiles, cf_spm_handle_t *h, int *owned,
                      uint64_t *spm_base) {
  uint64_t abs = 0, bytes = 0;
  int rc;
  *owned = 0;
  if (a->spm) {
    rc = cf_spm_window(a->spm, &abs, &bytes);
    if (rc != CF_OK) return rc;
    *h = a->spm;
  } else {
    unsigned ways = t->spm_ways;
    for (;;) {
      rc = cf_spm_alloc((size_t)ways * CF_SPM_WAY_BYTES, 0, h);
      if (rc == CF_OK) break;
      /* SW-012: capacity exhaustion -> documented smaller legal tile, else an explicit error
       * (never a silent cache-only run reported as CF) */
      if ((rc != CF_ERR_NOSPC && rc != CF_ERR_BUSY) || ways <= 1u || !own_tiles) return rc;
      ways--;
      rc = cf_gemm_default_tiles(CF_ALGO_RVV_CF, t->vlenb, ways, a->M, a->N, a->K, t);
      if (rc != CF_OK) return rc;
    }
    *owned = 1;
    rc = cf_spm_window(*h, &abs, &bytes);
    if (rc != CF_OK) return rc;
  }
  if ((uint64_t)t->kc * t->nc * 2u > bytes || abs % t->vlenb) {
    if (*owned) (void)cf_spm_release(*h, 0);
    *owned = 0;
    return CF_ERR_INVAL;
  }
  t->spm_ways = (unsigned)(bytes / CF_SPM_WAY_BYTES);
  *spm_base = abs;
  return CF_OK;
}
#endif

int cf_gemm_run(const cf_gemm_args_t *a, cf_gemm_stats_t *st) {
  cf_gemm_stats_t lst;
  cf_gemm_tiles_t t;
  gemm_ws_t w;
  unsigned mode;
  size_t need, mark = 0, nr, vlenb, jb, pc, ib, jc, ic;
  int rc, heap = 0;
  uint64_t spm_base = 0, t_all;
  int cf = 0;
#if CF_VARIANT_CF
  cf_spm_handle_t h = CF_SPM_HANDLE_INVALID;
  int owned = 0;
#endif
  if (!st) st = &lst;
  __builtin_memset(st, 0, sizeof(*st));
  if (!a || !a->A || !a->B || !a->C || a->M == 0 || a->N == 0 || a->K == 0 || a->lda < a->K || a->ldb < a->N ||
      a->ldc < a->N)
    return CF_ERR_INVAL;
  mode = a->mode & CF_ALGO_MODE_MASK;
  if (mode > CF_ALGO_RVV_CF) return CF_ERR_INVAL;
  vlenb = (size_t)cf_read_vlenb();
  if (a->tiles) {
    t = *a->tiles;
    rc = cf_gemm_check_tiles(mode, &t);
    if (rc == CF_OK && t.vlenb != vlenb) rc = CF_ERR_INVAL; /* tiles for another VLEN: fail closed */
  } else {
    rc = cf_gemm_default_tiles(mode, (unsigned)vlenb, a->spm_ways, a->M, a->N, a->K, &t);
  }
  if (rc != CF_OK) return rc;
  if (mode == CF_ALGO_SCALAR_ORACLE) {
    st->tiles = t;
    return gemm_oracle(a, &t);
  }
  if (mode == CF_ALGO_RVV_CF) {
#if CF_VARIANT_CF
    rc = cf_acquire(a, &t, a->tiles == (const cf_gemm_tiles_t *)0, &h, &owned, &spm_base);
    if (rc != CF_OK) return rc;
    cf = 1;
#else
    return CF_ERR_NOTSUP;
#endif
  }
  st->tiles = t;
  st->spm_ways_used = cf ? t.spm_ways : 0u;
  nr = t.nr;
  need = ws_layout(&t, a->M, a->K, mode, (char *)0, (gemm_ws_t *)0);
  if (a->workspace) {
    if (a->workspace_bytes < need) {
      rc = CF_ERR_NOMEM;
      goto out;
    }
    ws_layout(&t, a->M, a->K, mode, (char *)a->workspace, &w);
  } else {
    void *p;
    mark = cf_heap_mark();
    p = cf_heap_alloc(need, 64u);
    if (!p) {
      rc = CF_ERR_NOMEM;
      goto out;
    }
    heap = 1;
    ws_layout(&t, a->M, a->K, mode, (char *)p, &w);
  }

  t_all = cf_rdcycle();
  for (jb = 0, jc = 0; jc < a->N; jc += t.nc, jb++) {
    size_t ncb = CF_MIN(t.nc, a->N - jc), np = CF_DIV_UP(ncb, nr), jr;
    if (!cf_gemm_block_selected(jb, a->jc_first, a->jc_count, a->jc_step)) continue;
    for (pc = 0; pc < a->K; pc += t.kc) {
      size_t kcb = CF_MIN(t.kc, a->K - pc);
      int first = pc == 0, last = pc + kcb >= a->K;
      uint64_t t0 = cf_rdcycle();
      /* ---- stage the kcb x ncb block of B ---- */
      for (jr = 0; jr < np; jr++) {
        size_t cols = CF_MIN(nr, ncb - jr * nr);
        const uint16_t *src = a->B + pc * a->ldb + jc + jr * nr;
        if (!cf) {
          cf_vec_pack_rows(src, a->ldb, kcb, cols, w.bpack + jr * kcb * nr, vlenb);
          st->b_pack_rows += kcb;
        }
#if CF_VARIANT_CF
        else {
          uint64_t off = spm_base + (uint64_t)jr * kcb * vlenb;
          if (vlenb >= CF_BRIDGE_BYTES && cols == nr && ((uintptr_t)src % CF_BRIDGE_BYTES) == 0 &&
              ((a->ldb * 2u) % CF_BRIDGE_BYTES) == 0) {
            size_t k;
            for (k = 0; k < kcb; k++) cf_vec_bridge_in(src + k * a->ldb, vlenb, off + (uint64_t)k * vlenb);
            st->b_stage_slots_bridge += kcb * (vlenb / CF_BRIDGE_BYTES);
          } else {
            cf_vec_stage_rows_spm(src, a->ldb, kcb, cols, off, vlenb);
            st->b_stage_rows_vec += kcb;
          }
        }
#endif
      }
#if CF_VARIANT_CF
      if (cf) {
        cf_fence_rw(); /* bridges complete before the microkernels' spm_ld (ISA-10 fence rule) */
        st->fences++;
      }
#endif
      st->cyc_stage_b += cf_rdcycle() - t0;
      /* ---- Mc blocks ---- */
      for (ib = 0, ic = 0; ic < a->M; ic += t.mc, ib++) {
        size_t mcb = CF_MIN(t.mc, a->M - ic), npa = CF_DIV_UP(mcb, CF_UKR_MR), ir;
        if (!cf_gemm_block_selected(ib, a->ic_first, a->ic_count, a->ic_step)) continue;
        t0 = cf_rdcycle();
        for (ir = 0; ir < npa; ir++)
          cf_pack_a_panel(a->A + (ic + ir * CF_UKR_MR) * a->lda + pc, a->lda, CF_MIN(CF_UKR_MR, mcb - ir * CF_UKR_MR), kcb,
                 w.apack + ir * kcb * CF_UKR_MR);
        st->a_pack_elems += mcb * kcb;
        st->cyc_pack_a += cf_rdcycle() - t0;
        st->blocks++;
        for (jr = 0; jr < np; jr++) {
          size_t cols = CF_MIN(nr, ncb - jr * nr);
          for (ir = 0; ir < npa; ir++) {
            size_t row = ic + ir * CF_UKR_MR;
            cf_ukr_args_t u;
            u.a = w.apack + ir * kcb * CF_UKR_MR;
            u.b_mem = cf ? (const uint16_t *)0 : w.bpack + jr * kcb * nr;
            u.b_spm = cf ? spm_base + (uint64_t)jr * kcb * vlenb : 0u;
            u.kc = kcb;
            u.rows = CF_MIN(CF_UKR_MR, mcb - ir * CF_UKR_MR);
            u.cols = cols;
            u.cin = first ? (const float *)0 : w.acc + row * t.nc + jr * nr;
            u.cin_ld = t.nc * 4u;
            if (last) {
              u.out = a->C + row * a->ldc + jc + jr * nr;
              u.out_ld = a->ldc * 2u;
              u.out_f16 = 1;
            } else {
              u.out = w.acc + row * t.nc + jr * nr;
              u.out_ld = t.nc * 4u;
              u.out_f16 = 0;
            }
            cf_ukr_fp16(&u);
            st->ukr_calls++;
          }
        }
      }
    }
  }
  st->cyc_total = cf_rdcycle() - t_all;
  rc = CF_OK;
out:
  if (heap) cf_heap_release(mark);
#if CF_VARIANT_CF
  if (owned) {
    int r2 = cf_spm_release(h, 0);
    if (rc == CF_OK) rc = r2;
  }
#endif
  (void)spm_base;
  return rc;
}

/* Frozen runtime API entry point (contracts/generated/cacheflex_runtime.h). */
int cf_gemm_fp16(const uint16_t *A, const uint16_t *B, uint16_t *C, size_t M, size_t N, size_t K, size_t lda,
                 size_t ldb, size_t ldc, unsigned algorithm, void *workspace, size_t workspace_bytes) {
  cf_gemm_args_t a;
  __builtin_memset(&a, 0, sizeof(a));
  a.A = A;
  a.B = B;
  a.C = C;
  a.M = M;
  a.N = N;
  a.K = K;
  a.lda = lda;
  a.ldb = ldb;
  a.ldc = ldc;
  a.mode = algorithm & CF_ALGO_MODE_MASK;
  a.workspace = workspace;
  a.workspace_bytes = workspace_bytes;
  return cf_gemm_run(&a, (cf_gemm_stats_t *)0);
}
