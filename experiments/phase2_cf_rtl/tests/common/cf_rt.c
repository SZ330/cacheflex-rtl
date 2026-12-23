// Phase-2 CacheFlex bare-metal test runtime (see cf_rt.h).
#include "cf_rt.h"

volatile int cf_priv = CF_PRIV_M;
volatile cf_trap_t cf_trap;
volatile int cf_trap_fatal;
volatile uint64_t cf_trap_resume;
volatile uint64_t cf_irq_period, cf_irq_count;
int (*cf_mcall_hook)(uint64_t *f);
int cf_log_on;
uint8_t cf_vbuf[3][256] __attribute__((aligned(64)));
static uint8_t cf_line_buf[64] __attribute__((aligned(64)));

extern void cf_trap_entry(void);
extern void cf_strap_entry(void);
extern void cf_resume(void);

#define CF_ECALL_RETURN 0xCF5E

// Common M/S trap handler. f[1..31] = x1..x31, f[32] = xepc.  to = 3 (M, mtvec) or 1 (S, stvec).
void cf_trap_c(uint64_t *f, uint64_t to) {
  uint64_t cause, tval, epc = f[32], st;
  if (to == CF_PRIV_M) {
    cause = p1_csrr(mcause);
    tval = p1_csrr(mtval);
    st = p1_csrr(mstatus);
  } else {
    cause = p1_csrr(scause);
    tval = p1_csrr(stval);
    st = p1_csrr(sstatus);
  }
  if (to == CF_PRIV_M && (cause == 8 || cause == 9) && f[17] == CF_ECALL_RETURN) {
    p1_csrs(mstatus, 3ull << 11);   // MPP = M
    f[32] = (uint64_t)(uintptr_t)cf_resume;
    return;
  }
  if (to == CF_PRIV_M && cause == 11 && cf_mcall_hook && cf_mcall_hook(f)) {
    f[32] = epc + 4;   // monitor call served (SW-stack images: tests/common/cf_sw_platform.c)
    return;
  }
  if (to == CF_PRIV_M && cause == ((1ull << 63) | 7) && cf_irq_period) {
    cf_irq_count++;
    uint64_t now = *(volatile uint64_t *)(uintptr_t)CF_CLINT_MTIME;
    *(volatile uint64_t *)(uintptr_t)CF_CLINT_MTIMECMP = now + 1 + (cf_irq_period >> ((cf_irq_count * 0x9E37u >> 4) & 3));
    return;   // asynchronous: resume at the interrupted instruction
  }
  int vs_on = ((st >> 9) & 3) != 0;
  uint64_t vstart = vs_on ? p1_csrr(vstart) : ~0ull;
  cf_trap.cause = cause;
  cf_trap.tval = tval;
  cf_trap.epc = epc;
  cf_trap.vstart = vstart;
  cf_trap.to = to;
  cf_trap.insn = *(volatile const uint32_t *)(uintptr_t)epc;
  cf_trap.count++;
  if (cf_trap_fatal || (cause >> 63)) {
    p1_printf("[cf] UNEXPECTED TRAP to=%lu cause=%lx epc=%lx tval=%lx vstart=%lx\n", to, cause, epc, tval,
              vstart);
    p1_exit(0x40 | (int)(cause & 0x1f));
  }
  if (vs_on) p1_csrw(vstart, 0);
  if (cf_trap_resume) {
    f[32] = cf_trap_resume;
    cf_trap_resume = 0;
  } else {
    f[32] = epc + 4;   // every probed instruction is 4 bytes (-mno-relax/norvc images)
  }
}

void cf_rt_init(uint64_t test_id) {
  p1_csrw(mtvec, (uint64_t)(uintptr_t)cf_trap_entry);
  p1_csrw(stvec, (uint64_t)(uintptr_t)cf_strap_entry);
  p1_csrw(medeleg, 0);
  p1_csrw(mideleg, 0);
  // PMP entry 0: NAPOT over the whole physical space, RWX for S/U (what firmware such as OpenSBI programs);
  // without a matching entry every S/U access (and the S-privilege spill-page check) fails.
  p1_csrw(pmpaddr0, ~0ull);
  p1_csrw(pmpcfg0, 0x1F);
  cf_trap_fatal = 1;
  cf_trap.count = 0;
  p1_out_init(test_id);
  cf_log_on = 1;
  static const uint64_t all[3] = {0, 0, 7};   // length 0 = whole 2^64 space
  cf_pmp_rec(all, 1);
}

