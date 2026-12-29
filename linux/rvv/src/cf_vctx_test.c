/*
 * U50-LNX-05/rvv - complete user RVV state across context switches (OS_LINUX_SPEC.md OSK-012, LNX-015..018).
 *
 * Every process owns a distinct v0..v31, vl, vtype, vstart and vcsr.  It loads them (vctx_set), executes scalar
 * code only while the kernel switches to the other processes, and reads everything back (vctx_get): the kernel's
 * cf_vsave / cf_vrestore are the only vector instructions in between.  A round of the preemption test ends only
 * after the process was switched out involuntarily (ru_nivcsw), so each comparison follows at least one forced
 * preemption with live vector state.
 */
#include <errno.h>
#include <sched.h>
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <sys/resource.h>
#include <sys/time.h>
#include <sys/wait.h>
#include <unistd.h>

#include "cf_lnx.h"
#include "rvv_guest.h"

#define T "U50-LNX-05/rvv"
#define NPROC 3
#define DEADLINE_NS 20000000000ull	/* of one round, guest time */

static unsigned vlenb;

struct report {
	uint32_t ready, done, rounds, bad, timeouts;
	uint32_t nvcsw, nivcsw;
	char first[104];	/* first mismatch */
};
static struct report *rep;
static volatile uint32_t *go;

static struct vctx_img *img_new(void)
{
	struct vctx_img *p = aligned_alloc(64, (VCTX_IMG_MAX + 63) & ~63ul);

	if (!p)
		_exit(90);
	memset(p, 0, VCTX_IMG_MAX);
	return p;
}

/* vtype (vma | vta | vsew | vlmul): fractional and integral LMUL, all SEW, and vill */
static const uint64_t vtypes[] = {
	0x00,			/* e8  m1 tu mu */
	0x49,			/* e16 m2 ta mu */
	0x92,			/* e32 m4 tu ma */
	0xDB,			/* e64 m8 ta ma */
	0x0F,			/* e16 mf2 */
	1ull << 63,		/* vill */
};

/* unique state for (seed); vl is whatever the hardware grants, so the expected image is self-consistent */
static void img_fill(struct vctx_img *p, uint64_t seed)
{
	uint64_t *w = (uint64_t *)p->data, r = rvv_mix(seed);
	size_t i;

	for (i = 0; i < 4ul * vlenb; i++)
		w[i] = rvv_mix(seed * 0x10001 + i);
	p->vtype = vtypes[r % (sizeof(vtypes) / sizeof(vtypes[0]))];
	p->vl = vctx_vsetvl(1 + (r >> 8) % (8 * vlenb), p->vtype);
	if (p->vtype >> 63)
		p->vl = 0;
	p->vstart = p->vl ? (r >> 24) % p->vl : 0;
	p->vcsr = (r >> 40) & 7;
}

static int img_diff(const struct vctx_img *want, const struct vctx_img *got, char *msg, size_t n)
{
	size_t i;

	if (want->vl != got->vl || want->vtype != got->vtype || want->vstart != got->vstart || want->vcsr != got->vcsr) {
		snprintf(msg, n, "vl %lx/%lx vtype %lx/%lx vstart %lx/%lx vcsr %lx/%lx", want->vl, got->vl, want->vtype,
			 got->vtype, want->vstart, got->vstart, want->vcsr, got->vcsr);
		return 1;
	}
	for (i = 0; i < 32ul * vlenb; i++)
		if (want->data[i] != got->data[i]) {
			snprintf(msg, n, "v%zu byte %zu want %02x got %02x", i / vlenb, i % vlenb, want->data[i],
				 got->data[i]);
			return 1;
		}
	return 0;
}

static void spin(unsigned n)
{
	while (n--)
		__asm__ volatile("" : : : "memory");
}

static long nivcsw(void)
{
	struct rusage u;

	getrusage(RUSAGE_SELF, &u);
	return u.ru_nivcsw;
}

static void compare_live(struct report *r, const struct vctx_img *want, struct vctx_img *got, int round)
{
	char msg[80];

	vctx_get(got);
	r->rounds++;
	if (img_diff(want, got, msg, sizeof(msg)) && r->bad++ == 0)
		snprintf(r->first, sizeof(r->first), "round %d: %s", round, msg);
}

