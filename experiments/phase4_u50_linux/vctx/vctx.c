// S-mode + Sv39 test of the Linux vector context code (arch/riscv/kernel/cacheflex_vector.c: cf_vsave/cf_vrestore).
//
// vctx_kernel.h is cut out of the kernel patch at build time (extract_kernel_code.py), so the instructions executed
// here are the shipped ones.  The phases, each step with its own progress value (a hang names its step):
//   wrong   the reserved vector words a mispredicted branch of kernel code can fetch, with sstatus.VS as the kernel's
//           trap entry leaves it, then a restore + save (see s_wrong)
//   micro   restore + save round trips in S mode: vtype (vill included), vstart, buffer alignment, cold/warm TLB
//   flight  save right behind vector/scalar memory traffic that is still in flight
//   irq     the same round trips with machine timer interrupts landing inside the sequences
//   tasks   a two-privilege kernel model: U tasks take the lazy first use (illegal instruction with VS = Off ->
//           cf_vrestore of a vill context -> sret re-executes), are preempted by the timer and switched with
//           cacheflex_vstate_switch's rules after a satp write + sfence.vma (set_mm_noasid), and check every register
//   user_wrong  a program of its own (-DUSER_WRONG_PATH=1): a reserved vector word on a wrong path of the U tasks, which
//           have VS on by right (see u_wrong); it stalls the core as long as the RTL does not decode the word as illegal
#include "p1_rt.h"

typedef uint64_t u64;
typedef uint32_t u32;
typedef uint8_t u8;
#define UL(x) x##UL
#define _AC(X, Y) X##Y
#define STR1(x) #x
#define STR(x) STR1(x)
#define asm __asm__
#define CSR_STATUS 0x100
#define csr_read(c) ({ unsigned long v_; asm volatile("csrr %0, " STR(c) : "=r"(v_) :: "memory"); v_; })
#define csr_write(c, x) asm volatile("csrw " STR(c) ", %0" ::"r"((unsigned long)(x)) : "memory")
#define csr_set(c, x) asm volatile("csrs " STR(c) ", %0" ::"r"((unsigned long)(x)) : "memory")
#define csr_clear(c, x) asm volatile("csrc " STR(c) ", %0" ::"r"((unsigned long)(x)) : "memory")
#define csr_read_set(c, x) \
  ({ unsigned long v_; asm volatile("csrrs %0, " STR(c) ", %1" : "=r"(v_) : "r"((unsigned long)(x)) : "memory"); v_; })
#include "vctx_kernel.h"

#define VA(p) ((u64)(uintptr_t)(p))
#define NOINIT __attribute__((section(".noinit"), aligned(4096)))
#define PG 4096ull
#define KVA(k) (0xC0000000ull + (u64)(k) * PG)      // kernel buffers, 4 KiB supervisor pages
#define UVA(k) (0xC0200000ull + (u64)(k) * PG)      // user data, 4 KiB user pages
#define UALIAS(p) (VA(p) - 0x40000000ull)           // user view of the image (gigapage with U)
#define P_LEAF 0xC7ull                              // V R W A D
#define P_X 0x08ull
#define P_U 0x10ull
#define P_G 0x20ull

#define NBUF 8
#define BUFPG 3                                     // pages per kernel buffer (32 * 256 B + header + offset)
#define NTASK 3
#define UPG 10                                      // pages per user context
static u64 root[512] NOINIT, l1[512] NOINIT, l0k[512] NOINIT, l0u[512] NOINIT;
static u8 kbuf[NBUF][BUFPG * PG] NOINIT;
static u8 udata[NTASK][UPG * PG] NOINIT;
static u8 ustack[NTASK][PG] NOINIT;
static u8 scratch[4 * PG] NOINIT;
static u32 nb;                                      // 32 * vlenb
static u64 step;                                    // progress value
static u64 ticks_per_64k;                           // mtime ticks in 65536 core cycles

void m_entry(void), k_entry(void), run_s(void (*fn)(void));
extern u8 m_stack_top[];
struct task;
void k_ret_to_user(struct task *t) __attribute__((noreturn));

