/*
 * Normal-L2 Linux microbenchmark (LNX-T04 BL microbench, LNX-T15 regression):
 * dependent-load latency over working sets below and above the 512 KiB private L2, and a
 * memcpy/compare pass.  Every result line carries a checksum so a wrong answer can never
 * pass as a fast one.
 *
 *   cf_l2bench [--sizes K1,K2,...] [--accesses N] [--copy-kib N]
 *
 * Latency uses rdcycle when user cycle reads are enabled, else CLOCK_MONOTONIC only.
 */
#include <setjmp.h>
#include <signal.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "cf_lnx.h"

#define LINE 64

static sigjmp_buf jb;

static void on_sigill(int sig)
{
	(void)sig;
	siglongjmp(jb, 1);
}

static int have_rdcycle(void)
{
	struct sigaction sa, old;
	volatile int ok = 0;

	memset(&sa, 0, sizeof(sa));
	sa.sa_handler = on_sigill;
	sigaction(SIGILL, &sa, &old);
	if (!sigsetjmp(jb, 1)) {
		uint64_t c;

		__asm__ volatile("rdcycle %0" : "=r"(c));
		ok = 1;
	}
	sigaction(SIGILL, &old, NULL);
	return ok;
}

static inline uint64_t cycles(void)
{
	uint64_t c;

	__asm__ volatile("rdcycle %0" : "=r"(c));
	return c;
}

/* xorshift64 for the permutation (deterministic) */
static uint64_t rng = 0x2545F4914F6CDD1Dull;
static uint64_t next(void)
{
	rng ^= rng << 13;
	rng ^= rng >> 7;
	rng ^= rng << 17;
	return rng;
}

int main(int argc, char **argv)
{
	size_t sizes[16] = { 16, 256, 1024 }, nsizes = 3, accesses = 512, copy_kib = 64, i, s;
	int cyc = have_rdcycle(), a, ok_all = 1;
	char *p, *q, sha[65];

	for (a = 1; a < argc; a++) {
		if (!strcmp(argv[a], "--sizes") && a + 1 < argc) {
			char *t = argv[++a];

			for (nsizes = 0; *t && nsizes < 16; nsizes++) {
				sizes[nsizes] = strtoul(t, &t, 0);
				if (*t == ',')
					t++;
			}
		} else if (!strcmp(argv[a], "--accesses") && a + 1 < argc)
			accesses = strtoul(argv[++a], NULL, 0);
		else if (!strcmp(argv[a], "--copy-kib") && a + 1 < argc)
			copy_kib = strtoul(argv[++a], NULL, 0);
	}
	cfl_mark("L2BENCH rdcycle=%d accesses=%zu", cyc, accesses);
	for (s = 0; s < nsizes; s++) {
		size_t lines = sizes[s] * 1024 / LINE, cur = 0, n;
		size_t *perm = malloc(lines * sizeof(size_t));
		uint64_t t0, t1, c0 = 0, c1 = 0, sum = 0;
		char *buf = aligned_alloc(4096, lines * LINE);

		if (!perm || !buf) {
			cfl_mark("L2 ws_kib=%zu status=FAIL reason=ENOMEM", sizes[s]);
			ok_all = 0;
			continue;
		}
		/* one random cycle through all lines (Sattolo) */
		for (i = 0; i < lines; i++)
			perm[i] = i;
		for (i = lines - 1; i > 0; i--) {
			size_t j = next() % i, t = perm[i];

			perm[i] = perm[j];
			perm[j] = t;
		}
		for (i = 0; i < lines; i++)
			*(size_t *)(buf + perm[i] * LINE) = perm[(i + 1) % lines] * LINE;
		/* warm: one pass when the set fits the private L2, else none (DRAM latency) */
		if (sizes[s] <= 512)
			for (i = 0, cur = 0; i < lines; i++)
				cur = *(volatile size_t *)(buf + cur);
		n = accesses;
		t0 = cfl_now_ns();
		if (cyc)
			c0 = cycles();
		for (i = 0; i < n; i++) {
			cur = *(volatile size_t *)(buf + cur);
			sum += cur;
		}
		if (cyc)
			c1 = cycles();
		t1 = cfl_now_ns();
		cfl_mark("L2 ws_kib=%zu lines=%zu accesses=%zu ns=%llu ns_per_access=%.1f cycles_per_access=%.1f checksum=%llu",
			 sizes[s], lines, n, (unsigned long long)(t1 - t0), (double)(t1 - t0) / n,
			 cyc ? (double)(c1 - c0) / n : -1.0, (unsigned long long)sum);
		free(perm);
		free(buf);
	}
	p = aligned_alloc(4096, copy_kib * 1024);
	q = aligned_alloc(4096, copy_kib * 1024);
	if (p && q) {
		uint64_t t0, t1;
		int same;

		for (i = 0; i < copy_kib * 1024; i++)
			p[i] = (char)(i * 131 + 7);
		t0 = cfl_now_ns();
		memcpy(q, p, copy_kib * 1024);
		t1 = cfl_now_ns();
		same = !memcmp(p, q, copy_kib * 1024);
		cfl_sha256(q, copy_kib * 1024, sha);
		ok_all &= same;
		cfl_mark("MEMCPY kib=%zu ns=%llu bytes_per_us=%.1f equal=%d sha256=%s", copy_kib, (unsigned long long)(t1 - t0),
			 t1 > t0 ? copy_kib * 1024.0 * 1000.0 / (double)(t1 - t0) : 0.0, same, sha);
	}
	free(p);
	free(q);
	return !ok_all;
}
