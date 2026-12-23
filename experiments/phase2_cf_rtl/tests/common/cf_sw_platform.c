// Phase-2 RTL platform layer for the CacheFlex SW stack (sw/runtime, sw/firmware/monitor_svc.c, sw/kernels).
//
// The GEMM / attention images run the shared SW kernels (cf_gemm_run / cf_attn_run) through the unmodified guest
// runtime: cf_mcall() issues an ecall exactly as on the guest, and this layer serves it in M-mode by dispatching to
// the shared monitor services (cf_mon_dispatch) - the role sw/firmware/trap_monitor.c plays on the U50 guest.  It
// provides the platform hooks of sw/firmware/monitor.h (console -> the P1 HTIF putchar console, exit -> p1_exit,
// the same hardware probe as trap_monitor.c, the registry CF_SPILL_BACKING pool), the privileged-op trap guard on
// top of the P2 trap handler, and the heap the SW allocator (cf_util.c) expects from its linker script.
#if CF_VARIANT_CF && !defined(CF_PRIVILEGED)
#define CF_PRIVILEGED 1   // the platform layer is the privileged side (guard API of cacheflex_rt.h)
#endif
#include "cacheflex_memmap.h"
#include "cacheflex_profiles.h"
#include "cacheflex_rt.h"
#include "monitor.h"
#include "cf_sw_platform.h"

#ifndef CF_SW_HEAP_BYTES
#define CF_SW_HEAP_BYTES 8388608
#endif

// cf_util.c heap bounds (sw/compiler/baremetal.ld defines them on the guest)
__asm__(".pushsection .noinit,\"aw\",@nobits\n"
        ".balign 4096\n"
        ".globl __heap_start\n__heap_start:\n"
        ".skip " CF_SW_STR(CF_SW_HEAP_BYTES) "\n"
        ".globl __heap_end\n__heap_end:\n"
        ".popsection\n");

static cf_mon_hwinfo_t g_hw;
static volatile uint64_t g_guard_count;
static struct {
  int hit;
  uint64_t cause, tval;
} g_guard;

static int sw_mcall(uint64_t *f) {
  uint64_t v = 0;
  long rc = cf_mon_dispatch((long)f[17], f[10], f[11], f[12], &v);
  f[10] = (uint64_t)rc;
  f[11] = v;
  return 1;
}

const cf_mon_hwinfo_t *cf_platform_hwinfo(void) { return &g_hw; }

void cf_platform_write(const char *s, size_t n) {
  for (size_t i = 0; i < n; i++) p1_putc(s[i]);
}

void cf_platform_exit(long code) {
  p1_printf("[cf-sw] platform exit 0x%lx\n", (unsigned long)code);
  p1_exit((int)(code ? code : 1));
}

long cf_platform_expect_trap(uint64_t cause) {
  (void)cause;
  return CF_ERR_NOTSUP;
}

long cf_platform_trap_result(cf_mon_trap_record_t *out) {
  (void)out;
  return CF_ERR_NOTSUP;
}

int cf_platform_user_range_ok(uintptr_t p, size_t n) {
  return p >= CF_MM_DRAM_BASE && p + n >= p && p + n <= CF_MM_DRAM_BASE + CF_MM_DRAM_SIZE;
}

uintptr_t cf_platform_backing_base(void) { return (uintptr_t)CF_MM_CF_SPILL_BACKING_BASE; }

// Privileged-op guard: a synchronous trap between begin and end is recorded and skipped (P2 trap handler in
// non-fatal mode resumes after the faulting instruction).
static void guard_begin(void) {
  g_guard.hit = 0;
  g_guard.cause = g_guard.tval = 0;
  g_guard_count = cf_trap.count;
  cf_trap_fatal = 0;
  __asm__ volatile("" ::: "memory");
}

static int guard_end(void) {
  __asm__ volatile("" ::: "memory");
  if (cf_trap.count != g_guard_count) {
    g_guard.hit = 1;
    g_guard.cause = cf_trap.cause;
    g_guard.tval = cf_trap.tval;
  }
  cf_trap_fatal = 1;
  return g_guard.hit;
}

