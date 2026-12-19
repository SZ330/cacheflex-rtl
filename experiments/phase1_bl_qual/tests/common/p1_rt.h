// Phase-1 BL qualification bare-metal runtime (M-mode, no libc).
#ifndef P1_RT_H
#define P1_RT_H

#include <stdint.h>
#include <stddef.h>

#ifndef VLEN_BITS
#error "compile with -DVLEN_BITS=<128|256|512|1024|2048>"
#endif
#define VLENB_EXP (VLEN_BITS / 8)

// ---- HTIF-style mailbox (served by harness/p1_tsi.cc) ----------------------
extern volatile uint64_t tohost;
extern volatile uint64_t fromhost;
extern volatile uint64_t p1_progress;   // watched by the harness stall watchdog

void p1_putc(char c);
void p1_puts(const char *s);
int p1_printf(const char *fmt, ...);
void p1_exit(int code) __attribute__((noreturn));
// The fence makes the new value globally visible before the next probe/case
// starts: a probe that wedges the core early can otherwise leave this store
// (and the record header) undrained, mis-attributing the hang to the
// previous probe (observed at VLEN=256 in arith_int).
static inline void p1_set_progress(uint64_t v) {
  p1_progress = v;
  __asm__ volatile("fence rw, rw" ::: "memory");
}

// ---- result buffer (dumped coherently by the harness after exit) -----------
#define P1_OUT_MAGIC 0x4655424f54553150ULL  /* "P1OUTBUF" */
typedef struct {
  uint32_t id;
  uint32_t nbytes;
  uint64_t meta[7];
} p1_rec_t;  // 64 B; record data follows, 64 B aligned
extern uint8_t p1_outbuf[];
void p1_out_init(uint64_t test_id);
p1_rec_t *p1_out_rec(uint32_t id, uint32_t nbytes);
static inline uint8_t *p1_rec_data(p1_rec_t *r) { return (uint8_t *)(r + 1); }

// ---- traps -----------------------------------------------------------------
enum { P1_TRAP_FATAL = 0, P1_TRAP_SKIP = 1, P1_TRAP_RESUME = 2 };
typedef struct {
  uint64_t count;
  uint64_t mcause, mepc, mtval, vstart, mstatus;
  uint64_t a1;      // x11 at trap entry (precise-state probe)
  uint64_t insn;    // instruction bits at mepc
} p1_trap_t;
extern volatile p1_trap_t p1_trap;
extern volatile int p1_trap_mode;
extern volatile uint64_t p1_trap_resume;
extern volatile int p1_trap_keep_vstart;  // 1: do not clear vstart when skipping
void p1_trap_reset(void);

// ---- checks ----------------------------------------------------------------
extern volatile uint64_t p1_fail_count;
extern volatile uint64_t p1_check_count;
#define P1_CHECK(cond, ...)                                     \
  do {                                                          \
    p1_check_count++;                                           \
    if (!(cond)) {                                              \
      p1_fail_count++;                                          \
      p1_printf("[CHECK-FAIL] %s:%d ", __FILE__, __LINE__);     \
      p1_printf(__VA_ARGS__);                                   \
      p1_printf("\n");                                          \
    }                                                           \
  } while (0)

// ---- CSR helpers -------------------------------------------------------------
#define p1_csrr(csr) ({ uint64_t __v; __asm__ volatile("csrr %0, " #csr : "=r"(__v) :: "memory"); __v; })
#define p1_csrw(csr, v) __asm__ volatile("csrw " #csr ", %0" :: "r"((uint64_t)(v)) : "memory")
#define p1_csrs(csr, v) __asm__ volatile("csrs " #csr ", %0" :: "r"((uint64_t)(v)) : "memory")
#define p1_csrc(csr, v) __asm__ volatile("csrc " #csr ", %0" :: "r"((uint64_t)(v)) : "memory")
static inline uint64_t p1_rdcycle(void) { return p1_csrr(mcycle); }
static inline uint64_t p1_rdinstret(void) { return p1_csrr(minstret); }

void *p1_memset(void *d, int c, size_t n);
void *p1_memcpy(void *d, const void *s, size_t n);
int p1_memcmp(const void *a, const void *b, size_t n);

// Standard test epilogue: print totals and return the exit code.
int p1_finish(const char *name);

#endif
