/*
 * U50-LNX-04 - FP16 GEMM and attention in a Linux user process, baseline against CacheFlex, on the kernel objects of the
 * bare-metal images (OS_LINUX_SPEC.md LNX-023..026, LNX-T11 / LNX-T12).
 *
 * Built twice: cf_kern_bl_test with CF_VARIANT_CF=0 (test U50-LNX-04/bl, no CacheFlex instruction in the program) and
 * cf_kern_cf_test with CF_VARIANT_CF=1 (U50-LNX-04/cf), which runs the same baseline and then the CacheFlex kernels
 * on SPM windows from /dev/cacheflex.  Every output is checked against the FP64 oracle under the registry tolerance, and
 * the CacheFlex output must be bit-identical to the baseline.  Lines "@@CF KV <test> run ..." keep the driver, wall and
 * scheduling costs apart from the core cycles of the kernel; "sha256" pairs BL and CF programs, boots and hosts.
 *
 * CF_SIZES=board (environment, e.g. from the kernel command line) selects the workloads of the card instead of the ones
 * small enough for RTL simulation.  --inject-error corrupts one output element: the run must then fail.
 */
#include <setjmp.h>
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/resource.h>

#include "cf_kernels.h"
#include "cf_lnx.h"
#include "perf_counters.h"
#include "rvv_guest.h"

#if CF_VARIANT_CF
#define TEST "U50-LNX-04/cf"
#else
#define TEST "U50-LNX-04/bl"
#endif
#define NMODE (1 + CF_VARIANT_CF)
#define PASSES 2			/* cold, warm */

struct work {
	const char *id;
	int attn, fused;
	size_t M, N, K;			/* GEMM */
	size_t tok, heads, d;		/* attention */
	unsigned ways;
	size_t check;			/* output elements (GEMM) or rows (attention) checked against the oracle, 0: all */
};
static const struct work rtl[] = {
	{ "gemm_16x80x64", 0, 0, 16, 80, 64, 0, 0, 0, 2, 0 },
	{ "attn_80x1x16", 1, 0, 0, 0, 0, 80, 1, 16, 4, 10 },
	{ "attn_80x1x16_fused", 1, 1, 0, 0, 0, 80, 1, 16, 4, 10 },
}, board[] = {
	{ "gemm_W6", 0, 0, 2048, 2048, 64, 0, 0, 0, 2, 4096 },
	{ "gemm_W7", 0, 0, 784, 1024, 256, 0, 0, 0, 2, 4096 },
	{ "gemm_W4", 0, 0, 512, 768, 768, 0, 0, 0, 2, 4096 },
	{ "gemm_W3", 0, 0, 256, 2048, 2048, 0, 0, 0, 2, 4096 },
	{ "gemm_W2", 0, 0, 256, 4096, 4096, 0, 0, 0, 2, 4096 },
	{ "gemm_W1", 0, 0, 128, 11008, 4096, 0, 0, 0, 2, 4096 },
	{ "gemm_W5", 0, 0, 2048, 2048, 2048, 0, 0, 0, 2, 4096 },
	{ "attn_A256H2", 1, 0, 0, 0, 0, 256, 2, 128, 4, 16 },
	{ "attn_A256H2_fused", 1, 1, 0, 0, 0, 256, 2, 128, 4, 16 },
	{ "attn_A2048_fused", 1, 1, 0, 0, 0, 2048, 1, 64, 4, 16 },
};

static int inject;

static sigjmp_buf env;
static void on_ill(int sig)
{
	(void)sig;
	siglongjmp(env, 1);
}

/* cycle counter readable in user mode?  The kernels time their phases with it. */
static int cycle_ok(void)
{
	struct sigaction sa, old;
	volatile int ok = 0;

	memset(&sa, 0, sizeof(sa));
	sa.sa_handler = on_ill;
	sigaction(SIGILL, &sa, &old);
	if (!sigsetjmp(env, 1)) {
		unsigned long a, b;

		__asm__ volatile("rdcycle %0\n\trdcycle %1" : "=r"(a), "=r"(b));
		ok = b > a;
	}
	sigaction(SIGILL, &old, NULL);
	return ok;
}

