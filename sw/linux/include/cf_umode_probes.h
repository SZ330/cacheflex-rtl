/*
 * The CacheFlex management instructions and supervisor CSR accesses that must raise an
 * illegal-instruction trap in user mode (ISA_ABI_SPEC.md sections 4 and 5 ABI-LNX-04, ISA-01, ABI-03).
 *
 * One table for two programs: sw/linux/tests/cf_uapi_test.c runs it as a Linux user process and
 * experiments/phase3_linux/diag/umode_cf_trap.c runs it on the bare RTL.  The words are data.  Each program copies
 * them into an executable buffer at run time, so no ELF of the normal-L2 guest contains a CacheFlex instruction
 * (BE-07, checked by scan_insns.py).
 *
 * Operands: rd = a0, rs1 = a1, rs2 = a2.  The callers pass a1 = a2 = 0, so that an access that wrongly completes
 * on CacheFlex hardware would only clear state.
 */
#ifndef CF_UMODE_PROBES_H
#define CF_UMODE_PROBES_H

#include <stdint.h>

#include "cacheflex_isa.h"

#define CF_PROBE_CSRR(csr) ((uint32_t)((csr) << 20 | 2u << 12 | 10u << 7 | 0x73u))		/* csrrs a0, csr, x0 */
#define CF_PROBE_CSRW(csr) ((uint32_t)((csr) << 20 | 11u << 15 | 1u << 12 | 10u << 7 | 0x73u))	/* csrrw a0, csr, a1 */

struct cf_umode_probe {
	uint32_t insn;
	const char *name;
};

#define CF_UMODE_NUM_INSNS 3	/* the first entries are instructions, the others CSR accesses */
static const struct cf_umode_probe cf_umode_probes[] = {
	{ CF_ENCODE_SPM_CONFIG(11, 12), "spm_config" },
	{ CF_ENCODE_SPM_ALLOCATE(10, 11), "spm_allocate" },
	{ CF_ENCODE_SPM_DEALLOCATE(10, 11), "spm_deallocate" },
	{ CF_PROBE_CSRR(CF_CSR_SPM_CTL), "csrr_spm_ctl" },
	{ CF_PROBE_CSRW(CF_CSR_SPM_CTL), "csrw_spm_ctl" },
	{ CF_PROBE_CSRR(CF_CSR_SPM_BASE), "csrr_spm_base" },
	{ CF_PROBE_CSRW(CF_CSR_SPM_BASE), "csrw_spm_base" },
	{ CF_PROBE_CSRR(CF_CSR_SPM_BOUND), "csrr_spm_bound" },
	{ CF_PROBE_CSRW(CF_CSR_SPM_BOUND), "csrw_spm_bound" },
	{ CF_PROBE_CSRR(CF_CSR_SPM_BACKING_PTR), "csrr_spm_backing_ptr" },
	{ CF_PROBE_CSRW(CF_CSR_SPM_BACKING_PTR), "csrw_spm_backing_ptr" },
	{ CF_PROBE_CSRR(CF_CSR_SPM_STATUS), "csrr_spm_status" },
	{ CF_PROBE_CSRW(CF_CSR_SPM_STATUS), "csrw_spm_status" },
};
#define CF_UMODE_NUM_PROBES (sizeof(cf_umode_probes) / sizeof(cf_umode_probes[0]))
CF_STATIC_ASSERT(CF_UMODE_NUM_PROBES == 13, "3 instructions, a read and a write of 5 CSRs");

#endif
