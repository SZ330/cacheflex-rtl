/*
 * cf_app.h - shared plumbing of the guest benchmark programs (gemm_bench, attn_bench, l2_microbench,
 * cf_selftest): run parameters, machine-readable result lines and input generation.
 *
 * Parameters: every parameter has a compile-time default (-DCF_<NAME>=...).  Board images (CF_RUN_PARAMS = 1)
 * take overrides from the run parameter block the host writes before START (host/include/u50_result_fmt.h),
 * the host model (CF_HOST_EMU) from the environment variable of the same name.  Results are printed
 * as one line per measurement: "CFRES {json}" (parsed by tests/sw and by the receipt tooling).
 */
#ifndef CF_APP_H
#define CF_APP_H

#include <stddef.h>
#include <stdint.h>

#include "cacheflex_rt.h"
#include "cf_util.h"

#ifndef CF_ENV_NAME
#define CF_ENV_NAME "rtl_sim"
#endif
#ifndef CF_SEED
#define CF_SEED 0x5EEDC0DEull
#endif

uint64_t cf_app_param(const char *name, uint64_t dflt);
const char *cf_app_env(void);
unsigned cf_app_vlen_bits(void);
/* host model: write bytes to $CF_DUMP_DIR/<name>.bin (no-op on the guest and without CF_DUMP_DIR) */
void cf_app_dump(const char *name, const void *p, size_t bytes);

/* Raw results for the independent host oracle (HOST-ORACLE-01, format: host/include/u50_result_fmt.h).
 * Board images (CF_RESULT_EXPORT = 1) write them into the host-configured result buffer; the host model
 * writes the same image to $CF_RESULT_FILE; simulation images skip it.  rows x row_bytes are copied densely
 * from a source with the given stride.  A section that does not fit is counted in the header, and the host
 * then rejects the run. */
void cf_app_export_begin(void);
void cf_app_export(const char *name, uint32_t kind, uint32_t elem_bytes, const void *p, size_t rows, size_t row_bytes,
                   size_t stride_bytes, const uint64_t dims[6]);
void cf_app_export_end(void);
void *cf_app_alloc(size_t bytes);

/* Result classification (result_schema.enumerations.classification) of a measurement on the running
 * hardware profile: the profile's registry default_classification for a complete run; a sampled run is
 * PROJECT_EXTENSION (CD-012, its scope is in the result line's ROI fields) unless the profile is
 * DIAGNOSTIC_BRINGUP.  It never stands for the canonical workload row, which stays NOT_RUN. */
const char *cf_app_classification(int complete);

/* uniform header line with build/caps provenance (SW-T02) */
void cf_app_banner(const char *prog);

#endif /* CF_APP_H */
