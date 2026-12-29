/*
 * Linux FP16 multi-head attention through libcacheflex cf_attention_fp16 (LNX-022 /
 * LNX-T04 / LNX-T12).
 *
 *   cf_attention [--tokens T] [--heads H] [--head-dim D] [--seed N] [--fused] [--dump]
 *
 * Inputs are cforacle.numerics.attention_inputs(seed, T, H, D) (Q, K, V from one FP16
 * stream over the registry attention range, each [heads][tokens][head_dim]); --dump prints
 * the output for the host FP64 oracle check (tolerance policy, not bit-exact).
 */
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "cacheflex.h"
#include "cf_lnx.h"

#define ATTN_LO (-0.5)
#define ATTN_HI 0.5
#define CF_ALGO_FUSED 0x10u

int main(int argc, char **argv)
{
	size_t T = 64, H = 2, D = 64, n;
	uint64_t seed = 0xA77, t0, t1;
	unsigned algo = 0;
	int dump = 0, a, r;
	uint16_t *qkv, *O;
	char sha[65];

	for (a = 1; a < argc; a++) {
		if (!strcmp(argv[a], "--tokens") && a + 1 < argc)
			T = strtoul(argv[++a], NULL, 0);
		else if (!strcmp(argv[a], "--heads") && a + 1 < argc)
			H = strtoul(argv[++a], NULL, 0);
		else if (!strcmp(argv[a], "--head-dim") && a + 1 < argc)
			D = strtoul(argv[++a], NULL, 0);
		else if (!strcmp(argv[a], "--seed") && a + 1 < argc)
			seed = strtoull(argv[++a], NULL, 0);
		else if (!strcmp(argv[a], "--fused"))
			algo |= CF_ALGO_FUSED;
		else if (!strcmp(argv[a], "--dump"))
			dump = 1;
		else {
			fprintf(stderr, "usage: %s [--tokens T] [--heads H] [--head-dim D] [--seed N] [--fused] [--dump]\n",
				argv[0]);
			return 2;
		}
	}
	n = T * H * D;
	qkv = malloc(3 * n * sizeof(uint16_t));
	O = malloc(n * sizeof(uint16_t));
	if (!qkv || !O || !n) {
		cfl_mark("ATTN status=FAIL reason=args");
		return 1;
	}
	cfl_gen_fp16(seed, 3 * n, ATTN_LO, ATTN_HI, qkv);
	t0 = cfl_now_ns();
	r = cf_attention_fp16(qkv, qkv + n, qkv + 2 * n, O, T, H, D, algo, NULL, 0);
	t1 = cfl_now_ns();
	cfl_sha256(O, n * sizeof(uint16_t), sha);
	cfl_mark("ATTN tokens=%zu heads=%zu head_dim=%zu seed=%llu fused=%d rc=%d ns=%llu sha256=%s", T, H, D,
		 (unsigned long long)seed, !!(algo & CF_ALGO_FUSED), r, (unsigned long long)(t1 - t0),
		 r == CF_OK ? sha : "-");
	if (dump && r == CF_OK)
		cfl_hex_dump16(algo & CF_ALGO_FUSED ? "ATTN_FUSED" : "ATTN", O, n);
	free(qkv);
	free(O);
	return r != CF_OK;
}
