/*
 * attention_fp16.c - single-layer multi-head attention O = softmax(Q K^T / sqrt(d)) V in FP16
 * storage (SW-005..008, CC-012..015, CD-012 attention rule).
 *
 * Layout: Q, K, V, O are [heads][tokens][head_dim] FP16 (MHA, non-causal: every query attends to
 * every key).  Modes: SCALAR_ORACLE (FP64 reference rounded once to FP16), RVV_BL, RVV_CF, crossed
 * with
 *  UNFUSED_ATTN     S = Q K^T materialized in FP16 (GEMM), row softmax in FP32 -> P (FP16), O = P V
 *                   (GEMM).  In RVV_CF both GEMMs stage their B operand (K^T, V) in SPM.
 *  FUSED_FLASH_ATTN FlashAttention-2: per Br-row query block, stream Bc-token K/V blocks with an
 *                   online softmax (running max m, sum l, FP32 output accumulator rescaled by
 *                   exp(m_old - m_new)); S and P never leave the block.  RVV_CF pins the first K/V
 *                   blocks (packed K^T and V panels) in SPM once per head with spm_cp, so every query
 *                   block re-reads them with spm_ld instead of thrashing the remaining normal L2
 *                   (K/V per head = 2*T*d*2 B = 512 KiB at T=2048, d=64, more than the L2 left after
 *                   the SPM partition); blocks that do not fit stream from regular memory.
 * Same operation order in BL and CF: bit-identical outputs.
 */
#include "cf_fp16.h"
#include "cf_kernels.h"
#include "cf_util.h"
#include "perf_counters.h"

static size_t round_up(size_t x, size_t a) { return (x + a - 1u) / a * a; }

typedef struct {
  size_t T, d, br, bc, nr, vlenb, nblk, npan_bc, npan_d, d_pad, kt_blk, v_blk;
} geo_t;

static int geometry(const cf_attn_args_t *a, size_t vlenb, geo_t *g) {
  g->T = a->T;
  g->d = a->d;
  g->vlenb = vlenb;
  g->nr = vlenb / 2u;
  g->br = a->br ? a->br : CF_ATTN_BR_DEFAULT;
  g->bc = a->bc ? a->bc : CF_MAX((size_t)64u, g->nr);
  if (g->br % CF_UKR_MR || g->bc % g->nr) return CF_ERR_INVAL;
  g->nblk = CF_DIV_UP(g->T, g->bc);
  g->npan_bc = g->bc / g->nr;
  g->npan_d = CF_DIV_UP(g->d, g->nr);
  g->d_pad = g->npan_d * g->nr;
  g->kt_blk = g->npan_bc * g->d * vlenb; /* K^T block: npan_bc panels of d rows x vlenb */
  g->v_blk = g->npan_d * g->bc * vlenb;  /* V block: npan_d panels of bc rows x vlenb */
  return CF_OK;
}

typedef struct {
  uint16_t *ktpack, *vpack, *qpack, *p16, *ppack, *kt, *s;
  float *sblk, *oacc, *m, *l, *row;
  void *gemm_ws;
  size_t gemm_ws_bytes;
} attn_ws_t;

static size_t gemm_ws_need(const cf_attn_args_t *a, size_t vlenb, size_t rows) {
  cf_gemm_tiles_t t;
  size_t n1 = 0, n2 = 0;
  unsigned mode = a->mode & CF_ALGO_MODE_MASK, ways = a->spm_ways ? a->spm_ways : CF_ATTN_DEFAULT_SPM_WAYS;
  if (cf_gemm_default_tiles(mode, (unsigned)vlenb, ways, rows, a->T, a->d, &t) == CF_OK)
    n1 = cf_gemm_workspace_bytes(&t, rows, a->T, a->d, mode);
  if (cf_gemm_default_tiles(mode, (unsigned)vlenb, ways, rows, a->d, a->T, &t) == CF_OK)
    n2 = cf_gemm_workspace_bytes(&t, rows, a->d, a->T, mode);
  return CF_MAX(n1, n2);
}

