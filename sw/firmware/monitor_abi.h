/*
 * monitor_abi.h - versioned bare-metal monitor-call ABI (FW-006..008, OSK-001..003).
 *
 * User-mode guest code never executes spm_config/spm_allocate/spm_deallocate or touches the
 * 0x5C0..0x5C4 CSRs; it asks the M-mode monitor with "ecall":
 *   a7 = call number, a0..a2 = arguments;  returns a0 = CF_OK or a negative CF_ERR_* code,
 *   a1 = call-specific value.
 * The same call numbers are dispatched by cf_mon_dispatch() on the host model (CF_HOST_EMU).
 */
#ifndef CF_MONITOR_ABI_H
#define CF_MONITOR_ABI_H

#ifndef __ASSEMBLER__
#include <stdint.h>
#endif

#define CF_MCALL_ABI_VERSION 0x00020000u /* (major << 16) | minor; 2.0: release names its grant */

#define CF_MCALL_GET_VERSION 0   /* -> a1 = CF_MCALL_ABI_VERSION */
#define CF_MCALL_EXIT 1          /* a0 = exit code (0 = PASS); never returns */
#define CF_MCALL_WRITE 2         /* a0 = buffer, a1 = length: console + mailbox log ring */
#define CF_MCALL_QUERY_CAPS 3    /* a0 = cf_caps_t * (in: abi_version of the caller) */
#define CF_MCALL_SPM_ALLOC 4     /* a0 = number of ways, a1 = cf_mon_spm_grant_t * (out) */
#define CF_MCALL_SPM_RELEASE 5   /* a0 = way mask, a1 = preserve (0 discard / 1 spill), a2 = grant_id;
                                    EPERM unless a2 is the current context's grant of exactly a0 */
#define CF_MCALL_SPM_STATUS 6    /* -> a1 = spm_status (RO CSR value) */
#define CF_MCALL_SPM_DRAIN 7     /* fence + wait spm_status.PENDING_BRIDGES == 0 */
#define CF_MCALL_CTX_SWITCH 8    /* a0 = incoming context slot, a1 = 1 spill / 0 retain outgoing;
                                    -> a1 = OWNER_ID of the context now current */
#define CF_MCALL_EXPECT_TRAP 9   /* a0 = cause expected from the next trapping user instruction (0 disarms) */
#define CF_MCALL_TRAP_RESULT 10  /* a0 = cf_mon_trap_record_t * (out); disarms */
#define CF_MCALL_SPM_CTL 11      /* -> a1 = spm_ctl (read-only snapshot for diagnostics) */
#define CF_MCALL_COUNT 12

#define CF_MON_MAX_CONTEXTS 4u   /* cooperative bare-metal contexts (slot 0 = boot context) */
#define CF_MON_OWNER_BASE 1u     /* OWNER_ID of context slot s = CF_MON_OWNER_BASE + s */

#ifndef __ASSEMBLER__
typedef struct {
  uint64_t way_mask;     /* absolute ways granted by this call */
  uint64_t spm_off;      /* absolute SPM offset of the grant (lowest granted way * way_bytes) */
  uint64_t bytes;        /* grant size (ways * way_bytes) */
  uint64_t owner_id;     /* spm_ctl.OWNER_ID tagging the caller's slots */
  uint64_t window_base;  /* spm_base after the call */
  uint64_t window_bound; /* spm_bound after the call */
  uint64_t grant_id;     /* owner generation of this grant (never 0, never reused): release names it */
} cf_mon_spm_grant_t;

typedef struct {
  uint64_t hit;    /* 1 if the armed trap was taken (and skipped) */
  uint64_t cause;  /* mcause */
  uint64_t epc;    /* mepc of the trapping instruction */
  uint64_t tval;   /* mtval */
} cf_mon_trap_record_t;
#endif /* __ASSEMBLER__ */

#endif /* CF_MONITOR_ABI_H */
