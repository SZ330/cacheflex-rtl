/*
 * cf_kernels.h - FP16 GEMM / attention kernels, vector primitives and numerical verification
 * (COMPILER_SW_SPEC.md SW-005..009, BENCHMARK_PERF_SPEC.md W1-W7 / CD-012).
 *
 * Modes (SW-005..008): SCALAR_ORACLE (independent FP64 reference rounded to FP16), RVV_BL
 * (conventional loads/stores through L1/L2), RVV_CF (identical arithmetic; the B operand blocks are
 * staged in thread-private SPM with spm_cp/spm_st and read by the microkernel with spm_ld).
 * RVV_BL and RVV_CF execute the same operation order (FP32 accumulation of exact FP16 products,
 * one RNE narrowing per output), so their outputs are bit-identical; both are checked against the
 * FP64 oracle under the registry SW-009 policy fp32_widening_or_small_k.
 */
#ifndef CF_KERNELS_H
#define CF_KERNELS_H

#include <stddef.h>
#include <stdint.h>

#include "cacheflex_rt.h"

/* ---- algorithm word (cf_gemm_fp16 / cf_attention_fp16 "algorithm" argument) ------------------ */
#define CF_ALGO_SCALAR_ORACLE 0u
#define CF_ALGO_RVV_BL 1u
#define CF_ALGO_RVV_CF 2u
#define CF_ALGO_MODE_MASK 0x0Fu
#define CF_ALGO_UNFUSED_ATTN 0x00u
#define CF_ALGO_FUSED_FLASH_ATTN 0x10u
#define CF_ALGO_ATTN_MASK 0xF0u
const char *cf_mode_name(unsigned mode);

/* ---- register blocking -------------------------------------------------------------------------- */
#define CF_UKR_MR 8u /* output rows per microkernel (8 FP32 accumulator groups of LMUL = 2) */
/* nr = one LMUL = 1 vector of FP16 = vlenb / 2 columns (8 .. 128 for VLEN 128 .. 2048) */
static inline size_t cf_ukr_nr(unsigned vlenb) { return vlenb / 2u; }

/* Microkernel: C[mr x nr] (+)= A_panel[mr x kc] * B_panel[kc x nr], output-stationary in vector
 * registers for the whole kc loop.  a: packed A panel, a[k * CF_UKR_MR + i] (rows >= valid rows
 * zero-padded); B panel rows are vlenb bytes apart (BL: memory; CF: absolute SPM offset).
 * cin == NULL starts from zero, else from FP32 rows (cin_ld bytes apart); output either FP32
 * (out_f16 = 0) or narrowed FP16 (out_f16 = 1). */
typedef struct {
  const uint16_t *a;
  const uint16_t *b_mem; /* BL panel */
  uint64_t b_spm;        /* CF panel (absolute SPM offset), used when b_mem == NULL */
  size_t kc, rows, cols; /* rows <= CF_UKR_MR valid rows, cols <= nr valid columns */
  const float *cin;
  size_t cin_ld;          /* bytes */
  void *out;
  size_t out_ld;          /* bytes */
  int out_f16;
} cf_ukr_args_t;
void cf_ukr_fp16(const cf_ukr_args_t *u);

/* ---- vector primitives (RVV asm on the guest, bit-exact C twins on the host model) -------------- */
/* Copy rows x cols FP16 (src row stride src_ld elements) into full-vlenb rows dst_stride bytes
 * apart, zero-filling columns >= cols: to SPM (spm_st) when dst_spm != 0... else to memory. */
void cf_vec_pack_rows(const uint16_t *src, size_t src_ld, size_t rows, size_t cols, uint16_t *dst, size_t dst_stride);
#if CF_VARIANT_CF
void cf_vec_stage_rows_spm(const uint16_t *src, size_t src_ld, size_t rows, size_t cols, uint64_t spm_off, size_t dst_stride);
/* bytes from a 64 B-aligned source into 64 B-aligned SPM via spm_cp (bytes % 64 == 0) */
void cf_vec_bridge_in(const void *src, size_t bytes, uint64_t spm_off);
#endif
float cf_vec_max_f32(const float *x, size_t n);
float cf_vec_exp_shift_f32(float *x, size_t n, float scale, float m); /* x = exp(x*scale - m); ordered sum */
void cf_vec_scale_f32(float *x, size_t n, float a);
void cf_vec_f32_to_f16_scaled(const float *x, size_t n, float a, uint16_t *out);
void cf_vec_f16_to_f32(const uint16_t *in, size_t n, float *out);
/* dst[i] = src[i * stride] for i < n (vlse16 + vse16 strip-mined, <= 256 elements per vlse16): transposition for
 * K^T */
void cf_vec_gather_u16(const uint16_t *src, size_t stride, size_t n, uint16_t *dst);
/* A[rows x kc] (row stride lda) -> k-major CF_UKR_MR panel dst[k * CF_UKR_MR + i], rows >= `rows` zero */
void cf_pack_a_panel(const uint16_t *A, size_t lda, size_t rows, size_t kc, uint16_t *dst);
float cf_expf(float x);    /* scalar twin of the vector exp (same arithmetic) */
double cf_exp_f64(double x); /* oracle exp, ~1 ulp */