/* Lay out (or size, base == NULL) the workspace. */
static size_t ws_layout(const cf_attn_args_t *a, const geo_t *g, char *base, attn_ws_t *w) {
  size_t off = 0, rows = a->qb_count ? g->br : g->T;
  uintptr_t b0 = base ? CF_ALIGN_UP(base, 64u) : 0u;
  attn_ws_t dummy;
  if (!w) w = &dummy;
  __builtin_memset(w, 0, sizeof(*w));
#define TAKE(field, type, bytes)                  \
  do {                                            \
    w->field = (type *)(b0 + off);                \
    off += round_up((size_t)(bytes), 64u);        \
  } while (0)
  if (a->fused) {
    TAKE(ktpack, uint16_t, g->nblk * g->kt_blk);
    TAKE(vpack, uint16_t, g->nblk * g->v_blk);
    TAKE(qpack, uint16_t, g->br * g->d * 2u);
    TAKE(p16, uint16_t, g->br * g->bc * 2u);
    TAKE(ppack, uint16_t, g->br * g->bc * 2u);
    TAKE(sblk, float, g->br * g->bc * 4u);
    TAKE(oacc, float, g->br * g->d_pad * 4u);
    TAKE(m, float, g->br * 4u);
    TAKE(l, float, g->br * 4u);
  } else {
    TAKE(kt, uint16_t, g->d * g->T * 2u);
    TAKE(s, uint16_t, rows * g->T * 2u);
    TAKE(row, float, g->T * 4u);
    w->gemm_ws_bytes = gemm_ws_need(a, g->vlenb, rows);
    TAKE(gemm_ws, void, w->gemm_ws_bytes);
  }
#undef TAKE
  return off + 64u;
}

size_t cf_attn_workspace_bytes(const cf_attn_args_t *a, unsigned vlenb) {
  geo_t g;
  if (!a || (a->mode & CF_ALGO_MODE_MASK) == CF_ALGO_SCALAR_ORACLE) return 64u;
  if (geometry(a, vlenb, &g) != CF_OK) return 0;
  return ws_layout(a, &g, (char *)0, (attn_ws_t *)0);
}

/* ---- FP64 oracle ------------------------------------------------------------------------------ */
void cf_attn_ref_row(const uint16_t *Q, const uint16_t *K, const uint16_t *V, size_t T, size_t d, size_t h,
                     size_t i, double *out, double *s) {
  const uint16_t *q = Q + (h * T + i) * d, *Kh = K + h * T * d, *Vh = V + h * T * d;
  double mx = -1e300, l = 0.0, inv_sqrt_d = 1.0 / __builtin_sqrt((double)d);
  size_t j, c;
  for (j = 0; j < T; j++) {
    double acc = 0.0;
    for (c = 0; c < d; c++) acc += cf_f16_to_f64(q[c]) * cf_f16_to_f64(Kh[j * d + c]); /* exact */
    s[j] = acc * inv_sqrt_d;
    if (s[j] > mx) mx = s[j];
  }
  for (c = 0; c < d; c++) out[c] = 0.0;
  for (j = 0; j < T; j++) {
    double p = cf_exp_f64(s[j] - mx);
    l += p;
    for (c = 0; c < d; c++) out[c] += p * cf_f16_to_f64(Vh[j * d + c]);
  }
  for (c = 0; c < d; c++) out[c] /= l;
}

static int attn_oracle(const cf_attn_args_t *a, const geo_t *g) {
  size_t h, qb, i, c, mark = cf_heap_mark();
  double *s = (double *)cf_heap_alloc(a->T * sizeof(double), 64u), *o = (double *)cf_heap_alloc(a->d * sizeof(double), 64u);
  if (!s || !o) {
    cf_heap_release(mark);
    return CF_ERR_NOMEM;
  }
  for (h = 0; h < a->H; h++)
    for (qb = 0; qb * g->br < a->T; qb++) {
      if (!cf_gemm_block_selected(qb, a->qb_first, a->qb_count, a->qb_step)) continue;
      for (i = qb * g->br; i < CF_MIN(a->T, (qb + 1u) * g->br); i++) {
        cf_attn_ref_row(a->Q, a->K, a->V, a->T, a->d, h, i, o, s);
        for (c = 0; c < a->d; c++) a->O[(h * a->T + i) * a->d + c] = cf_f64_to_f16(o[c]);
      }
    }
  cf_heap_release(mark);
  return CF_OK;
}

