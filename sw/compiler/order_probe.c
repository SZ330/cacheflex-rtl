/*
 * order_probe.c - CC-T06 probe: bridge / fence / alias ordering must survive -O3.
 *
 * tests/sw compiles this file at -O0 and -O3 and compares the per-function sequence of memory,
 * fence and CacheFlex instructions with the golden trace in tests/sw/golden/order_probe.trace:
 *  - probe_store_cp:   the store that produces the line precedes spm_cp, the later store follows it
 *                      (no dead-store elimination or sinking across the bridge);
 *  - probe_wb_fence_load: the load after spm_wb + fence is re-executed (not CSE'd with the load
 *                      before the bridge, not hoisted above the fence);
 *  - probe_double_cp:  two identical spm_cp both remain (side effects, never CSE'd);
 *  - probe_st_ld:      spm_st then spm_ld of the same SPM offset keep their order;
 *  - probe_cp_fence_ld: spm_cp, fence, then spm_ld of the staged slot.
 */
#include <stdint.h>

#include "cacheflex_intrinsics.h"

#if !CF_VARIANT_CF
#error "order_probe.c is a CF (user) object"
#endif

void probe_store_cp(uint64_t *line, uint64_t off, uint64_t v) {
  line[0] = v;
  cf_spm_cp(line, off);
  line[0] = v + 1u;
}

uint64_t probe_wb_fence_load(uint64_t *line, uint64_t off) {
  uint64_t before = line[0];
  cf_spm_wb(off, line);
  cf_fence_rw();
  return before + line[0];
}

void probe_double_cp(const uint64_t *line, uint64_t off) {
  cf_spm_cp(line, off);
  cf_spm_cp(line, off);
}

void probe_st_ld(void *dst, const void *src, uint64_t off) {
  cf_spm_st_bytes(off, src, 16);
  cf_spm_ld_bytes(dst, off, 16);
}

void probe_cp_fence_ld(void *dst, const uint64_t *line, uint64_t off) {
  cf_spm_cp(line, off);
  cf_fence_rw();
  cf_spm_ld_bytes(dst, off, 16);
}