/* mode 0: until an involuntary switch happened; mode 1: a few sched_yield()s */
static void worker(int id, int mode, int rounds)
{
	struct report *r = &rep[id];
	struct vctx_img *want = img_new(), *got = img_new();
	struct rusage u;
	int i, k;

	vctx_get(got);			/* first use in this process, before the barrier */
	__atomic_store_n(&r->ready, 1, __ATOMIC_RELEASE);
	while (!__atomic_load_n(go, __ATOMIC_ACQUIRE))
		sched_yield();
	for (i = 0; i < rounds; i++) {
		img_fill(want, ((uint64_t)getpid() << 20) + (mode << 16) + i);
		if (mode) {
			vctx_set(want);
			for (k = 0; k < 3; k++)
				sched_yield();
		} else {
			long before = nivcsw();
			uint64_t t0 = cfl_now_ns();

			vctx_set(want);
			do {
				spin(4000);
				if (cfl_now_ns() - t0 > DEADLINE_NS) {
					r->timeouts++;
					break;
				}
			} while (nivcsw() == before);
		}
		compare_live(r, want, got, i);
	}
	/* keep competing for the CPU until every process has its rounds: a lone process is never preempted */
	__atomic_store_n(&r->done, 1, __ATOMIC_RELEASE);
	for (i = 0; !mode && i < NPROC; i++) {
		uint64_t t0 = cfl_now_ns();

		while (!__atomic_load_n(&rep[i].done, __ATOMIC_ACQUIRE) && cfl_now_ns() - t0 < DEADLINE_NS)
			spin(4000);
	}
	getrusage(RUSAGE_SELF, &u);
	r->nvcsw = u.ru_nvcsw;
	r->nivcsw = u.ru_nivcsw;
	_exit(0);
}

static void group(const char *name, int mode, int rounds)
{
	uint32_t total = 0, bad = 0, late = 0, nv = 0, niv = 0;
	pid_t pid[NPROC];
	int i, st, rc = 0;

	memset(rep, 0, NPROC * sizeof(*rep));
	*go = 0;
	for (i = 0; i < NPROC; i++) {
		pid[i] = fork();
		if (pid[i] == 0)
			worker(i, mode, rounds);
	}
	for (i = 0; i < NPROC; i++)
		while (pid[i] > 0 && !__atomic_load_n(&rep[i].ready, __ATOMIC_ACQUIRE) && waitpid(pid[i], &st, WNOHANG) == 0)
			sched_yield();
	__atomic_store_n(go, 1, __ATOMIC_RELEASE);
	for (i = 0; i < NPROC; i++) {
		if (pid[i] < 0 || waitpid(pid[i], &st, 0) != pid[i] || st != 0)
			rc++;
		total += rep[i].rounds;
		bad += rep[i].bad;
		late += rep[i].timeouts;
		nv += rep[i].nvcsw;
		niv += rep[i].nivcsw;
		if (rep[i].bad)
			cfl_mark("KV %s %s_mismatch_p%d=%s", T, name, i, rep[i].first);
	}
	/* Linux counts a switch at sched_yield() as involuntary too: the task stays runnable */
	cfl_check(T, name, rc == 0 && bad == 0 && late == 0 && total == (uint32_t)(NPROC * rounds) && nv + niv >= total,
		  "procs=%d rounds=%u bad=%u timeouts=%u abnormal_exits=%d voluntary=%u involuntary=%u", NPROC, total, bad,
		  late, rc, nv, niv);
}

/* v0..v31 and the CSRs of a process that has not used RVV yet must hold nothing of another process */
static int state_is_clean(const struct vctx_img *g)
{
	size_t i;

	if ((g->vl | g->vstart | g->vcsr) || (g->vtype & ~(1ull << 63)))
		return 0;
	for (i = 0; i < 32ul * vlenb; i++)
		if (g->data[i])
			return 0;
	return 1;
}

static int child_status(pid_t pid)
{
	int st = -1;

	if (pid < 0 || waitpid(pid, &st, 0) != pid)
		return -1;
	return WIFEXITED(st) ? WEXITSTATUS(st) : 256 + WTERMSIG(st);
}