#if CF_VARIANT_CF
void cf_priv_guard_begin(void) { guard_begin(); }

int cf_priv_guard_end(cf_priv_fault_t *f) {
  int hit = guard_end();
  if (f) {
    f->hit = g_guard.hit;
    f->cause = g_guard.cause;
    f->tval = g_guard.tval;
  }
  return hit;
}
#endif

static unsigned log2u(unsigned v) {
  unsigned n = 0;
  while (v > 1u) v >>= 1, n++;
  return n;
}

// Hardware probe of sw/firmware/trap_monitor.c probe_hw(): vlenb, the e16 FP16 vector ops of the kernels, and (CF
// builds) a consistent spm_status.
static void probe_hw(void) {
  uint64_t vlenb = 0, n16 = 0, w32 = 0;
  __asm__ volatile("csrr %0, vlenb" : "=r"(vlenb));
  g_hw.vlenb = (uint32_t)vlenb;
  guard_begin();
  __asm__ volatile(".option push\n\t.option arch, +zvfh\n\t"
                   "li t0, 0x3C00\n\tli t1, 0x4000\n\tli t2, 0x3F000000\n\t"
                   "vsetivli zero, 1, e32, m2, ta, ma\n\t"
                   "vmv.v.x v4, t2\n\t"
                   "vsetivli zero, 1, e16, m1, ta, ma\n\t"
                   "vmv.v.x v1, t0\n\tvmv.v.x v2, t1\n\t"
                   "vfwcvt.f.f.v v6, v2\n\t"
                   "vfwmacc.vv v4, v1, v2\n\t"
                   "vfncvt.f.f.w v3, v4\n\t"
                   "vmv.x.s %0, v3\n\t"
                   "vsetivli zero, 1, e32, m2, ta, ma\n\t"
                   "vmv.x.s %1, v6\n\t"
                   ".option pop"
                   : "=r"(n16), "=r"(w32)
                   :
                   : "t0", "t1", "t2", "v1", "v2", "v3", "v4", "v5", "v6", "v7", "vl", "vtype");
  g_hw.fp16_vector = !guard_end() && (n16 & 0xFFFFu) == 0x4100u && (w32 & 0xFFFFFFFFu) == 0x40000000u;
  g_hw.cf_present = 0;
  g_hw.spm_status = 0;
#if CF_VARIANT_CF
  uint64_t st = cf_csr_read_spm_status();
  g_hw.cf_present = CF_SPM_STATUS_FIELD(st, ISA_VER) == CF_SPM_STATUS_ISA_VER_VALUE &&
                    CF_SPM_STATUS_FIELD(st, MAX_WAYS) == CF_SPM_STATUS_MAX_WAYS_VALUE &&
                    CF_SPM_STATUS_FIELD(st, NUM_SETS_LOG2) == CF_SPM_STATUS_NUM_SETS_LOG2_VALUE &&
                    CF_SPM_STATUS_FIELD(st, VLENB) == g_hw.vlenb;
  g_hw.spm_status = st;
#endif
  g_hw.hw_profile_code = ((g_hw.cf_present ? CF_PROFILE_MODE_CF : CF_PROFILE_MODE_BL) << 8) | log2u(g_hw.vlenb * 8u);
}

int cf_sw_init(void) {
  cf_mcall_hook = sw_mcall;
  probe_hw();
  cf_mon_reset();
  p1_printf("[cf-sw] vlenb=%u fp16_vector=%d cf_present=%d spm_status=0x%lx\n", g_hw.vlenb, g_hw.fp16_vector,
            g_hw.cf_present, (unsigned long)g_hw.spm_status);
  return g_hw.fp16_vector && (g_hw.cf_present || !CF_VARIANT_CF);
}

int cf_sw_teardown(void) {
  uint8_t released = 0;
  return cf_mon_spm_teardown(&released);
}
