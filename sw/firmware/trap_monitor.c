/*
 * trap_monitor.c - guest platform layer of the bare-metal monitor (FW-001..011, SW-001..004).
 *
 *  - boot (cf_fw_main): mailbox header, capability probe (vlenb vs ABI stamp, RVV, FP16 vector
 *    arithmetic, CacheFlex spm_status consistency) failing closed with MB_STATE_MISMATCH, then
 *    main() in U-mode;
 *  - trap handler: monitor calls (ecall), guarded privileged ops/probes, user expected-trap checks,
 *    and fatal traps that capture mcause/mepc/mtval/vl/vtype/vstart/spm_ctl/pending bridges into the
 *    mailbox (a trap never yields PASS);
 *  - console: mailbox log ring always, plus HTIF syscalls (RTL simulation, fesvr) or the UART;
 *  - exit: SPM drained and every way released (SW-010..013), then mailbox DONE + exit code and HTIF
 *    tohost = (code << 1) | 1; fatal traps release the SPM before publishing TRAPPED.
 */
#include "cacheflex_memmap.h"
#include "cacheflex_profiles.h"
#include "cacheflex_rt.h"
#include "cf_util.h"
#include "mailbox.h"
#include "mb_telemetry.h"
#include "monitor.h"
#include "perf_counters.h"

#ifndef CF_CONSOLE_HTIF
#define CF_CONSOLE_HTIF 1 /* rtl_sim: fesvr proxies HTIF syscalls; u50_board builds set 0 */
#endif
#ifndef CF_CONSOLE_UART
#define CF_CONSOLE_UART 0
#endif
#ifndef CF_PLATFORM_DRAM_SIZE
#define CF_PLATFORM_DRAM_SIZE CF_MM_DRAM_SIZE /* what the platform backs: the bare-metal board build has 256 MiB */
#endif
#ifndef CF_TRAP_STACK_BYTES
#define CF_TRAP_STACK_BYTES 16384u
#endif

#define CAUSE_ILLEGAL_INSTRUCTION 2u
#define CAUSE_ECALL_U 8u
#define CAUSE_ECALL_S 9u
#define CAUSE_ECALL_M 11u
#define MSTATUS_MPP_SHIFT 11

typedef struct {
  uint64_t x[32];
  uint64_t mepc, mstatus, mcause, mtval;
} cf_trap_frame_t;

extern const cf_abi_stamp_t cf_abi_stamp;
extern char __user_stack_top[];
void cf_enter_user(uintptr_t entry, uintptr_t user_sp, uintptr_t trap_stack_top) __attribute__((noreturn));
void cf_user_start(void);
void cf_fw_main(void);
void cf_trap_handler(cf_trap_frame_t *f);

/* HTIF (fesvr) */
volatile uint64_t tohost __attribute__((section(".tohost"), aligned(64)));
volatile uint64_t fromhost __attribute__((section(".tohost"), aligned(64)));
static volatile uint64_t htif_magic[8] __attribute__((aligned(64)));

static unsigned char trap_stack[CF_TRAP_STACK_BYTES] __attribute__((aligned(16)));
static cf_mon_hwinfo_t g_hw;

static struct {
  volatile int active, hit;
  uint64_t cause, tval;
} g_guard;                                     /* M-mode guarded region */
static cf_mon_trap_record_t g_expect_rec;      /* user expected-trap record */
static uint64_t g_expect_cause;
static int g_in_fatal;

static inline uint64_t read_csr_mstatus(void) {
  uint64_t v;
  __asm__ volatile("csrr %0, mstatus" : "=r"(v));
  return v;
}

/* ---- console ------------------------------------------------------------------------------------ */
static void htif_write(const char *s, size_t n) {
#if CF_CONSOLE_HTIF
  htif_magic[0] = 64; /* SYS_write */
  htif_magic[1] = 1;  /* stdout */
  htif_magic[2] = (uintptr_t)s;
  htif_magic[3] = n;
  __asm__ volatile("fence rw, rw" ::: "memory");
  tohost = (uintptr_t)htif_magic;
  while (fromhost == 0) {
  }
  fromhost = 0;
  __asm__ volatile("fence rw, rw" ::: "memory");
#else
  (void)s;
  (void)n;
#endif
}

