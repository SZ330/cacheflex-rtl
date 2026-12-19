/*
 * cf_util.c - see cf_util.h.  Freestanding: no libc on the guest; the host test build links the
 * same file against the host libc (CF_HOST_EMU) and then omits the mem* definitions.
 */
#include "cf_util.h"

#include "cf_fp16.h"
#include "perf_counters.h"

#if defined(__riscv) && !defined(CF_HOST_EMU)
#define CF_UTIL_GUEST 1
#else
#define CF_UTIL_GUEST 0
#include <stdlib.h>
#include <string.h>
#endif

/* Issued-SPM-op counters (perf_counters.h): one definition per program. */
cf_spm_sw_counters_t cf_spm_sw_counters;

#if CF_UTIL_GUEST
/* GCC may emit calls to these for struct copies/zeroing; keep them from being turned back into
 * calls to themselves. */
#define CF_NO_LDP __attribute__((optimize("no-tree-loop-distribute-patterns")))
CF_NO_LDP void *memcpy(void *d, const void *s, size_t n) {
  unsigned char *dp = (unsigned char *)d;
  const unsigned char *sp = (const unsigned char *)s;
  if ((((uintptr_t)dp | (uintptr_t)sp) & 7u) == 0) {
    for (; n >= 8; n -= 8, dp += 8, sp += 8) *(uint64_t *)(void *)dp = *(const uint64_t *)(const void *)sp;
  }
  while (n--) *dp++ = *sp++;
  return d;
}
CF_NO_LDP void *memset(void *d, int c, size_t n) {
  unsigned char *dp = (unsigned char *)d;
  if (((uintptr_t)dp & 7u) == 0) {
    uint64_t v = (unsigned char)c;
    v |= v << 8;
    v |= v << 16;
    v |= v << 32;
    for (; n >= 8; n -= 8, dp += 8) *(uint64_t *)(void *)dp = v;
  }
  while (n--) *dp++ = (unsigned char)c;
  return d;
}
CF_NO_LDP void *memmove(void *d, const void *s, size_t n) {
  unsigned char *dp = (unsigned char *)d;
  const unsigned char *sp = (const unsigned char *)s;
  if (dp == sp || n == 0) return d;
  if (dp < sp || dp >= sp + n) {
    while (n--) *dp++ = *sp++;
  } else {
    dp += n;
    sp += n;
    while (n--) *--dp = *--sp;
  }
  return d;
}
CF_NO_LDP int memcmp(const void *a, const void *b, size_t n) {
  const unsigned char *x = (const unsigned char *)a, *y = (const unsigned char *)b;
  for (; n; n--, x++, y++)
    if (*x != *y) return *x < *y ? -1 : 1;
  return 0;
}
#endif

size_t cf_strlen(const char *s) {
  size_t n = 0;
  while (s[n]) n++;
  return n;
}

int cf_strcmp(const char *a, const char *b) {
  while (*a && *a == *b) a++, b++;
  return (unsigned char)*a - (unsigned char)*b;
}

/* ---- formatting ------------------------------------------------------------------------------ */
typedef struct {
  cf_sink_fn sink;
  void *ctx;
  int count;
} fmt_out_t;

static void emit(fmt_out_t *o, const char *s, size_t n) {
  if (n) o->sink(o->ctx, s, n);
  o->count += (int)n;
}

static void emit_pad(fmt_out_t *o, char c, int n) {
  char buf[16];
  int i;
  for (i = 0; i < 16; i++) buf[i] = c;
  while (n > 0) {
    int k = n > 16 ? 16 : n;
    emit(o, buf, (size_t)k);
    n -= k;
  }
}

static void emit_field(fmt_out_t *o, const char *s, int len, int width, int left, char pad) {
  if (!left && width > len) {
    if (pad == '0' && len > 0 && (s[0] == '-' || s[0] == '+')) {
      emit(o, s, 1);
      emit_pad(o, '0', width - len);
      emit(o, s + 1, (size_t)(len - 1));
      return;
    }
    emit_pad(o, pad, width - len);
  }
  emit(o, s, (size_t)len);
  if (left && width > len) emit_pad(o, ' ', width - len);
}