static u64 rng = 0x243F6A8885A308D3ull;
static u64 rnd(void) {
  u64 z = (rng += 0x9E3779B97F4A7C15ull);
  z = (z ^ (z >> 30)) * 0xBF58476D1CE4E5B9ull;
  z = (z ^ (z >> 27)) * 0x94D049BB133111EBull;
  return z ^ (z >> 31);
}
static void next_step(void) { p1_set_progress(++step); }
static void sfence(void) { asm volatile("sfence.vma" ::: "memory"); }

// ---- M mode: timer forwarding ------------------------------------------------------------------------------
#define MTIME (*(volatile u64 *)0x200BFF8ull)
#define MTIMECMP (*(volatile u64 *)0x2004000ull)
static volatile u64 m_rearm, m_irqs;                // m_rearm != 0: count and re-arm in M, S never sees it
u64 m_trap_c(u64 *f) {
  u64 cause = p1_csrr(mcause);
  if (cause == ((1ull << 63) | 7)) {
    m_irqs++;
    if (m_rearm) {
      MTIMECMP = MTIME + m_rearm;
    } else {
      MTIMECMP = ~0ull;
      p1_csrs(mip, 1 << 5);
    }
    return 0;
  }
  if (cause == 9 && f[17] == 99) {
    p1_csrs(mstatus, 3 << 11);
    return 1;
  }
  if (cause == 9 && f[17] == 1) {
    p1_csrc(mip, 1 << 5);
    MTIMECMP = f[10] == ~0ull ? ~0ull : MTIME + f[10];
    p1_csrw(mepc, p1_csrr(mepc) + 4);
    return 0;
  }
  p1_printf("[vctx] UNEXPECTED M TRAP cause=%lx epc=%lx tval=%lx step=%lu\n", cause, p1_csrr(mepc), p1_csrr(mtval), step);
  p1_exit(0x41);
}
static void sbi_timer(u64 delta) {
  register u64 a0 asm("a0") = delta;
  register u64 a7 asm("a7") = 1;
  asm volatile("ecall" : "+r"(a0) : "r"(a7) : "memory");
}
static u64 cyc2tick(u64 cyc) { u64 t = (cyc * ticks_per_64k) >> 16; return t ? t : 1; }

