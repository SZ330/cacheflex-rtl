/*
 * cf_util.h - freestanding support library shared by the monitor and user programs:
 * formatted console output, SHA-256, a bump heap and the deterministic seeded FP16 generator.
 */
#ifndef CF_UTIL_H
#define CF_UTIL_H

#include <stdarg.h>
#include <stddef.h>
#include <stdint.h>

#define CF_ALIGN_UP(x, a) ((((uintptr_t)(x)) + ((uintptr_t)(a) - 1u)) & ~((uintptr_t)(a) - 1u))
#define CF_DIV_UP(a, b) (((a) + (b) - 1u) / (b))
#define CF_MIN(a, b) ((a) < (b) ? (a) : (b))
#define CF_MAX(a, b) ((a) > (b) ? (a) : (b))

/* ---- console -------------------------------------------------------------------------------- */
/* User programs: implemented by the runtime (monitor call CF_MCALL_WRITE); host: stdout. */
void cf_console_write(const char *s, size_t n);
typedef void (*cf_sink_fn)(void *ctx, const char *s, size_t n);
int cf_vformat(cf_sink_fn sink, void *ctx, const char *fmt, va_list ap);
int cf_vsnprintf(char *buf, size_t n, const char *fmt, va_list ap);
int cf_snprintf(char *buf, size_t n, const char *fmt, ...) __attribute__((format(printf, 3, 4)));
int cf_printf(const char *fmt, ...) __attribute__((format(printf, 1, 2)));
size_t cf_strlen(const char *s);
int cf_strcmp(const char *a, const char *b);

/* ---- SHA-256 (input/output/binary provenance, SW-001..004) --------------------------------- */
typedef struct {
  uint32_t h[8];
  uint64_t len;
  uint8_t buf[64];
  size_t fill;
} cf_sha256_t;
void cf_sha256_init(cf_sha256_t *s);
void cf_sha256_update(cf_sha256_t *s, const void *data, size_t n);
void cf_sha256_final(cf_sha256_t *s, uint8_t out[32]);
void cf_sha256_hex(const void *data, size_t n, char out[65]);
void cf_hex32(const uint8_t digest[32], char out[65]);
/* SHA-256 of a strided 2-D uint16 region (rows x cols, row stride ld elements), row-major bytes. */
void cf_sha256_hex_2d_u16(const uint16_t *p, size_t rows, size_t cols, size_t ld, char out[65]);

/* ---- bump heap (user data: matrices, workspaces) ------------------------------------------- */
void *cf_heap_alloc(size_t bytes, size_t align);
size_t cf_heap_mark(void);
void cf_heap_release(size_t mark);
size_t cf_heap_free_bytes(void);

/* ---- deterministic seeded FP16 inputs (SW-009) ----------------------------------------------
 * value(seed, tensor, index) = q / denom with q = (mix64(seed, tensor, index) >> 11) % (2*1024+1)
 * - 1024, i.e. an exactly representable FP16 grid over [-1024/denom, +1024/denom].
 * denom = 1024 / range_hi: 4096 for GEMM ([-0.25, 0.25]) and 2048 for attention ([-0.5, 0.5]).
 * index is the logical row-major element index (row * logical_cols + col), independent of the
 * leading dimension, so strided/padded layouts hold identical values. */
#define CF_GEN_Q_MAX 1024u
uint64_t cf_mix64(uint64_t x);
uint16_t cf_gen_f16(uint64_t seed, uint32_t tensor_id, uint64_t index, uint32_t denom);
void cf_gen_fill_f16(uint16_t *dst, size_t rows, size_t cols, size_t ld, uint64_t seed, uint32_t tensor_id,
                     size_t row0, size_t col0, size_t logical_cols, uint32_t denom);
uint32_t cf_gen_denominator(double range_hi);

#endif /* CF_UTIL_H */