static void test_first_use_fork_exec(const char *self)
{
	struct vctx_img *want = img_new(), *got = img_new();
	char msg[80] = "";
	pid_t pid;
	int r;

	vctx_get(got);
	cfl_check(T, "first_use_clean", state_is_clean(got), "vl=%lu vtype=%lx vstart=%lu vcsr=%lu", got->vl, got->vtype,
		  got->vstart, got->vcsr);

	img_fill(want, 0xF0F0);
	vctx_set(want);
	pid = fork();
	vctx_get(got);			/* parent and child */
	r = img_diff(want, got, msg, sizeof(msg));
	if (pid == 0)
		_exit(r);
	r |= (child_status(pid) != 0) << 1;
	cfl_check(T, "fork_copies_state", r == 0, "parent_bad=%d child_bad=%d %s", r & 1, r >> 1, msg);

	img_fill(want, 0xE0E0);
	pid = fork();
	if (pid == 0) {
		vctx_set(want);
		execl(self, self, "--exec-probe", (char *)NULL);
		_exit(91);
	}
	r = child_status(pid);
	cfl_check(T, "exec_drops_state", r == 0, "probe_status=%d", r);
}

static struct vctx_img *sig_img;
static volatile sig_atomic_t sig_seen;

static void on_alarm(int s)
{
	(void)s;
	vctx_set(sig_img);		/* clobbers v0..v31 and every vector CSR */
	sig_seen++;
}

static void test_signal(int rounds)
{
	struct vctx_img *want = img_new(), *got = img_new();
	struct itimerval it = { .it_value = { .tv_usec = 1500 } };
	struct sigaction sa = { .sa_handler = on_alarm };
	char msg[80] = "";
	int i, bad = 0, late = 0;

	sig_img = img_new();
	sigaction(SIGALRM, &sa, NULL);
	for (i = 0; i < rounds; i++) {
		uint64_t t0 = cfl_now_ns();

		img_fill(sig_img, 0x51C0 + i);
		img_fill(want, 0xA1A0 + i);
		sig_seen = 0;
		setitimer(ITIMER_REAL, &it, NULL);
		vctx_set(want);
		while (!sig_seen) {
			spin(500);
			if (cfl_now_ns() - t0 > DEADLINE_NS) {
				late++;
				break;
			}
		}
		vctx_get(got);
		bad += img_diff(want, got, msg, sizeof(msg));
	}
	cfl_check(T, "signal_frame", bad == 0 && late == 0, "rounds=%d bad=%d timeouts=%d %s", rounds, bad, late, msg);
}

static struct vctx_img *entry_img;

static void on_usr1(int s)
{
	(void)s;
	vctx_get(entry_img);
	vctx_set(sig_img);
	sig_seen++;
}

/*
 * A signal handler is a procedure entry, so it starts with vstart = 0 (RISC-V psABI), whatever the interrupted code had;
 * the interrupted value comes back with the frame.  dirty: the state is newer than the kernel's copy.  clean: the task
 * slept, so the kernel saved the state and loaded it again, and nothing has changed it since.
 */
static void test_signal_entry(void)
{
	struct vctx_img *want = img_new(), *got = img_new();
	struct sigaction sa = { .sa_handler = on_usr1 };
	int clean;

	entry_img = img_new();
	img_fill(sig_img, 0x51D0);
	sigaction(SIGUSR1, &sa, NULL);
	for (clean = 0; clean < 2; clean++) {
		char msg[80] = "";
		int bad;

		img_fill(want, 0xB1B0 + clean);
		want->vtype = 0;	/* e8, m1 */
		want->vl = vlenb;
		want->vstart = 5;
		sig_seen = 0;
		vctx_set(want);
		if (clean)
			usleep(1000);
		raise(SIGUSR1);
		vctx_get(got);
		bad = img_diff(want, got, msg, sizeof(msg));
		cfl_check(T, clean ? "signal_entry_clean" : "signal_entry_dirty", !bad && sig_seen == 1 &&
			  entry_img->vstart == 0, "handler_vstart=%lu interrupted_state_bad=%d %s", entry_img->vstart, bad,
			  msg);
	}
}

