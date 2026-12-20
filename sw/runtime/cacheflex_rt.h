/*
 * cacheflex_rt.h - CacheFlex guest runtime (ISA_ABI_SPEC.md section 5, COMPILER_SW_SPEC.md section 3).
 *
 * The frozen API (cf_query_caps, cf_spm_alloc/release/copy_in/copy_out/load_vector/store_vector/
 * fence, cf_gemm_fp16, cf_attention_fp16), cf_caps_t (32 bytes, 8 x u32), cf_spm_handle_t, the
 * CF_ERR_* codes and CF_CAP_* flags all come from the generated contracts/generated/
 * cacheflex_runtime.h; this header adds the bare-metal plumbing (monitor calls, handle windows)
 * and, for privileged objects only (CF_PRIVILEGED), the OSK-012 SPM context-switch helpers.
 *
 * Baseline builds (CF_VARIANT_CF = 0) contain no SPM instruction: every cf_spm_* call returns
 * CF_ERR_NOTSUP and cf_query_caps() reports spm_isa_version = 0 without CF_CAP_SPM (SW-001..004).
 */
#ifndef CACHEFLEX_RT_H
#define CACHEFLEX_RT_H

#include <stddef.h>
#include <stdint.h>

#include "cacheflex_intrinsics.h"
#include "cacheflex_runtime.h"
#include "monitor_abi.h"

#ifdef __cplusplus
extern "C" {
#endif

#define CF_RT_MAX_HANDLES 8u

/* Monitor call (ecall on the guest; direct dispatch into the monitor services on the host model). */
long cf_mcall(long n, uint64_t a0, uint64_t a1, uint64_t a2, uint64_t *val);
void cf_exit(int code) __attribute__((noreturn));

/* Cached capability record (first call queries the monitor).  NULL on failure. */
const cf_caps_t *cf_rt_caps(void);

/* Absolute SPM offset and size of a live handle's window (for kernels that issue spm_* directly
 * with intrinsics; runtime spm_off arguments are always relative to this window). */
int cf_spm_window(cf_spm_handle_t h, uint64_t *abs_off, uint64_t *bytes);

/* Human-readable error name for logs. */
const char *cf_strerror(int err);

#if defined(CF_PRIVILEGED)
/* ---------------------- OSK-012 SPM context-switch helpers (S/M only) ---------------------- */
typedef struct {
  uint32_t owner_id;        /* saved spm_ctl.OWNER_ID */
  uint8_t enable;           /* saved spm_ctl.ENABLE */
  uint8_t preserve_default; /* saved spm_ctl.PRESERVE_DEFAULT */
  uint8_t way_mask;         /* this context's ways: from the thread's SPM descriptor, never ACTIVE_WAYS */
  uint8_t spilled;          /* 1 = ways spilled to backing and returned; 0 = retained */
  uint8_t latched_faults;   /* OR of FAULTS[39:32] seen at save points */
  uint8_t valid;
  uint8_t pad[2];
  uint64_t base, bound;     /* saved spm_base / spm_bound */
  uint64_t backing;         /* saved spm_backing_ptr (physical) */
  void *backing_kva;        /* kernel/monitor mapping of the backing buffer (== backing on bare metal) */
} cf_spm_ctx_t;

/* Save the outgoing context at a drained boundary.  spill = 1: zero-fill the in-window backing
 * lines, fence, then spm_deallocate(ctx->way_mask | PRESERVE); spill = 0: retain the ways. */
int cf_spm_ctx_save(cf_spm_ctx_t *ctx, int spill);
/* Restore an incoming context (retained: no spm_allocate/refill; spilled: spm_allocate, install
 * OWNER_ID + ENABLE = 1 before the in-window spm_cp refill, drain PENDING_BRIDGES == 0, then the
 * saved ENABLE).  Verifies the isolation invariants before returning CF_OK. */
int cf_spm_ctx_restore(cf_spm_ctx_t *ctx);
/* fence + poll spm_status.PENDING_BRIDGES == 0 (CF_ERR_TIMEDOUT after max_polls polls). */
int cf_spm_drain_bridges(uint64_t max_polls);
/* Invariants: OWNER_ID == ctx->owner_id, way_mask within ACTIVE_WAYS, window inside way_mask. */
int cf_spm_ctx_verify(const cf_spm_ctx_t *ctx);

/* Guarded execution of privileged ops: a synchronous spm_fault / illegal_instruction taken between
 * begin and end is recorded and skipped instead of being fatal (implemented by the platform:
 * sw/firmware/trap_monitor.c on the guest, the host model harness on x86). */
typedef struct {
  int hit;
  uint64_t cause, tval;
} cf_priv_fault_t;
void cf_priv_guard_begin(void);
int cf_priv_guard_end(cf_priv_fault_t *f);
#endif /* CF_PRIVILEGED */

#ifdef __cplusplus
}
#endif

#endif /* CACHEFLEX_RT_H */