/* ---- FUSED_FLASH_ATTN ------------------------------------------------------------------------- */
static void pack_head(const geo_t *g, const uint16_t *Kh, const uint16_t *Vh, attn_ws_t *w) {
  size_t j, p, kk, q;
  for (j = 0; j < g->nblk; j++) {
    size_t tok0 = j * g->bc, bcv = CF_MIN(g->bc, g->T - tok0);
    for (p = 0; p < g->npan_bc; p++) {
      size_t cols = bcv > p * g->nr ? CF_MIN(g->nr, bcv - p * g->nr) : 0u;
      uint16_t *panel = (uint16_t *)((char *)w->ktpack + j * g->kt_blk + p * g->d * g->vlenb);
      for (kk = 0; kk < g->d; kk++) {
        uint16_t *row = panel + kk * g->nr;
        size_t t;
        for (t = cols; t < g->nr; t++) row[t] = 0u; /* zero pad: no bleed into the next slot */
        if (cols) cf_vec_gather_u16(Kh + (tok0 + p * g->nr) * g->d + kk, g->d, cols, row);
      }
    }
    for (q = 0; q < g->npan_d; q++)
      cf_vec_pack_rows(Vh + tok0 * g->d + q * g->nr, g->d, bcv, CF_MIN(g->nr, g->d - q * g->nr),
                       (uint16_t *)((char *)w->vpack + j * g->v_blk + q * g->bc * g->vlenb), g->vlenb);
  }
}

