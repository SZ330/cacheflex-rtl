/*
 * host_platform.c - x86 host-model platform for the guest programs (CF_HOST_EMU).
 *
 * Provides the monitor platform hooks (sw/firmware/monitor.h) on top of the sequential CacheFlex
 * model (cf_emu.c): console -> stdout, exit -> exit(), privileged-op guards -> model fault records.
 * The guest programs are compiled unchanged with -Dmain=cf_app_main; the model's VLEN comes from
 * CF_VLENB (default 64).  Host runs are functional twins only (cycles are host nanoseconds) and never
 * count as RTL/FPGA evidence.
 */
#include <stdio.h>
#include <stdlib.h>
#include <time.h>

#include "cacheflex_rt.h"
#include "cf_emu.h"
#include "monitor.h"

int cf_app_main(void);

static cf_mon_hwinfo_t g_hw;

uint64_t cf_host_cycles(void) {
  struct timespec ts;
  clock_gettime(CLOCK_MONOTONIC, &ts);
  return (uint64_t)ts.tv_sec * 1000000000ull + (uint64_t)ts.tv_nsec;
}

const cf_mon_hwinfo_t *cf_platform_hwinfo(void) { return &g_hw; }

void cf_platform_write(const char *s, size_t n) { fwrite(s, 1, n, stdout); }

void cf_platform_exit(long code) {
  uint8_t released;
  /* SW-010..013: the guest's halt-path SPM teardown, run on the model before the process exits */
  if (cf_mon_spm_teardown(&released) && code == 0) code = CF_EXIT_SPM_TEARDOWN;
  fflush(stdout);
  exit((int)(code & 0xFF ? code & 0xFF : (code ? 1 : 0)));
}

long cf_platform_expect_trap(uint64_t cause) {
  (void)cause;
  return CF_ERR_NOTSUP; /* no privilege levels in the host model */
}

long cf_platform_trap_result(cf_mon_trap_record_t *out) {
  (void)out;
  return CF_ERR_NOTSUP;
}

int cf_platform_user_range_ok(uintptr_t p, size_t n) { return p != 0 && p + n >= p; }

uintptr_t cf_platform_backing_base(void) {
  static void *pool;
  if (!pool && posix_memalign(&pool, 4096, (size_t)CF_MON_MAX_CONTEXTS * CF_SPM_L2_BYTES)) {
    fprintf(stderr, "host model: no memory for the spill-backing pool\n");
    exit(2);
  }
  return (uintptr_t)pool;
}

#if CF_VARIANT_CF
void cf_priv_guard_begin(void) { cf_emu_clear_faults(); }

int cf_priv_guard_end(cf_priv_fault_t *f) {
  const cf_emu_faults_t *e = cf_emu_faults();
  int hit = e->count != 0 || e->illegal_count != 0;
  if (f) {
    f->hit = hit;
    f->cause = e->count ? CF_CAUSE_SPM_FAULT : (e->illegal_count ? 2u : 0u);
    f->tval = e->last_tval;
  }
  cf_emu_clear_faults();
  return hit;
}
#endif

static void dump_trace(void) {
  size_t i, n = cf_emu_trace_count();
  for (i = 0; i < n; i++) printf("CFTRACE %s\n", cf_emu_trace_line(i));
  fflush(stdout);
}

static unsigned log2u(unsigned v) {
  unsigned n = 0;
  while (v > 1u) v >>= 1, n++;
  return n;
}

int main(void) {
  const char *v = getenv("CF_VLENB");
  unsigned vlenb = v && *v ? (unsigned)strtoul(v, (char **)0, 0) : 64u;
  if (vlenb < 16u || vlenb > 256u || (vlenb & (vlenb - 1u))) {
    fprintf(stderr, "CF_VLENB must be a power of two in 16..256\n");
    return 2;
  }
  setvbuf(stdout, (char *)0, _IOLBF, 0);
  cf_emu_reset(vlenb);
  g_hw.vlenb = vlenb;
  g_hw.cf_present = CF_VARIANT_CF;
  g_hw.fp16_vector = 1;
  g_hw.hw_profile_code = ((CF_VARIANT_CF ? 2u : 1u) << 8) | log2u(vlenb * 8u);
#if CF_VARIANT_CF
  g_hw.spm_status = cf_emu_csr_read(CF_CSR_SPM_STATUS);
#endif
  cf_mon_reset();
  if (getenv("CF_EMU_TRACE")) { /* OSK-012 / CC-T06 order assertions in tests/sw */
    cf_emu_trace_enable(1);
    atexit(dump_trace);
  }
  cf_platform_exit(cf_app_main()); /* returning from main is an exit, as on the guest (crt0: CF_MCALL_EXIT) */
}
