/*
 * LNX-T03 (OS_LINUX_SPEC.md LNX-012..014): timers, traps, VM, syscalls and the scheduler of
 * the guest kernel, from an unprivileged-capable static RV64 user ELF.
 *
 *   cf_lnx_sys            run every check, print @@CF CHECK/RESULT lines for test T03
 *   cf_lnx_sys --child-exec <token>   (internal) the exec target of the fork/exec check
 */
#include <errno.h>
#include <fcntl.h>
#include <sched.h>
#include <setjmp.h>
#include <signal.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <sys/resource.h>
#include <sys/time.h>
#include <sys/utsname.h>
#include <sys/wait.h>
#include <time.h>
#include <unistd.h>

#include "cf_lnx.h"

#define T "T03"

static sigjmp_buf jb;
static volatile sig_atomic_t got_sig, got_code;
static volatile uintptr_t got_addr;
static volatile sig_atomic_t alarms;

static void trap_handler(int sig, siginfo_t *si, void *uc)
{
	(void)uc;
	got_sig = sig;
	got_code = si->si_code;
	got_addr = (uintptr_t)si->si_addr;
	siglongjmp(jb, 1);
}

static void on_alarm(int sig)
{
	(void)sig;
	alarms++;
}

/* run fn under SIGSEGV/SIGBUS/SIGILL/SIGTRAP handlers; returns the signal taken (0 = none) */
static int trapped(void (*fn)(void *), void *arg)
{
	struct sigaction sa;
	int sigs[] = { SIGSEGV, SIGBUS, SIGILL, SIGTRAP };
	unsigned i;

	memset(&sa, 0, sizeof(sa));
	sa.sa_sigaction = trap_handler;
	sa.sa_flags = SA_SIGINFO | SA_NODEFER;
	for (i = 0; i < sizeof(sigs) / sizeof(sigs[0]); i++)
		sigaction(sigs[i], &sa, NULL);
	got_sig = 0;
	got_addr = 0;
	if (!sigsetjmp(jb, 1))
		fn(arg);
	sa.sa_handler = SIG_DFL;
	sa.sa_flags = 0;
	for (i = 0; i < sizeof(sigs) / sizeof(sigs[0]); i++)
		sigaction(sigs[i], &sa, NULL);
	return got_sig;
}

static void do_load(void *p) { (void)*(volatile int *)p; }
static void do_store(void *p) { *(volatile int *)p = 1; }
static void do_illegal(void *p) { (void)p; __asm__ volatile(".word 0x00000000"); }
static void do_ebreak(void *p) { (void)p; __asm__ volatile("ebreak"); }
static void do_sret(void *p) { (void)p; __asm__ volatile("sret"); }	/* S-mode only */
static void do_satp(void *p)
{
	unsigned long v;

	(void)p;
	__asm__ volatile("csrr %0, satp" : "=r"(v));
}

static long status_field(const char *key)
{
	char buf[4096], *p;

	if (cfl_read_file("/proc/self/status", buf, sizeof(buf)) < 0 || !(p = strstr(buf, key)))
		return -1;
	return strtol(p + strlen(key), NULL, 10);
}

static void check_uname(void)
{
	struct utsname u;
	int ok = uname(&u) == 0;

	cfl_check(T, "uname", ok && !strcmp(u.sysname, "Linux") && !strcmp(u.machine, "riscv64") &&
		  strstr(u.release, "cacheflex") != NULL,
		  "sysname=%s release=%s machine=%s version=\"%s\"", u.sysname, u.release, u.machine, u.version);
}

static void check_timers(void)
{
	struct timespec req = { 0, 2000000 }, t0, t1, r0, r1;
	struct sigaction sa;
	struct itimerval it;
	char up[128];
	uint64_t a, b, ns;

	clock_gettime(CLOCK_MONOTONIC, &t0);
	clock_gettime(CLOCK_REALTIME, &r0);
	a = cfl_now_ns();
	nanosleep(&req, NULL);
	b = cfl_now_ns();
	clock_gettime(CLOCK_MONOTONIC, &t1);
	clock_gettime(CLOCK_REALTIME, &r1);
	ns = b - a;
	cfl_check(T, "nanosleep_2ms", ns >= 2000000ull && ns < 2000000000ull, "slept_ns=%llu", (unsigned long long)ns);
	cfl_check(T, "clock_monotonic", t1.tv_sec > t0.tv_sec || (t1.tv_sec == t0.tv_sec && t1.tv_nsec > t0.tv_nsec),
		  "t0=%ld.%09ld t1=%ld.%09ld", (long)t0.tv_sec, t0.tv_nsec, (long)t1.tv_sec, t1.tv_nsec);
	cfl_check(T, "clock_realtime", r1.tv_sec >= r0.tv_sec, "r0=%ld r1=%ld", (long)r0.tv_sec, (long)r1.tv_sec);

	memset(&sa, 0, sizeof(sa));
	sa.sa_handler = on_alarm;
	sigaction(SIGALRM, &sa, NULL);
	memset(&it, 0, sizeof(it));
	it.it_value.tv_usec = 1000;
	it.it_interval.tv_usec = 1000;
	alarms = 0;
	setitimer(ITIMER_REAL, &it, NULL);
	a = cfl_now_ns();
	while (alarms < 3 && cfl_now_ns() - a < 5000000000ull)
		;	/* busy: the timer interrupt must preempt user mode to deliver SIGALRM */
	memset(&it, 0, sizeof(it));
	setitimer(ITIMER_REAL, &it, NULL);
	cfl_check(T, "itimer_sigalrm", alarms >= 3, "alarms=%d after_ns=%llu", (int)alarms,
		  (unsigned long long)(cfl_now_ns() - a));
	cfl_read_file("/proc/uptime", up, sizeof(up));
	cfl_mark("KV %s uptime=\"%s\"", T, up);
}