static void run_fused_head(const cf_attn_args_t *a, const geo_t *g, size_t h, attn_ws_t *w, int cf, uint64_t spm_base,
                           size_t npin, cf_attn_stats_t *st) {
  const uint16_t *Qh = a->Q + h * g->T * g->d;
  uint16_t *Oh = a->O + h * g->T * g->d;
  const float scale = (float)(1.0 / __builtin_sqrt((double)g->d));
  size_t qb, j, p, q, ir, r, slot = g->kt_blk + g->v_blk;
  for (qb = 0; qb * g->br < g->T; qb++) {
    size_t q0 = qb * g->br, brv = CF_MIN(g->br, g->T - q0), npa = CF_DIV_UP(brv, CF_UKR_MR);
    uint64_t t0;
    if (!cf_gemm_block_selected(qb, a->qb_first, a->qb_count, a->qb_step)) continue;
    t0 = cf_rdcycle();
    for (ir = 0; ir < npa; ir++)
      cf_pack_a_panel(Qh + (q0 + ir * CF_UKR_MR) * g->d, g->d, CF_MIN(CF_UKR_MR, brv - ir * CF_UKR_MR), g->d,
                      w->qpack + ir * g->d * CF_UKR_MR);
    st->cyc_pack += cf_rdcycle() - t0;
    for (r = 0; r < brv; r++) {
      w->m[r] = -__builtin_inff();
      w->l[r] = 0.0f;
    }
    __builtin_memset(w->oacc, 0, g->br * g->d_pad * 4u);
    for (j = 0; j < g->nblk; j++) {
      size_t bcv = CF_MIN(g->bc, g->T - j * g->bc), npb = CF_DIV_UP(bcv, g->nr);
      int pinned = cf && j < npin;
      const char *ktm = (const char *)w->ktpack + j * g->kt_blk, *vm = (const char *)w->vpack + j * g->v_blk;
      uint64_t kts = spm_base + j * slot, vs = kts + g->kt_blk;
      cf_ukr_args_t u;
      /* S = Q_blk K_blk^T (FP32) */
      for (p = 0; p < npb; p++)
        for (ir = 0; ir < npa; ir++) {
          u.a = w->qpack + ir * g->d * CF_UKR_MR;
          u.b_mem = pinned ? (const uint16_t *)0 : (const uint16_t *)(ktm + p * g->d * g->vlenb);
          u.b_spm = pinned ? kts + p * g->d * g->vlenb : 0u;
          u.kc = g->d;
          u.rows = CF_MIN(CF_UKR_MR, brv - ir * CF_UKR_MR);
          u.cols = CF_MIN(g->nr, bcv - p * g->nr);
          u.cin = (const float *)0;
          u.cin_ld = 0;
          u.out = w->sblk + ir * CF_UKR_MR * g->bc + p * g->nr;
          u.out_ld = g->bc * 4u;
          u.out_f16 = 0;
          cf_ukr_fp16(&u);
          st->ukr_calls++;
        }
      /* online softmax */
      for (r = 0; r < brv; r++) {
        float *srow = w->sblk + r * g->bc, mx = cf_vec_max_f32(srow, bcv) * scale, mnew, sum;
        mnew = mx > w->m[r] ? mx : w->m[r];
        sum = cf_vec_exp_shift_f32(srow, bcv, scale, mnew);
        if (j == 0) {
          w->l[r] = sum;
        } else {
          float alpha = cf_expf(w->m[r] - mnew);
          w->l[r] = w->l[r] * alpha + sum;
          cf_vec_scale_f32(w->oacc + r * g->d_pad, g->d_pad, alpha);
        }
        w->m[r] = mnew;
        cf_vec_f32_to_f16_scaled(srow, bcv, 1.0f, w->p16 + r * g->bc);
      }
      for (ir = 0; ir < npa; ir++)
        cf_pack_a_panel(w->p16 + ir * CF_UKR_MR * g->bc, g->bc, CF_MIN(CF_UKR_MR, brv - ir * CF_UKR_MR), bcv,
                        w->ppack + ir * bcv * CF_UKR_MR);
      /* O_acc += P_blk V_blk (FP32) */
      for (q = 0; q < g->npan_d; q++)
        for (ir = 0; ir < npa; ir++) {
          float *o = w->oacc + ir * CF_UKR_MR * g->d_pad + q * g->nr;
          u.a = w->ppack + ir * bcv * CF_UKR_MR;
          u.b_mem = pinned ? (const uint16_t *)0 : (const uint16_t *)(vm + q * g->bc * g->vlenb);
          u.b_spm = pinned ? vs + q * g->bc * g->vlenb : 0u;
          u.kc = bcv;
          u.rows = CF_MIN(CF_UKR_MR, brv - ir * CF_UKR_MR);
          u.cols = CF_MIN(g->nr, g->d - q * g->nr);
          u.cin = o;
          u.cin_ld = g->d_pad * 4u;
          u.out = o;
          u.out_ld = g->d_pad * 4u;
          u.out_f16 = 0;
          cf_ukr_fp16(&u);
          st->ukr_calls++;
        }
      if (pinned)
        st->pinned_block_uses++;
      else
        st->streamed_block_uses++;
    }
    for (r = 0; r < brv; r++)
      cf_vec_f32_to_f16_scaled(w->oacc + r * g->d_pad, g->d, 1.0f / w->l[r], Oh + (q0 + r) * g->d);
  }
}

