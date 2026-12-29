/*
 * Shared helpers of the RV64 Linux qualification programs (OS_LINUX_SPEC.md LNX-T01..T16).
 *
 * Console protocol (parsed by experiments/phase3_linux/scripts/parse_boot_log.py): every
 * evidence line starts with "@@CF ", e.g.
 *   @@CF CHECK <test> <name> PASS|FAIL <detail>
 *   @@CF RESULT <test> PASS|FAIL checks=<n> failed=<m>
 *   @@CF KV <test> <key>=<value> ...
 */
#ifndef CF_LNX_H
#define CF_LNX_H

#include <stddef.h>
#include <stdint.h>

/* "@@CF " + printf line, flushed */
void cfl_mark(const char *fmt, ...) __attribute__((format(printf, 1, 2)));
/* one named check of a test; returns ok */
int cfl_check(const char *test, const char *name, int ok, const char *fmt, ...)
	__attribute__((format(printf, 4, 5)));
/* RESULT line of a test from its CHECK lines (then resets the tally); 0 when all passed */
int cfl_result(const char *test);

/* whole small file into buf (NUL-terminated, trailing newline stripped); bytes or -errno */
int cfl_read_file(const char *path, char *buf, size_t n);
/* integer value of "key=<int>" in a "k=v k=v" file (or a bare integer file when key is NULL) */
long long cfl_kv(const char *path, const char *key, long long dflt);

uint64_t cfl_now_ns(void);	/* CLOCK_MONOTONIC */

/* SHA-256 */
void cfl_sha256(const void *data, size_t n, char hex[65]);

/* FP16 helpers (bit-exact with tests/oracle/cforacle/numerics.py) */
uint16_t cfl_f64_to_fp16(double x);	/* IEEE binary16, round to nearest even */
float cfl_fp16_to_f32(uint16_t h);
/* gen_fp16(seed, n, lo, hi): SplitMix64 stream, FP64 lo + (hi - lo) * u, rounded to FP16 */
void cfl_gen_fp16(uint64_t seed, size_t n, double lo, double hi, uint16_t *out);

/* "@@CF HEX <tag> <index> <hex16 words>" lines (oracle re-check on the host) */
void cfl_hex_dump16(const char *tag, const uint16_t *v, size_t n);

#endif /* CF_LNX_H */