// ---- S-mode round trips --------------------------------------------------------------------------------------
static struct cf_vstate *pa_vs(int b, u64 off) { return (struct cf_vstate *)(kbuf[b] + off); }
static struct cf_vstate *va_vs(int b, u64 off) { return (struct cf_vstate *)(uintptr_t)(KVA(b * BUFPG) + off); }
static void fill_vs(struct cf_vstate *v, u64 vtype, u64 vl, u64 vstart, u64 vcsr) {
  v->vtype = vtype; v->vl = vl; v->vstart = vstart; v->vcsr = vcsr;
  for (u32 i = 0; i < nb; i += 8) *(u64 *)(v->data + i) = rnd();
}
static int same_vs(const char *what, const struct cf_vstate *a, const struct cf_vstate *b) {
  u32 bad = 0, first = 0;
  for (u32 i = 0; i < nb; i++)
    if (a->data[i] != b->data[i] && !bad++) first = i;
  int csr = a->vtype == b->vtype && a->vl == b->vl && a->vstart == b->vstart && a->vcsr == b->vcsr;
  P1_CHECK(!bad && csr, "%s step %lu: %u bytes differ (first v%u+%u) vtype %lx/%lx vl %lu/%lu vstart %lu/%lu vcsr %lx/%lx",
           what, step, bad, first / cf_vlenb, first % cf_vlenb, a->vtype, b->vtype, a->vl, b->vl, a->vstart, b->vstart,
           a->vcsr, b->vcsr);
  return !bad && csr;
}
static const struct { u64 vtype; int vl; } VT[] = {   // vl: -1 = VLMAX, else the value
  {1ull << 63, 0}, {0xC0, -1}, {0x08 | 3, -1}, {0x18 | 3, 3}, {0xC0, 0}, {0x10 | 7, 1},
};
static u64 vl_of(int i) {
  if (VT[i].vl >= 0) return (u64)VT[i].vl;
  u64 sew = (VT[i].vtype >> 3) & 7, lmul = VT[i].vtype & 7;      // only integral LMUL uses VLMAX here
  return ((u64)cf_vlenb >> sew) << lmul;
}
static u64 live_vstart(void) {
  unsigned long old = cf_v_enable();
  u64 v = csr_read(CF_CSR_VSTART);
  cf_v_restore_status(old);
  return v;
}
static void round_trips(const char *what, int reps) {
  // offsets of the struct: 0 = kzalloc (data at 32 mod 64), 32 = 64 B aligned data, 8, page crossing
  const u64 off[4] = {0, 32, 8, PG - 32 - 24};
  for (int r = 0; r < reps; r++)
    for (int cold = 0; cold < 2; cold++)
      for (unsigned t = 0; t < sizeof VT / sizeof VT[0]; t++)
        for (int o = 0; o < 4; o++) {
          u64 vl = vl_of((int)t), vstart = vl > 1 && (o & 1) ? 1 + rnd() % (vl - 1) : 0;
          next_step();
          fill_vs(pa_vs(0, off[o]), VT[t].vtype, vl, vstart, rnd() & 7);
          p1_memset(pa_vs(1, off[o]), 0xA5, sizeof(struct cf_vstate) + nb);
          if (cold) sfence();
          cf_vrestore(va_vs(0, off[o]));
          if (cold) sfence();
          cf_vsave(va_vs(1, off[o]));
          u64 live = live_vstart();                     // fork and signal delivery go on with the registers they saved
          same_vs(what, pa_vs(0, off[o]), pa_vs(1, off[o]));
          P1_CHECK(live == vstart, "%s step %lu: the save left vstart = %lu, it was %lu", what, step, live, vstart);
        }
}
static void s_micro(void) { round_trips("micro", 1); }

// Vector instructions of the interrupted user task: VS is on for them alone, then the trap entry clears its bits.  No
// branch may stand between the two CSR writes (see s_wrong).
#define USER_V(...)                                                                                                    \
  do {                                                                                                                \
    csr_set(CSR_STATUS, CF_SR_VS);                                                                                    \
    asm volatile(__VA_ARGS__);                                                                                        \
    csr_clear(CSR_STATUS, KERNEL_ENTRY_CLEAR);                                                                        \
  } while (0)

static void s_flight(void) {
  for (int kind = 0; kind < 6; kind++)
    for (int n = 0; n < 8; n++) {
      next_step();
      fill_vs(pa_vs(0, 0), 0xC0 | 3, 8 * cf_vlenb, 0, 0);
      cf_vrestore(va_vs(0, 0));
      if (n & 1) sfence();
      u64 p = KVA(4 * BUFPG) + (n >> 1) * 40, stride = 64 + 8 * (u64)n, x = 0;
      switch (kind) {
        case 0:   // unit-stride store groups
          USER_V("vse8.v v0, (%0)\nvse8.v v8, (%1)\nvse8.v v16, (%0)\nvse8.v v24, (%1)" ::"r"(p), "r"(p + 2048) : "memory");
          break;
        case 1:   // strided stores (one access per element)
          USER_V("vsetvli zero, %2, e8, m1, ta, ma\nvsse8.v v8, (%0), %1" ::"r"(p), "r"(stride), "r"(16) : "memory");
          break;
        case 2:   // loads into the groups that are saved
          USER_V("vle8.v v8, (%0)\nvle8.v v24, (%0)" ::"r"(p) : "memory");
          break;
        case 3:   // long-latency arithmetic
          USER_V("vsetvli zero, %0, e64, m8, ta, ma\nvdivu.vv v8, v16, v24\nvdivu.vv v0, v24, v16" ::"r"(8) : "memory");
          break;
        case 4:   // scalar stores and a scalar load that walks the page table
          for (int i = 0; i < 16; i++) ((volatile u64 *)(uintptr_t)p)[i] = x + i;
          x += *(volatile u64 *)(uintptr_t)(KVA(5 * BUFPG) + 8 * n);
          break;
        default:  // strided load
          USER_V("vsetvli zero, %2, e8, m1, ta, ma\nvlse8.v v8, (%0), %1" ::"r"(p), "r"(stride), "r"(16) : "memory");
      }
      cf_vsave(va_vs(1, 0));                          // the registers are quiescent now: a second save must agree
      cf_vsave(va_vs(2, 0));
      same_vs("flight", pa_vs(1, 0), pa_vs(2, 0));
      if (kind != 2 && kind != 3 && kind != 5)        // no register was written since the restore
        P1_CHECK(!p1_memcmp(pa_vs(0, 0)->data, pa_vs(1, 0)->data, nb), "flight kind %d n %d: saved data differ", kind, n);
    }
}
static void s_irq(void) { round_trips("irq", 2); }