static int fmt_u64(char *buf, uint64_t v, unsigned base, int upper) {
  char tmp[24];
  int n = 0, i;
  const char *dig = upper ? "0123456789ABCDEF" : "0123456789abcdef";
  do {
    tmp[n++] = dig[v % base];
    v /= base;
  } while (v);
  for (i = 0; i < n; i++) buf[i] = tmp[n - 1 - i];
  return n;
}

/* %e / %f for finite doubles without libm (diagnostic precision only). */
static int fmt_double(char *buf, double x, int prec, char conv) {
  int n = 0, exp10 = 0, i;
  uint64_t ip, fp, scale = 1;
  if (prec < 0) prec = 6;
  if (prec > 15) prec = 15;
  if (x != x) { buf[0] = 'n'; buf[1] = 'a'; buf[2] = 'n'; return 3; }
  if (x < 0) { buf[n++] = '-'; x = -x; }
  if (x > 1.7e308) { buf[n++] = 'i'; buf[n++] = 'n'; buf[n++] = 'f'; return n; }
  for (i = 0; i < prec; i++) scale *= 10u;
  if (conv == 'e') {
    if (x != 0.0) {
      while (x >= 10.0) { x /= 10.0; exp10++; }
      while (x < 1.0) { x *= 10.0; exp10--; }
    }
    ip = (uint64_t)x;
    fp = (uint64_t)((x - (double)ip) * (double)scale + 0.5);
    if (fp >= scale) { fp -= scale; ip++; if (ip >= 10) { ip = 1; exp10++; } }
  } else {
    if (x >= 1.8e19) x = 1.8e19;
    ip = (uint64_t)x;
    fp = (uint64_t)((x - (double)ip) * (double)scale + 0.5);
    if (fp >= scale) { fp -= scale; ip++; }
  }
  n += fmt_u64(buf + n, ip, 10, 0);
  if (prec > 0) {
    char tmp[24];
    int k = fmt_u64(tmp, fp, 10, 0);
    buf[n++] = '.';
    for (i = k; i < prec; i++) buf[n++] = '0';
    for (i = 0; i < k; i++) buf[n++] = tmp[i];
  }
  if (conv == 'e') {
    buf[n++] = 'e';
    buf[n++] = exp10 < 0 ? '-' : '+';
    if (exp10 < 0) exp10 = -exp10;
    if (exp10 < 10) buf[n++] = '0';
    n += fmt_u64(buf + n, (uint64_t)exp10, 10, 0);
  }
  return n;
}

int cf_vformat(cf_sink_fn sink, void *ctx, const char *fmt, va_list ap) {
  fmt_out_t o = {sink, ctx, 0};
  char buf[96];
  while (*fmt) {
    const char *start = fmt;
    int left = 0, width = 0, prec = -1, lng = 0, n;
    char pad = ' ';
    while (*fmt && *fmt != '%') fmt++;
    emit(&o, start, (size_t)(fmt - start));
    if (!*fmt) break;
    fmt++;
    for (;; fmt++) {
      if (*fmt == '-') left = 1;
      else if (*fmt == '0') pad = '0';
      else break;
    }
    if (*fmt == '*') { width = va_arg(ap, int); fmt++; }
    while (*fmt >= '0' && *fmt <= '9') width = width * 10 + (*fmt++ - '0');
    if (*fmt == '.') {
      fmt++;
      prec = 0;
      while (*fmt >= '0' && *fmt <= '9') prec = prec * 10 + (*fmt++ - '0');
    }
    while (*fmt == 'l' || *fmt == 'z' || *fmt == 'h') {
      if (*fmt != 'h') lng = 1;
      fmt++;
    }
    switch (*fmt) {
    case 'd':
    case 'i': {
      int64_t v = lng ? va_arg(ap, long) : va_arg(ap, int);
      uint64_t u = v < 0 ? (uint64_t)0 - (uint64_t)v : (uint64_t)v;
      n = 0;
      if (v < 0) buf[n++] = '-';
      n += fmt_u64(buf + n, u, 10, 0);
      emit_field(&o, buf, n, width, left, pad);
      break;
    }
    case 'u':
    case 'x':
    case 'X': {
      uint64_t v = lng ? va_arg(ap, unsigned long) : va_arg(ap, unsigned int);
      n = fmt_u64(buf, v, *fmt == 'u' ? 10u : 16u, *fmt == 'X');
      emit_field(&o, buf, n, width, left, pad);
      break;
    }
    case 'p': {
      uintptr_t v = (uintptr_t)va_arg(ap, void *);
      buf[0] = '0';
      buf[1] = 'x';
      n = 2 + fmt_u64(buf + 2, v, 16, 0);
      emit_field(&o, buf, n, width, left, ' ');
      break;
    }
    case 's': {
      const char *s = va_arg(ap, const char *);
      if (!s) s = "(null)";
      n = (int)cf_strlen(s);
      if (prec >= 0 && n > prec) n = prec;
      emit_field(&o, s, n, width, left, ' ');
      break;
    }
    case 'c':
      buf[0] = (char)va_arg(ap, int);
      emit_field(&o, buf, 1, width, left, ' ');
      break;
    case 'e':
    case 'f':
    case 'g':
      n = fmt_double(buf, va_arg(ap, double), prec, *fmt == 'f' ? 'f' : 'e');
      emit_field(&o, buf, n, width, left, pad);
      break;
    case '%':
      emit(&o, "%", 1);
      break;
    default:
      emit(&o, fmt - 1, 2);
      break;
    }
    if (*fmt) fmt++;
  }
  return o.count;
}

