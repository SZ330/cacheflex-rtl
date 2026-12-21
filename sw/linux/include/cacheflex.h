/*
 * libcacheflex - CacheFlex runtime API for RV64 Linux user programs (ISA_ABI_SPEC.md §5,
 * COMPILER_SW_SPEC.md §3 SW-001..004 / CC-020, ABI-LNX-01..03).
 *
 * The function set and the error codes are the generated runtime contract
 * (contracts/generated/cacheflex_runtime.h); on Linux every privileged step goes through
 * the /dev/cacheflex ioctl UAPI (contracts/generated/cacheflex_uapi.h).  Errors are the
 * negative CF_ERR_* (= -errno) values.  Without CacheFlex hardware every call except
 * cf_query_caps() returns CF_ERR_NOTSUP (fail closed); a kernel without the driver
 * (no /dev/cacheflex) makes cf_query_caps() return CF_ERR_NOTSUP too.
 */
#ifndef LIBCACHEFLEX_H
#define LIBCACHEFLEX_H

#include "cacheflex_runtime.h"

#ifdef __cplusplus
extern "C" {
#endif

/* libcacheflex version (SONAME libcacheflex.so.1) and the UAPI it was built against */
#define CF_LIB_VERSION 0x00010000u

/* The /dev/cacheflex fd libcacheflex uses (opened O_RDWR | O_CLOEXEC on first use), or a
 * negative CF_ERR_* value.  Exposed for tests (fork/exec policy, raw ioctl checks). */
int cf_dev_fd(void);
/* Close the cached fd (all handles are released by the driver, discard). */
void cf_dev_close(void);

/* CF_IOC_STATUS for a handle (0 = device-wide counters only). */
int cf_spm_status(cf_spm_handle_t h, struct cf_ioc_status *st);

/* Raw ioctl with an explicit UAPI version word (LNX-T16 version-mismatch tests). */
int cf_ioctl_raw(unsigned long cmd, void *arg);

const char *cf_strerror(int err);

#ifdef __cplusplus
}
#endif
#endif /* LIBCACHEFLEX_H */
