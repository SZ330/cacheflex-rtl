/*
 * LNX-T10 - RVV user operations and the vector length (OS_LINUX_SPEC.md section 3: vlenb readback, numeric, mask, tail).
 *
 * The operations are those of the bare-metal test U50-V05, here in a user process of a kernel with cacheflex.rvv=on.  Every
 * output element is compared with a scalar model of the operation: elements that a mask or the tail excludes must keep
 * their old value.
 */
#include <math.h>
#include <stdio.h>
#include <string.h>

#include "cf_lnx.h"
#include "rvv_guest.h"

#define T "LNX-T10"
/* 16 whole strips at VLEN 2048 and LMUL 1, and a rest that is no whole strip at any VLEN; more than two pages */
#ifndef N			/* experiments/phase4_u50_linux/rvvops sets a shorter one for RTL simulation */
#define N 1027u
#endif
#define FIRST 3u		/* the arrays start 12 bytes into a cache line, so strips straddle lines and pages */

static uint32_t mem[4][FIRST + 2 * N + 1] __attribute__((aligned(4096)));
static uint32_t *const x = &mem[0][FIRST], *const y = &mem[1][FIRST], *const r = &mem[2][FIRST], *const idx = &mem[3][FIRST];
static size_t half;

static float f32(uint32_t u)
{
	float f;

	memcpy(&f, &u, 4);
	return f;
}

static uint32_t u32(float f)
{
	uint32_t u;

	memcpy(&u, &f, 4);
	return u;
}

enum op { ADD, FMACC, STRIDED, INDEXED, SCATTER, MASKED_ADD, MASKED_STORE, TAIL_ADD };

/* element i of the result of an operation; old: its value before */
static uint32_t model(enum op op, size_t i, uint32_t old, size_t vlmax)
{
	switch (op) {
	case FMACC:
		return u32(fmaf(f32(x[i]), f32(y[i]), f32(old)));
	case STRIDED:
		return x[2 * i];
	case INDEXED:
		return x[idx[i] / 4];
	case SCATTER:			/* idx is its own inverse */
		return x[idx[i] / 4];
	case MASKED_ADD:
		return x[i] < y[i] ? x[i] + y[i] : old;
	case MASKED_STORE:
		return x[i] < y[i] ? x[i] : old;
	case TAIL_ADD:
		return i % vlmax < half ? x[i] + y[i] : old;
	default:
		return x[i] + y[i];
	}
}

static const struct test {
	const char *check, *name;
	enum op op;
	void (*run)(size_t n, const uint32_t *x, const uint32_t *y, uint32_t *r, size_t half);
} tests[] = {
	{ "numeric", "add_m1", ADD, rvvo_add_m1 },
	{ "numeric", "add_m2", ADD, rvvo_add_m2 },
	{ "numeric", "add_m4", ADD, rvvo_add_m4 },
	{ "numeric", "add_m8", ADD, rvvo_add_m8 },
	{ "numeric", "fmacc_fp32", FMACC, rvvo_fmacc },
	{ "numeric", "strided", STRIDED, rvvo_strided },
	{ "numeric", "indexed", INDEXED, rvvo_indexed },
	{ "numeric", "scatter", SCATTER, rvvo_scatter },
	{ "mask", "masked_add", MASKED_ADD, rvvo_masked_add },
	{ "mask", "masked_store", MASKED_STORE, rvvo_masked_store },
	{ "tail", "tail_add", TAIL_ADD, rvvo_tail_add },
};

/* one operation; returns how many elements differ from the model, or changed outside the N results.  msg: the first one */
static size_t run(const struct test *t, size_t vlmax, char *msg, size_t len)
{
	const int fp = t->op == FMACC;
	size_t i, bad = 0;

	for (i = 0; i < 2 * N; i++) {
		uint64_t s = rvv_mix(i + 0x7100);

		x[i] = (uint32_t)s;
		y[i] = (uint32_t)(s >> 32);
		if (fp) {		/* in +-2 with a full significand, so that the products and sums round */
			x[i] = u32((float)(int32_t)x[i] * 0x1p-30f);
			y[i] = u32((float)(int32_t)y[i] * 0x1p-30f);
		}
	}
	for (i = 0; i < N; i++)
		idx[i] = (uint32_t)((N - 1 - i) * 4);
	for (i = 0; i < FIRST + 2 * N + 1; i++)
		mem[2][i] = fp ? u32((float)i * 0x1p-12f) : ~(uint32_t)rvv_mix(i);
	t->run(N, x, t->op == INDEXED || t->op == SCATTER ? idx : y, r, half);
	for (i = 0; i < FIRST + 2 * N + 1; i++) {
		const uint32_t old = fp ? u32((float)i * 0x1p-12f) : ~(uint32_t)rvv_mix(i);
		const uint32_t want = i >= FIRST && i < FIRST + N ? model(t->op, i - FIRST, old, vlmax) : old;

		if (mem[2][i] != want && !bad++ && !*msg)
			snprintf(msg, len, " first=%s[%ld] got=%08x want=%08x", t->name, (long)i - (long)FIRST, mem[2][i], want);
	}
	return bad;
}

int main(void)
{
	static const char *const checks[] = { "numeric", "mask", "tail" };
	const unsigned vlenb = (unsigned)vctx_vlenb();
	unsigned sew, lmul, wrong = 0;
	size_t c, k;

	setvbuf(stdout, NULL, _IOLBF, 0);
	for (sew = 0; sew < 4; sew++)
		for (lmul = 0; lmul < 4; lmul++)
			wrong += vctx_vsetvl(~0ull, sew << 3 | lmul) != (vlenb >> sew) << lmul;
	cfl_check(T, "vlenb", vlenb == cfl_kv(KCF "features", "hw_vlenb", -1) && !wrong, "vlenb=%u wrong_vlmax=%u", vlenb, wrong);
	half = vlenb / 8 + 1;		/* of the vlenb / 4 elements of a strip */
	for (c = 0; c < 3; c++) {
		char msg[96] = "";
		size_t bad = 0, ops = 0;

		for (k = 0; k < sizeof(tests) / sizeof(tests[0]); k++)
			if (!strcmp(tests[k].check, checks[c])) {
				bad += run(&tests[k], vlenb / 4, msg, sizeof(msg));
				ops++;
			}
		cfl_check(T, checks[c], !bad, "ops=%zu elements=%u bad=%zu%s", ops, N, bad, msg);
	}
	return cfl_result(T);
}