static uint16_t *alloc16(size_t n)
{
	uint16_t *p = cf_heap_alloc(n * 2, 64);

	if (!p) {
		cfl_check(TEST, "heap", 0, "%zu elements", n);
		exit(cfl_result(TEST));
	}
	return p;
}

#if CF_VARIANT_CF
/* slots of the window that hold data: a new window is all zero, so these were written by the kernel under test */
static unsigned slots_written(cf_spm_handle_t h)
{
	uint64_t b[8] __attribute__((aligned(64))), base, bytes, off;
	unsigned n = 0, k;

	if (cf_spm_window(h, &base, &bytes))
		return 0;
	for (off = 0; off < bytes; off += off < 64 * SPM_SLOT ? SPM_SLOT : 61 * SPM_SLOT) {
		memset(b, 0, sizeof(b));
		spmu_wb(base + off, b);
		spmu_fence();
		for (k = 0; k < 8 && !b[k]; k++)
			;
		n += k != 8;
	}
	return n;
}
#endif

static void check_oracle(const struct work *w, const uint16_t *in, const uint16_t *out, cf_check_t *c)
{
	size_t i, k;

	if (!w->attn) {
		size_t n = w->M * w->N, step = w->check && w->check < n ? n / w->check | 1 : 1;

		cf_check_init(c, CF_TOL_FP32_WIDENING, w->K);
		for (i = 0; i < n; i += step)
			cf_check_add(c, out[i], cf_gemm_ref_elem(in, in + w->M * w->K, w->K, w->N, w->K, i / w->N, i % w->N));
	} else {
		size_t n = w->heads * w->tok, sz = n * w->d, step = w->check && w->check < n ? n / w->check | 1 : 1;
		size_t mark = cf_heap_mark();
		double *ref = cf_heap_alloc(w->d * sizeof(double), 64), *tmp = cf_heap_alloc(w->tok * sizeof(double), 64);

		cf_check_init(c, CF_TOL_FP32_WIDENING, w->d > w->tok ? w->d : w->tok);
		for (i = 0; ref && tmp && i < n; i += step) {
			cf_attn_ref_row(in, in + sz, in + 2 * sz, w->tok, w->d, i / w->tok, i % w->tok, ref, tmp);
			for (k = 0; k < w->d; k++)
				cf_check_add(c, out[i * w->d + k], ref[k]);
		}
		cf_heap_release(mark);
	}
	cf_check_finish(c);
	if (!c->n)
		c->pass = 0;
}

struct run {
	int rc;
	unsigned ways;
	uint64_t cyc, pack, stage, stage_rows, slots, fences, pinned;
	cf_spm_sw_counters_t spm;	/* SPM instructions that the kernels issued */
};

static void run_kernel(const struct work *w, int cf, cf_spm_handle_t h, const uint16_t *in, uint16_t *out, struct run *r)
{
	const size_t n = w->heads * w->tok * w->d;

	memset(r, 0, sizeof(*r));
	cf_spm_sw_counters_reset();
	if (w->attn) {
		cf_attn_args_t a;
		cf_attn_stats_t st;

		memset(&a, 0, sizeof(a));
		memset(&st, 0, sizeof(st));
		a.Q = in;
		a.K = in + n;
		a.V = in + 2 * n;
		a.O = out;
		a.T = w->tok;
		a.H = w->heads;
		a.d = w->d;
		a.mode = cf ? CF_ALGO_RVV_CF : CF_ALGO_RVV_BL;
		a.fused = w->fused;
		a.spm = h;
		a.spm_ways = w->ways;
		r->rc = cf_attn_run(&a, &st);
		r->cyc = st.cyc_total;
		r->pack = st.cyc_pack;
		r->stage = st.cyc_stage;
		r->slots = st.bridge_slots;
		r->fences = st.fences;
		r->pinned = st.pinned_blocks;
		r->ways = st.spm_ways_used;
	} else {
		cf_gemm_args_t a;
		cf_gemm_stats_t st;

		memset(&a, 0, sizeof(a));
		memset(&st, 0, sizeof(st));
		a.A = in;
		a.B = in + w->M * w->K;
		a.C = out;
		a.M = w->M;
		a.N = w->N;
		a.K = a.lda = w->K;
		a.ldb = a.ldc = w->N;
		a.mode = cf ? CF_ALGO_RVV_CF : CF_ALGO_RVV_BL;
		a.spm = h;
		a.spm_ways = w->ways;
		r->rc = cf_gemm_run(&a, &st);
		r->cyc = st.cyc_total;
		r->pack = st.cyc_pack_a;
		r->stage = st.cyc_stage_b;
		r->stage_rows = st.b_stage_rows_vec;
		r->slots = st.b_stage_slots_bridge;
		r->fences = st.fences;
		r->ways = st.spm_ways_used;
	}
	r->spm = cf_spm_sw_counters;
}