static void uart_write(const char *s, size_t n) {
#if CF_CONSOLE_UART
  volatile uint32_t *txdata = (volatile uint32_t *)(uintptr_t)CF_MM_UART0_BASE;
  volatile uint32_t *txctrl = (volatile uint32_t *)(uintptr_t)(CF_MM_UART0_BASE + 0x08u);
  *txctrl |= 1u;
  while (n--) {
    while ((int32_t)*txdata < 0) {
    }
    *txdata = (uint8_t)*s++;
  }
#else
  (void)s;
  (void)n;
#endif
}

void cf_platform_write(const char *s, size_t n) {
  size_t i;
  for (i = 0; i < n; i++) cf_mb_log_putc(s[i]);
  htif_write(s, n);
  uart_write(s, n);
}

/* SPM operations this program issued: published before the state word that ends the run */
static void publish_telemetry(void) {
  const cf_spm_sw_counters_t *k = &cf_spm_sw_counters;
  cf_mb_publish_telemetry(k->spm_cp + k->spm_wb, k->spm_ld + k->spm_st);
}

/* ---- exit ---------------------------------------------------------------------------------------- */
/* Every halt (CF_MCALL_EXIT, fatal trap, monitor or boot failure) ends here.  SW-010..013 / HREG-01..07:
 * the SPM is drained and released (cf_mon_spm_teardown; a no-op when fatal_trap already did it) before
 * DONE is published, and a run whose SPM could not be released never reports PASS. */
void cf_platform_exit(long code) {
  uint32_t c = (uint32_t)code;
  uint8_t released;
  int bad = cf_mon_spm_teardown(&released);
  if (bad && c == 0) c = CF_EXIT_SPM_TEARDOWN;
  cf_mb_write32(CF_MB_EXIT_CODE_OFFSET, c);
  if (cf_mb_read32(CF_MB_STATE_OFFSET) == CF_MB_STATE_RUNNING) {
    publish_telemetry();
    cf_mb_set_state(CF_MB_STATE_DONE);
  }
  cf_mon_printf("[cf-monitor] exit code %u (%s), SPM ways released 0x%02x%s\n", (unsigned)c, c == 0 ? "PASS" : "FAIL",
                (unsigned)released, bad ? " (SPM teardown FAILED)" : "");
  __asm__ volatile("fence rw, rw" ::: "memory");
  tohost = ((uint64_t)c << 1) | 1u;
  for (;;) __asm__ volatile("wfi");
}

const cf_mon_hwinfo_t *cf_platform_hwinfo(void) { return &g_hw; }

uintptr_t cf_platform_backing_base(void) { return (uintptr_t)CF_MM_CF_SPILL_BACKING_BASE; }

int cf_platform_user_range_ok(uintptr_t p, size_t n) {
  return p >= CF_MM_DRAM_BASE && p + n >= p && p + n <= CF_MM_DRAM_BASE + CF_PLATFORM_DRAM_SIZE;
}

long cf_platform_expect_trap(uint64_t cause) {
  g_expect_cause = cause;
  g_expect_rec.hit = 0;
  return CF_OK;
}

long cf_platform_trap_result(cf_mon_trap_record_t *out) {
  *out = g_expect_rec;
  g_expect_cause = 0;
  return CF_OK;
}

#if CF_VARIANT_CF
void cf_priv_guard_begin(void) {
  g_guard.hit = 0;
  g_guard.cause = g_guard.tval = 0;
  __asm__ volatile("" ::: "memory");
  g_guard.active = 1;
}

