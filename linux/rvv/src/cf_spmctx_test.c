/*
 * U50-LNX-05/cf - SPM contexts under forced preemption, fork, exec and exit in the middle of bridges
 * (OS_LINUX_SPEC.md OSK-012..017, LNX-019..022).
 *
 * Preemption: two processes own all seven SPM ways between them and rewrite and verify their windows while the timer
 * switches them.  Exit mid-bridge: a child that is moving slots with spm_cp or COPY_IN is killed, exits without a
 * fence, faults or execs; afterwards every way must be free, and the next owner of the ways must read zeros.
 */
#include <errno.h>
#include <sched.h>
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <sys/resource.h>
#include <sys/wait.h>
#include <time.h>
#include <unistd.h>

#include "cacheflex.h"
#include "cf_lnx.h"
#include "rvv_guest.h"

#define T "U50-LNX-05/cf"
#define DEADLINE_NS 20000000000ull	/* of one step, guest time */
#define NSLOT 24u			/* slots per window and round, spread over all its ways */

static unsigned vlenb;

static struct shared {
	struct spm_win w[2];
	volatile uint32_t ready[2], go, done[2], progress;
	uint32_t rounds[2], bad[2], nivcsw[2], iso[2], timeout[2], vbad[2];
	char first[2][96];
} *sh;

static long nivcsw(void)
{
	struct rusage u;

	getrusage(RUSAGE_SELF, &u);
	return u.ru_nivcsw;
}

static uint64_t slot_at(const struct spm_win *w, unsigned i)
{
	uint64_t n = (w->bound - w->base) / SPM_SLOT;

	return w->base + (n - 1) * i / (NSLOT - 1) * SPM_SLOT;
}

/* one slot through spm_cp / spm_wb, or register by register through spm_st / spm_ld */
static void slot_write(uint64_t off, uint64_t *line, int vec)
{
	unsigned k;

	if (!vec || vlenb > SPM_SLOT)
		spmu_cp(line, off);
	else
		for (k = 0; k < SPM_SLOT; k += vlenb)
			spmu_st(off + k, (char *)line + k);
}

static void slot_read(uint64_t off, uint64_t *line, int vec)
{
	unsigned k;

	if (!vec || vlenb > SPM_SLOT)
		spmu_wb(off, line);
	else
		for (k = 0; k < SPM_SLOT; k += vlenb)
			spmu_ld((char *)line + k, off + k);
	spmu_fence();
}

static unsigned window_bad(const struct spm_win *w, uint64_t seed, int vec)
{
	uint64_t want[8], got[8] __attribute__((aligned(64)));
	unsigned i, bad = 0;

	for (i = 0; i < NSLOT; i++) {
		spm_pattern(want, seed, i);
		memset(got, 0, sizeof(got));
		slot_read(slot_at(w, i), got, vec);
		bad += memcmp(want, got, sizeof(got)) != 0;
	}
	return bad;
}

static void window_fill(const struct spm_win *w, uint64_t seed, int vec)
{
	uint64_t line[8] __attribute__((aligned(64)));
	unsigned i;

	for (i = 0; i < NSLOT; i++) {
		spm_pattern(line, seed, i);
		slot_write(slot_at(w, i), line, vec);
		spmu_fence();		/* the line buffer is reused */
	}
}

/*
 * Even rounds hold still (SPM window and a full v0..v31 image live) until an involuntary switch happened; odd rounds
 * keep rewriting and verifying, so the switch lands in the middle of SPM and bridge operations.
 */