/* one timed run and the check that it used exactly the SPM resources of its mode */
static void run_pass(const struct work *w, int cf, int warm, const uint16_t *in, uint16_t *out)
{
	const char *algo = cf ? "RVV_CF" : "RVV_BL";
	long long a0 = spm_counter("alloc"), b0 = spm_counter("bridges"), t0 = kcf_counter("spm_trap");
	uint64_t t[3], rel_ns = 0;
	unsigned held, left, written = 0;
	struct rusage r0, r1;
	cf_spm_handle_t h = 0;
	struct run r;
	int rc = CF_OK, rel = CF_OK, ok;
	char name[64];

	memset(&r, 0, sizeof(r));
	getrusage(RUSAGE_SELF, &r0);
	t[0] = cfl_now_ns();
#if CF_VARIANT_CF
	if (cf)
		rc = cf_spm_alloc((size_t)w->ways * CF_SPM_WAY_BYTES, 0, &h);
#endif
	t[1] = cfl_now_ns();
	if (rc == CF_OK) {
		run_kernel(w, cf, h, in, out, &r);
		rc = r.rc;
	}
	t[2] = cfl_now_ns();
	getrusage(RUSAGE_SELF, &r1);
	held = (unsigned)spm_ways_used(NULL);
#if CF_VARIANT_CF
	if (h) {
		written = slots_written(h);
		rel_ns = cfl_now_ns();
		rel = cf_spm_release(h, 0);
		rel_ns = cfl_now_ns() - rel_ns;
	}
#endif
	left = (unsigned)spm_ways_used(NULL);

	{
		const struct { const char *name; unsigned long v; } f[] = {
			{ "alloc_ns", t[1] - t[0] }, { "run_ns", t[2] - t[1] }, { "release_ns", rel_ns },
			{ "core_cycles", r.cyc }, { "pack_cycles", r.pack }, { "stage_cycles", r.stage },
			{ "spm_ways", r.ways }, { "stage_rows", r.stage_rows }, { "bridge_slots", r.slots },
			{ "pinned_blocks", r.pinned }, { "fences", r.fences },
			{ "sw_issued_spm_ld", r.spm.spm_ld }, { "sw_issued_spm_st", r.spm.spm_st },
			{ "sw_issued_spm_cp", r.spm.spm_cp }, { "sw_issued_spm_wb", r.spm.spm_wb },
			{ "nivcsw", r1.ru_nivcsw - r0.ru_nivcsw }, { "nvcsw", r1.ru_nvcsw - r0.ru_nvcsw },
			{ "minflt", r1.ru_minflt - r0.ru_minflt },
		};
		char line[512];
		size_t k, len = 0;

		/* counters that are 0 are left out: a console character costs thousands of cycles */
		line[0] = 0;
		for (k = 0; k < sizeof(f) / sizeof(f[0]); k++)
			if (f[k].v)
				len += snprintf(line + len, sizeof(line) - len, " %s=%lu", f[k].name, f[k].v);
		cfl_mark("KV %s run work=%s algo=%s pass=%s rc=%d%s", TEST, w->id, algo, warm ? "warm" : "cold", rc, line);
	}
	/* a CacheFlex run must have used its SPM ways, a baseline run must not have touched SPM at all */
	ok = rc == CF_OK && rel == CF_OK && r.cyc > 0 && kcf_counter("spm_trap") == t0;
	if (cf)
		ok &= r.ways == w->ways && (unsigned)__builtin_popcount(held) == w->ways && left == 0 && written > 0 &&
		      r.spm.spm_ld > 0 && r.spm.spm_st + r.spm.spm_cp > 0 && spm_counter("alloc") == a0 + 1;
	else
		ok &= r.ways == 0 && r.stage_rows + r.slots == 0 &&
		      r.spm.spm_ld + r.spm.spm_st + r.spm.spm_cp + r.spm.spm_wb == 0 && spm_counter("alloc") == a0 &&
		      spm_counter("bridges") == b0 &&
		      (held == 0 || held == ~0u);	/* ~0: no driver loaded */
	snprintf(name, sizeof(name), "%s/%s/%s", w->id, algo, warm ? "warm" : "cold");
	cfl_check(TEST, name, ok,
		  "rc=%d release=%d ways=%u held=0x%x left=0x%x written_slots=%u alloc=+%lld spm_trap=+%lld", rc, rel, r.ways, held, left, written, spm_counter("alloc") - a0, kcf_counter("spm_trap") - t0);
}