/* ---- UNFUSED_ATTN ----------------------------------------------------------------------------- */
static int run_unfused_head(const cf_attn_args_t *a, const geo_t *g, size_t h, attn_ws_t *w, cf_spm_handle_t spm,
                            unsigned ways, cf_attn_stats_t *st) {
  const uint16_t *Qh = a->Q + h * g->T * g->d, *Kh = a->K + h * g->T * g->d, *Vh = a->V + h * g->T * g->d;
  uint16_t *Oh = a->O + h * g->T * g->d;
  const float scale = (float)(1.0 / __builtin_sqrt((double)g->d));
  size_t kk, qb, r, nslab = a->qb_count ? CF_DIV_UP(g->T, g->br) : 1u, slab = a->qb_count ? g->br : g->T;
  uint64_t t0 = cf_rdcycle();
  int rc;
  for (kk = 0; kk < g->d; kk++) cf_vec_gather_u16(Kh + kk, g->d, g->T, w->kt + kk * g->T); /* K^T, d x T */
  st->cyc_pack += cf_rdcycle() - t0;
  for (qb = 0; qb < nslab; qb++) {
    size_t r0 = qb * slab, rows = CF_MIN(slab, g->T - r0);
    cf_gemm_args_t ga;
    cf_gemm_stats_t gs;
    if (a->qb_count && !cf_gemm_block_selected(qb, a->qb_first, a->qb_count, a->qb_step)) continue;
    __builtin_memset(&ga, 0, sizeof(ga));
    ga.mode = a->mode & CF_ALGO_MODE_MASK;
    ga.spm = spm;
    ga.spm_ways = ways;
    ga.workspace = w->gemm_ws;
    ga.workspace_bytes = w->gemm_ws_bytes;
    /* S = Q K^T (FP16, materialized) */
    ga.A = Qh + r0 * g->d;
    ga.B = w->kt;
    ga.C = w->s;
    ga.M = rows;
    ga.N = g->T;
    ga.K = g->d;
    ga.lda = g->d;
    ga.ldb = g->T;
    ga.ldc = g->T;
    rc = cf_gemm_run(&ga, &gs);
    if (rc != CF_OK) return rc;
    st->ukr_calls += gs.ukr_calls;
    st->bridge_slots += gs.b_stage_slots_bridge;
    st->fences += gs.fences;
    st->cyc_stage += gs.cyc_stage_b;
    st->cyc_pack += gs.cyc_pack_a;
    /* P = softmax(S * scale) row by row (FP32 math, FP16 storage) */
    for (r = 0; r < rows; r++) {
      uint16_t *srow = w->s + r * g->T;
      float mx, sum;
      cf_vec_f16_to_f32(srow, g->T, w->row);
      mx = cf_vec_max_f32(w->row, g->T) * scale;
      sum = cf_vec_exp_shift_f32(w->row, g->T, scale, mx);
      cf_vec_f32_to_f16_scaled(w->row, g->T, 1.0f / sum, srow);
    }
    /* O = P V */
    ga.A = w->s;
    ga.B = Vh;
    ga.C = Oh + r0 * g->d;
    ga.M = rows;
    ga.N = g->d;
    ga.K = g->T;
    ga.lda = g->T;
    ga.ldb = g->d;
    ga.ldc = g->d;
    rc = cf_gemm_run(&ga, &gs);
    if (rc != CF_OK) return rc;
    st->ukr_calls += gs.ukr_calls;
    st->bridge_slots += gs.b_stage_slots_bridge;
    st->fences += gs.fences;
    st->cyc_stage += gs.cyc_stage_b;
    st->cyc_pack += gs.cyc_pack_a;
  }
  return CF_OK;
}

