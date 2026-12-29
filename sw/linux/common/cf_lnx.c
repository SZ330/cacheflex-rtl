/* Shared helpers of the RV64 Linux qualification programs (see include/cf_lnx.h). */
#include <errno.h>
#include <fcntl.h>
#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <unistd.h>

#include "cf_fp16_inline.h"
#include "cf_lnx.h"

static unsigned cfl_checks, cfl_failed;

void cfl_mark(const char *fmt, ...)
{
	va_list ap;

	fputs("@@CF ", stdout);
	va_start(ap, fmt);
	vprintf(fmt, ap);
	va_end(ap);
	fputc('\n', stdout);
	fflush(stdout);
}

int cfl_check(const char *test, const char *name, int ok, const char *fmt, ...)
{
	va_list ap;

	cfl_checks++;
	cfl_failed += !ok;
	printf("@@CF CHECK %s %s %s ", test, name, ok ? "PASS" : "FAIL");
	va_start(ap, fmt);
	vprintf(fmt, ap);
	va_end(ap);
	fputc('\n', stdout);
	fflush(stdout);
	return ok;
}

int cfl_result(const char *test)
{
	int bad = cfl_failed || !cfl_checks;

	cfl_mark("RESULT %s %s checks=%u failed=%u", test, bad ? "FAIL" : "PASS", cfl_checks, cfl_failed);
	cfl_checks = cfl_failed = 0;	/* the next test of the same program starts afresh */
	return bad;
}

int cfl_read_file(const char *path, char *buf, size_t n)
{
	int fd = open(path, O_RDONLY | O_CLOEXEC);
	ssize_t r, got = 0;

	if (fd < 0)
		return -errno;
	while (got + 1 < (ssize_t)n && (r = read(fd, buf + got, n - 1 - got)) > 0)
		got += r;
	close(fd);
	buf[got] = '\0';
	while (got && buf[got - 1] == '\n')
		buf[--got] = '\0';
	return (int)got;
}

long long cfl_kv(const char *path, const char *key, long long dflt)
{
	char buf[2048], pat[96];
	const char *p;

	if (cfl_read_file(path, buf, sizeof(buf)) < 0)
		return dflt;
	if (!key)
		return strtoll(buf, NULL, 0);
	snprintf(pat, sizeof(pat), "%s=", key);
	for (p = buf; (p = strstr(p, pat)); p++)
		if (p == buf || p[-1] == ' ' || p[-1] == '\n')
			return strtoll(p + strlen(pat), NULL, 0);
	return dflt;
}

uint64_t cfl_now_ns(void)
{
	struct timespec ts;

	clock_gettime(CLOCK_MONOTONIC, &ts);
	return (uint64_t)ts.tv_sec * 1000000000ull + (uint64_t)ts.tv_nsec;
}

/* ---- SHA-256 (FIPS 180-4) ---- */
static const uint32_t K256[64] = {
	0x428a2f98, 0x71374491, 0xb5c0fbcf, 0xe9b5dba5, 0x3956c25b, 0x59f111f1, 0x923f82a4, 0xab1c5ed5,
	0xd807aa98, 0x12835b01, 0x243185be, 0x550c7dc3, 0x72be5d74, 0x80deb1fe, 0x9bdc06a7, 0xc19bf174,
	0xe49b69c1, 0xefbe4786, 0x0fc19dc6, 0x240ca1cc, 0x2de92c6f, 0x4a7484aa, 0x5cb0a9dc, 0x76f988da,
	0x983e5152, 0xa831c66d, 0xb00327c8, 0xbf597fc7, 0xc6e00bf3, 0xd5a79147, 0x06ca6351, 0x14292967,
	0x27b70a85, 0x2e1b2138, 0x4d2c6dfc, 0x53380d13, 0x650a7354, 0x766a0abb, 0x81c2c92e, 0x92722c85,
	0xa2bfe8a1, 0xa81a664b, 0xc24b8b70, 0xc76c51a3, 0xd192e819, 0xd6990624, 0xf40e3585, 0x106aa070,
	0x19a4c116, 0x1e376c08, 0x2748774c, 0x34b0bcb5, 0x391c0cb3, 0x4ed8aa4a, 0x5b9cca4f, 0x682e6ff3,
	0x748f82ee, 0x78a5636f, 0x84c87814, 0x8cc70208, 0x90befffa, 0xa4506ceb, 0xbef9a3f7, 0xc67178f2,
};