// ---- wrong-path vector words -----------------------------------------------------------------------------------
// Behind a mispredicted branch or return the core fetches whatever bytes are there.  With sstatus.VS on it issues words
// that look like vector instructions to the vector unit before the branch resolves.  A reserved OP-V encoding that the
// illegal-instruction filter does not know gets a load-queue entry, is killed, and the entry is never released since no
// unit writes a result for it: the next vsetvl waits for an empty load queue for ever ("Pipeline has hung").  With VS
// off the decoder marks the word as excepting and it is never issued.  So the kernel must run with VS off outside its
// save and restore code.  0xc70330d7 is the word found in the recorded stall of a Linux boot.
//
// This phase is the first one, so the branch predictors know the words when the others run: a return or a branch of
// their C code can fetch them too.  The program keeps the rule of the kernel in all S and M mode code (main, USER_V).
#define WP_WORD 0xc70330d7
#ifndef WRONG_PATH_ONLY
#define WRONG_PATH_ONLY 0                             // 1: stop after this phase
#endif
#define WP_SITE(n)                                                                                                    \
  __attribute__((noinline, aligned(64))) static void wp_site##n(u64 a, u64 b) {                                       \
    asm volatile("div t0, %0, %1\ndiv t0, t0, %1\nbnez t0, 1f\n.rept " #n "\nnop\n.endr\n.rept 4\n.word %2\n.endr\n1:" \
                 "div t0, %0, %1\ndiv t0, t0, %1\nbeqz t0, 2f\nj 3f\n"                                                \
                 "2:.rept " #n "\nnop\n.endr\n.rept 4\n.word %2\n.endr\n3:"                                          \
                 ::"r"(a), "r"(b), "i"(WP_WORD) : "t0");                                                              \
  }
WP_SITE(0) WP_SITE(1) WP_SITE(2) WP_SITE(3) WP_SITE(5) WP_SITE(8) WP_SITE(13) WP_SITE(21)
static void (*const wp_site[8])(u64, u64) = {wp_site0, wp_site1, wp_site2, wp_site3, wp_site5, wp_site8, wp_site13, wp_site21};
static void s_wrong(void) {
  for (int n = 0; n < 8; n++) {
    next_step();
    fill_vs(pa_vs(0, 0), 0xC0, cf_vlenb, 0, 0);
    cf_vrestore(va_vs(0, 0));
    csr_set(CSR_STATUS, CF_SR_VS);                    // the interrupted user task had live vector state
    csr_clear(CSR_STATUS, KERNEL_ENTRY_CLEAR);        // what the kernel's trap entry clears
    wp_site[n](~0ull >> 1, 3);                        // two branches, the words on the taken and on the other side
    cf_vrestore(va_vs(0, 0));
    cf_vsave(va_vs(1, 0));
    same_vs("wrong", pa_vs(0, 0), pa_vs(1, 0));
  }
}

// ---- kernel model ----------------------------------------------------------------------------------------------
struct task {
  u64 x[32], epc, status;                 // offsets used by vctx_entry.S
  struct cf_vstate *vstate;               // kernel VA, NULL until the first use
  u64 iters, first_use, saves, restores, preempts, errs;
  int done;
};
static struct task task[NTASK] __attribute__((aligned(64)));
static u64 kticks, knested, tick_cyc;