typedef struct {
  char *buf;
  size_t cap, len;
} snbuf_t;

static void sn_sink(void *ctx, const char *s, size_t n) {
  snbuf_t *b = (snbuf_t *)ctx;
  while (n--) {
    if (b->len + 1 < b->cap) b->buf[b->len] = *s;
    b->len++;
    s++;
  }
}

int cf_vsnprintf(char *buf, size_t n, const char *fmt, va_list ap) {
  snbuf_t b = {buf, n, 0};
  int r = cf_vformat(sn_sink, &b, fmt, ap);
  if (n) buf[b.len < n ? b.len : n - 1] = 0;
  return r;
}

int cf_snprintf(char *buf, size_t n, const char *fmt, ...) {
  va_list ap;
  int r;
  va_start(ap, fmt);
  r = cf_vsnprintf(buf, n, fmt, ap);
  va_end(ap);
  return r;
}

typedef struct {
  char buf[256];
  size_t len;
} conbuf_t;

static void con_sink(void *ctx, const char *s, size_t n) {
  conbuf_t *b = (conbuf_t *)ctx;
  while (n--) {
    b->buf[b->len++] = *s;
    if (*s == '\n' || b->len == sizeof(b->buf)) {
      cf_console_write(b->buf, b->len);
      b->len = 0;
    }
    s++;
  }
}

int cf_printf(const char *fmt, ...) {
  conbuf_t b;
  va_list ap;
  int r;
  b.len = 0;
  va_start(ap, fmt);
  r = cf_vformat(con_sink, &b, fmt, ap);
  va_end(ap);
  if (b.len) cf_console_write(b.buf, b.len);
  return r;
}

/* ---- SHA-256 (FIPS 180-4) -------------------------------------------------------------------- */
static const uint32_t K256[64] = {
    0x428a2f98u, 0x71374491u, 0xb5c0fbcfu, 0xe9b5dba5u, 0x3956c25bu, 0x59f111f1u, 0x923f82a4u, 0xab1c5ed5u,
    0xd807aa98u, 0x12835b01u, 0x243185beu, 0x550c7dc3u, 0x72be5d74u, 0x80deb1feu, 0x9bdc06a7u, 0xc19bf174u,
    0xe49b69c1u, 0xefbe4786u, 0x0fc19dc6u, 0x240ca1ccu, 0x2de92c6fu, 0x4a7484aau, 0x5cb0a9dcu, 0x76f988dau,
    0x983e5152u, 0xa831c66du, 0xb00327c8u, 0xbf597fc7u, 0xc6e00bf3u, 0xd5a79147u, 0x06ca6351u, 0x14292967u,
    0x27b70a85u, 0x2e1b2138u, 0x4d2c6dfcu, 0x53380d13u, 0x650a7354u, 0x766a0abbu, 0x81c2c92eu, 0x92722c85u,
    0xa2bfe8a1u, 0xa81a664bu, 0xc24b8b70u, 0xc76c51a3u, 0xd192e819u, 0xd6990624u, 0xf40e3585u, 0x106aa070u,
    0x19a4c116u, 0x1e376c08u, 0x2748774cu, 0x34b0bcb5u, 0x391c0cb3u, 0x4ed8aa4au, 0x5b9cca4fu, 0x682e6ff3u,
    0x748f82eeu, 0x78a5636fu, 0x84c87814u, 0x8cc70208u, 0x90befffau, 0xa4506cebu, 0xbef9a3f7u, 0xc67178f2u};