static p1_rec_t *rec(uint32_t id, uint32_t n) { return p1_out_rec(id, n); }

void cf_case(const char *name) {
  uint32_t n = 0;
  while (name[n]) n++;
  p1_set_progress(p1_progress + 1);
  if (!cf_log_on) return;
  p1_rec_t *r = rec(CF_REC_CASE, n + 1);
  p1_memcpy(p1_rec_data(r), name, n + 1);
  r->meta[0] = cf_trap.count;
  r->meta[1] = p1_check_count;   // self-check totals at the case boundary (attributed per case by cfcheck)
  r->meta[2] = p1_fail_count;
}

void cf_poke_rec(uint64_t pa, const void *data, uint32_t n) {
  if (!cf_log_on) return;
  p1_rec_t *r = rec(CF_REC_POKE, n);
  r->meta[0] = pa;
  p1_memcpy(p1_rec_data(r), data, n);
}

void cf_obs(uint64_t pa, uint32_t n) {
  p1_rec_t *r = rec(CF_REC_OBS, n);
  r->meta[0] = pa;
  r->meta[1] = cf_priv;
  volatile const uint8_t *p = (volatile const uint8_t *)(uintptr_t)pa;
  uint8_t *d = p1_rec_data(r);
  for (uint32_t i = 0; i < n; i++) d[i] = p[i];
}

void cf_note(uint64_t a, uint64_t b, uint64_t c, uint64_t d) {
  if (!cf_log_on) return;
  p1_rec_t *r = rec(CF_REC_NOTE, 0);
  r->meta[0] = a;
  r->meta[1] = b;
  r->meta[2] = c;
  r->meta[3] = d;
}

void cf_pmp_rec(const uint64_t *e, int n) {
  if (!cf_log_on) return;
  p1_rec_t *r = rec(CF_REC_PMP, (uint32_t)(n * 24));
  p1_memcpy(p1_rec_data(r), e, (uint32_t)(n * 24));
  r->meta[0] = (uint64_t)n;
}

void cf_busfault_rec(uint64_t pa, int corrupt, int ops, int64_t count) {
  p1_rec_t *r = rec(CF_REC_BUSFAULT, 0);
  r->meta[0] = pa;
  r->meta[1] = (uint64_t)corrupt;
  r->meta[2] = (uint64_t)ops;   // 1 = get, 2 = put, 4 = probe
  r->meta[3] = (uint64_t)count; // -1 = persistent
}

// Model state the test changed outside logged instructions (M-mode CSR writes, priv)
void cf_sync_rec(void) {
  if (!cf_log_on) return;
  p1_rec_t *r = rec(CF_REC_SYNC, 0);
  r->meta[0] = 1;
  r->meta[1] = p1_csrr(satp);
  r->meta[2] = p1_csrr(medeleg);
  r->meta[3] = p1_csrr(mstatus);
}

void cf_sfence_all(void) {
  __asm__ volatile("sfence.vma x0, x0" ::: "memory");
  if (!cf_log_on) return;
  rec(CF_REC_SFENCE, 0)->meta[0] = cf_priv;
}

void cf_log_op(const cf_op_t *o) {
  if (!cf_log_on) return;
  uint32_t vb = (uint32_t)cf_vlenb();
  uint32_t n = 64 + (o->kind == CF_K_VEC ? 3 * vb : 0) + ((o->kind == CF_K_CP || o->kind == CF_K_WB) ? 64 : 0);
  p1_rec_t *r = rec(CF_REC_OP, n);
  int trapped = cf_trap.count != o->trap_count_before;
  r->meta[0] = (uint64_t)o->word | ((uint64_t)(cf_priv & 3) << 32) | ((uint64_t)o->kind << 40) |
               ((uint64_t)o->vreg << 48) | ((uint64_t)(o->line_valid & 1) << 56) | ((uint64_t)trapped << 57);
  r->meta[1] = o->a0;
  r->meta[2] = o->a1;
  r->meta[3] = o->a2_before;
  r->meta[4] = o->a2_after;
  r->meta[5] = o->vtype;
  r->meta[6] = o->vl | (o->vstart_before << 20) | (o->vstart_after << 40);
  uint64_t *t = (uint64_t *)p1_rec_data(r);
  t[0] = trapped ? cf_trap.cause : ~0ull;
  t[1] = trapped ? cf_trap.tval : 0;
  t[2] = trapped ? cf_trap.epc : 0;
  t[3] = trapped ? cf_trap.vstart : 0;
  t[4] = trapped ? cf_trap.to : 0;
  t[5] = cf_trap.count - o->trap_count_before;
  t[6] = trapped ? cf_trap.insn : 0;
  t[7] = 0;
  uint8_t *d = p1_rec_data(r) + 64;
  if (o->kind == CF_K_VEC) {
    p1_memcpy(d, o->v0, vb);
    p1_memcpy(d + vb, o->vbefore, vb);
    p1_memcpy(d + 2 * vb, o->vafter, vb);
  } else if (o->kind == CF_K_CP || o->kind == CF_K_WB) {
    if (o->line_valid) p1_memcpy(d, o->line, 64);
    else p1_memset(d, 0, 64);
  }
}