static void run_work(const struct work *w)
{
	const size_t nin = w->attn ? 3 * w->heads * w->tok * w->d : w->M * w->K + w->K * w->N;
	const size_t nout = w->attn ? w->heads * w->tok * w->d : w->M * w->N;
	size_t mark = cf_heap_mark();
	uint16_t *in = alloc16(nin), *out[NMODE][PASSES];
	char name[64], sha[65];
	int m, p, same;

	/* the operand streams of sw/linux/tools and the bare-metal benches */
	if (w->attn)
		cfl_gen_fp16(0xA77, nin, -0.5, 0.5, in);
	else
		cfl_gen_fp16(0xCF16, nin, -0.25, 0.25, in);
	cfl_sha256(in, nin * 2, sha);
	cfl_mark("KV %s input work=%s elements=%zu sha256=%s", TEST, w->id, nin, sha);

	for (m = 0; m < NMODE; m++) {
		const char *algo = m ? "RVV_CF" : "RVV_BL";
		cf_check_t c;

		for (p = 0; p < PASSES; p++) {
			out[m][p] = alloc16(nout);
			memset(out[m][p], 0xFF, nout * 2);	/* a NaN pattern the kernels never write; maps the pages */
			run_pass(w, m, p, in, out[m][p]);
		}
		if (inject && m == NMODE - 1)
			for (p = 0; p < PASSES; p++)
				out[m][p][0] ^= 0x0400;
		check_oracle(w, in, out[m][PASSES - 1], &c);
		same = !memcmp(out[m][0], out[m][1], nout * 2);
		cfl_sha256(out[m][PASSES - 1], nout * 2, sha);
		snprintf(name, sizeof(name), "%s/%s/oracle", w->id, algo);
		cfl_check(TEST, name, c.pass && same, "policy=%s checked=%lu failing=%lu nan_inf=%lu abs_err=%.3e rel_err=%.3e "
			  "cold_equals_warm=%d sha256=%s", cf_tol_policy_name(c.policy), c.n, c.failing, c.nan_inf, c.abs_err,
			  c.rel_err, same, sha);
	}
#if CF_VARIANT_CF
	snprintf(name, sizeof(name), "%s/bl_equals_cf", w->id);
	cfl_check(TEST, name, !memcmp(out[0][1], out[1][1], nout * 2), "elements=%zu bitwise", nout);
#endif
	/* a few output words, so that the host can redo the oracle check without trusting this program */
	snprintf(name, sizeof(name), "%s_%s", w->id, NMODE > 1 ? "RVV_CF" : "RVV_BL");
	cfl_hex_dump16(name, out[NMODE - 1][1], nout < 32 ? nout : 32);
	cf_heap_release(mark);
}

int main(int argc, char **argv)
{
	const char *s = getenv("CF_SIZES");
	int big = s && !strcmp(s, "board");
	const struct work *w = big ? board : rtl;
	size_t i, n = big ? sizeof(board) / sizeof(board[0]) : sizeof(rtl) / sizeof(rtl[0]);

	setvbuf(stdout, NULL, _IOLBF, 0);
	inject = argc > 1 && !strcmp(argv[1], "--inject-error");
	cfl_mark("KV %s vlen=%u sizes=%s", TEST, 8 * (unsigned)vctx_vlenb(), big ? "board" : "rtl");
	if (cfl_check(TEST, "user_cycle_counter", cycle_ok(), "rdcycle in user mode"))
		for (i = 0; i < n; i++)
			run_work(&w[i]);
	return cfl_result(TEST);
}