#define ROR32(x, n) (((x) >> (n)) | ((x) << (32 - (n))))

static void sha_block(cf_sha256_t *s, const uint8_t *p) {
  uint32_t w[64], a, b, c, d, e, f, g, h, t1, t2;
  int i;
  for (i = 0; i < 16; i++)
    w[i] = ((uint32_t)p[4 * i] << 24) | ((uint32_t)p[4 * i + 1] << 16) | ((uint32_t)p[4 * i + 2] << 8) | p[4 * i + 3];
  for (i = 16; i < 64; i++) {
    uint32_t s0 = ROR32(w[i - 15], 7) ^ ROR32(w[i - 15], 18) ^ (w[i - 15] >> 3);
    uint32_t s1 = ROR32(w[i - 2], 17) ^ ROR32(w[i - 2], 19) ^ (w[i - 2] >> 10);
    w[i] = w[i - 16] + s0 + w[i - 7] + s1;
  }
  a = s->h[0]; b = s->h[1]; c = s->h[2]; d = s->h[3];
  e = s->h[4]; f = s->h[5]; g = s->h[6]; h = s->h[7];
  for (i = 0; i < 64; i++) {
    t1 = h + (ROR32(e, 6) ^ ROR32(e, 11) ^ ROR32(e, 25)) + ((e & f) ^ (~e & g)) + K256[i] + w[i];
    t2 = (ROR32(a, 2) ^ ROR32(a, 13) ^ ROR32(a, 22)) + ((a & b) ^ (a & c) ^ (b & c));
    h = g; g = f; f = e; e = d + t1;
    d = c; c = b; b = a; a = t1 + t2;
  }
  s->h[0] += a; s->h[1] += b; s->h[2] += c; s->h[3] += d;
  s->h[4] += e; s->h[5] += f; s->h[6] += g; s->h[7] += h;
}

void cf_sha256_init(cf_sha256_t *s) {
  static const uint32_t iv[8] = {0x6a09e667u, 0xbb67ae85u, 0x3c6ef372u, 0xa54ff53au,
                                 0x510e527fu, 0x9b05688cu, 0x1f83d9abu, 0x5be0cd19u};
  int i;
  for (i = 0; i < 8; i++) s->h[i] = iv[i];
  s->len = 0;
  s->fill = 0;
}

void cf_sha256_update(cf_sha256_t *s, const void *data, size_t n) {
  const uint8_t *p = (const uint8_t *)data;
  s->len += n;
  while (n) {
    size_t k = 64 - s->fill;
    if (k > n) k = n;
    __builtin_memcpy(s->buf + s->fill, p, k);
    s->fill += k;
    p += k;
    n -= k;
    if (s->fill == 64) {
      sha_block(s, s->buf);
      s->fill = 0;
    }
  }
}

void cf_sha256_final(cf_sha256_t *s, uint8_t out[32]) {
  uint64_t bits = s->len * 8u;
  uint8_t pad = 0x80, z = 0, lenb[8];
  int i;
  cf_sha256_update(s, &pad, 1);
  while (s->fill != 56) cf_sha256_update(s, &z, 1);
  for (i = 0; i < 8; i++) lenb[i] = (uint8_t)(bits >> (56 - 8 * i));
  cf_sha256_update(s, lenb, 8);
  for (i = 0; i < 8; i++) {
    out[4 * i] = (uint8_t)(s->h[i] >> 24);
    out[4 * i + 1] = (uint8_t)(s->h[i] >> 16);
    out[4 * i + 2] = (uint8_t)(s->h[i] >> 8);
    out[4 * i + 3] = (uint8_t)s->h[i];
  }
}