static void owner(int id, unsigned ways, int rounds)
{
	struct vctx_img *want = aligned_alloc(64, (VCTX_IMG_MAX + 63) & ~63ul);
	struct vctx_img *got = aligned_alloc(64, (VCTX_IMG_MAX + 63) & ~63ul);
	struct spm_win *w = &sh->w[id], *other = &sh->w[!id];
	struct spm_sig s;
	uint64_t seed = 0, buf[VCTX_MAX_VLENB / 8] __attribute__((aligned(64)));
	unsigned bad;
	size_t k;
	int i, r = spm_win_alloc(ways * SPM_WAY, w);

	memset(want, 0, VCTX_IMG_MAX);
	memset(got, 0, VCTX_IMG_MAX);
	memset(buf, 0, sizeof(buf));
	__atomic_store_n(&sh->ready[id], r ? 2 : 1, __ATOMIC_RELEASE);
	while (!sh->go)
		sched_yield();
	if (r || sh->ready[!id] != 1)
		_exit(91);

	for (i = 0; i < rounds; i++) {
		long before = nivcsw();
		uint64_t t0 = cfl_now_ns();

		seed = ((uint64_t)id << 32) + i;
		window_fill(w, seed, i & 2);
		bad = 0;
		if (i & 1) {
			do {
				bad += window_bad(w, seed, i & 2);
				seed += 1ull << 40;
				window_fill(w, seed, i & 2);
			} while (nivcsw() == before && cfl_now_ns() - t0 < DEADLINE_NS);
		} else {
			for (k = 0; k < 4ul * vlenb; k++)
				((uint64_t *)want->data)[k] = rvv_mix(seed * 1000 + k);
			want->vtype = 0xC0;		/* e8, m1, ta, ma */
			want->vl = vlenb;
			want->vstart = 1 + i % (vlenb - 1);
			vctx_set(want);
			do
				for (k = 0; k < 2000; k++)
					__asm__ volatile("" : : : "memory");
			while (nivcsw() == before && cfl_now_ns() - t0 < DEADLINE_NS);
			vctx_get(got);
			sh->vbad[id] += memcmp(want, got, sizeof(*want) + 32ul * vlenb) != 0;
		}
		sh->timeout[id] += nivcsw() == before;
		bad += window_bad(w, seed, !(i & 2));
		if (bad && !sh->bad[id])
			snprintf(sh->first[id], sizeof(sh->first[id]), "round %d: %u slots", i, bad);
		sh->bad[id] += bad;
		sh->rounds[id]++;

		/* the other owner's window stays out of reach; that owner's next comparison shows it is untouched */
		sh->iso[id] += spm_try(SPM_OP_ST, other->base, buf, &s) && spm_sig_is(&s, SPM_OP_ST, SPMF_BOUNDS, other->base) &&
			spm_try(SPM_OP_WB, other->bound - SPM_SLOT, buf, &s) &&
			spm_sig_is(&s, SPM_OP_WB, SPMF_BOUNDS, other->bound - SPM_SLOT);
	}
	sh->nivcsw[id] = nivcsw();
	__atomic_store_n(&sh->done[id], 1, __ATOMIC_RELEASE);
	/* stay runnable until the other one has had its switches, and prove the window still holds */
	while (!sh->done[!id])
		sched_yield();
	_exit(window_bad(w, seed, 0) ? 92 : 0);
}

static void test_preemption(int rounds)
{
	long long s0 = kcf_counter("ctx_save"), r0 = kcf_counter("ctx_restore");
	int i, st[2], used;
	unsigned live = 0;
	pid_t pid[2];

	for (i = 0; i < 2; i++) {
		pid[i] = fork();
		if (!pid[i])
			owner(i, i ? SPM_WAYS_TOTAL - SPM_QUOTA_WAYS : SPM_QUOTA_WAYS, rounds);
	}
	while (!sh->ready[0] || !sh->ready[1])
		sched_yield();
	used = spm_ways_used(&live);
	cfl_mark("KV %s owners windows=[0x%lx,0x%lx),[0x%lx,0x%lx) used_ways=0x%x handles=%u", T, sh->w[0].base,
		 sh->w[0].bound, sh->w[1].base, sh->w[1].bound, used, live);
	__atomic_store_n(&sh->go, 1, __ATOMIC_RELEASE);
	for (i = 0; i < 2; i++)
		waitpid(pid[i], &st[i], 0);
	for (i = 0; i < 2; i++)
		cfl_mark("KV %s owner=%d rounds=%u nivcsw=%u bad_slots=%u bad_vector=%u isolated=%u timeouts=%u status=0x%x %s", T, i,
			 sh->rounds[i], sh->nivcsw[i], sh->bad[i], sh->vbad[i], sh->iso[i], sh->timeout[i], st[i], sh->first[i]);
#define BOTH(f, v) (sh->f[0] == (v) && sh->f[1] == (v))
	cfl_check(T, "all_ways_two_owners", used == 0xfe && live == 2, "used_ways=0x%x handles=%u", used, live);
	cfl_check(T, "forced_preemption", !st[0] && !st[1] && BOTH(rounds, (unsigned)rounds) && BOTH(timeout, 0) &&
		  BOTH(bad, 0) && sh->nivcsw[0] >= (unsigned)rounds && sh->nivcsw[1] >= (unsigned)rounds,
		  "rounds=%d per owner, each across an involuntary switch; bad_slots=%u/%u", rounds, sh->bad[0], sh->bad[1]);
	cfl_check(T, "vector_state_with_spm", BOTH(vbad, 0) && BOTH(rounds, (unsigned)rounds), "bad=%u/%u",
		  sh->vbad[0], sh->vbad[1]);
	cfl_check(T, "windows_isolated", BOTH(iso, (unsigned)rounds), "precise BOUNDS faults on the other window: %u/%u of %d",
		  sh->iso[0], sh->iso[1], rounds);
	cfl_check(T, "kernel_switched_spm_context", kcf_counter("ctx_save") - s0 >= 2 * rounds &&
		  kcf_counter("ctx_restore") - r0 >= 2 * rounds, "ctx_save=+%lld ctx_restore=+%lld",
		  kcf_counter("ctx_save") - s0, kcf_counter("ctx_restore") - r0);
	cfl_check(T, "ways_free_after_exit", spm_ways_used(&live) == 0 && live == 0, "used_ways=0x%x handles=%u",
		  spm_ways_used(NULL), live);
}