/* ---- GEMM ----------------------------------------------------------------------------------------- */
typedef struct {
  size_t mc, nc, kc; /* cache/SPM blocking (nc multiple of nr) */
  size_t mr, nr;     /* register blocking */
  unsigned vlenb;
  unsigned spm_ways; /* CF: SPM ways holding one kc x nc B block */
} cf_gemm_tiles_t;

typedef struct {
  const uint16_t *A, *B;
  uint16_t *C;
  size_t M, N, K, lda, ldb, ldc;
  unsigned mode;                 /* CF_ALGO_SCALAR_ORACLE / RVV_BL / RVV_CF */
  const cf_gemm_tiles_t *tiles;  /* NULL: cf_gemm_default_tiles */
  cf_spm_handle_t spm;           /* CF: caller-owned handle (0: allocate inside the call) */
  unsigned spm_ways;             /* CF: ways to allocate when spm == 0 (0: 2 ways, the CF/2 profile) */
  size_t ic_first, ic_count, ic_step; /* Mc-block row sampling (ic_count 0 = all blocks) */
  size_t jc_first, jc_count, jc_step; /* Nc-block column sampling (jc_count 0 = all blocks) */
  void *workspace;
  size_t workspace_bytes;
} cf_gemm_args_t;

typedef struct {
  uint64_t blocks, ukr_calls, a_pack_elems, b_pack_rows, b_stage_rows_vec, b_stage_slots_bridge, fences;
  uint64_t cyc_total, cyc_pack_a, cyc_stage_b; /* ROI split: compute = total - pack_a - stage_b */
  unsigned spm_ways_used;                      /* CF: ways actually granted (after any fallback) */
  cf_gemm_tiles_t tiles;                       /* tiles actually used */
} cf_gemm_stats_t;

#define CF_GEMM_DEFAULT_SPM_WAYS 2u
int cf_gemm_default_tiles(unsigned mode, unsigned vlenb, unsigned spm_ways, size_t M, size_t N, size_t K,
                          cf_gemm_tiles_t *t);
int cf_gemm_check_tiles(unsigned mode, const cf_gemm_tiles_t *t);
size_t cf_gemm_workspace_bytes(const cf_gemm_tiles_t *t, size_t M, size_t N, size_t K, unsigned mode);
int cf_gemm_run(const cf_gemm_args_t *a, cf_gemm_stats_t *st);
/* selected block ranges (rows [*r0, *r1) of block index b etc.) */
int cf_gemm_block_selected(size_t b, size_t first, size_t count, size_t step);
double cf_gemm_ref_elem(const uint16_t *A, const uint16_t *B, size_t lda, size_t ldb, size_t K, size_t i, size_t j);

/* ---- attention ------------------------------------------------------------------------------------- */
typedef struct {
  const uint16_t *Q, *K, *V; /* [heads][tokens][head_dim] FP16 */
  uint16_t *O;
  size_t T, H, d;
  unsigned mode;   /* CF_ALGO_SCALAR_ORACLE / RVV_BL / RVV_CF */
  unsigned fused;  /* 0 = UNFUSED_ATTN, 1 = FUSED_FLASH_ATTN */
  size_t br, bc;   /* query / key-value block (0 = defaults) */
  cf_spm_handle_t spm;
  unsigned spm_ways;
  size_t qb_first, qb_count, qb_step; /* query-block sampling (qb_count 0 = all) */
  void *workspace;
  size_t workspace_bytes;
} cf_attn_args_t;

typedef struct {
  uint64_t kv_blocks, pinned_blocks, pinned_block_uses, streamed_block_uses, bridge_slots, ukr_calls, fences;
  uint64_t cyc_total, cyc_pack, cyc_stage; /* ROI split: compute = total - pack - stage */
  size_t kv_bytes_per_head, spm_bytes, br, bc;
  unsigned spm_ways_used;
} cf_attn_stats_t;
#define CF_ATTN_DEFAULT_SPM_WAYS 4u
#define CF_ATTN_BR_DEFAULT 64u

int cf_attn_run(const cf_attn_args_t *a, cf_attn_stats_t *st);
size_t cf_attn_workspace_bytes(const cf_attn_args_t *a, unsigned vlenb);
/* FP64 oracle for output row i of head h: out[d] */
void cf_attn_ref_row(const uint16_t *Q, const uint16_t *K, const uint16_t *V, size_t T, size_t d, size_t h,
                     size_t i, double *out, double *scratch_T);

/* ---- SW-009 verification (registry tolerances via cf_registry_gen.h) ----------------------------- */
typedef enum { CF_TOL_EXACT_BITWISE = 0, CF_TOL_FP32_WIDENING = 1, CF_TOL_FP16_ACCUM = 2 } cf_tol_policy_t;
typedef struct {
  cf_tol_policy_t policy;
  double atol, rtol, frob_max, guard;
  double abs_err, rel_err, diff_sq, ref_sq, frob;
  uint64_t n, failing, nan_inf;
  int pass;
} cf_check_t;
const char *cf_tol_policy_name(cf_tol_policy_t p);
void cf_check_init(cf_check_t *c, cf_tol_policy_t p, size_t K);
void cf_check_add(cf_check_t *c, uint16_t out, double ref);
void cf_check_add_exact(cf_check_t *c, uint16_t out, uint16_t ref);
void cf_check_finish(cf_check_t *c);

#endif /* CF_KERNELS_H */
