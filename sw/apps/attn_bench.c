/*
 * attn_bench.c - UNFUSED_ATTN / FUSED_FLASH_ATTN x RVV_BL / RVV_CF benchmark and numerical check
 * (SW-T04, CD-T08, CC-T07, CD-012 attention K/V-reuse rule).
 *
 * Inputs: seeded FP16 Q/K/V in the registry attention range.  Every output row that is checked is
 * compared with the independent FP64 oracle (SW-009 fp32_widening_or_small_k, K = max(head_dim,
 * tokens)); RVV_BL vs RVV_CF of the same algorithm must be bit-identical; the K/V bytes per head
 * are reported against the normal L2 left beside the SPM partition (must exceed it at T >= 2048).
 * Parameters: CF_ATTN_CONFIGS_MASK, CF_ATTN_QBLOCKS (query blocks computed per head, spread over
 * T, every K/V block still streamed/pinned for each; 0 = all - the u50_board and host-model default),
 * CF_ATTN_CHECK_ROWS (oracle-checked rows per run), CF_ATTN_SPM_WAYS, CF_INJECT_ERROR.  Result lines
 * carry "full" and "classification" (a query-block subset is scoped PROJECT_EXTENSION credit, cf_app.h).
 */
#include "cf_app.h"
#include "cf_fp16.h"
#include "cf_kernels.h"
#include "cf_registry_gen.h"
#include "cf_workloads.h"
#include "u50_result_fmt.h"

#ifndef CF_ATTN_QBLOCKS
#define CF_ATTN_QBLOCKS 4
#endif
#ifndef CF_ATTN_CHECK_ROWS
#define CF_ATTN_CHECK_ROWS 8
#endif
#ifndef CF_ATTN_SPM_WAYS
#define CF_ATTN_SPM_WAYS CF_ATTN_DEFAULT_SPM_WAYS
#endif
#ifndef CF_INJECT_ERROR
#define CF_INJECT_ERROR 0
#endif

typedef struct {
  const char *id;
  size_t T, H, d;
} acfg_t;

#define A_ROW(id, T, H, d) {#id, T, H, d},
static const acfg_t g_cfg[] = {CF_ATTN_CONFIGS(A_ROW)};
#define NCFG (sizeof(g_cfg) / sizeof(g_cfg[0]))

static int row_selected(const cf_attn_args_t *a, size_t br, size_t i) {
  return cf_gemm_block_selected(i / br, a->qb_first, a->qb_count, a->qb_step);
}

