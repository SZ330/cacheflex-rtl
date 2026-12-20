/*
 * monitor.h - internal interface between the monitor services (monitor_svc.c, shared by the guest
 * and the host model) and the platform layer (trap_monitor.c on the guest, the host harness).
 */
#ifndef CF_MONITOR_H
#define CF_MONITOR_H

#include <stddef.h>
#include <stdint.h>

#include "cacheflex_runtime.h"
#include "monitor_abi.h"

typedef struct {
  uint32_t vlenb;            /* csrr vlenb */
  uint32_t hw_profile_code;  /* (mode << 8) | log2(vlen_bits), mode from the CacheFlex probe */
  int cf_present;            /* spm_status readable and consistent (CF builds only) */
  int fp16_vector;           /* e16 vfwcvt / vfwmacc / vfncvt probe gave the exact results */
  uint64_t spm_status;       /* spm_status at boot (0 when absent) */
} cf_mon_hwinfo_t;

const cf_mon_hwinfo_t *cf_platform_hwinfo(void);
void cf_platform_write(const char *s, size_t n);
void cf_platform_exit(long code) __attribute__((noreturn));
long cf_platform_expect_trap(uint64_t cause);
long cf_platform_trap_result(cf_mon_trap_record_t *out);
int cf_platform_user_range_ok(uintptr_t p, size_t n);
/* Base of the per-context SPM spill-backing pool (4 KiB aligned, CF_MON_MAX_CONTEXTS x L2 bytes):
 * the registry CF_SPILL_BACKING region on the guest, a host buffer in the host model. */
uintptr_t cf_platform_backing_base(void);

/* monitor services */
long cf_mon_dispatch(long n, uint64_t a0, uint64_t a1, uint64_t a2, uint64_t *val);
void cf_mon_reset(void);
/* SW-010..013: halt-path SPM cleanup (every platform exit, before DONE / TRAPPED is published).
 * Returns nonzero if the SPM could not be released; *released = ways returned to the cache. */
int cf_mon_spm_teardown(uint8_t *released);
#define CF_EXIT_SPM_TEARDOWN 0x301 /* exit code of an otherwise passing run whose SPM teardown failed */
/* BE-01 / IC-001 boot gate (guest cf_fw_main, host model main): NULL when the probed hart runs the image
 * of ABI stamp `st` - stamp magic and ABI major, VLEN, (CF) hardware profile, and FP16 vector arithmetic,
 * which every BL and CF kernel uses - else why the monitor fails closed (MISMATCH) before guest entry. */
const char *cf_mon_boot_mismatch(const cf_abi_stamp_t *st, const cf_mon_hwinfo_t *hw);
int cf_mon_printf(const char *fmt, ...) __attribute__((format(printf, 1, 2)));

#endif /* CF_MONITOR_H */