struct uctx { u64 seed, iters, vlenb, scalar_only; };   // page 0 of the user data; then src A, src B, dst, scratch (2 pages each)
#define U_ECALL(n, a) ({ register u64 a0 asm("a0") = (a); register u64 a7 asm("a7") = (n); \
                         asm volatile("ecall" : "+r"(a0) : "r"(a7) : "memory"); a0; })

static __attribute__((noinline)) void u_task(struct uctx *c) {     // runs in U through the alias
  const u64 vb = c->vlenb, bytes = 32 * vb;
  u8 *base = (u8 *)c + PG, *dst = base + 4 * PG, *scr = base + 6 * PG;
  u64 h = c->seed * 0x9E3779B97F4A7C15ull | 1;
  for (u64 i = 0; i < c->iters; i++) {
    h = h * 0xD1342543DE82EF95ull + 0x63;
    u64 err = 0, spin = (h >> 40) & 63;
    if (c->scalar_only) {
      for (u64 k = 0; k < 40 * spin; k++) asm volatile("" ::: "memory");
    } else {
      const u8 *src = base + (i & 1) * 2 * PG, *q = src;
      u64 vt = ((h >> 33) & 3) << 3 | ((h >> 37) & 3), avl = 1 + ((h >> 50) & 63), vl, vcsr = (h >> 58) & 7, r, s8 = 8 * vb;
      asm volatile("vl8re8.v v0, (%0)\nadd %0, %0, %1\nvl8re8.v v8, (%0)\nadd %0, %0, %1\nvl8re8.v v16, (%0)\n"
                   "add %0, %0, %1\nvl8re8.v v24, (%0)" : "+r"(q) : "r"(s8) : "memory");
      asm volatile("vsetvl %0, %1, %2\ncsrw vcsr, %3" : "=&r"(vl) : "r"(avl), "r"(vt), "r"(vcsr));
      for (u64 k = 0; k < spin; k++) {
        if (k & 1) asm volatile("vs4r.v v8, (%0)" ::"r"(scr) : "memory");
        if (k & 2) asm volatile("vl8re8.v v16, (%0)" ::"r"(src + 2 * s8) : "memory");
        for (int w = 0; w < 20; w++) asm volatile("" ::: "memory");
      }
      asm volatile("csrr %0, vl" : "=r"(r)); err |= (r != vl) << 0;
      asm volatile("csrr %0, vtype" : "=r"(r)); err |= (r != vt) << 1;
      asm volatile("csrr %0, vcsr" : "=r"(r)); err |= (r != vcsr) << 2;
      asm volatile("csrr %0, vstart" : "=r"(r)); err |= (r != 0) << 3;
      u8 *d = dst;
      asm volatile("vs8r.v v0, (%0)\nadd %0, %0, %1\nvs8r.v v8, (%0)\nadd %0, %0, %1\nvs8r.v v16, (%0)\n"
                   "add %0, %0, %1\nvs8r.v v24, (%0)" : "+r"(d) : "r"(s8) : "memory");
      for (u64 b = 0; b < bytes; b += 8)
        if (*(volatile u64 *)(dst + b) != *(const u64 *)(src + b)) { err |= 1 << 4 | (b / vb) << 8; break; }
    }
    if (err) U_ECALL(4, err);
    U_ECALL((h >> 45) & 3 ? 1 : 3, i);
  }
  U_ECALL(2, 0);
  for (;;) ;
}

