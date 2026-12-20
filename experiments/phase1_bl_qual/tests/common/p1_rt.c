// Phase-1 BL qualification bare-metal runtime implementation.
#include <stdarg.h>
#include "p1_rt.h"

volatile uint64_t tohost __attribute__((section(".tohost"), aligned(64)));
volatile uint64_t fromhost __attribute__((section(".tohost"), aligned(64)));
volatile uint64_t p1_progress __attribute__((section(".tohost"), aligned(64)));

#ifndef P1_OUT_BYTES
#define P1_OUT_BYTES (2u << 20)
#endif
uint8_t p1_outbuf[P1_OUT_BYTES] __attribute__((section(".noinit"), aligned(64)));

volatile p1_trap_t p1_trap;
volatile int p1_trap_mode;
volatile uint64_t p1_trap_resume;
volatile int p1_trap_keep_vstart;
volatile uint64_t p1_fail_count;
volatile uint64_t p1_check_count;

static void p1_syscall(uint64_t v) {
  tohost = v;
  while (tohost != 0) {
  }
}

void p1_putc(char c) { p1_syscall((1ULL << 56) | (1ULL << 48) | (uint8_t)c); }

void p1_puts(const char *s) {
  if (*s) p1_syscall((2ULL << 56) | ((uint64_t)(uintptr_t)s & 0xffffffffffffULL));
}

void p1_exit(int code) {
  __asm__ volatile("fence" ::: "memory");
  tohost = ((uint64_t)(uint32_t)code << 1) | 1;
  for (;;) {
  }
}

void *p1_memset(void *d, int c, size_t n) {
  uint8_t *p = (uint8_t *)d;
  while (n--) *p++ = (uint8_t)c;
  return d;
}

void *p1_memcpy(void *d, const void *s, size_t n) {
  uint8_t *p = (uint8_t *)d;
  const uint8_t *q = (const uint8_t *)s;
  while (n--) *p++ = *q++;
  return d;
}

int p1_memcmp(const void *a, const void *b, size_t n) {
  const uint8_t *p = (const uint8_t *)a, *q = (const uint8_t *)b;
  for (; n; n--, p++, q++)
    if (*p != *q) return *p < *q ? -1 : 1;
  return 0;
}

// GCC may emit calls to these for struct copies / zeroing.
void *memset(void *d, int c, size_t n) { return p1_memset(d, c, n); }
void *memcpy(void *d, const void *s, size_t n) { return p1_memcpy(d, s, n); }
int memcmp(const void *a, const void *b, size_t n) { return p1_memcmp(a, b, n); }

// ---- printf (subset: %c %s %d %u %x %p, l/ll, 0-padding, width) -----------
static char *fmt_u(char *o, uint64_t v, int base, int width, char pad) {
  char tmp[24];
  int n = 0;
  do {
    int d = (int)(v % base);
    tmp[n++] = (char)(d < 10 ? '0' + d : 'a' + d - 10);
    v /= base;
  } while (v);
  while (n < width) tmp[n++] = pad;
  while (n) *o++ = tmp[--n];
  return o;
}

int p1_printf(const char *fmt, ...) {
  char buf[256];
  char *o = buf, *end = buf + sizeof(buf) - 24;
  va_list ap;
  va_start(ap, fmt);
  for (const char *f = fmt; *f && o < end; f++) {
    if (*f != '%') { *o++ = *f; continue; }
    f++;
    char pad = ' ';
    int width = 0, lng = 0;
    if (*f == '0') { pad = '0'; f++; }
    while (*f >= '0' && *f <= '9') width = width * 10 + (*f++ - '0');
    while (*f == 'l') { lng++; f++; }
    switch (*f) {
      case 'c': *o++ = (char)va_arg(ap, int); break;
      case 's': {
        const char *s = va_arg(ap, const char *);
        while (*s && o < end) *o++ = *s++;
        break;
      }
      case 'd': {
        int64_t v = lng ? va_arg(ap, int64_t) : va_arg(ap, int);
        if (v < 0) { *o++ = '-'; v = -v; }
        o = fmt_u(o, (uint64_t)v, 10, width, pad);
        break;
      }
      case 'u': o = fmt_u(o, lng ? va_arg(ap, uint64_t) : va_arg(ap, unsigned), 10, width, pad); break;
      case 'x': o = fmt_u(o, lng ? va_arg(ap, uint64_t) : va_arg(ap, unsigned), 16, width, pad); break;
      case 'p': o = fmt_u(o, (uint64_t)(uintptr_t)va_arg(ap, void *), 16, 16, '0'); break;
      case '%': *o++ = '%'; break;
      default: *o++ = '?'; break;
    }
  }
  va_end(ap);
  *o = 0;
  p1_puts(buf);
  return (int)(o - buf);
}

