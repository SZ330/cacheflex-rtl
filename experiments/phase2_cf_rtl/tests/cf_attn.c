// Phase-2 RTL FP16 attention image (BENCHMARK_PERF_SPEC.md section 2 attention / CD-T08, VERIFICATION_SPEC
// SIM-T11, SIM-T12, IT-114): the shared SW kernel cf_attn_run (sw/kernels/attention_fp16.c) in UNFUSED_ATTN and
// FUSED_FLASH_ATTN, on a canonical configuration sampled by scripts/p2workloads.py ATTN_RTL (query-block sampling:
// every K/V block is still streamed / pinned for each computed query block).
//   WL_ALGOS (bit 0 UNFUSED_ATTN, bit 1 FUSED_FLASH_ATTN) selects the algorithms of the image.
//   BL build (CF_VARIANT_CF = 0, Phase-1 BL simulator): RVV_BL.   CF build: the modes of WL_CF_MODES (bit 0 RVV_BL,
//   bit 1 RVV_CF: K/V blocks pinned in SPM), same binary.
// Every computed output row is logged (CF_REC_WORKLOAD) and judged by scripts/p2numeric.py (FP64 oracle, SW-009,
// reduction length max(head_dim, tokens); bitwise between modes / simulators); the image checks return codes,
// untouched unselected rows and RVV_BL == RVV_CF per algorithm.
#include "cf_kernels.h"
#include "cf_util.h"
#include "cf_sw_platform.h"
#include CF_WL_HEADER

#ifndef WL_ALGOS
#define WL_ALGOS 3u
#endif
#ifndef WL_CF_MODES
#define WL_CF_MODES 3u
#endif

#define NQB ((WL_T + WL_BR - 1) / WL_BR)
#define NSEL (WL_QBLOCKS < NQB ? WL_QBLOCKS * WL_BR : WL_T)   // first blocks (qb_first = 0, qb_step = NQB / qblocks)

static int row_selected(size_t i) {
  if (WL_QBLOCKS >= NQB) return 1;
  size_t b = i / WL_BR, step = NQB / WL_QBLOCKS;
  return b % step == 0 && b / step < WL_QBLOCKS;
}

