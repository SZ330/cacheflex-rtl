/*
 * u50_mock_guest.h - scripted guest programs understood by the mock backend.
 *
 * The mock backend models HREG-MAP-1 and guest DRAM; it has no RISC-V core.  A guest image whose
 * entry PC holds this 64-byte little-endian header ("CFMG") is executed as a scripted program so
 * the host protocol (DMA sync, START/DONE/FAULT, watchdog, mailbox, console ring, counters) can be
 * exercised end to end.  Any other entry word makes the mock core take an illegal-instruction trap
 * (mcause 2); the library refuses such images on the mock backend with U50_E_UNSUPPORTED.
 *
 * Layout (offsets in bytes):
 *   0  u32 magic        U50_MG_MAGIC
 *   4  u16 version      U50_MG_VERSION
 *   6  u16 op           U50_MG_OP_*
 *   8  u32 flags        U50_MG_F_*
 *  12  u32 vlen_bits    VLEN the guest was built for (0 = any); mismatch -> ERROR_CODE ABI_VLEN_MISMATCH
 *  16  u64 in_gpa       input buffer (guest physical)
 *  24  u64 in_size
 *  32  u64 work_cycles  modelled compute cycles before completion
 *  40  u32 arg          XOR key (XOR_COPY), mcause (TRAP), exit code (NOP / CONSOLE)
 *  44  u32 profile_code expected hardware_profile_code (0 = any)
 *  48  u64 aux          TRAP: faulting PC offset from entry; CONSOLE: console text length
 *  56  u32 text_off     CONSOLE: offset of the console text from the header start
 *  60  u32 reserved
 */
#ifndef U50_MOCK_GUEST_H
#define U50_MOCK_GUEST_H

#define U50_MG_MAGIC 0x474D4643u /* "CFMG" */
#define U50_MG_VERSION 1u
#define U50_MG_HEADER_BYTES 64u

#define U50_MG_OP_NOP 0u          /* complete after work_cycles with exit code arg */
#define U50_MG_OP_XOR_COPY 1u     /* result[i] = input[i] ^ key[i % 4] for min(in_size, RESULT_SIZE) */
#define U50_MG_OP_TRAP 2u         /* guest trap after work_cycles (FAULT, GUEST_TRAP, FAULT_PC) */
#define U50_MG_OP_HANG 3u         /* no forward progress: HEARTBEAT freezes, never DONE */
#define U50_MG_OP_CONSOLE 4u      /* stream console text into the HBM log ring, then finish */
#define U50_MG_OP_AXI_ERROR 5u    /* outgoing HBM request outside the DRAM window (HBM_AXI_ERROR) */
#define U50_MG_OP_SPM_FAULT 6u    /* SPM ownership fault (SPM_OWNER_FAULT) */
#define U50_MG_OP_SELFCHECK_FAIL 7u /* guest self-check failure (OUTPUT_CHECK_FAIL) */
#define U50_MG_OP_HANDOFF 8u      /* the guest's half of u50_handoff.h; arg: U50_MG_HO_* fault to make */

#define U50_MG_F_USE_SPM (1u << 0)      /* route the copy through SPM (CACHEFLEX_SPM capability) */
#define U50_MG_F_THEN_HANG (1u << 1)    /* CONSOLE: hang after the text instead of finishing */
#define U50_MG_F_ENABLE_SPM (1u << 2)   /* set STATUS.SPM_ENABLED while running */
#define U50_MG_F_NO_TELEMETRY (1u << 3) /* non-compliant guest: skip the CFGT block on a CacheFlex card */
#define U50_MG_F_TRANSIENT_SPM (1u << 4) /* CONSOLE: enable, copy in and out, and release between polls */

/* HANDOFF: what the guest does wrong (0: nothing), in round 2 unless said otherwise */
#define U50_MG_HO_STALE 1u    /* hashes the data it had read before the host wrote */
#define U50_MG_HO_UNCLEAN 2u  /* leaves a line of its reply in its caches */
#define U50_MG_HO_GUARD 3u    /* writes to a guard page */
#define U50_MG_HO_WRONG 4u    /* answers with other data than the reply asked for */
#define U50_MG_HO_ORDER 5u    /* skips a round */
#define U50_MG_HO_COLD 6u     /* every round: reports that no line still read as the old data */
#define U50_MG_HO_EARLY 7u    /* stops after round 1 */
#define U50_MG_HO_GIVES_UP 8u /* reports a failure of its own */
#define U50_MG_HO_TORN 9u     /* every round: publishes half a control block first (not a fault) */

#endif /* U50_MOCK_GUEST_H */