// The wrong path in user mode: the program has live vector state, so VS has to be on while it runs any code, and the kernel
// can do nothing about the words its branches fetch.  0x069300d7 is no instruction of a program: it is the upper half of a
// `bgeu a4, a3` and the lower half of the `addi a3, a4, 1` behind it, as they stand in the C library.  A recorded boot of
// Linux started a wrong path between them in user mode; the kernel's next vector restore then waited for ever.  With this
// bitstream's RTL the phase must stall, whatever the kernel does; with RTL that decodes reserved OP-V words as illegal it passes.
#ifndef USER_WRONG_PATH
#define USER_WRONG_PATH 0                             // 1: this phase alone
#endif
#if USER_WRONG_PATH
#ifndef UWP_WORD
#define UWP_WORD 0x069300d7                           // control: a legal word (0x02840457, vadd.vv v8, v8, v8) passes
#endif
#define UWP(n)                                                                                                        \
  asm volatile("div t0, %0, %1\ndiv t0, t0, %1\nbnez t0, 1f\n.rept " #n "\nnop\n.endr\n.rept 4\n.word %2\n.endr\n1:"    \
               "div t0, %0, %1\ndiv t0, t0, %1\nbeqz t0, 2f\nj 3f\n"                                                  \
               "2:.rept " #n "\nnop\n.endr\n.rept 4\n.word %2\n.endr\n3:"                                            \
               ::"r"(~0ull >> 1), "r"(3ull), "i"(UWP_WORD) : "t0");                                                    \
  U_ECALL(3, n);                                      /* a system call that switches the task: save and restore */
static __attribute__((noinline)) void u_wrong(struct uctx *c) {     // runs in U through the alias
  asm volatile("vsetvli t0, zero, e8, m1, ta, ma\nvmv.v.i v8, 5" ::: "t0");      // first use: VS is on from here
  UWP(0) UWP(1) UWP(2) UWP(3) UWP(5) UWP(8) UWP(13) UWP(21)
  u64 bad;
  asm volatile("vmsne.vi v0, v8, 5\nvcpop.m %0, v0" : "=r"(bad));
  if (bad) U_ECALL(4, bad);
  U_ECALL(2, 0);
  for (;;) ;
}
#endif

static void set_vs(struct task *t, u64 vs) { t->status = (t->status & ~CF_SR_VS) | vs; }
static struct task *pick(struct task *prev) {        // round robin; the switch follows context_switch()
  struct task *next = prev;
  for (int i = 1; i <= NTASK; i++) {
    struct task *t = &task[(prev - task + i) % NTASK];
    if (!t->done) { next = t; break; }
  }
  if (next->done) {                                  // everybody finished: leave S mode
    register u64 a7 asm("a7") = 99;
    asm volatile("ecall" ::"r"(a7));
    __builtin_unreachable();
  }
  if (next == prev) return prev;
  csr_write(0x180, (8ull << 60) | (VA(root) >> 12)); // set_mm_noasid: satp, local_flush_tlb_all
  sfence();
  if (prev->vstate && !prev->done && (prev->status & CF_SR_VS) == CF_SR_VS_DIRTY) {   // cacheflex_vstate_switch
    cf_vsave(prev->vstate);
    set_vs(prev, CF_SR_VS_CLEAN);
    prev->saves++;
  }
  if (next->vstate && (next->status & CF_SR_VS) != CF_SR_VS_OFF) {
    cf_vrestore(next->vstate);
    next->restores++;
  }
  return next;
}
static void rearm(void) { sbi_timer(cyc2tick(tick_cyc / 2 + rnd() % tick_cyc)); }