#define ROR(x, n) (((x) >> (n)) | ((x) << (32 - (n))))

static void sha256_block(uint32_t h[8], const uint8_t *p)
{
	uint32_t w[64], a, b, c, d, e, f, g, k, t1, t2;
	int i;

	for (i = 0; i < 16; i++)
		w[i] = (uint32_t)p[4 * i] << 24 | (uint32_t)p[4 * i + 1] << 16 | (uint32_t)p[4 * i + 2] << 8 | p[4 * i + 3];
	for (i = 16; i < 64; i++)
		w[i] = w[i - 16] + (ROR(w[i - 15], 7) ^ ROR(w[i - 15], 18) ^ (w[i - 15] >> 3)) + w[i - 7] +
		       (ROR(w[i - 2], 17) ^ ROR(w[i - 2], 19) ^ (w[i - 2] >> 10));
	a = h[0]; b = h[1]; c = h[2]; d = h[3]; e = h[4]; f = h[5]; g = h[6]; k = h[7];
	for (i = 0; i < 64; i++) {
		t1 = k + (ROR(e, 6) ^ ROR(e, 11) ^ ROR(e, 25)) + ((e & f) ^ (~e & g)) + K256[i] + w[i];
		t2 = (ROR(a, 2) ^ ROR(a, 13) ^ ROR(a, 22)) + ((a & b) ^ (a & c) ^ (b & c));
		k = g; g = f; f = e; e = d + t1; d = c; c = b; b = a; a = t1 + t2;
	}
	h[0] += a; h[1] += b; h[2] += c; h[3] += d; h[4] += e; h[5] += f; h[6] += g; h[7] += k;
}

void cfl_sha256(const void *data, size_t n, char hex[65])
{
	uint32_t h[8] = { 0x6a09e667, 0xbb67ae85, 0x3c6ef372, 0xa54ff53a,
			  0x510e527f, 0x9b05688c, 0x1f83d9ab, 0x5be0cd19 };
	const uint8_t *p = data;
	uint8_t tail[128];
	size_t rem = n % 64, i, tl;
	uint64_t bits = (uint64_t)n * 8;

	for (i = 0; i + 64 <= n; i += 64)
		sha256_block(h, p + i);
	memset(tail, 0, sizeof(tail));
	memcpy(tail, p + n - rem, rem);
	tail[rem] = 0x80;
	tl = rem < 56 ? 64 : 128;
	for (i = 0; i < 8; i++)
		tail[tl - 1 - i] = (uint8_t)(bits >> (8 * i));
	sha256_block(h, tail);
	if (tl == 128)
		sha256_block(h, tail + 64);
	for (i = 0; i < 8; i++)
		sprintf(hex + 8 * i, "%08x", h[i]);
}

/* ---- FP16 ---- */
uint16_t cfl_f64_to_fp16(double x)
{
	return cf_f64_to_fp16(x);
}

float cfl_fp16_to_f32(uint16_t h)
{
	return cf_fp16_to_f32(h);
}

void cfl_gen_fp16(uint64_t seed, size_t n, double lo, double hi, uint16_t *out)
{
	uint64_t state = seed, z;
	double span = hi - lo;
	size_t i;

	for (i = 0; i < n; i++) {
		state += 0x9E3779B97F4A7C15ull;
		z = state;
		z = (z ^ (z >> 30)) * 0xBF58476D1CE4E5B9ull;
		z = (z ^ (z >> 27)) * 0x94D049BB133111EBull;
		z ^= z >> 31;
		out[i] = cfl_f64_to_fp16(lo + span * ((double)(z >> 11) * 0x1.0p-53));
	}
}

void cfl_hex_dump16(const char *tag, const uint16_t *v, size_t n)
{
	size_t i, j;

	for (i = 0; i < n; i += 32) {
		printf("@@CF HEX %s %zu", tag, i);
		for (j = i; j < n && j < i + 32; j++)
			printf(" %04x", v[j]);
		fputc('\n', stdout);
	}
	fflush(stdout);
}