/* vector loads and stores that take the first touch of each page themselves */
static void test_demand_paging(void)
{
	const size_t n = 6 * 4096;
	uint8_t *src = mmap(NULL, n, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANONYMOUS, -1, 0);
	uint8_t *dst = mmap(NULL, n, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANONYMOUS, -1, 0);
	uint8_t *zero = mmap(NULL, n, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANONYMOUS, -1, 0);
	struct rusage a, b;
	size_t i, bad = 0;

	if (src == MAP_FAILED || dst == MAP_FAILED || zero == MAP_FAILED) {
		cfl_check(T, "demand_paging", 0, "mmap failed");
		return;
	}
	for (i = 0; i < n / 8; i++)
		((uint64_t *)src)[i] = rvv_mix(i);
	getrusage(RUSAGE_SELF, &a);
	/* start 8 bytes before a multiple of the register group, so groups straddle the page boundaries */
	vctx_copy(dst + 8, src + 8, n - 16);
	getrusage(RUSAGE_SELF, &b);
	for (i = 1; i < n / 8 - 1; i++)
		bad += ((uint64_t *)dst)[i] != rvv_mix(i);
	bad += ((uint64_t *)dst)[0] != 0 || ((uint64_t *)dst)[n / 8 - 1] != 0;
	cfl_check(T, "demand_paging_store", bad == 0 && b.ru_minflt - a.ru_minflt >= 6, "bytes=%zu bad_words=%zu faults=%ld",
		  n, bad, b.ru_minflt - a.ru_minflt);
	vctx_copy(dst + 8, zero + 8, n - 16);
	for (bad = 0, i = 0; i < n / 8; i++)
		bad += ((uint64_t *)dst)[i] != 0;
	cfl_check(T, "demand_paging_load", bad == 0, "bytes=%zu bad_words=%zu", n, bad);
	munmap(src, n);
	munmap(dst, n);
	munmap(zero, n);
}

static long long kc(const char *name)
{
	char path[96];

	snprintf(path, sizeof(path), KCF "%s", name);
	return cfl_kv(path, NULL, -1);
}

int main(int argc, char **argv)
{
	int preempt_rounds = 3, yield_rounds = 12, signal_rounds = 3, i;
	long long save0, restore0;

	setvbuf(stdout, NULL, _IOLBF, 0);
	for (i = 1; i < argc; i++) {
		if (!strcmp(argv[i], "--exec-probe")) {
			struct vctx_img *got = img_new();

			vctx_get(got);	/* the first vector instruction of the new image */
			vlenb = vctx_vlenb();
			_exit(state_is_clean(got) ? 0 : 1);
		} else if (!strcmp(argv[i], "--rounds") && i + 1 < argc) {
			preempt_rounds = atoi(argv[++i]);
		} else if (!strcmp(argv[i], "--yields") && i + 1 < argc) {
			yield_rounds = atoi(argv[++i]);
		} else if (!strcmp(argv[i], "--signals") && i + 1 < argc) {
			signal_rounds = atoi(argv[++i]);
		} else {
			fprintf(stderr, "usage: %s [--rounds N] [--yields N] [--signals N]\n", argv[0]);
			return 2;
		}
	}
	rep = mmap(NULL, 8192, PROT_READ | PROT_WRITE, MAP_SHARED | MAP_ANONYMOUS, -1, 0);
	if (rep == MAP_FAILED)
		return 90;
	go = (volatile uint32_t *)((char *)rep + 4096);
	save0 = kc("vstate_save");
	restore0 = kc("vstate_restore");

	{
		/* before vlenb is read: vctx_get must be the first vector instruction (its trap is the first use) */
		struct vctx_img *g = img_new();

		vctx_get(g);
		vlenb = vctx_vlenb();
		free(g);
	}
	cfl_mark("KV %s vlenb=%u procs=%d preempt_rounds=%d yield_rounds=%d", T, vlenb, NPROC, preempt_rounds, yield_rounds);
	test_first_use_fork_exec(argv[0]);
	group("yield_switch", 1, yield_rounds);
	group("forced_preemption", 0, preempt_rounds);
	test_signal(signal_rounds);
	test_signal_entry();
	test_demand_paging();
	cfl_check(T, "kernel_vsave_vrestore_ran", kc("vstate_save") - save0 >= NPROC * preempt_rounds &&
		  kc("vstate_restore") - restore0 >= NPROC * preempt_rounds, "vstate_save=+%lld vstate_restore=+%lld",
		  kc("vstate_save") - save0, kc("vstate_restore") - restore0);
	return cfl_result(T);
}
