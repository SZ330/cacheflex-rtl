// Phase-2 RTL images built on the CacheFlex SW stack (tests/cf_gemm.c, tests/cf_attn.c, cf_sw_platform.c).
//
// These files include the SW headers (sw/runtime/cacheflex_rt.h -> sw/compiler/cacheflex_intrinsics.h), whose
// cf_spm_* intrinsics share names with the P2 test wrappers of tests/common/cf_rt.h, so they see the P2 runtime
// only through this view (same objects, declarations kept identical to cf_rt.h).
#ifndef CF_SW_PLATFORM_H
#define CF_SW_PLATFORM_H

#include <stdint.h>
#include "p1_rt.h"

#define CF_SW_STR_(x) #x
#define CF_SW_STR(x) CF_SW_STR_(x)

// ---- tests/common/cf_rt.h view -------------------------------------------------------------------------------
void cf_rt_init(uint64_t test_id);
typedef struct {
  uint64_t count;
  uint64_t cause, tval, epc, vstart, to, insn;
} cf_trap_t;
extern volatile cf_trap_t cf_trap;
extern volatile int cf_trap_fatal;
extern int (*cf_mcall_hook)(uint64_t *f);
void cf_case(const char *name);
#define cf_end() cf_case("(end)")
void cf_note(uint64_t a, uint64_t b, uint64_t c, uint64_t d);

// ---- SW stack platform ------------------------------------------------------------------------------------
// install the monitor-call service, probe the hardware like the guest firmware, reset the monitor; returns 1
// when the hart can run the image (FP16 vector ops exact; CF builds: CacheFlex present and consistent)
int cf_sw_init(void);
// halt-path SPM release (SW-010..013); 0 on success
int cf_sw_teardown(void);

// ---- workload result records (scripts/p2numeric.py) ------------------------------------------------------------
// one record per kernel run: meta[0] = kind | mode << 8 | fused << 16 | (rc & 0xFF) << 24,
// meta[1] = mcycle around cf_*_run, meta[2] = minstret around it, meta[3..6] = record-specific;
// data = CF_WL_INFO_WORDS u64 info words, then the output elements (FP16 bits)
#define CF_REC_WORKLOAD 10u
#define CF_WL_GEMM 1u
#define CF_WL_ATTN 2u
#define CF_WL_INFO_WORDS 32u

#endif /* CF_SW_PLATFORM_H */