// ---- result buffer ---------------------------------------------------------
static uint64_t out_used;
void p1_out_init(uint64_t test_id) {
  uint64_t *h = (uint64_t *)p1_outbuf;
  for (int i = 0; i < 8; i++) h[i] = 0;
  h[0] = P1_OUT_MAGIC;
  out_used = 64;
  h[1] = out_used;
  h[2] = 0;
  h[3] = p1_csrr(vlenb);
  h[4] = test_id;
}

p1_rec_t *p1_out_rec(uint32_t id, uint32_t nbytes) {
  uint64_t *h = (uint64_t *)p1_outbuf;
  if (out_used + 64 + nbytes + 64 > P1_OUT_BYTES) {
    p1_printf("[p1] outbuf overflow (rec %u, %u B)\n", id, nbytes);
    p1_exit(0x7e);
  }
  p1_rec_t *r = (p1_rec_t *)(p1_outbuf + out_used);
  r->id = id;
  r->nbytes = nbytes;
  for (int i = 0; i < 7; i++) r->meta[i] = 0;
  out_used += 64 + ((nbytes + 63u) & ~63u);
  h[1] = out_used;
  h[2]++;
  return r;
}

// ---- traps -----------------------------------------------------------------
void p1_trap_reset(void) {
  p1_trap.count = 0;
  p1_trap.mcause = p1_trap.mepc = p1_trap.mtval = p1_trap.vstart = ~0ULL;
  p1_trap.mstatus = p1_trap.a1 = p1_trap.insn = ~0ULL;
  p1_trap_mode = P1_TRAP_SKIP;
  p1_trap_resume = 0;
  p1_trap_keep_vstart = 0;
}

void p1_trap_c(uint64_t *f) {
  uint64_t mcause = p1_csrr(mcause), mepc = f[32], mtval = p1_csrr(mtval);
  uint64_t mstatus = p1_csrr(mstatus);
  int vs_on = ((mstatus >> 9) & 3) != 0;
  uint64_t vstart = vs_on ? p1_csrr(vstart) : ~0ULL;
  uint16_t lo = *(volatile uint16_t *)mepc;
  uint64_t insn = lo;
  int len = (lo & 3) == 3 ? 4 : 2;
  if (len == 4) insn |= (uint64_t)(*(volatile uint16_t *)(mepc + 2)) << 16;
  p1_trap.count++;
  p1_trap.mcause = mcause;
  p1_trap.mepc = mepc;
  p1_trap.mtval = mtval;
  p1_trap.vstart = vstart;
  p1_trap.mstatus = mstatus;
  p1_trap.a1 = f[11];
  p1_trap.insn = insn;
  if (p1_trap_mode == P1_TRAP_FATAL || (mcause >> 63)) {
    p1_printf("[p1] UNEXPECTED TRAP mcause=%lx mepc=%lx mtval=%lx vstart=%lx insn=%lx\n", mcause,
              mepc, mtval, vstart, insn);
    p1_exit(0x40 | (int)(mcause & 0x1f));
  }
  if (vs_on && !p1_trap_keep_vstart) p1_csrw(vstart, 0);
  if (p1_trap_mode == P1_TRAP_RESUME && p1_trap_resume) {
    f[32] = p1_trap_resume;
    p1_trap_resume = 0;
  } else {
    f[32] = mepc + len;
  }
}

int p1_finish(const char *name) {
  p1_printf("[p1] %s: checks=%lu failures=%lu cycles=%lu instret=%lu\n", name, p1_check_count,
            p1_fail_count, p1_rdcycle(), p1_rdinstret());
  return p1_fail_count ? 1 : 0;
}
