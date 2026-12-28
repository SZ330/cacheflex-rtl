/*
 * Linux FP16 GEMM workloads W1..W7 (BENCHMARK_PERF_SPEC.md §2) through libcacheflex
 * cf_gemm_fp16 (LNX-022 / LNX-T04 / LNX-T11).
 *
 *   cf_gemm [--w W1..W7|all] [--shape M N K] [--scale S] [--seed N] [--algo A] [--dump]
 *
 * Inputs are cforacle.numerics.gemm_inputs(seed, M, N, K) (one SplitMix64 FP16 stream over
 * the registry GEMM range: A[M,K] then B[K,N]); the output line carries the SHA-256 of C
 * (little-endian FP16) for the host oracle (experiments/phase3_linux/scripts/oracle_check.py).
 * --scale S divides M, K and N by S (rounding up) for RTL-simulation smoke runs; the line
 * records the scale, so a scaled run is never reported as the canonical shape.
 */
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "cacheflex.h"
#include "cf_lnx.h"

static const struct {
	const char *name;
	size_t M, K, N;
} W[] = {
	{ "W1", 128, 4096, 11008 }, { "W2", 256, 4096, 4096 }, { "W3", 256, 2048, 2048 },
	{ "W4", 512, 768, 768 },    { "W5", 2048, 2048, 2048 }, { "W6", 2048, 64, 2048 },
	{ "W7", 784, 256, 1024 },
};

#define GEMM_LO (-0.25)
#define GEMM_HI 0.25

static size_t scaled(size_t v, size_t s)
{
	return (v + s - 1) / s;
}

static int run(const char *name, size_t M, size_t N, size_t K, size_t scale, uint64_t seed, unsigned algo, int dump)
{
	uint16_t *ab = malloc((M * K + K * N) * sizeof(uint16_t)), *C = malloc(M * N * sizeof(uint16_t));
	char sha[65];
	uint64_t t0, t1;
	int r;

	if (!ab || !C) {
		cfl_mark("GEMM name=%s status=FAIL reason=ENOMEM", name);
		return 1;
	}
	cfl_gen_fp16(seed, M * K + K * N, GEMM_LO, GEMM_HI, ab);
	t0 = cfl_now_ns();
	r = cf_gemm_fp16(ab, ab + M * K, C, M, N, K, K, N, N, algo, NULL, 0);
	t1 = cfl_now_ns();
	cfl_sha256(C, M * N * sizeof(uint16_t), sha);
	cfl_mark("GEMM name=%s scale=%zu M=%zu N=%zu K=%zu seed=%llu algo=%u rc=%d ns=%llu macs=%llu sha256=%s", name,
		 scale, M, N, K, (unsigned long long)seed, algo, r, (unsigned long long)(t1 - t0),
		 (unsigned long long)M * N * K, r == CF_OK ? sha : "-");
	if (dump && r == CF_OK)
		cfl_hex_dump16(name, C, M * N);
	free(ab);
	free(C);
	return r != CF_OK;
}

int main(int argc, char **argv)
{
	size_t scale = 1, M = 0, N = 0, K = 0, i;
	uint64_t seed = 0xCF16;
	const char *sel = "all";
	unsigned algo = 0;
	int dump = 0, rc = 0, a;

	for (a = 1; a < argc; a++) {
		if (!strcmp(argv[a], "--w") && a + 1 < argc)
			sel = argv[++a];
		else if (!strcmp(argv[a], "--shape") && a + 3 < argc) {
			M = strtoul(argv[++a], NULL, 0);
			N = strtoul(argv[++a], NULL, 0);
			K = strtoul(argv[++a], NULL, 0);
		} else if (!strcmp(argv[a], "--scale") && a + 1 < argc)
			scale = strtoul(argv[++a], NULL, 0);
		else if (!strcmp(argv[a], "--seed") && a + 1 < argc)
			seed = strtoull(argv[++a], NULL, 0);
		else if (!strcmp(argv[a], "--algo") && a + 1 < argc)
			algo = (unsigned)strtoul(argv[++a], NULL, 0);
		else if (!strcmp(argv[a], "--dump"))
			dump = 1;
		else {
			fprintf(stderr, "usage: %s [--w W1..W7|all] [--shape M N K] [--scale S] [--seed N] [--algo A] [--dump]\n",
				argv[0]);
			return 2;
		}
	}
	if (!scale)
		scale = 1;
	if (M && N && K)
		return run("custom", M, N, K, 1, seed, algo, dump);
	for (i = 0; i < sizeof(W) / sizeof(W[0]); i++)
		if (!strcmp(sel, "all") || !strcmp(sel, W[i].name))
			rc |= run(W[i].name, scaled(W[i].M, scale), scaled(W[i].N, scale), scaled(W[i].K, scale), scale,
				  seed + i, algo, dump);
	return rc;
}
