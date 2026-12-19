/*
 * perf_counters.h - cycle/instret counters and issued-SPM-op counters (SW-001..004, CPU-12).
 *
 * cycle/instret are read with the unprivileged rdcycle/rdinstret CSRs (crt0 sets mcounteren so
 * U-mode may read them).  The guest-visible register map (contracts/interface_registry.json)
 * defines no SPM hardware event counters for the guest (they exist only as host registers), so the
 * runtime and kernels additionally count every SPM instruction they issue (cf_spm_sw_counters);
 * results report them under "sw_issued", never as hardware counters.
 *
 * Hardware HPM hook (HW-016, L2-REQ-013..017): the SPM / bridge / L2 mhpmevent selector IDs are bound
 * by the Phase-2 CacheFlex RTL.  Until then CF_HPM_EVENTS is empty: the monitor programs nothing,
 * cf_hpm_bound() is 0 and results report "hpm":"NOT_BOUND".  A build that binds them passes
 * -DCF_HPM_EVENTS(X)=X(0,name,selector)...; the monitor then writes mhpmevent(3 + i) and opens
 * hpmcounter(3 + i) to U-mode, and cf_hpm_read(i) returns hardware counts under the "hpm" key.
 */
#ifndef CF_PERF_COUNTERS_H
#define CF_PERF_COUNTERS_H

#include <stdint.h>

#if defined(__riscv) && !defined(CF_HOST_EMU)
static inline uint64_t cf_rdcycle(void) {
  uint64_t v;
  __asm__ volatile("rdcycle %0" : "=r"(v)::"memory");
  return v;
}
static inline uint64_t cf_rdinstret(void) {
  uint64_t v;
  __asm__ volatile("rdinstret %0" : "=r"(v)::"memory");
  return v;
}
#else
uint64_t cf_host_cycles(void);
static inline uint64_t cf_rdcycle(void) { return cf_host_cycles(); }
static inline uint64_t cf_rdinstret(void) { return 0; }
#endif

typedef struct {
  uint64_t cycle0, instret0;
  uint64_t cycles, instret;
} cf_perf_t;

/* ROI brackets: the fences keep loads/stores of the kernel inside the measured interval. */
static inline void cf_perf_begin(cf_perf_t *p) {
  __asm__ volatile("" ::: "memory");
  p->instret0 = cf_rdinstret();
  p->cycle0 = cf_rdcycle();
}
static inline void cf_perf_end(cf_perf_t *p) {
  uint64_t c = cf_rdcycle(), i = cf_rdinstret();
  __asm__ volatile("" ::: "memory");
  p->cycles = c - p->cycle0;
  p->instret = i - p->instret0;
}

/* ---- hardware HPM hook -------------------------------------------------------------------------- */
#ifndef CF_HPM_EVENTS
#define CF_HPM_EVENTS(X) /* X(slot 0..CF_HPM_SLOTS-1, name, mhpmevent selector): none bound yet */
#endif
#define CF_HPM_FIRST 3u /* hpmcounter3 / mhpmevent3 */
#define CF_HPM_SLOTS 4u

static inline unsigned cf_hpm_bound(void) {
  unsigned n = 0;
#define CF_HPM_COUNT_(slot, name, sel) n++;
  CF_HPM_EVENTS(CF_HPM_COUNT_)
#undef CF_HPM_COUNT_
  return n;
}

static inline uint64_t cf_hpm_read(unsigned slot) {
  uint64_t v = 0;
#if defined(__riscv) && !defined(CF_HOST_EMU)
  switch (slot) {
  case 0: __asm__ volatile("csrr %0, hpmcounter3" : "=r"(v)); break;
  case 1: __asm__ volatile("csrr %0, hpmcounter4" : "=r"(v)); break;
  case 2: __asm__ volatile("csrr %0, hpmcounter5" : "=r"(v)); break;
  case 3: __asm__ volatile("csrr %0, hpmcounter6" : "=r"(v)); break;
  default: break;
  }
#else
  (void)slot;
#endif
  return v;
}

/* ---- software issued-op counters (never hardware counts) ---------------------------------------- */
typedef struct {
  uint64_t spm_ld, spm_st, spm_cp, spm_wb, mcalls;
} cf_spm_sw_counters_t;

extern cf_spm_sw_counters_t cf_spm_sw_counters;
#define CF_SPM_COUNT(field, n) (cf_spm_sw_counters.field += (uint64_t)(n))

static inline void cf_spm_sw_counters_reset(void) {
  cf_spm_sw_counters.spm_ld = cf_spm_sw_counters.spm_st = 0;
  cf_spm_sw_counters.spm_cp = cf_spm_sw_counters.spm_wb = cf_spm_sw_counters.mcalls = 0;
}

#endif /* CF_PERF_COUNTERS_H */