/* ---- exit in the middle of bridges ----------------------------------------------------------------------------- */
enum { KILL_USER, KILL_DRIVER, EXIT_NO_FENCE, FAULT_XLATE, EXEC, NFLAVOR };
static const char *const flavor[NFLAVOR] = { "sigkill_in_spm_cp", "sigkill_in_copy_in", "exit_without_fence",
	"fault_in_spm_cp", "exec_in_spm_cp" };
#define SRC_BYTES 16384u

static void burst(const uint8_t *src, uint64_t base, unsigned n)
{
	unsigned i;

	for (i = 0; i < n; i++)
		spmu_cp(src + i * SPM_SLOT % SRC_BYTES, base + i * SPM_SLOT);
}

static void victim(int f, const char *self)
{
	uint8_t *src = mmap(NULL, SRC_BYTES, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANONYMOUS, -1, 0);
	struct rlimit nocore = { 0, 0 };
	struct cf_ioc_copy c;
	struct spm_win w;
	char base[24];
	unsigned i;

	setrlimit(RLIMIT_CORE, &nocore);
	for (i = 0; i < SRC_BYTES / 64; i++)	/* also maps every source page: bridges do not demand-fault */
		spm_pattern((uint64_t *)src + 8 * i, 0xDEAD, i);
	if (spm_win_alloc(SPM_QUOTA_WAYS * SPM_WAY, &w))
		_exit(93);
	sh->w[0] = w;
	burst(src, w.base, 64);
	spmu_fence();
	switch (f) {
	case KILL_USER:
		for (;;) {
			burst(src, w.base, 256);
			__atomic_fetch_add(&sh->progress, 1, __ATOMIC_RELEASE);
		}
	case KILL_DRIVER:
		memset(&c, 0, sizeof(c));
		c.uapi_version = CF_UAPI_VERSION;
		c.handle = w.h;
		c.user_addr = (uint64_t)src;
		c.bytes = SRC_BYTES;
		for (;;) {
			if (cf_ioctl_raw(CF_IOC_COPY_IN, &c))
				_exit(94);
			__atomic_fetch_add(&sh->progress, 1, __ATOMIC_RELEASE);
		}
	case EXIT_NO_FENCE:
		sh->progress = 1;
		burst(src, w.base, 256);
		_exit(0);
	case FAULT_XLATE:
		munmap(src + SRC_BYTES - 4096, 4096);
		sh->progress = 1;
		burst(src, w.base, 256);		/* reaches the hole at slot 192 */
		_exit(95);
	default:
		snprintf(base, sizeof(base), "0x%lx", w.base);
		sh->progress = 1;
		burst(src, w.base, 256);
		execl(self, self, "--exec-probe", base, (char *)NULL);
		_exit(96);
	}
}

/* the new image must not have a window any more */
static int exec_probe(uint64_t base)
{
	uint64_t buf[VCTX_MAX_VLENB / 8] __attribute__((aligned(64)));
	struct spm_sig s;

	spm_try(SPM_OP_LD, base, buf, &s);
	return spm_sig_is(&s, SPM_OP_LD, SPMF_OWNER_DISABLED, base) && spm_ways_used(NULL) == 0 ? 0 : 1;
}

/* the next owner of the victim's ways: full quota again, and nothing of the victim readable */
static int reuse_is_clean(unsigned *nonzero)
{
	uint64_t b[8] __attribute__((aligned(64)));
	struct spm_win w;
	unsigned i, k;
	int r = spm_win_alloc(SPM_QUOTA_WAYS * SPM_WAY, &w);

	*nonzero = 0;
	if (r)
		return r;
	if (w.base != sh->w[0].base)
		*nonzero = 1000;		/* not the same ways: the check would prove nothing */
	for (i = 0; i < 256; i += 5) {
		memset(b, 0xA5, sizeof(b));
		spmu_wb(w.base + i * SPM_SLOT, b);
		spmu_fence();
		for (k = 0; k < 8 && !b[k]; k++)
			;
		*nonzero += k != 8;
	}
	return spm_win_release(&w, 0);
}

