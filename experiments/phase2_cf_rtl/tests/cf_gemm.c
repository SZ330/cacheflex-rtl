// Phase-2 RTL FP16 GEMM image (BENCHMARK_PERF_SPEC.md section 2 W1-W7 / CD-012, VERIFICATION_SPEC SIM-T11,
// SIM-T12, IT-113): the shared SW kernel cf_gemm_run (sw/kernels/gemm_fp16.c, output-stationary register-blocked
// vfwmacc microkernel, FP32 accumulation of exact FP16 products) on the rtl_sim sampled ROI of one workload
// (scripts/p2workloads.py: gemm_bench's gemm_roi on the true strides, canonical seeded inputs).
//   BL build (CF_VARIANT_CF = 0, Phase-1 BL simulator): RVV_BL.
//   CF build (same source, CacheFlex simulator): RVV_BL then RVV_CF in one binary - identical operation order, the
//   B blocks staged in SPM (spm_cp / spm_st) and read by the microkernel with spm_ld.
// Kernel cycles (mcycle around cf_gemm_run and the kernel's own ROI split) are measured apart from every check.
// Every output element of the ROI is logged (CF_REC_WORKLOAD) and judged by scripts/p2numeric.py against the FP64
// oracle (SW-009) and bitwise between modes and between the BL and CF simulators; the image itself checks the
// return codes, the sentinel band around the ROI (no stray writes) and RVV_BL == RVV_CF.
#include "cf_kernels.h"
#include "cf_util.h"
#include "cf_sw_platform.h"
#include CF_WL_HEADER

#define SENTINEL 0x7C01u   // signalling-NaN pattern (gemm_bench): never produced by the kernels

static uint64_t stray_writes(const uint16_t *C, size_t rows, size_t cols, size_t ldc) {
  uint64_t bad = 0;
  for (size_t i = 0; i < rows; i++)
    for (size_t j = 0; j < cols; j++) {
      int inside = i < WL_RM && j < WL_RN;
      bad += inside ? C[i * ldc + j] == SENTINEL : C[i * ldc + j] != SENTINEL;
    }
  return bad;
}

