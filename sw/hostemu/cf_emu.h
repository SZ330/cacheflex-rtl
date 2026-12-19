/*
 * cf_emu.h - host (x86) architectural model of the CacheFlex user/privileged ops and SPM CSRs.
 *
 * Only compiled into host test harnesses (CF_HOST_EMU).  It is a sequential reference model of the
 * registry semantics used to exercise the guest runtime, kernels and OSK-012 helpers on the host:
 * 64 B slots with X-state + owner tags, lazy conversion with zeroing, window/alignment/owner/enable
 * checks with zero side effect on fault, spm_allocate/spm_deallocate way bookkeeping, compacted
 * preserve spill, W1C FAULTS and an operation trace for ordering assertions.  It is not the
 * authoritative ISA verification (that is Ocelot RTL, CC-016..017).
 */
#ifndef CF_EMU_H
#define CF_EMU_H

#include <stddef.h>
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

void cf_emu_reset(unsigned vlenb);
unsigned long cf_emu_vlenb(void);
void cf_emu_fatal(const char *msg);

/* user ops */
void cf_emu_spm_cp(const void *reg_va, uint64_t spm_off);
void cf_emu_spm_wb(uint64_t spm_off, void *reg_va);
void cf_emu_spm_ld(void *dst, uint64_t spm_off, size_t active_bytes);
void cf_emu_spm_st(uint64_t spm_off, const void *src, size_t active_bytes);
void cf_emu_spm_ld_range(uintptr_t mem_base, uint64_t spm_off, size_t lo, size_t hi);
void cf_emu_spm_st_range(uint64_t spm_off, uintptr_t mem_base, size_t lo, size_t hi);
void cf_emu_fence(void);

/* privileged ops */
void cf_emu_spm_config(uint64_t selector, uint64_t data);
uint64_t cf_emu_spm_allocate(uint64_t way_operand);
uint64_t cf_emu_spm_deallocate(uint64_t way_operand);
uint64_t cf_emu_csr_read(unsigned csr);
uint64_t cf_emu_csr_rw(unsigned csr, uint64_t val);
uint64_t cf_emu_csr_rs(unsigned csr, uint64_t mask);
uint64_t cf_emu_csr_rc(unsigned csr, uint64_t mask);

/* faults: every faulting op leaves zero side effects and is recorded here */
typedef struct {
  unsigned count;
  unsigned last_subcode;   /* CF_SPM_FAULT_* */
  unsigned last_op_id;     /* CF_OP_ID_* */
  uint64_t last_tval;      /* CF_SPM_FAULT_TVAL(...) */
  unsigned illegal_count;  /* illegal_instruction (e.g. write to spm_status) */
} cf_emu_faults_t;
const cf_emu_faults_t *cf_emu_faults(void);
void cf_emu_clear_faults(void);

/* counters of issued ops */
typedef struct {
  uint64_t spm_ld, spm_st, spm_cp, spm_wb, mgmt, conversions, spilled_lines, fences;
} cf_emu_counters_t;
const cf_emu_counters_t *cf_emu_counters(void);

/* operation trace (for OSK-012 order assertions); entries are short text lines */
void cf_emu_trace_enable(int on);
size_t cf_emu_trace_count(void);
const char *cf_emu_trace_line(size_t i);
void cf_emu_trace_clear(void);

/* inspection helpers for tests */
int cf_emu_slot_converted(uint64_t spm_off);
unsigned cf_emu_slot_owner(uint64_t spm_off);
const unsigned char *cf_emu_spm_bytes(void);

#ifdef __cplusplus
}
#endif

#endif /* CF_EMU_H */