static void read_line(uint64_t va, uint8_t *d) {
  volatile const uint64_t *p = (volatile const uint64_t *)(uintptr_t)va;
  uint64_t *q = (uint64_t *)d;
  for (int i = 0; i < 8; i++) q[i] = p[i];
}

void cf_spm_cp(uint64_t va, uint64_t off, int snap) {
  cf_op_t o = {0};
  o.word = CF_ENCODE_SPM_CP(CF_X_RS1, CF_X_RS2);
  o.kind = CF_K_CP;
  o.a0 = va;
  o.a1 = off;
  o.a2_before = o.a2_after = CF_RD_SENTINEL;
  if (snap) {
    read_line(va, cf_line_buf);
    o.line = cf_line_buf;
    o.line_valid = 1;
  }
  o.trap_count_before = cf_trap.count;
  register uint64_t a0 __asm__("a0") = va;
  register uint64_t a1 __asm__("a1") = off;
  __asm__ volatile(".word %2" : "+r"(a0), "+r"(a1) : "i"(CF_ENCODE_SPM_CP(CF_X_RS1, CF_X_RS2)) : "memory");
  cf_log_op(&o);
}

void cf_spm_wb(uint64_t off, uint64_t va, int snap) {
  cf_op_t o = {0};
  o.word = CF_ENCODE_SPM_WB(CF_X_RS1, CF_X_RS2);
  o.kind = CF_K_WB;
  o.a0 = off;
  o.a1 = va;
  o.a2_before = o.a2_after = CF_RD_SENTINEL;
  o.trap_count_before = cf_trap.count;
  register uint64_t a0 __asm__("a0") = off;
  register uint64_t a1 __asm__("a1") = va;
  __asm__ volatile(".word %2" : "+r"(a0), "+r"(a1) : "i"(CF_ENCODE_SPM_WB(CF_X_RS1, CF_X_RS2)) : "memory");
  if (snap) {
    read_line(va, cf_line_buf);
    o.line = cf_line_buf;
    o.line_valid = 1;
  }
  cf_log_op(&o);
}

static uint64_t cf_seed = 0x0123456789ABCDEFull;
void cf_srand(uint64_t s) { cf_seed = s; }
uint64_t cf_rand(void) {   // splitmix64
  uint64_t z = (cf_seed += 0x9E3779B97F4A7C15ull);
  z = (z ^ (z >> 30)) * 0xBF58476D1CE4E5B9ull;
  z = (z ^ (z >> 27)) * 0x94D049BB133111EBull;
  return z ^ (z >> 31);
}
void cf_fill(void *p, uint32_t n, uint64_t salt) {
  uint64_t s = cf_seed;
  cf_seed = salt;
  uint8_t *b = (uint8_t *)p;
  for (uint32_t i = 0; i < n; i += 8) {
    uint64_t v = cf_rand();
    for (uint32_t k = 0; k < 8 && i + k < n; k++) b[i + k] = (uint8_t)(v >> (8 * k));
  }
  cf_seed = s;
}

void cf_irq_start(uint64_t period) {
  cf_irq_period = period;
  uint64_t now = *(volatile uint64_t *)(uintptr_t)CF_CLINT_MTIME;
  *(volatile uint64_t *)(uintptr_t)CF_CLINT_MTIMECMP = now + period;
  p1_csrs(mie, 1ull << 7);
  p1_csrs(mstatus, 1ull << 3);
}

void cf_irq_stop(void) {
  p1_csrc(mstatus, 1ull << 3);
  p1_csrc(mie, 1ull << 7);
  *(volatile uint64_t *)(uintptr_t)CF_CLINT_MTIMECMP = ~0ull;
  cf_irq_period = 0;
}