int main(void) {
  static const unsigned modes[2] = {CF_ALGO_RVV_BL, CF_ALGO_RVV_CF};
  const size_t lda = WL_K, ldb = WL_N, ldc = WL_N;
  const size_t crows = CF_MIN((size_t)WL_M, (size_t)WL_RM + 1u), ccols = CF_MIN(ldc, (size_t)WL_RN + 64u);
  uint16_t *A, *B, *C[2] = {0, 0};
  cf_rt_init(P1_TEST_ID);
  const unsigned vlenb = (unsigned)cf_read_vlenb();
  p1_printf("[cf] gemm %s VLEN=%d vlenb=%u full %dx%dx%d roi %dx%dx%d (divisor %d) variant=%s\n", WL_ID, VLEN_BITS,
            vlenb, WL_M, WL_N, WL_K, WL_RM, WL_RN, WL_RK, WL_DIV, CF_VARIANT_CF ? "CF" : "BL");
  P1_CHECK(cf_sw_init(), "SW platform probe (FP16 vector ops / CacheFlex presence)");
  cf_case("SIM-T12/gemm_" WL_ID);
  // operands on the true strides; the ROI values come from the generated canonical stream
  A = (uint16_t *)cf_heap_alloc(((size_t)WL_RM * lda + 64u) * 2u, 64);
  B = (uint16_t *)cf_heap_alloc(((size_t)WL_RK * ldb + 64u) * 2u, 64);
  P1_CHECK(A && B, "operand allocation");
  for (size_t i = 0; i < WL_RM; i++) p1_memcpy(A + i * lda, wl_A + i * WL_RK, WL_RK * 2u);
  for (size_t p = 0; p < WL_RK; p++) p1_memcpy(B + p * ldb, wl_B + p * WL_RN, WL_RN * 2u);
  __asm__ volatile("fence rw, rw" ::: "memory");

  for (unsigned m = 0; m < (CF_VARIANT_CF ? 2u : 1u); m++) {
    cf_gemm_tiles_t t;
    cf_gemm_stats_t st;
    cf_gemm_args_t ga;
    int rc = cf_gemm_default_tiles(modes[m], vlenb, WL_SPM_WAYS, WL_RM, WL_RN, WL_RK, &t);
    P1_CHECK(rc == CF_OK, "%s tiles rc=%d", cf_mode_name(modes[m]), rc);
    C[m] = (uint16_t *)cf_heap_alloc((crows * ldc + 64u) * 2u, 64);
    for (size_t i = 0; i < crows; i++)
      for (size_t j = 0; j < ccols; j++) C[m][i * ldc + j] = SENTINEL;
    __builtin_memset(&ga, 0, sizeof(ga));
    __builtin_memset(&st, 0, sizeof(st));
    ga.A = A;
    ga.B = B;
    ga.C = C[m];
    ga.M = WL_RM;
    ga.N = WL_RN;
    ga.K = WL_RK;
    ga.lda = lda;
    ga.ldb = ldb;
    ga.ldc = ldc;
    ga.mode = modes[m];
    ga.tiles = &t;
    ga.spm_ways = WL_SPM_WAYS;
    __asm__ volatile("fence rw, rw" ::: "memory");
    uint64_t c0 = p1_rdcycle(), i0 = p1_rdinstret();
    if (rc == CF_OK) rc = cf_gemm_run(&ga, &st);
    uint64_t c1 = p1_rdcycle(), i1 = p1_rdinstret();
    uint64_t stray = stray_writes(C[m], crows, ccols, ldc);
    P1_CHECK(rc == CF_OK, "%s cf_gemm_run rc=%d", cf_mode_name(modes[m]), rc);
    P1_CHECK(stray == 0, "%s: %lu stray/missing writes around the ROI", cf_mode_name(modes[m]),
             (unsigned long)stray);
    p1_printf("[cf] gemm %s %s rc=%d cycles=%lu roi=%lu pack_a=%lu stage_b=%lu ukr=%lu tiles mc=%lu nc=%lu kc=%lu "
              "mr=%lu nr=%lu spm_ways=%u\n",
              WL_ID, cf_mode_name(modes[m]), rc, (unsigned long)(c1 - c0), (unsigned long)st.cyc_total,
              (unsigned long)st.cyc_pack_a, (unsigned long)st.cyc_stage_b, (unsigned long)st.ukr_calls,
              (unsigned long)st.tiles.mc, (unsigned long)st.tiles.nc, (unsigned long)st.tiles.kc,
              (unsigned long)st.tiles.mr, (unsigned long)st.tiles.nr, st.spm_ways_used);
    p1_rec_t *r = p1_out_rec(CF_REC_WORKLOAD, CF_WL_INFO_WORDS * 8u + (uint32_t)WL_RM * WL_RN * 2u);
    r->meta[0] = CF_WL_GEMM | (uint64_t)modes[m] << 8 | (uint64_t)(rc & 0xFF) << 24;
    r->meta[1] = c1 - c0;
    r->meta[2] = i1 - i0;
    r->meta[3] = stray;
    uint64_t *w = (uint64_t *)p1_rec_data(r);
    const uint64_t info[CF_WL_INFO_WORDS] = {
        WL_M, WL_N, WL_K, WL_RM, WL_RN, WL_RK, WL_DIV, lda, ldb, ldc,
        st.tiles.mc, st.tiles.nc, st.tiles.kc, st.tiles.mr, st.tiles.nr, st.spm_ways_used,
        st.cyc_total, st.cyc_pack_a, st.cyc_stage_b, st.blocks, st.ukr_calls, st.a_pack_elems,
        st.b_pack_rows, st.b_stage_rows_vec, st.b_stage_slots_bridge, st.fences, vlenb};
    for (unsigned k = 0; k < CF_WL_INFO_WORDS; k++) w[k] = info[k];
    uint16_t *o = (uint16_t *)(w + CF_WL_INFO_WORDS);
    for (size_t i = 0; i < WL_RM; i++) p1_memcpy(o + i * WL_RN, C[m] + i * ldc, WL_RN * 2u);
  }
#if CF_VARIANT_CF
  cf_case("SIM-T11/gemm_" WL_ID "_bl_cf_bitwise");
  uint64_t diff = 0;
  for (size_t i = 0; i < WL_RM; i++)
    for (size_t j = 0; j < WL_RN; j++) diff += C[0][i * ldc + j] != C[1][i * ldc + j];
  P1_CHECK(diff == 0, "RVV_BL vs RVV_CF: %lu elements differ", (unsigned long)diff);
#endif
  P1_CHECK(cf_sw_teardown() == 0, "SPM teardown");
  cf_end();
  return p1_finish("cf_gemm_" WL_ID);
}