struct task *k_trap_user(struct task *t) {
  u64 cause = csr_read(0x142);
  if (cause == ((1ull << 63) | 5)) {
    kticks++;
    t->preempts++;
    rearm();
    return pick(t);
  }
  if (cause == 8) {
    u64 n = t->x[17];
    t->epc += 4;
    if (n == 4) {
      t->errs++;
      P1_CHECK(0, "task %d iter %lu: state differs: bits %lx (1 vl 2 vtype 4 vcsr 8 vstart 16 data, reg %lu)",
               (int)(t - task), t->iters, t->x[10] & 0xff, t->x[10] >> 8);
      return t;
    }
    if (n == 2) { t->done = 1; return pick(t); }
    t->iters++;
    next_step();
    return n == 3 ? pick(t) : t;
  }
  if (cause == 2 && (t->status & CF_SR_VS) == CF_SR_VS_OFF && !t->vstate) {   // cacheflex_vector_first_use
    int b = (int)(t - task);
    p1_memset(kbuf[b], 0, sizeof(struct cf_vstate) + nb);
    pa_vs(b, 0)->vtype = CF_VTYPE_VILL;
    t->vstate = va_vs(b, 0);
    csr_set(CSR_STATUS, 2);                          // the trap handler runs with interrupts on
    cf_vrestore(t->vstate);
    csr_clear(CSR_STATUS, 2);
    set_vs(t, CF_SR_VS_CLEAN);
    t->first_use++;
    return t;
  }
  p1_printf("[vctx] UNEXPECTED U TRAP task %d cause=%lx epc=%lx tval=%lx status=%lx\n", (int)(t - task), cause, t->epc,
            csr_read(0x143), t->status);
  p1_exit(0x42);
}
void k_trap_kernel(u64 *f) {
  u64 cause = csr_read(0x142);
  if (cause == ((1ull << 63) | 5)) {
    knested++;
    rearm();
    return;
  }
  p1_printf("[vctx] UNEXPECTED S TRAP cause=%lx epc=%lx tval=%lx step=%lu\n", cause, f[32], csr_read(0x143), step);
  p1_exit(0x43);
}
static void s_tasks(void) {
  for (int i = 0; i < NTASK; i++) {
    struct uctx *c = (struct uctx *)udata[i];
    p1_memset(&task[i], 0, sizeof task[i]);
    c->seed = (u64)i + 1 + step; c->iters = 40; c->vlenb = cf_vlenb; c->scalar_only = i == NTASK - 1;
    for (u64 b = 0; b < 4 * PG; b += 8) *(u64 *)(udata[i] + PG + b) = rnd();
    task[i].x[2] = UALIAS(ustack[i]) + PG;
    task[i].x[10] = UVA(i * UPG);
#if USER_WRONG_PATH
    task[i].epc = UALIAS(u_wrong);
#else
    task[i].epc = UALIAS(u_task);
#endif
    task[i].status = 2ull << 32 | 1ull << 13 | 1ull << 5;           // UXL = 64, FS = Initial, VS = Off, SPIE
  }
  rearm();
  k_ret_to_user(&task[0]);
}