static void check_traps_vm(void)
{
	long pg = sysconf(_SC_PAGESIZE);
	struct rusage r0, r1;
	unsigned char *m;
	int sig, i;

	sig = trapped(do_load, (void *)0);
	cfl_check(T, "null_load_sigsegv", sig == SIGSEGV && got_addr == 0, "sig=%d code=%d addr=0x%lx", sig,
		  (int)got_code, (unsigned long)got_addr);
	sig = trapped(do_load, (void *)0xffffffff80000000ul);
	cfl_check(T, "kernel_va_load_sigsegv", sig == SIGSEGV, "sig=%d code=%d addr=0x%lx (user/kernel protection)", sig,
		  (int)got_code, (unsigned long)got_addr);
	sig = trapped(do_store, (void *)(uintptr_t)check_traps_vm);
	cfl_check(T, "text_store_sigsegv", sig == SIGSEGV && got_code == SEGV_ACCERR, "sig=%d code=%d", sig, (int)got_code);
	sig = trapped(do_illegal, NULL);
	cfl_check(T, "illegal_insn_sigill", sig == SIGILL, "sig=%d code=%d", sig, (int)got_code);
	sig = trapped(do_ebreak, NULL);
	cfl_check(T, "ebreak_sigtrap", sig == SIGTRAP, "sig=%d code=%d", sig, (int)got_code);
	sig = trapped(do_sret, NULL);
	cfl_check(T, "sret_from_user_sigill", sig == SIGILL, "sig=%d (S-mode instruction denied in U-mode)", sig);
	sig = trapped(do_satp, NULL);
	cfl_check(T, "satp_from_user_sigill", sig == SIGILL, "sig=%d (S-mode CSR denied in U-mode)", sig);

	/* demand paging + protection change on an anonymous mapping */
	getrusage(RUSAGE_SELF, &r0);
	m = mmap(NULL, 64 * pg, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANONYMOUS, -1, 0);
	for (i = 0; m != MAP_FAILED && i < 64; i++)
		m[i * pg] = (unsigned char)i;
	getrusage(RUSAGE_SELF, &r1);
	cfl_check(T, "demand_paging", m != MAP_FAILED && r1.ru_minflt - r0.ru_minflt >= 64 && m[63 * pg] == 63,
		  "minflt_delta=%ld pages=64", r1.ru_minflt - r0.ru_minflt);
	if (m != MAP_FAILED) {
		mprotect(m, 64 * pg, PROT_READ);
		sig = trapped(do_store, m + 5 * pg);
		cfl_check(T, "mprotect_ro_store_sigsegv", sig == SIGSEGV && got_code == SEGV_ACCERR &&
			  got_addr == (uintptr_t)(m + 5 * pg), "sig=%d code=%d addr_ok=%d", sig, (int)got_code,
			  got_addr == (uintptr_t)(m + 5 * pg));
		munmap(m, 64 * pg);
		sig = trapped(do_load, m);
		cfl_check(T, "munmap_load_sigsegv", sig == SIGSEGV && got_code == SEGV_MAPERR, "sig=%d code=%d", sig,
			  (int)got_code);
	}
}