static void test_exit_mid_bridge(int f, int times, const char *self)
{
	long long rel0 = kcf_counter("task_release"), t0 = kcf_counter("spm_trap");
	unsigned live = 0, nz = 0, leaked = 0, bursts = 0;
	int i, st = 0, ok = 1, used = 0, r = 0;

	for (i = 0; i < times; i++) {
		struct timespec d = { 0, 1000000 * (i + 1) + 137000 * i };
		uint64_t start = cfl_now_ns();
		pid_t pid;
		int sig;

		sh->progress = 0;
		pid = fork();
		if (!pid)
			victim(f, self);
		if (f == KILL_USER || f == KILL_DRIVER) {
			while (!sh->progress && cfl_now_ns() - start < DEADLINE_NS)
				sched_yield();
			nanosleep(&d, NULL);
			kill(pid, SIGKILL);
		}
		waitpid(pid, &st, 0);
		bursts += sh->progress;
		sig = WIFSIGNALED(st) ? WTERMSIG(st) : 0;
		ok &= f == KILL_USER || f == KILL_DRIVER ? sig == SIGKILL && sh->progress :
			f == FAULT_XLATE ? sig == SIGSEGV : WIFEXITED(st) && WEXITSTATUS(st) == 0;
		used = spm_ways_used(&live);
		ok &= used == 0 && live == 0;
		r = reuse_is_clean(&nz);
		ok &= r == 0;
		leaked += nz;
	}
	if (f == FAULT_XLATE)
		ok &= kcf_counter("spm_trap") - t0 == times;
	cfl_check(T, flavor[f], ok && leaked == 0,
		  "times=%d last_status=0x%x bursts=%u used_ways=0x%x handles=%u realloc=%d leaked_slots=%u "
		  "task_release=+%lld",
		  times, st, bursts, used, live, r, leaked, kcf_counter("task_release") - rel0);
}

/* fork copies no SPM window; the parent's stays */
static void test_fork(void)
{
	uint64_t buf[VCTX_MAX_VLENB / 8] __attribute__((aligned(64)));
	struct spm_win w;
	int st = -1, r = spm_win_alloc(SPM_WAY, &w);
	unsigned bad = 99;
	pid_t pid;

	if (!r) {
		window_fill(&w, 77, 0);
		pid = fork();
		if (!pid) {
			struct spm_sig s;

			spm_try(SPM_OP_LD, w.base, buf, &s);
			_exit(spm_sig_is(&s, SPM_OP_LD, SPMF_OWNER_DISABLED, w.base) ? 0 : 1);
		}
		waitpid(pid, &st, 0);
		bad = window_bad(&w, 77, 1);
		r = spm_win_release(&w, 0);
	}
	cfl_check(T, "fork_has_no_window", !r && st == 0 && bad == 0, "rc=%d child=0x%x parent_bad_slots=%u", r, st, bad);
}

int main(int argc, char **argv)
{
	int rounds = 4, kills = 3, i;

	setvbuf(stdout, NULL, _IOLBF, 0);
	vlenb = vctx_vlenb();
	for (i = 1; i < argc; i++) {
		if (!strcmp(argv[i], "--exec-probe") && i + 1 < argc)
			return exec_probe(strtoull(argv[i + 1], NULL, 0));
		else if (!strcmp(argv[i], "--rounds") && i + 1 < argc)
			rounds = atoi(argv[++i]);
		else if (!strcmp(argv[i], "--kills") && i + 1 < argc)
			kills = atoi(argv[++i]);
		else {
			fprintf(stderr, "usage: %s [--rounds N] [--kills N]\n", argv[0]);
			return 2;
		}
	}
	sh = mmap(NULL, 4096, PROT_READ | PROT_WRITE, MAP_SHARED | MAP_ANONYMOUS, -1, 0);
	if (sh == MAP_FAILED)
		return 90;
	cfl_mark("KV %s vlenb=%u rounds=%d kills=%d", T, vlenb, rounds, kills);
	test_preemption(rounds);
	test_fork();
	for (i = 0; i < NFLAVOR; i++)
		test_exit_mid_bridge(i, i <= KILL_DRIVER ? kills : 1, argv[0]);
	return cfl_result(T);
}