static int run_cfg(const acfg_t *c) {
  const size_t n = c->H * c->T * c->d, br = CF_ATTN_BR_DEFAULT, nqb = CF_DIV_UP(c->T, br);
  const size_t qblocks = (size_t)cf_app_param("CF_ATTN_QBLOCKS", CF_ATTN_QBLOCKS);
  const size_t check_rows = (size_t)cf_app_param("CF_ATTN_CHECK_ROWS", CF_ATTN_CHECK_ROWS);
  const unsigned ways = (unsigned)cf_app_param("CF_ATTN_SPM_WAYS", CF_ATTN_SPM_WAYS);
  static const unsigned modes[2] = {CF_ALGO_RVV_BL, CF_ALGO_RVV_CF};
  size_t mark = cf_heap_mark(), f, m, h, i, k, nrows_sel = 0;
  uint16_t *Q, *K, *V, *O[2][2];
  double *ref, *scratch;
  char in_sha[65], out_sha[65], tmp[65];
  cf_sha256_t sh;
  uint8_t dg[32];
  int ok = 1;
  cf_attn_args_t a;

  Q = (uint16_t *)cf_app_alloc(n * 2u);
  K = (uint16_t *)cf_app_alloc(n * 2u);
  V = (uint16_t *)cf_app_alloc(n * 2u);
  ref = (double *)cf_app_alloc(c->d * sizeof(double));
  scratch = (double *)cf_app_alloc(c->T * sizeof(double));
  /* one canonical stream: Q, then K, then V, each [heads][tokens][head_dim] */
  cf_gen_fill_f16(Q, c->H * c->T, c->d, c->d, CF_SEED, 0, 0, 0, c->d, CF_INPUT_RANGE_ATTENTION_LO,
                  CF_INPUT_RANGE_ATTENTION_HI);
  cf_gen_fill_f16(K, c->H * c->T, c->d, c->d, CF_SEED, n, 0, 0, c->d, CF_INPUT_RANGE_ATTENTION_LO,
                  CF_INPUT_RANGE_ATTENTION_HI);
  cf_gen_fill_f16(V, c->H * c->T, c->d, c->d, CF_SEED, 2u * (uint64_t)n, 0, 0, c->d, CF_INPUT_RANGE_ATTENTION_LO,
                  CF_INPUT_RANGE_ATTENTION_HI);
  cf_sha256_init(&sh);
  cf_sha256_hex(Q, n * 2u, tmp);
  cf_sha256_update(&sh, tmp, 64);
  cf_sha256_hex(K, n * 2u, tmp);
  cf_sha256_update(&sh, tmp, 64);
  cf_sha256_hex(V, n * 2u, tmp);
  cf_sha256_update(&sh, tmp, 64);
  cf_sha256_final(&sh, dg);
  cf_hex32(dg, in_sha);

  __builtin_memset(&a, 0, sizeof(a));
  a.Q = Q;
  a.K = K;
  a.V = V;
  a.T = c->T;
  a.H = c->H;
  a.d = c->d;
  a.br = br;
  a.spm_ways = ways;
  if (qblocks && qblocks < nqb) {
    a.qb_first = 0;
    a.qb_count = qblocks;
    a.qb_step = nqb / qblocks;
  }
  for (i = 0; i < c->T; i++) nrows_sel += row_selected(&a, br, i);

  for (f = 0; f < 2; f++) {
    for (m = 0; m < 2; m++) {
      cf_attn_stats_t st;
      cf_check_t ck;
      size_t r, sel = 0, checked_rows = 0, stride;
      int rc, pass;
      O[f][m] = (uint16_t *)0;
      if (modes[m] == CF_ALGO_RVV_CF && !CF_VARIANT_CF) continue;
      O[f][m] = (uint16_t *)cf_app_alloc(n * 2u);
      __builtin_memset(O[f][m], 0xFF, n * 2u);
      a.O = O[f][m];
      a.mode = modes[m];
      a.fused = (unsigned)f;
      rc = cf_attn_run(&a, &st);
      if (rc == CF_OK && cf_app_param("CF_INJECT_ERROR", CF_INJECT_ERROR) && m == (CF_VARIANT_CF ? 1u : 0u))
        O[f][m][0] ^= 0x0400u; /* SW-T08 */
      cf_check_init(&ck, CF_TOL_FP32_WIDENING, CF_MAX(c->d, c->T));
      stride = check_rows ? CF_MAX((size_t)1u, nrows_sel / check_rows) : 1u;
      for (h = 0; h < c->H && rc == CF_OK; h++)
        for (i = 0, sel = 0; i < c->T; i++) {
          if (!row_selected(&a, br, i)) continue;
          if ((sel++ % stride) != 0 || (check_rows && checked_rows >= check_rows * c->H)) continue;
          cf_attn_ref_row(Q, K, V, c->T, c->d, h, i, ref, scratch);
          for (k = 0; k < c->d; k++) cf_check_add(&ck, O[f][m][(h * c->T + i) * c->d + k], ref[k]);
          checked_rows++;
        }
      cf_check_finish(&ck);
      /* rows not selected must stay untouched (0xFFFF) */
      for (h = 0, r = 0; h < c->H && rc == CF_OK; h++)
        for (i = 0; i < c->T; i++)
          if (!row_selected(&a, br, i))
            for (k = 0; k < c->d; k++) r += O[f][m][(h * c->T + i) * c->d + k] != 0xFFFFu;
      cf_sha256_hex(O[f][m], n * 2u, out_sha);
      pass = rc == CF_OK && ck.pass && r == 0;
      cf_printf("CFRES {\"kind\":\"attention\",\"id\":\"%s\",\"T\":%lu,\"H\":%lu,\"d\":%lu,\"algo\":\"%s\","
                "\"mode\":\"%s\",\"rc\":%d,\"vlen\":%u,\"env\":\"%s\",\"full\":%d,\"classification\":\"%s\","
                "\"br\":%lu,\"bc\":%lu,\"qblocks\":%lu,"
                "\"rows_computed\":%lu,\"kv_blocks\":%lu,\"pinned_blocks\":%lu,\"pinned_block_uses\":%lu,"
                "\"streamed_block_uses\":%lu,\"bridge_slots\":%lu,\"fences\":%lu,\"spm_ways\":%u,\"spm_bytes\":%lu,"
                "\"kv_bytes_per_head\":%lu,\"normal_l2_bytes\":%lu,\"roi_cycles\":%lu,\"pack_cycles\":%lu,"
                "\"stage_cycles\":%lu,\"ukr_calls\":%lu,\"policy\":\"%s\",\"checked\":%lu,\"abs_err\":%.6e,"
                "\"rel_err\":%.6e,\"frob\":%.6e,\"failing\":%lu,\"nan_inf\":%lu,\"stray_writes\":%lu,"
                "\"input_sha256\":\"%s\",\"output_sha256\":\"%s\",\"pass\":%d}\n",
                c->id, (unsigned long)c->T, (unsigned long)c->H, (unsigned long)c->d,
                f ? "FUSED_FLASH_ATTN" : "UNFUSED_ATTN", cf_mode_name(modes[m]), rc, cf_app_vlen_bits(), cf_app_env(),
                a.qb_count == 0, cf_app_classification(a.qb_count == 0),
                (unsigned long)st.br, (unsigned long)st.bc, (unsigned long)(a.qb_count ? a.qb_count : nqb),
                (unsigned long)nrows_sel, (unsigned long)st.kv_blocks, (unsigned long)st.pinned_blocks,
                (unsigned long)st.pinned_block_uses, (unsigned long)st.streamed_block_uses,
                (unsigned long)st.bridge_slots, (unsigned long)st.fences, st.spm_ways_used, (unsigned long)st.spm_bytes,
                (unsigned long)st.kv_bytes_per_head,
                (unsigned long)(CF_SPM_L2_BYTES - (size_t)(modes[m] == CF_ALGO_RVV_CF ? ways : 0u) * CF_SPM_WAY_BYTES),
                (unsigned long)st.cyc_total, (unsigned long)st.cyc_pack, (unsigned long)st.cyc_stage,
                (unsigned long)st.ukr_calls, cf_tol_policy_name(ck.policy), (unsigned long)ck.n, ck.abs_err, ck.rel_err,
                ck.frob, (unsigned long)ck.failing, (unsigned long)ck.nan_inf, (unsigned long)r, in_sha, out_sha, pass);
      {
        char nm[64];
        cf_snprintf(nm, sizeof(nm), "attn_%s_%s_%s_O", c->id, f ? "FUSED" : "UNFUSED", cf_mode_name(modes[m]));
        cf_app_dump(nm, O[f][m], n * 2u);
        if (modes[m] == (CF_VARIANT_CF ? CF_ALGO_RVV_CF : CF_ALGO_RVV_BL)) { /* as in gemm_bench */
          const uint64_t dims[6] = {c->T, c->H, c->d, br, a.qb_count, a.qb_step};
          cf_app_export(nm, U50_RB_ATTENTION_FP16, 2u, O[f][m], 1u, n * 2u, n * 2u, dims);
        }
      }
      ok &= pass;
    }
    if (O[f][0] && O[f][1]) {
      cf_check_t ex;
      cf_check_init(&ex, CF_TOL_EXACT_BITWISE, c->T);
      for (h = 0; h < c->H; h++)
        for (i = 0; i < c->T; i++)
          if (row_selected(&a, br, i))
            for (k = 0; k < c->d; k++)
              cf_check_add_exact(&ex, O[f][1][(h * c->T + i) * c->d + k], O[f][0][(h * c->T + i) * c->d + k]);
      cf_check_finish(&ex);
      cf_printf("CFRES {\"kind\":\"attention_blcf\",\"id\":\"%s\",\"algo\":\"%s\",\"policy\":\"%s\",\"compared\":%lu,"
                "\"mismatches\":%lu,\"pass\":%d}\n",
                c->id, f ? "FUSED_FLASH_ATTN" : "UNFUSED_ATTN", cf_tol_policy_name(ex.policy), (unsigned long)ex.n,
                (unsigned long)ex.failing, ex.pass);
      ok &= ex.pass;
    }
  }
  cf_heap_release(mark);
  return ok;
}

int main(void) {
  uint64_t mask = cf_app_param("CF_ATTN_CONFIGS_MASK", ~0ull);
  size_t i;
  int ok = 1, n = 0;
  cf_app_banner("attn_bench");
  cf_app_export_begin();
  for (i = 0; i < NCFG; i++) {
    if (!(mask & (1ull << i))) continue;
    ok &= run_cfg(&g_cfg[i]);
    n++;
  }
  cf_app_export_end();
  cf_printf("CFRES {\"kind\":\"summary\",\"prog\":\"attn_bench\",\"cases\":%d,\"pass\":%d}\n", n, ok);
  cf_printf("%s\n", ok ? "PASS" : "FAIL");
  return ok ? 0 : 1;
}