int cf_priv_guard_end(cf_priv_fault_t *f) {
  g_guard.active = 0;
  __asm__ volatile("" ::: "memory");
  if (f) {
    f->hit = g_guard.hit;
    f->cause = g_guard.cause;
    f->tval = g_guard.tval;
  }
  return g_guard.hit;
}
#else
static void cf_priv_guard_begin(void) {
  g_guard.hit = 0;
  g_guard.active = 1;
}
static int cf_priv_guard_end(void *f) {
  (void)f;
  g_guard.active = 0;
  return g_guard.hit;
}
#endif

/* ---- traps ---------------------------------------------------------------------------------------- */
static uint64_t insn_len(uint64_t epc) {
  uint16_t lo = *(volatile uint16_t *)(uintptr_t)epc;
  return (lo & 3u) == 3u ? 4u : 2u;
}

static void fatal_trap(cf_trap_frame_t *f) {
  uint64_t vl, vtype, vstart, spm_ctl = 0, pending = 0;
  uint8_t released;
  if (g_in_fatal) { /* a trap while reporting a trap: stop immediately */
    tohost = (0xFFull << 1) | 1u;
    for (;;) __asm__ volatile("wfi");
  }
  g_in_fatal = 1;
  __asm__ volatile("csrr %0, vl\n\tcsrr %1, vtype\n\tcsrr %2, vstart" : "=r"(vl), "=r"(vtype), "=r"(vstart));
#if CF_VARIANT_CF
  if (g_hw.cf_present) {
    spm_ctl = cf_csr_read_spm_ctl();
    pending = CF_SPM_STATUS_FIELD(cf_csr_read_spm_status(), PENDING_BRIDGES);
  }
#endif
  cf_mb_write64(CF_MB_MCAUSE_OFFSET, f->mcause);
  cf_mb_write64(CF_MB_MEPC_OFFSET, f->mepc);
  cf_mb_write64(CF_MB_MTVAL_OFFSET, f->mtval);
  cf_mb_write64(CF_MB_VL_OFFSET, vl);
  cf_mb_write64(CF_MB_VTYPE_OFFSET, vtype);
  cf_mb_write64(CF_MB_VSTART_OFFSET, vstart);
  cf_mb_write64(CF_MB_SPM_CTL_OFFSET, spm_ctl);
  cf_mb_write64(CF_MB_PENDING_BRIDGES_OFFSET, pending);
  /* SW-010..013: with the trap-time spm_ctl / pending-bridge snapshot recorded, release the SPM
   * before TRAPPED is published */
  (void)cf_mon_spm_teardown(&released);
  publish_telemetry();
  cf_mb_set_state(CF_MB_STATE_TRAPPED);
  cf_mon_printf("[cf-monitor] TRAP mcause=0x%lx mepc=0x%lx mtval=0x%lx priv=%lu vl=%lu vtype=0x%lx vstart=%lu "
                "spm_ctl=0x%lx pending_bridges=%lu\n",
                (unsigned long)f->mcause, (unsigned long)f->mepc, (unsigned long)f->mtval,
                (unsigned long)((f->mstatus >> MSTATUS_MPP_SHIFT) & 3u), (unsigned long)vl, (unsigned long)vtype,
                (unsigned long)vstart, (unsigned long)spm_ctl, (unsigned long)pending);
  cf_platform_exit((long)(0x100u | (f->mcause & 0xFFu))); /* never PASS */
}