static void check_syscalls(void)
{
	char buf[256];
	int p[2], n = -1;
	void *brk0 = sbrk(0), *brk1;

	if (pipe(p) == 0) {
		n = (int)write(p[1], "cacheflex", 9);
		n = n == 9 ? (int)read(p[0], buf, sizeof(buf)) : -1;
		close(p[0]);
		close(p[1]);
	}
	cfl_check(T, "pipe_rw", n == 9 && !memcmp(buf, "cacheflex", 9), "bytes=%d", n);
	sbrk(1 << 20);
	brk1 = sbrk(0);
	cfl_check(T, "brk", (char *)brk1 - (char *)brk0 >= (1 << 20), "grew=%ld", (long)((char *)brk1 - (char *)brk0));
	n = cfl_read_file("/proc/version", buf, sizeof(buf));
	cfl_check(T, "proc_version", n > 0 && strstr(buf, "Linux version") != NULL, "\"%s\"", n > 0 ? buf : "");
	cfl_check(T, "getpid", getpid() > 1 && getppid() >= 1, "pid=%d ppid=%d uid=%d", getpid(), getppid(), getuid());
}

static void check_fork_exec(const char *self)
{
	static volatile int cow = 1;
	char tok[32];
	pid_t pid;
	int st = -1;

	pid = fork();
	if (pid == 0) {
		_exit(cow == 1 ? 42 : 1);	/* sees the pre-fork value */
	}
	cow = 2;	/* copy-on-write: the child keeps its own page */
	waitpid(pid, &st, 0);
	cfl_check(T, "fork_cow_wait", pid > 0 && WIFEXITED(st) && WEXITSTATUS(st) == 42, "pid=%d status=0x%x", pid, st);

	snprintf(tok, sizeof(tok), "%d", getpid());
	pid = fork();
	if (pid == 0) {
		execl(self, self, "--child-exec", tok, (char *)NULL);
		_exit(127);
	}
	waitpid(pid, &st, 0);
	cfl_check(T, "fork_exec_wait", pid > 0 && WIFEXITED(st) && WEXITSTATUS(st) == 7, "pid=%d status=0x%x", pid, st);

	pid = fork();
	if (pid == 0) {
		pause();
		_exit(0);
	}
	kill(pid, SIGTERM);
	waitpid(pid, &st, 0);
	cfl_check(T, "kill_sigterm", WIFSIGNALED(st) && WTERMSIG(st) == SIGTERM, "status=0x%x", st);

	pid = fork();
	if (pid == 0) {
		do_load(NULL);	/* uncaught: the kernel kills only this process (no oops) */
		_exit(0);
	}
	waitpid(pid, &st, 0);
	cfl_check(T, "child_segv_killed", WIFSIGNALED(st) && WTERMSIG(st) == SIGSEGV, "status=0x%x", st);
}

/* two CPU-bound processes on one hart both progress only if the timer preempts them */
static void check_scheduler(void)
{
	volatile uint64_t *shared;
	long nv0 = status_field("nonvoluntary_ctxt_switches:");
	pid_t kids[2];
	int i, st;

	shared = mmap(NULL, 4096, PROT_READ | PROT_WRITE, MAP_SHARED | MAP_ANONYMOUS, -1, 0);
	if (shared == MAP_FAILED) {
		cfl_check(T, "preemption", 0, "mmap shared failed errno=%d", errno);
		return;
	}
	shared[0] = shared[1] = shared[2] = 0;
	for (i = 0; i < 2; i++) {
		kids[i] = fork();
		if (kids[i] == 0) {
			uint64_t t0 = cfl_now_ns();

			/* 12 ms of spinning, never yielding: 4x the 3 ms CFS slice of two runnable
			 * tasks (6 ms sched_latency on one hart); ~1.2 Mcycles at the RTL's 100 MHz RTC
			 * divider, so the check stays cheap in simulation */
			while (cfl_now_ns() - t0 < 12000000ull)
				shared[i]++;
			shared[2 + i] = (uint64_t)status_field("nonvoluntary_ctxt_switches:");
			_exit(0);
		}
	}
	for (i = 0; i < 2; i++)
		waitpid(kids[i], &st, 0);
	cfl_check(T, "preemption", shared[0] > 0 && shared[1] > 0 && (shared[2] > 0 || shared[3] > 0),
		  "spins=%llu,%llu child_nonvoluntary_switches=%llu,%llu parent_before=%ld",
		  (unsigned long long)shared[0], (unsigned long long)shared[1], (unsigned long long)shared[2],
		  (unsigned long long)shared[3], nv0);
	munmap((void *)shared, 4096);
	cfl_check(T, "sched_yield", sched_yield() == 0, "ok");
}

int main(int argc, char **argv)
{
	if (argc == 3 && !strcmp(argv[1], "--child-exec"))
		return atoi(argv[2]) == getppid() ? 7 : 3;	/* the parent's pid survives exec */
	setvbuf(stdout, NULL, _IOLBF, 0);
	cfl_mark("BEGIN %s pid=%d", T, getpid());
	check_uname();
	check_timers();
	check_traps_vm();
	check_syscalls();
	check_fork_exec(argv[0][0] == '/' ? argv[0] : "/usr/bin/cf_lnx_sys");
	check_scheduler();
	return cfl_result(T);
}
