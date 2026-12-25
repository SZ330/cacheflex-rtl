/*
 * mb_telemetry.h - guest telemetry block "CFGT" of the U50 mailbox page (host/include/u50_mailbox_ext.h).
 *
 * The host registers count SPM reads and writes but no bridge transfers, so a guest publishes them itself before
 * DONE / TRAPPED; without the block a run on a CacheFlex card can never be reported as PASS.  The numbers are
 * operations the software issued (perf_counters.h), not hardware events.
 */
#ifndef CF_MB_TELEMETRY_H
#define CF_MB_TELEMETRY_H

#include "mailbox.h"
#include "u50_mailbox_ext.h"

static inline void cf_mb_publish_telemetry(uint64_t spm_bridge_ops, uint64_t spm_lsq_ops) {
  cf_mb_write64(U50_MB_TELEM_OFFSET + U50_MB_TELEM_SPM_BRIDGE_OPS, spm_bridge_ops);
  cf_mb_write64(U50_MB_TELEM_OFFSET + U50_MB_TELEM_SPM_LSQ_OPS, spm_lsq_ops);
  cf_mb_write32(U50_MB_TELEM_OFFSET + U50_MB_TELEM_VERSION_OFF, U50_MB_TELEM_VERSION);
  cf_mb_write32(U50_MB_TELEM_OFFSET + U50_MB_TELEM_MAGIC_OFF, U50_MB_TELEM_MAGIC);
}

#endif /* CF_MB_TELEMETRY_H */