void cf_trap_handler(cf_trap_frame_t *f) {
  uint64_t cause = f->mcause, prev = (f->mstatus >> MSTATUS_MPP_SHIFT) & 3u, val = 0;
  int interrupt = (int)(cause >> 63);
  if (!interrupt && (cause == CAUSE_ECALL_U || cause == CAUSE_ECALL_S || cause == CAUSE_ECALL_M)) {
    f->x[10] = (uint64_t)cf_mon_dispatch((long)f->x[17], f->x[10], f->x[11], f->x[12], &val);
    f->x[11] = val;
    f->mepc += 4u;
    return;
  }
  if (!interrupt && prev == 3u && g_guard.active &&
      (cause == CF_CAUSE_SPM_FAULT || cause == CAUSE_ILLEGAL_INSTRUCTION)) {
    g_guard.hit = 1;
    g_guard.cause = cause;
    g_guard.tval = f->mtval;
    f->mepc += insn_len(f->mepc);
    return;
  }
  if (!interrupt && prev != 3u && g_expect_cause && cause == g_expect_cause && !g_expect_rec.hit) {
    g_expect_rec.hit = 1;
    g_expect_rec.cause = cause;
    g_expect_rec.epc = f->mepc;
    g_expect_rec.tval = f->mtval;
    f->mepc += insn_len(f->mepc);
    return;
  }
  fatal_trap(f);
}

/* ---- boot ----------------------------------------------------------------------------------------- */
static void fail_closed(const char *why) __attribute__((noreturn));
static void fail_closed(const char *why) {
  uint8_t released;
  cf_mon_printf("[cf-monitor] MISMATCH: %s (fail closed, IC-001/BE-01)\n", why);
  (void)cf_mon_spm_teardown(&released); /* SW-010..013: before MISMATCH, as before DONE / TRAPPED */
  cf_mb_set_state(CF_MB_STATE_MISMATCH);
  cf_platform_exit(0x200);
}

static unsigned log2u(unsigned v) {
  unsigned n = 0;
  while (v > 1u) v >>= 1, n++;
  return n;
}

static void probe_hw(void) {
  uint64_t vlenb = 0, n16 = 0, w32 = 0;
  cf_priv_guard_begin();
  __asm__ volatile("csrr %0, vlenb" : "=r"(vlenb));
  if (cf_priv_guard_end((void *)0) || vlenb == 0) fail_closed("RVV not present (vlenb unreadable)");
  g_hw.vlenb = (uint32_t)vlenb;
  /* FP16 vector arithmetic exactly as the kernels use it (cf_vec.c: e16 sources, e32 accumulators):
   * vfwcvt.f.f.v 2.0h -> 2.0f (0x40000000), vfwmacc.vv 0.5f + 1.0h * 2.0h = 2.5f, vfncvt.f.f.w 2.5f -> 2.5h
   * (0x4100); every value is exact, so any trap or other result fails the BE-01 boot gate */
  cf_priv_guard_begin();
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
  g_hw.fp16_vector = !cf_priv_guard_end((void *)0) && (n16 & 0xFFFFu) == 0x4100u && (w32 & 0xFFFFFFFFu) == 0x40000000u;
  g_hw.cf_present = 0;
  g_hw.spm_status = 0;
#if CF_VARIANT_CF
  {
    cf_priv_fault_t f;
    uint64_t st;
    cf_priv_guard_begin();
    st = cf_csr_read_spm_status();
    if (!cf_priv_guard_end(&f)) {
      if (CF_SPM_STATUS_FIELD(st, ISA_VER) != CF_SPM_STATUS_ISA_VER_VALUE)
        fail_closed("spm_status.ISA_VER != registry spm_isa_version");
      if (CF_SPM_STATUS_FIELD(st, MAX_WAYS) != CF_SPM_STATUS_MAX_WAYS_VALUE ||
          CF_SPM_STATUS_FIELD(st, NUM_SETS_LOG2) != CF_SPM_STATUS_NUM_SETS_LOG2_VALUE)
        fail_closed("spm_status L2 geometry != registry");
      if (CF_SPM_STATUS_FIELD(st, VLENB) != g_hw.vlenb) fail_closed("spm_status.VLENB != vlenb CSR");
      g_hw.cf_present = 1;
      g_hw.spm_status = st;
    }
  }
#endif
  g_hw.hw_profile_code = ((g_hw.cf_present ? CF_PROFILE_MODE_CF : CF_PROFILE_MODE_BL) << 8) | log2u(g_hw.vlenb * 8u);
}