int main(void) {
  p1_out_init(P1_TEST_ID);
  cf_vlenb = (u32)p1_csrr(vlenb);
  nb = 32 * cf_vlenb;
  p1_csrc(mstatus, KERNEL_ENTRY_CLEAR & CF_SR_VS);    // the start-up code turned VS on; the fixed firmware leaves it off
  p1_printf("[vctx] VLEN=%d vlenb=%u\n", VLEN_BITS, cf_vlenb);
  for (int i = 0; i < 512; i++) root[i] = l1[i] = l0k[i] = l0u[i] = 0;
  root[1] = 0x80000000ull >> 12 << 10 | P_LEAF | P_X | P_U;
  root[2] = 0x80000000ull >> 12 << 10 | P_LEAF | P_X | P_G;
  root[3] = VA(l1) >> 12 << 10 | 1;
  l1[0] = VA(l0k) >> 12 << 10 | 1;
  l1[1] = VA(l0u) >> 12 << 10 | 1;
  for (u32 i = 0; i < sizeof kbuf / PG; i++) l0k[i] = (VA(kbuf) + i * PG) >> 12 << 10 | P_LEAF | P_G;
  for (u32 i = 0; i < sizeof udata / PG; i++) l0u[i] = (VA(udata) + i * PG) >> 12 << 10 | P_LEAF | P_U;
  p1_memset(scratch, 0, sizeof scratch);
  asm volatile("fence rw, rw");
  p1_csrw(mtvec, VA(m_entry));
  p1_csrw(mscratch, VA(m_stack_top));
  p1_csrw(stvec, VA(k_entry));
  p1_csrw(sscratch, 0);
  p1_csrw(pmpaddr0, ~0ull);
  p1_csrw(pmpcfg0, 0x1F);
  p1_csrw(medeleg, 1 << 0 | 1 << 1 | 1 << 2 | 1 << 3 | 1 << 4 | 1 << 5 | 1 << 6 | 1 << 7 | 1 << 8 | 1 << 12 | 1 << 13 | 1 << 15);
  p1_csrw(mideleg, 1 << 5);
  p1_csrw(mcounteren, 7);
  p1_csrw(satp, (8ull << 60) | (VA(root) >> 12));
  sfence();
  u64 c0 = p1_rdcycle(), t0 = MTIME;
  while (p1_rdcycle() - c0 < 65536) ;
  ticks_per_64k = MTIME - t0;
  p1_printf("[vctx] mtime: %lu ticks per 65536 cycles\n", ticks_per_64k);

#if USER_WRONG_PATH
  p1_printf("[vctx] user_wrong from step %lu (trap entry clears %lx), word %lx\n", step + 1, (u64)KERNEL_ENTRY_CLEAR,
            (u64)UWP_WORD);
  tick_cyc = 1000000;                                 // no timer interrupt: the system calls switch the tasks
  p1_csrs(mie, 1 << 7 | 1 << 5);
  run_s(s_tasks);
  MTIMECMP = ~0ull;
  for (int i = 0; i < NTASK; i++) {
    p1_printf("[vctx]   task %d: system calls %lu saves %lu restores %lu errors %lu\n", i, task[i].iters, task[i].saves,
              task[i].restores, task[i].errs);
    P1_CHECK(task[i].iters == 8 && task[i].saves && task[i].restores && !task[i].errs, "task %d", i);
  }
  p1_csrw(mie, 0);
  p1_csrw(satp, 0);
  return p1_finish("vctx");
#endif
  p1_printf("[vctx] wrong from step %lu (trap entry clears %lx)\n", step + 1, (u64)KERNEL_ENTRY_CLEAR);
  run_s(s_wrong);
  if (WRONG_PATH_ONLY) return p1_finish("vctx");
  p1_printf("[vctx] micro from step %lu\n", step + 1);
  run_s(s_micro);
  p1_printf("[vctx] flight from step %lu\n", step + 1);
  run_s(s_flight);

  p1_printf("[vctx] irq from step %lu\n", step + 1);
  m_rearm = cyc2tick(700);
  MTIMECMP = MTIME + 1;
  p1_csrs(mie, 1 << 7);
  run_s(s_irq);
  p1_csrc(mie, 1 << 7);
  MTIMECMP = ~0ull;
  m_rearm = 0;
  p1_printf("[vctx] irq: %lu machine timer interrupts\n", m_irqs);
  P1_CHECK(m_irqs > 0, "no machine timer interrupt was taken");

  static const u64 period[3] = {20000, 6000, 2500};
  p1_csrs(mie, 1 << 7 | 1 << 5);
  for (int p = 0; p < 3; p++) {
    tick_cyc = period[p];
    kticks = knested = 0;
    p1_printf("[vctx] tasks (tick ~%lu cycles) from step %lu\n", tick_cyc, step + 1);
    run_s(s_tasks);
    MTIMECMP = ~0ull;
    p1_csrc(mip, 1 << 5);
    p1_csrw(sscratch, 0);
    for (int i = 0; i < NTASK; i++)
      p1_printf("[vctx]   task %d: iters %lu first_use %lu saves %lu restores %lu preempts %lu errors %lu\n", i,
                task[i].iters, task[i].first_use, task[i].saves, task[i].restores, task[i].preempts, task[i].errs);
    p1_printf("[vctx]   timer interrupts: %lu in U, %lu inside the first-use restore\n", kticks, knested);
    for (int i = 0; i < NTASK; i++) {
      P1_CHECK(task[i].iters == 40 && !task[i].errs, "task %d: %lu of 40 iterations, %lu errors", i, task[i].iters, task[i].errs);
      P1_CHECK(task[i].first_use == (u64)(i != NTASK - 1), "task %d: %lu first uses", i, task[i].first_use);
      P1_CHECK(i == NTASK - 1 || (task[i].saves && task[i].restores), "task %d was never switched with live state", i);
    }
  }
  p1_csrw(mie, 0);
  p1_csrw(satp, 0);
  return p1_finish("vctx");
}