int cf_attn_run(const cf_attn_args_t *a, cf_attn_stats_t *st) {
  cf_attn_stats_t lst;
  geo_t g;
  attn_ws_t w;
  unsigned mode, ways = 0;
  size_t need, mark = 0, h, npin = 0;
  uint64_t spm_base = 0, spm_bytes = 0, t_all;
  cf_spm_handle_t spm = CF_SPM_HANDLE_INVALID;
  int rc, heap = 0, owned = 0, cf = 0;
  if (!st) st = &lst;
  __builtin_memset(st, 0, sizeof(*st));
  if (!a || !a->Q || !a->K || !a->V || !a->O || a->T == 0 || a->H == 0 || a->d == 0) return CF_ERR_INVAL;
  mode = a->mode & CF_ALGO_MODE_MASK;
  if (mode > CF_ALGO_RVV_CF) return CF_ERR_INVAL;
  rc = geometry(a, (size_t)cf_read_vlenb(), &g);
  if (rc != CF_OK) return rc;
  st->br = g.br;
  st->bc = g.bc;
  st->kv_blocks = g.nblk;
  st->kv_bytes_per_head = 2u * g.T * g.d * 2u;
  if (mode == CF_ALGO_SCALAR_ORACLE) return attn_oracle(a, &g);
  if (mode == CF_ALGO_RVV_CF) {
#if CF_VARIANT_CF
    ways = a->spm_ways ? a->spm_ways : CF_ATTN_DEFAULT_SPM_WAYS;
    if (a->spm) {
      spm = a->spm;
    } else {
      for (;;) { /* SW-012: fewer ways (smaller pinned set) on exhaustion, else explicit error */
        rc = cf_spm_alloc((size_t)ways * CF_SPM_WAY_BYTES, 0, &spm);
        if (rc == CF_OK) break;
        if ((rc != CF_ERR_NOSPC && rc != CF_ERR_BUSY) || ways <= 1u) return rc;
        ways--;
      }
      owned = 1;
    }
    rc = cf_spm_window(spm, &spm_base, &spm_bytes);
    if (rc != CF_OK) goto out;
    ways = (unsigned)(spm_bytes / CF_SPM_WAY_BYTES);
    cf = 1;
    if (a->fused) {
      npin = CF_MIN(g.nblk, (size_t)(spm_bytes / (g.kt_blk + g.v_blk)));
      if (npin == 0) {
        rc = CF_ERR_NOSPC; /* not even one K/V block fits: never claim CF without SPM traffic */
        goto out;
      }
    }
#else
    return CF_ERR_NOTSUP;
#endif
  }
  st->spm_bytes = (size_t)spm_bytes;
  st->spm_ways_used = ways;
  st->pinned_blocks = npin;
  need = ws_layout(a, &g, (char *)0, (attn_ws_t *)0);
  if (a->workspace) {
    if (a->workspace_bytes < need) {
      rc = CF_ERR_NOMEM;
      goto out;
    }
    ws_layout(a, &g, (char *)a->workspace, &w);
  } else {
    void *p;
    mark = cf_heap_mark();
    p = cf_heap_alloc(need, 64u);
    if (!p) {
      rc = CF_ERR_NOMEM;
      goto out;
    }
    heap = 1;
    ws_layout(a, &g, (char *)p, &w);
  }
  rc = CF_OK;
  t_all = cf_rdcycle();
  for (h = 0; h < a->H && rc == CF_OK; h++) {
    if (a->fused) {
      uint64_t t0 = cf_rdcycle();
      pack_head(&g, a->K + h * g.T * g.d, a->V + h * g.T * g.d, &w);
      st->cyc_pack += cf_rdcycle() - t0;
#if CF_VARIANT_CF
      if (cf) {
        size_t j;
        t0 = cf_rdcycle();
        for (j = 0; j < npin; j++) {
          uint64_t base = spm_base + j * (g.kt_blk + g.v_blk);
          cf_vec_bridge_in((const char *)w.ktpack + j * g.kt_blk, g.kt_blk, base);
          cf_vec_bridge_in((const char *)w.vpack + j * g.v_blk, g.v_blk, base + g.kt_blk);
          st->bridge_slots += (g.kt_blk + g.v_blk) / CF_BRIDGE_BYTES;
        }
        cf_fence_rw(); /* pinned K/V complete before the first spm_ld */
        st->fences++;
        st->cyc_stage += cf_rdcycle() - t0;
      }
#endif
      run_fused_head(a, &g, h, &w, cf, spm_base, npin, st);
    } else {
      rc = run_unfused_head(a, &g, h, &w, cf ? spm : CF_SPM_HANDLE_INVALID, ways, st);
    }
  }
  st->cyc_total = cf_rdcycle() - t_all;
out:
  if (heap) cf_heap_release(mark);
#if CF_VARIANT_CF
  if (owned) {
    int r2 = cf_spm_release(spm, 0);
    if (rc == CF_OK) rc = r2;
  }
#endif
  (void)owned;
  return rc;
}

/* Frozen runtime API entry point (contracts/generated/cacheflex_runtime.h). */
int cf_attention_fp16(const void *Q, const void *K, const void *V, void *Out, size_t tokens, size_t heads,
                      size_t head_dim, unsigned algorithm, void *workspace, size_t workspace_bytes) {
  cf_attn_args_t a;
  __builtin_memset(&a, 0, sizeof(a));
  a.Q = (const uint16_t *)Q;
  a.K = (const uint16_t *)K;
  a.V = (const uint16_t *)V;
  a.O = (uint16_t *)Out;
  a.T = tokens;
  a.H = heads;
  a.d = head_dim;
  a.mode = algorithm & CF_ALGO_MODE_MASK;
  a.fused = (algorithm & CF_ALGO_ATTN_MASK) == CF_ALGO_FUSED_FLASH_ATTN;
  a.workspace = workspace;
  a.workspace_bytes = workspace_bytes;
  return cf_attn_run(&a, (cf_attn_stats_t *)0);
}