void cf_hex32(const uint8_t d[32], char out[65]) {
  static const char hx[] = "0123456789abcdef";
  int i;
  for (i = 0; i < 32; i++) {
    out[2 * i] = hx[d[i] >> 4];
    out[2 * i + 1] = hx[d[i] & 15];
  }
  out[64] = 0;
}

void cf_sha256_hex(const void *data, size_t n, char out[65]) {
  cf_sha256_t s;
  uint8_t d[32];
  cf_sha256_init(&s);
  cf_sha256_update(&s, data, n);
  cf_sha256_final(&s, d);
  cf_hex32(d, out);
}

void cf_sha256_hex_2d_u16(const uint16_t *p, size_t rows, size_t cols, size_t ld, char out[65]) {
  cf_sha256_t s;
  uint8_t d[32];
  size_t r;
  cf_sha256_init(&s);
  for (r = 0; r < rows; r++) cf_sha256_update(&s, p + r * ld, cols * sizeof(uint16_t));
  cf_sha256_final(&s, d);
  cf_hex32(d, out);
}

/* ---- bump heap --------------------------------------------------------------------------------- */
#if CF_UTIL_GUEST
extern char __heap_start[], __heap_end[];
static uintptr_t heap_base(void) { return (uintptr_t)__heap_start; }
static uintptr_t heap_limit(void) { return (uintptr_t)__heap_end; }
#else
static char *host_arena;
static size_t host_arena_bytes;
static uintptr_t heap_base(void) {
  if (!host_arena) {
    const char *mb = getenv("CF_HOST_HEAP_MB");
    host_arena_bytes = (size_t)(mb ? strtoul(mb, NULL, 10) : 1024u) << 20;
    host_arena = (char *)calloc(1, host_arena_bytes + 4096u);
    if (!host_arena) abort();
  }
  return CF_ALIGN_UP(host_arena, 4096u);
}
static uintptr_t heap_limit(void) { return heap_base() + host_arena_bytes; }
#endif

static size_t heap_used;

void *cf_heap_alloc(size_t bytes, size_t align) {
  uintptr_t base = heap_base(), p;
  if (align < 16u) align = 16u;
  p = CF_ALIGN_UP(base + heap_used, align);
  if (p + bytes < p || p + bytes > heap_limit()) return (void *)0;
  heap_used = (size_t)(p + bytes - base);
  return (void *)p;
}

size_t cf_heap_mark(void) { return heap_used; }
void cf_heap_release(size_t mark) { heap_used = mark; }
size_t cf_heap_free_bytes(void) { return (size_t)(heap_limit() - heap_base()) - heap_used; }

/* ---- seeded FP16 generator ---------------------------------------------------------------------- */
uint64_t cf_mix64(uint64_t z) {
  z += 0x9E3779B97F4A7C15ull;
  z = (z ^ (z >> 30)) * 0xBF58476D1CE4E5B9ull;
  z = (z ^ (z >> 27)) * 0x94D049BB133111EBull;
  return z ^ (z >> 31);
}

uint16_t cf_gen_f16(uint64_t seed, uint32_t tensor_id, uint64_t index, uint32_t denom) {
  uint64_t h = cf_mix64(seed * 0x9E3779B97F4A7C15ull + (uint64_t)tensor_id * 0xD1B54A32D192ED03ull + index);
  int32_t q = (int32_t)((h >> 11) % (2u * CF_GEN_Q_MAX + 1u)) - (int32_t)CF_GEN_Q_MAX;
  return cf_f32_to_f16((float)q / (float)denom); /* exact: |q| <= 1024, denom a power of two */
}

void cf_gen_fill_f16(uint16_t *dst, size_t rows, size_t cols, size_t ld, uint64_t seed, uint32_t tensor_id,
                     size_t row0, size_t col0, size_t logical_cols, uint32_t denom) {
  size_t r, c;
  for (r = 0; r < rows; r++)
    for (c = 0; c < cols; c++)
      dst[r * ld + c] = cf_gen_f16(seed, tensor_id, (uint64_t)(row0 + r) * logical_cols + (col0 + c), denom);
}

uint32_t cf_gen_denominator(double range_hi) {
  /* range_hi comes from the registry (0.25 / 0.5); the grid spans +/- CF_GEN_Q_MAX steps. */
  return (uint32_t)((double)CF_GEN_Q_MAX / range_hi + 0.5);
}