/* HW-016 HPM hook (perf_counters.h): program the bound CacheFlex event selectors, open their counters
 * to U-mode; a no-op until the Phase-2 RTL binds selector IDs. */
static void hpm_program(void) {
  uint64_t open = 0;
#define CF_HPM_PROGRAM_(slot, name, sel)                                               \
  do {                                                                                 \
    switch (slot) {                                                                    \
    case 0: __asm__ volatile("csrw mhpmevent3, %0" ::"r"((uint64_t)(sel))); break;     \
    case 1: __asm__ volatile("csrw mhpmevent4, %0" ::"r"((uint64_t)(sel))); break;     \
    case 2: __asm__ volatile("csrw mhpmevent5, %0" ::"r"((uint64_t)(sel))); break;     \
    case 3: __asm__ volatile("csrw mhpmevent6, %0" ::"r"((uint64_t)(sel))); break;     \
    default: break;                                                                    \
    }                                                                                  \
    open |= 1ull << (CF_HPM_FIRST + (slot));                                           \
  } while (0);
  CF_HPM_EVENTS(CF_HPM_PROGRAM_)
#undef CF_HPM_PROGRAM_
  if (open) {
    uint64_t misa;
    __asm__ volatile("csrs mcounteren, %0" ::"r"(open));
    __asm__ volatile("csrr %0, misa" : "=r"(misa));
    if ((misa >> ('S' - 'A')) & 1) __asm__ volatile("csrs scounteren, %0" ::"r"(open));
  }
}

void cf_fw_main(void) {
  const cf_abi_stamp_t *st = &cf_abi_stamp;
  const char *why;
  cf_mb_write64(CF_MB_LOG_HEAD_OFFSET, 0);
  cf_mb_write64(CF_MB_LOG_TAIL_OFFSET, 0);
  cf_mb_write32(CF_MB_MAGIC_OFFSET, CF_MB_MAGIC_VALUE);
  cf_mb_write32(CF_MB_VERSION_OFFSET, CF_MB_LAYOUT_VERSION);
  cf_mb_write32(CF_MB_EXIT_CODE_OFFSET, 0);
  cf_mb_write32(CF_MB_HARDWARE_PROFILE_CODE_OFFSET, st->hardware_profile_code);
  cf_mb_write32(CF_MB_SPM_ISA_VERSION_OFFSET, st->spm_isa_version);
  cf_mb_write32(CF_MB_PROJECT_ABI_VERSION_OFFSET, CF_PROJECT_ABI_VERSION);
  cf_mb_write32(CF_MB_BOOT_MODE_OFFSET, CF_BOOT_MODE_BARE_METAL);
  cf_mb_set_state(CF_MB_STATE_RUNNING);
  probe_hw();
  cf_mb_write32(CF_MB_VLEN_BITS_OFFSET, g_hw.vlenb * 8u);
  cf_mb_write32(CF_MB_VLENB_OFFSET, g_hw.vlenb);
  cf_mon_printf("[cf-monitor] build=%.32s source=%.40s profile=0x%04x stamp_vlen=%u hw_vlenb=%u hw_profile=0x%04x "
                "cf_present=%d fp16_vector=%d\n",
                st->build_id, st->source_sha, (unsigned)st->hardware_profile_code, (unsigned)st->vlen_bits,
                (unsigned)g_hw.vlenb, (unsigned)g_hw.hw_profile_code, g_hw.cf_present, g_hw.fp16_vector);
  /* BE-01: stamp vs probed hart (ABI, VLEN, CF profile) and the FP16 vector probe, before guest entry */
  if ((why = cf_mon_boot_mismatch(st, &g_hw)) != (const char *)0) fail_closed(why);
  hpm_program();
  cf_mon_reset();
  cf_enter_user((uintptr_t)cf_user_start, (uintptr_t)__user_stack_top, (uintptr_t)(trap_stack + sizeof(trap_stack)));
}