int main(void) {
  static const unsigned modes[2] = {CF_ALGO_RVV_BL, CF_ALGO_RVV_CF};
  const size_t n = (size_t)WL_H * WL_T * WL_D;
  uint16_t *O[2][2] = {{0, 0}, {0, 0}};
  cf_rt_init(P1_TEST_ID);
  const unsigned vlenb = (unsigned)cf_read_vlenb();
  p1_printf("[cf] attention %s VLEN=%d vlenb=%u T=%d H=%d d=%d br=%d qblocks=%d rows=%d variant=%s algos=%u modes=%u\n",
            WL_ID, VLEN_BITS, vlenb, WL_T, WL_H, WL_D, WL_BR, WL_QBLOCKS, NSEL, CF_VARIANT_CF ? "CF" : "BL",
            (unsigned)WL_ALGOS, CF_VARIANT_CF ? (unsigned)WL_CF_MODES : 1u);
  P1_CHECK(cf_sw_init(), "SW platform probe (FP16 vector ops / CacheFlex presence)");
  P1_CHECK(NQB % (WL_QBLOCKS < NQB ? WL_QBLOCKS : 1) == 0 || WL_QBLOCKS >= NQB, "query-block sampling layout");
  for (unsigned f = 0; f < 2; f++) {
    if (!((WL_ALGOS >> f) & 1u)) continue;
    cf_case(f ? "SIM-T12/attention_fused" : "SIM-T12/attention_unfused");
    for (unsigned m = 0; m < 2; m++) {
      if (!(CF_VARIANT_CF ? (WL_CF_MODES >> m) & 1u : m == 0)) continue;
      cf_attn_args_t a;
      cf_attn_stats_t st;
      __builtin_memset(&a, 0, sizeof(a));
      __builtin_memset(&st, 0, sizeof(st));
      O[f][m] = (uint16_t *)cf_heap_alloc(n * 2u + 128u, 64);
      P1_CHECK(O[f][m] != 0, "output allocation");
      __builtin_memset(O[f][m], 0xFF, n * 2u);
      a.Q = wl_Q;
      a.K = wl_K;
      a.V = wl_V;
      a.O = O[f][m];
      a.T = WL_T;
      a.H = WL_H;
      a.d = WL_D;
      a.br = WL_BR;
      a.spm_ways = WL_SPM_WAYS;
      if (WL_QBLOCKS < NQB) {
        a.qb_first = 0;
        a.qb_count = WL_QBLOCKS;
        a.qb_step = NQB / WL_QBLOCKS;
      }
      a.mode = modes[m];
      a.fused = f;
      __asm__ volatile("fence rw, rw" ::: "memory");
      uint64_t c0 = p1_rdcycle(), i0 = p1_rdinstret();
      int rc = cf_attn_run(&a, &st);
      uint64_t c1 = p1_rdcycle(), i1 = p1_rdinstret();
      uint64_t stray = 0;
      for (size_t h = 0; h < WL_H; h++)
        for (size_t i = 0; i < WL_T; i++)
          if (!row_selected(i))
            for (size_t k = 0; k < WL_D; k++) stray += O[f][m][(h * WL_T + i) * WL_D + k] != 0xFFFFu;
      P1_CHECK(rc == CF_OK, "%s %s cf_attn_run rc=%d", f ? "fused" : "unfused", cf_mode_name(modes[m]), rc);
      P1_CHECK(stray == 0, "%s %s: %lu writes outside the computed rows", f ? "fused" : "unfused",
               cf_mode_name(modes[m]), (unsigned long)stray);
      p1_printf("[cf] attention %s %s rc=%d cycles=%lu roi=%lu pack=%lu stage=%lu ukr=%lu br=%lu bc=%lu kv_blocks=%lu "
                "pinned=%lu spm_ways=%u\n",
                f ? "FUSED_FLASH_ATTN" : "UNFUSED_ATTN", cf_mode_name(modes[m]), rc, (unsigned long)(c1 - c0),
                (unsigned long)st.cyc_total, (unsigned long)st.cyc_pack, (unsigned long)st.cyc_stage,
                (unsigned long)st.ukr_calls, (unsigned long)st.br, (unsigned long)st.bc, (unsigned long)st.kv_blocks,
                (unsigned long)st.pinned_blocks, st.spm_ways_used);
      p1_rec_t *r = p1_out_rec(CF_REC_WORKLOAD, CF_WL_INFO_WORDS * 8u + (uint32_t)WL_H * NSEL * WL_D * 2u);
      r->meta[0] = CF_WL_ATTN | (uint64_t)modes[m] << 8 | (uint64_t)f << 16 | (uint64_t)(rc & 0xFF) << 24;
      r->meta[1] = c1 - c0;
      r->meta[2] = i1 - i0;
      r->meta[3] = stray;
      uint64_t *w = (uint64_t *)p1_rec_data(r);
      const uint64_t info[CF_WL_INFO_WORDS] = {
          WL_T, WL_H, WL_D, WL_BR, WL_QBLOCKS, NSEL, st.br, st.bc, st.kv_blocks, st.pinned_blocks,
          st.pinned_block_uses, st.streamed_block_uses, st.bridge_slots, st.ukr_calls, st.fences, st.cyc_total,
          st.cyc_pack, st.cyc_stage, st.kv_bytes_per_head, st.spm_bytes, st.spm_ways_used, vlenb};
      for (unsigned k = 0; k < CF_WL_INFO_WORDS; k++) w[k] = info[k];
      uint16_t *o = (uint16_t *)(w + CF_WL_INFO_WORDS);
      for (size_t h = 0, s = 0; h < WL_H; h++)
        for (size_t i = 0; i < WL_T; i++)
          if (row_selected(i)) p1_memcpy(o + (s++) * WL_D, O[f][m] + (h * WL_T + i) * WL_D, WL_D * 2u);
    }
#if CF_VARIANT_CF
    if ((WL_CF_MODES & 3u) == 3u) {
      uint64_t diff = 0;
      for (size_t e = 0; e < n; e++) diff += O[f][0][e] != O[f][1][e];
      P1_CHECK(diff == 0, "%s RVV_BL vs RVV_CF: %lu elements differ", f ? "fused" : "unfused", (unsigned long)diff);
    }
#endif
  }
  P1_CHECK(cf_sw_teardown() == 0, "SPM teardown");
  cf_end();
  return p1_finish("cf_attn_" WL_ID);
}
