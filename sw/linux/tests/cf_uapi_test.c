/*
 * /dev/cacheflex UAPI and libcacheflex checks (ABI-LNX-01..04, OS_LINUX_SPEC.md LNX-015..022).
 *
 *   cf_uapi_test [--ko PATH]     run all phases (needs root to load / unload the module)
 *   cf_uapi_test --exec-probe FD HANDLE      (internal) exec target of the exec-release check
 *
 * T16  (driver/UAPI compatibility and ABI mismatch, fail closed), on the running kernel:
 *      no driver -> CF_ERR_NOTSUP; module load; QUERY_CAPS feature report; every other
 *      ioctl -> EOPNOTSUPP without CacheFlex hardware; version words of another major or
 *      a newer minor -> EPROTO on all seven commands; unknown command -> ENOTTY; forked
 *      child on an inherited fd -> EPERM; the error precedence of ABI-LNX-04 with requests
 *      that are wrong in several ways at once; unprivileged user may query but not load or
 *      unload the driver; the SPM management instructions and CSRs executed directly in user
 *      mode -> SIGILL; zero SPM operations in the kernel; module unload.
 * DIAG_SWMODEL (only if the module is loaded with swmodel=1, a kernel-memory SPM model on
 *      hardware without CacheFlex): the policy paths that need a working backend - handle
 *      generations, quota, windows/alignment, user-VA pinning with zero torn writes,
 *      fork/exec/close release.  Diagnostic only, never CacheFlex qualification evidence.
 */
#include <errno.h>
#include <fcntl.h>
#include <signal.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/ioctl.h>
#include <sys/mman.h>
#include <sys/stat.h>
#include <sys/syscall.h>
#include <sys/wait.h>
#include <ucontext.h>
#include <unistd.h>

#include "cacheflex.h"
#include "cf_lnx.h"
#include "cf_umode_probes.h"

#define FEAT "/sys/class/misc/cacheflex/features"
#define CNT "/sys/class/misc/cacheflex/counters"
#define WAYS "/sys/class/misc/cacheflex/ways"
#define KCF "/sys/kernel/cacheflex"

static const char *test = "T16";

/* raw ioctl returning -errno (no libcacheflex in the way) */
static int rawio(int fd, unsigned long cmd, void *arg)
{
	return ioctl(fd, cmd, arg) == 0 ? 0 : -errno;
}

static int load_module(const char *ko, const char *params)
{
	int fd = open(ko, O_RDONLY | O_CLOEXEC), r;

	if (fd < 0)
		return -errno;
	r = (int)syscall(SYS_finit_module, fd, params, 0);
	r = r == 0 ? 0 : -errno;
	close(fd);
	return r;
}

static int unload_module(void)
{
	return syscall(SYS_delete_module, "cacheflex", O_NONBLOCK) == 0 ? 0 : -errno;
}

static void show(const char *path)
{
	char buf[1024];

	if (cfl_read_file(path, buf, sizeof(buf)) >= 0)
		cfl_mark("KV %s %s %s", test, path, buf);
}

/* one request of each command with the given version word */
static void all_cmds(int fd, uint32_t ver, int expect, const char *name)
{
	struct cf_caps c;
	struct cf_ioc_alloc a;
	struct cf_ioc_copy cp;
	struct cf_ioc_handle h;
	struct cf_ioc_status s;
	int r[7], i, ok = 1;

	memset(&c, 0, sizeof(c));
	memset(&a, 0, sizeof(a));
	memset(&cp, 0, sizeof(cp));
	memset(&h, 0, sizeof(h));
	memset(&s, 0, sizeof(s));
	c.abi_version = a.uapi_version = cp.uapi_version = h.uapi_version = s.uapi_version = ver;
	a.bytes = 4096;
	cp.handle = h.handle = 1ull << 32 | 1;
	cp.bytes = 64;
	cp.user_addr = (uint64_t)(uintptr_t)&c & ~63ull;
	r[0] = rawio(fd, CF_IOC_QUERY_CAPS, &c);
	r[1] = rawio(fd, CF_IOC_ALLOC, &a);
	r[2] = rawio(fd, CF_IOC_COPY_IN, &cp);
	r[3] = rawio(fd, CF_IOC_COPY_OUT, &cp);
	r[4] = rawio(fd, CF_IOC_FENCE, &h);
	r[5] = rawio(fd, CF_IOC_RELEASE, &h);
	r[6] = rawio(fd, CF_IOC_STATUS, &s);
	for (i = expect == -EOPNOTSUPP ? 1 : 0; i < 7; i++)
		ok &= r[i] == expect;
	cfl_check(test, name, ok, "version=0x%08x QUERY_CAPS=%d ALLOC=%d COPY_IN=%d COPY_OUT=%d FENCE=%d RELEASE=%d STATUS=%d (expect %d)",
		  ver, r[0], r[1], r[2], r[3], r[4], r[5], r[6], expect);
}

static const struct { unsigned long cmd; const char *name; } cmds[7] = {
	{ CF_IOC_QUERY_CAPS, "QUERY_CAPS" }, { CF_IOC_ALLOC, "ALLOC" }, { CF_IOC_COPY_IN, "COPY_IN" },
	{ CF_IOC_COPY_OUT, "COPY_OUT" }, { CF_IOC_FENCE, "FENCE" }, { CF_IOC_RELEASE, "RELEASE" },
	{ CF_IOC_STATUS, "STATUS" },
};

/* every command on the same argument pointer: 1 if QUERY_CAPS returns caps and the other six return rest */
static int all_on(int fd, void *arg, int caps, int rest, const char *what)
{
	int i, r, ok = 1;

	for (i = 0; i < 7; i++) {
		r = rawio(fd, cmds[i].cmd, arg);
		if (r != (i ? rest : caps)) {
			ok = 0;
			printf("@@CF KV %s %s %s=%d (expect %d)\n", test, what, cmds[i].name, r, i ? rest : caps);
		}
	}
	fflush(stdout);
	return ok;
}

/* ABI-LNX-04 without a backend: each request is wrong in several ways and the first step decides */
static void precedence(int fd)
{
	long pg = sysconf(_SC_PAGESIZE);
	uint8_t *m = mmap(NULL, 2 * pg, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANONYMOUS, -1, 0);
	uint32_t *edge = (uint32_t *)(m + pg - 4);	/* a version word whose struct continues in the hole */
	void *hole = m + pg;
	struct cf_caps *ro;
	int status = 0, r, ok;
	pid_t pid;

	munmap(hole, pg);

	/* 2 before 3: an unreadable version word is EFAULT although there is no hardware either */
	ok = all_on(fd, NULL, -EFAULT, -EFAULT, "null") & all_on(fd, hole, -EFAULT, -EFAULT, "unmapped");
	cfl_check(test, "order_unreadable_version_efault", ok, "all seven on NULL and on an unmapped page -> EFAULT");
	/* 2 before 5: only the version word is readable and it is wrong */
	*edge = 0x00020000u;
	cfl_check(test, "order_bad_version_before_payload", all_on(fd, edge, -EPROTO, -EPROTO, "edge_major2"),
		  "major 2 in the last word before an unmapped page -> EPROTO");
	/* 3 before 5: a good version word, no hardware, unreadable payload; QUERY_CAPS cannot return its 32 bytes */
	*edge = CF_UAPI_VERSION;
	cfl_check(test, "order_no_hw_before_payload", all_on(fd, edge, -EFAULT, -EOPNOTSUPP, "edge_1_0"),
		  "version 1.0 in the last word before an unmapped page -> EOPNOTSUPP, QUERY_CAPS -> EFAULT");
	/* 3: QUERY_CAPS succeeds only if the response reaches the caller */
	ro = (struct cf_caps *)m;
	memset(ro, 0, sizeof(*ro));
	ro->abi_version = CF_UAPI_VERSION;
	mprotect(m, pg, PROT_READ);
	r = rawio(fd, CF_IOC_QUERY_CAPS, ro);
	cfl_check(test, "query_caps_copy_out_efault", r == -EFAULT && ro->max_l2_ways == 0,
		  "request on a read-only page -> %d", r);

	/* 1 before everything: a forked child on the inherited fd, whatever it passes */
	pid = fork();
	if (pid == 0) {
		struct cf_ioc_status good;

		memset(&good, 0, sizeof(good));
		good.uapi_version = CF_UAPI_VERSION;
		ok = all_on(fd, &good, -EPERM, -EPERM, "inherited_good") & all_on(fd, NULL, -EPERM, -EPERM, "inherited_null") &
		     all_on(fd, hole, -EPERM, -EPERM, "inherited_unmapped");
		good.uapi_version = 0x00020000u;
		ok &= all_on(fd, &good, -EPERM, -EPERM, "inherited_major2");
		r = rawio(fd, _IOWR(CF_IOC_TYPE, 8, struct cf_caps), NULL);
		_exit(ok && r == -EPERM ? 0 : 1);
	}
	waitpid(pid, &status, 0);
	cfl_check(test, "order_inherited_fd_first", WIFEXITED(status) && WEXITSTATUS(status) == 0,
		  "inherited fd with a good, NULL, unmapped or major-2 request, and an unknown command -> EPERM (status=0x%x)",
		  status);
	munmap(m, pg);
}

static volatile sig_atomic_t ill_count, ill_code;
static volatile uintptr_t ill_addr;

static void on_sigill(int sig, siginfo_t *si, void *ctx)
{
	(void)sig;
	ill_count++;
	ill_code = si->si_code;
	ill_addr = (uintptr_t)si->si_addr;
	((ucontext_t *)ctx)->uc_mcontext.__gregs[REG_PC] += 4;	/* on to the ret behind the word */
}

/*
 * ABI-LNX-04 step 4: no command of the driver is privileged, so the privilege boundary is the
 * instruction set.  Every word of cf_umode_probes.h must raise SIGILL at itself and leave rd alone.
 * On normal-L2 hardware they trap because they do not exist; that a CacheFlex core denies them to
 * U-mode takes a run of this same test on that core (ABI-03).
 */
static void umode_traps(void)
{
	long pg = sysconf(_SC_PAGESIZE);
	uint32_t *code = mmap(NULL, pg, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANONYMOUS, -1, 0);
	const unsigned long rd = 0x5a5a1234c3c3a5a5ul;
	unsigned i, good, insns = 0, csrs = 0;
	struct sigaction sa, old;
	unsigned long r;

	for (i = 0; i < CF_UMODE_NUM_PROBES; i++) {
		code[2 * i] = cf_umode_probes[i].insn;
		code[2 * i + 1] = 0x00008067u;	/* ret */
	}
	mprotect(code, pg, PROT_READ | PROT_EXEC);
	__builtin___clear_cache((char *)code, (char *)(code + 2 * i));
	memset(&sa, 0, sizeof(sa));
	sa.sa_sigaction = on_sigill;
	sa.sa_flags = SA_SIGINFO;
	sigaction(SIGILL, &sa, &old);
	for (i = 0; i < CF_UMODE_NUM_PROBES; i++) {
		ill_count = 0;
		r = ((unsigned long (*)(unsigned long, unsigned long, unsigned long))(code + 2 * i))(rd, 0, 0);
		good = ill_count == 1 && ill_code == ILL_ILLOPC && ill_addr == (uintptr_t)(code + 2 * i) && r == rd;
		if (!good)
			cfl_mark("KV %s umode %s insn=0x%08x sigill=%d code=%d pc_ok=%d rd=0x%lx", test,
				 cf_umode_probes[i].name, cf_umode_probes[i].insn, (int)ill_count, (int)ill_code,
				 ill_addr == (uintptr_t)(code + 2 * i), r);
		*(i < CF_UMODE_NUM_INSNS ? &insns : &csrs) += good;
	}
	sigaction(SIGILL, &old, NULL);
	munmap(code, pg);
	cfl_check(test, "umode_spm_insns_sigill", insns == CF_UMODE_NUM_INSNS,
		  "spm_config, spm_allocate, spm_deallocate in user mode: %u of %u raise SIGILL, rd unchanged", insns,
		  (unsigned)CF_UMODE_NUM_INSNS);
	cfl_check(test, "umode_spm_csrs_sigill", csrs == CF_UMODE_NUM_PROBES - CF_UMODE_NUM_INSNS,
		  "read and write of CSRs 0x5c0..0x5c4 in user mode: %u of %u raise SIGILL, rd unchanged", csrs,
		  (unsigned)(CF_UMODE_NUM_PROBES - CF_UMODE_NUM_INSNS));
}

static int t16(const char *ko)
{
	char feat[1024];
	struct cf_caps c;
	struct cf_ioc_alloc a;
	cf_caps_t lc;
	cf_spm_handle_t h = 7;
	uint16_t A[4] = { 0x3c00, 0x3c00, 0x3c00, 0x3c00 }, C[4];
	struct stat st;
	int fd, r, status;
	long long hw_vlenb = cfl_kv(KCF "/features", "hw_vlenb", -1);
	pid_t pid;

	/* without the driver the library fails closed */
	r = cf_query_caps(&lc);
	cfl_check(test, "no_driver_notsup", r == CF_ERR_NOTSUP && stat(CF_UAPI_DEVICE, &st) != 0,
		  "cf_query_caps=%d (%s)", r, cf_strerror(r));

	r = load_module(ko, "");
	cfl_check(test, "insmod", r == 0, "finit_module(%s)=%d", ko, r);
	if (r)
		return cfl_result(test);
	cfl_check(test, "dev_node", stat(CF_UAPI_DEVICE, &st) == 0 && S_ISCHR(st.st_mode) && (st.st_mode & 0777) == 0666,
		  "mode=0%o", (unsigned)(st.st_mode & 07777));
	show(FEAT);
	cfl_read_file(FEAT, feat, sizeof(feat));
	cfl_check(test, "backend_none", strstr(feat, "backend=none ") != NULL && strstr(feat, "hw_present=0") != NULL,
		  "fail-closed backend on hardware without CacheFlex");

	fd = open(CF_UAPI_DEVICE, O_RDWR | O_CLOEXEC);
	memset(&c, 0, sizeof(c));
	c.abi_version = CF_UAPI_VERSION;
	r = rawio(fd, CF_IOC_QUERY_CAPS, &c);
	cfl_mark("KV %s caps abi_version=0x%08x spm_isa_version=0x%x hardware_profile_id=0x%04x vlen_bits=%u max_l2_ways=%u active_spm_ways=%u spm_slot_bytes=%u flags=0x%x",
		 test, c.abi_version, c.spm_isa_version, c.hardware_profile_id, c.vlen_bits, c.max_l2_ways,
		 c.active_spm_ways, c.spm_slot_bytes, c.flags);
	cfl_check(test, "query_caps", r == 0 && c.abi_version == CF_UAPI_VERSION && c.flags == CF_CAP_LINUX_UAPI &&
		  c.spm_isa_version == 0 && c.max_l2_ways == 8 && c.active_spm_ways == 0 && c.spm_slot_bytes == 0 &&
		  (long long)c.vlen_bits == hw_vlenb * 8 && (c.hardware_profile_id >> 8) == 1,
		  "rc=%d: no CF_CAP_SPM / CF_CAP_RVV, BL profile, vlen_bits = 8 x kernel hw_vlenb (%lld)", r, hw_vlenb);
	r = cf_query_caps(&lc);
	cfl_check(test, "lib_query_caps", r == CF_OK && !memcmp(&lc, &c, sizeof(c)), "cf_query_caps=%d", r);

	all_cmds(fd, CF_UAPI_VERSION, -EOPNOTSUPP, "fail_closed_eopnotsupp");
	all_cmds(fd, 0x00020000u, -EPROTO, "eproto_major2");
	all_cmds(fd, 0x00010001u, -EPROTO, "eproto_minor_newer");
	all_cmds(fd, 0x00000000u, -EPROTO, "eproto_zero");
	r = rawio(fd, _IOWR(CF_IOC_TYPE, 8, struct cf_caps), &c);
	cfl_check(test, "unknown_cmd_enotty", r == -ENOTTY, "nr 8 -> %d", r);
	r = rawio(fd, _IOWR(CF_IOC_TYPE, 1, struct cf_ioc_alloc), &a);
	cfl_check(test, "wrong_size_enotty", r == -ENOTTY, "QUERY_CAPS with a 64 B size -> %d", r);
	r = rawio(fd, CF_IOC_QUERY_CAPS, NULL);
	cfl_check(test, "null_arg_efault", r == -EFAULT, "QUERY_CAPS(NULL) -> %d", r);
	precedence(fd);

	r = cf_spm_alloc(4096, 0, &h);
	cfl_check(test, "lib_alloc_notsup", r == CF_ERR_NOTSUP && h == CF_SPM_HANDLE_INVALID, "cf_spm_alloc=%d handle=%llu",
		  r, (unsigned long long)h);
	r = cf_spm_copy_in(1, 0, A, 64);
	cfl_check(test, "lib_copy_notsup", r == CF_ERR_NOTSUP, "cf_spm_copy_in=%d", r);
	r = cf_spm_load_vector(1, 0, C, 16);
	cfl_check(test, "lib_vector_notsup", r == CF_ERR_NOTSUP, "cf_spm_load_vector=%d", r);
	r = cf_gemm_fp16(A, A, C, 2, 2, 1, 1, 2, 2, 2u, NULL, 0);
	cfl_check(test, "lib_gemm_rvv_cf_notsup", r == CF_ERR_NOTSUP, "cf_gemm_fp16(RVV_CF)=%d", r);
	r = cf_gemm_fp16(A, A, C, 2, 2, 1, 1, 2, 2, 0u, NULL, 0);
	cfl_check(test, "lib_gemm_scalar", r == CF_OK && C[0] == 0x3c00 && C[3] == 0x3c00, "cf_gemm_fp16(scalar)=%d C=%04x",
		  r, C[0]);
	r = fcntl(cf_dev_fd(), F_GETFD);
	cfl_check(test, "lib_fd_cloexec", r >= 0 && (r & FD_CLOEXEC), "F_GETFD=0x%x", r);

	pid = fork();
	if (pid == 0) {
		struct cf_caps cc;
		int e1, e2;

		memset(&cc, 0, sizeof(cc));
		cc.abi_version = CF_UAPI_VERSION;
		e1 = rawio(fd, CF_IOC_QUERY_CAPS, &cc);	/* inherited description */
		e2 = cf_query_caps(&lc);			/* the library opens its own */
		_exit(e1 == -EPERM && e2 == CF_OK ? 0 : 1);
	}
	waitpid(pid, &status, 0);
	cfl_check(test, "fork_inherited_fd_eperm", WIFEXITED(status) && WEXITSTATUS(status) == 0,
		  "child: inherited fd -> EPERM, own description -> OK (status=0x%x)", status);

	pid = fork();
	if (pid == 0) {
		struct cf_caps cc;
		struct cf_ioc_status any;	/* the largest request: a version word, the rest zero */
		int ufd, e1, e2, e3, e4;

		if (setgid(1000) || setuid(1000))
			_exit(2);
		ufd = open(CF_UAPI_DEVICE, O_RDWR | O_CLOEXEC);
		memset(&cc, 0, sizeof(cc));
		cc.abi_version = CF_UAPI_VERSION;
		e1 = rawio(ufd, CF_IOC_QUERY_CAPS, &cc);
		memset(&any, 0, sizeof(any));
		any.uapi_version = CF_UAPI_VERSION;
		e2 = all_on(ufd, &any, 0, -EOPNOTSUPP, "unprivileged");
		e3 = load_module(ko, "");
		e4 = unload_module();
		printf("@@CF KV %s unprivileged uid=%d open=%d query=%d no_hw_all_commands=%d finit_module=%d delete_module=%d\n", test,
		       getuid(), ufd >= 0, e1, e2, e3, e4);
		fflush(stdout);
		_exit(ufd >= 0 && e1 == 0 && e2 && e3 == -EPERM && e4 == -EPERM ? 0 : 1);
	}
	waitpid(pid, &status, 0);
	cfl_check(test, "unprivileged_user", WIFEXITED(status) && WEXITSTATUS(status) == 0,
		  "uid 1000 may query, gets EOPNOTSUPP for the other six, EPERM for module load/unload (status=0x%x)", status);
	umode_traps();

	show(CNT);
	cfl_check(test, "counters", cfl_kv(CNT, "eproto", 0) >= 28 && cfl_kv(CNT, "enotsup", 0) >= 18 &&
		  cfl_kv(CNT, "eperm", 0) >= 30 && cfl_kv(CNT, "efault", 0) >= 17 && cfl_kv(CNT, "alloc", -1) == 0,
		  "eproto=%lld enotsup=%lld eperm=%lld efault=%lld alloc=%lld", cfl_kv(CNT, "eproto", 0),
		  cfl_kv(CNT, "enotsup", 0), cfl_kv(CNT, "eperm", 0), cfl_kv(CNT, "efault", 0), cfl_kv(CNT, "alloc", -1));
	cfl_check(test, "zero_spm_ops", cfl_kv(KCF "/spm_ops", NULL, -1) == 0 && cfl_kv(KCF "/ctx_save", NULL, -1) == 0,
		  "kernel spm_ops=%lld ctx_save=%lld", cfl_kv(KCF "/spm_ops", NULL, -1), cfl_kv(KCF "/ctx_save", NULL, -1));

	r = unload_module();
	cfl_check(test, "rmmod_busy", r == -EWOULDBLOCK || r == -EBUSY, "delete_module with open fds -> %d", r);
	close(fd);
	cf_dev_close();
	r = unload_module();
	cfl_check(test, "rmmod", r == 0 && stat(CF_UAPI_DEVICE, &st) != 0, "delete_module=%d", r);
	return cfl_result(test);
}

/* ------------------------------------------------------------ DIAG_SWMODEL */
static int copy(int fd, unsigned long cmd, uint64_t h, uint64_t off, void *p, uint64_t n)
{
	struct cf_ioc_copy c;

	memset(&c, 0, sizeof(c));
	c.uapi_version = CF_UAPI_VERSION;
	c.handle = h;
	c.spm_off = off;
	c.user_addr = (uint64_t)(uintptr_t)p;
	c.bytes = n;
	return rawio(fd, cmd, &c);
}

static int alloc(int fd, uint64_t bytes, struct cf_ioc_alloc *a)
{
	memset(a, 0, sizeof(*a));
	a->uapi_version = CF_UAPI_VERSION;
	a->bytes = bytes;
	return rawio(fd, CF_IOC_ALLOC, a);
}

static int release(int fd, uint64_t h, uint32_t flags)
{
	struct cf_ioc_handle r;

	memset(&r, 0, sizeof(r));
	r.uapi_version = CF_UAPI_VERSION;
	r.flags = flags;
	r.handle = h;
	return rawio(fd, CF_IOC_RELEASE, &r);
}

static int status_of(int fd, uint64_t h, struct cf_ioc_status *s)
{
	memset(s, 0, sizeof(*s));
	s->uapi_version = CF_UAPI_VERSION;
	s->handle = h;
	return rawio(fd, CF_IOC_STATUS, s);
}

static int diag_swmodel(const char *ko, const char *self)
{
	static uint8_t src[8192] __attribute__((aligned(4096))), dst[8192] __attribute__((aligned(4096)));
	long pg = sysconf(_SC_PAGESIZE);
	struct cf_ioc_alloc a, b, q;
	struct cf_ioc_status s;
	struct cf_caps c;
	uint8_t *two;
	int fd, fd2, r, r2, i, status, ok;
	long long v0;
	pid_t pid;

	test = "DIAG_SWMODEL";
	r = load_module(ko, "swmodel=1 quota_ways=4");
	cfl_check(test, "insmod_swmodel", r == 0, "finit_module(swmodel=1 quota_ways=4)=%d", r);
	if (r)
		return cfl_result(test);
	show(FEAT);
	fd = open(CF_UAPI_DEVICE, O_RDWR | O_CLOEXEC);
	memset(&c, 0, sizeof(c));
	c.abi_version = CF_UAPI_VERSION;
	r = rawio(fd, CF_IOC_QUERY_CAPS, &c);
	cfl_check(test, "caps_never_claim_spm", r == 0 && !(c.flags & CF_CAP_SPM), "flags=0x%x", c.flags);

	/* allocation, round trip, window */
	for (i = 0; i < 8192; i++)
		src[i] = (uint8_t)(i * 7 + 3);
	r = alloc(fd, 8192, &a);
	cfl_check(test, "alloc", r == 0 && a.handle && a.spm_base == 65536 && a.spm_bound == 65536 + 8192,
		  "rc=%d handle=0x%llx window=[0x%llx,0x%llx)", r, (unsigned long long)a.handle,
		  (unsigned long long)a.spm_base, (unsigned long long)a.spm_bound);
	r = copy(fd, CF_IOC_COPY_IN, a.handle, 0, src, 8192);
	r2 = copy(fd, CF_IOC_COPY_OUT, a.handle, 0, dst, 8192);
	cfl_check(test, "copy_round_trip", r == 0 && r2 == 0 && !memcmp(src, dst, 8192), "in=%d out=%d", r, r2);
	r = copy(fd, CF_IOC_COPY_IN, a.handle, 32, src, 64);
	cfl_check(test, "spm_off_align_einval", r == -EINVAL, "spm_off=32 -> %d", r);
	r = copy(fd, CF_IOC_COPY_IN, a.handle, 0, src + 8, 64);
	cfl_check(test, "user_align_einval", r == -EINVAL, "user_addr%%64=8 -> %d", r);
	r = copy(fd, CF_IOC_COPY_IN, a.handle, 0, src, 100);
	cfl_check(test, "size_einval", r == -EINVAL, "bytes=100 -> %d", r);
	r = copy(fd, CF_IOC_COPY_IN, a.handle, 8128, src, 128);
	cfl_check(test, "window_einval", r == -EINVAL, "[8128, 8256) past an 8192 B window -> %d", r);
	r = copy(fd, CF_IOC_COPY_IN, a.handle, 0xffffffffffffffc0ull, src, 128);
	cfl_check(test, "offset_overflow_einval", r == -EINVAL, "-> %d", r);
	memset(&q, 0, sizeof(q));
	q.uapi_version = CF_UAPI_VERSION;
	q.bytes = 64;
	q.flags = 1;
	r = rawio(fd, CF_IOC_ALLOC, &q);
	cfl_check(test, "alloc_flags_einval", r == -EINVAL, "flags=1 -> %d", r);
	q.flags = 0;
	q.reserved[1] = 5;
	r = rawio(fd, CF_IOC_ALLOC, &q);
	cfl_check(test, "reserved_einval", r == -EINVAL, "reserved[1]=5 -> %d", r);

	/* ABI-LNX-04 with a backend: the payload is copied last, after the version check */
	two = mmap(NULL, 2 * pg, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANONYMOUS, -1, 0);
	munmap(two + pg, pg);
	*(uint32_t *)(two + pg - 4) = CF_UAPI_VERSION;
	ok = all_on(fd, two + pg - 4, -EFAULT, -EFAULT, "edge_1_0");
	*(uint32_t *)(two + pg - 4) = 0x00020000u;
	ok &= all_on(fd, two + pg - 4, -EPROTO, -EPROTO, "edge_major2");
	cfl_check(test, "order_payload_last", ok, "unreadable payload -> EFAULT with version 1.0, EPROTO with major 2");
	munmap(two, pg);

	/* step 4 of ABI-LNX-04 rejects nobody: the seven commands need no capability beyond owning the fd */
	pid = fork();
	if (pid == 0) {
		int ufd, e1, e2;

		if (setgid(1000) || setuid(1000))
			_exit(2);
		ufd = open(CF_UAPI_DEVICE, O_RDWR | O_CLOEXEC);
		e1 = alloc(ufd, 64, &b);
		e2 = release(ufd, b.handle, 0);
		_exit(e1 == 0 && e2 == 0 ? 0 : 1);
	}
	waitpid(pid, &status, 0);
	cfl_check(test, "unprivileged_owner_alloc_release", WIFEXITED(status) && WEXITSTATUS(status) == 0,
		  "uid 1000 on its own fd (status=0x%x)", status);

	/* user VA pinning: a bad page anywhere in the range fails before any byte moves */
	two = mmap(NULL, 2 * pg, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANONYMOUS, -1, 0);
	memset(two, 0xA5, 2 * pg);
	mprotect(two + pg, pg, PROT_READ);
	r = copy(fd, CF_IOC_COPY_OUT, a.handle, 0, two + pg - 2048, 4096);
	for (ok = 1, i = 0; i < 2048; i++)
		ok &= two[pg - 2048 + i] == 0xA5;
	cfl_check(test, "copy_out_ro_page_efault_no_torn_write", r == -EFAULT && ok,
		  "rc=%d first-page bytes untouched=%d", r, ok);
	munmap(two + pg, pg);
	r = copy(fd, CF_IOC_COPY_IN, a.handle, 0, two + pg - 2048, 4096);
	r2 = copy(fd, CF_IOC_COPY_OUT, a.handle, 0, dst, 8192);
	cfl_check(test, "copy_in_unmapped_efault_spm_unchanged", r == -EFAULT && r2 == 0 && !memcmp(src, dst, 8192),
		  "rc=%d spm intact=%d", r, !memcmp(src, dst, 8192));
	munmap(two, pg);
	r = copy(fd, CF_IOC_COPY_IN, a.handle, 0, (void *)0xffffffff80000000ul, 64);
	cfl_check(test, "kernel_va_efault", r == -EFAULT, "-> %d", r);

	/* handle generations */
	fd2 = open(CF_UAPI_DEVICE, O_RDWR | O_CLOEXEC);
	r = status_of(fd2, a.handle, &s);
	cfl_check(test, "other_description_ebadf", r == -EBADF, "-> %d", r);
	r = status_of(fd, a.handle ^ (1ull << 40), &s);
	cfl_check(test, "wrong_generation_ebadf", r == -EBADF, "-> %d", r);
	r = status_of(fd, a.handle, &s);
	cfl_check(test, "status", r == 0 && s.active_ways == 0x2 && s.alloc_count == 1 && s.bridge_count == 384,
		  "rc=%d active_ways=0x%llx bridge_count=%llu", r, (unsigned long long)s.active_ways,
		  (unsigned long long)s.bridge_count);
	r = release(fd, a.handle, 2);
	cfl_check(test, "release_flags_einval", r == -EINVAL, "flags=2 -> %d", r);
	r = release(fd, a.handle, CF_IOC_RELEASE_PRESERVE);
	r2 = copy(fd, CF_IOC_COPY_OUT, a.handle, 0, dst, 64);
	cfl_check(test, "stale_handle_ebadf", r == 0 && r2 == -EBADF, "release(preserve)=%d then copy=%d", r, r2);
	r = alloc(fd, 64, &b);
	r2 = copy(fd, CF_IOC_COPY_OUT, b.handle, 0, dst, 64);
	for (ok = 1, i = 0; i < 64; i++)
		ok &= dst[i] == 0;
	cfl_check(test, "reuse_wiped_new_generation", r == 0 && r2 == 0 && ok && b.handle != a.handle &&
		  (b.handle & 0xffffffffu) == (a.handle & 0xffffffffu),
		  "same slot, new generation, zero data (no stale leak) old=0x%llx new=0x%llx", (unsigned long long)a.handle,
		  (unsigned long long)b.handle);
	release(fd, b.handle, 0);

	/* quota and capacity: 4 ways per process, 7 convertible ways in total */
	r = alloc(fd, 5 * 65536ull, &a);
	cfl_check(test, "quota_enospc", r == -ENOSPC, "5 ways -> %d", r);
	r = alloc(fd, 4 * 65536ull, &a);
	r2 = alloc(fd, 64, &b);
	cfl_check(test, "quota_full_enospc", r == 0 && r2 == -ENOSPC, "4 ways=%d then 1 more=%d", r, r2);
	pid = fork();
	if (pid == 0) {
		struct cf_ioc_alloc ca, cb;
		struct cf_ioc_status cs;
		int cfd = open(CF_UAPI_DEVICE, O_RDWR | O_CLOEXEC);
		int e1 = alloc(cfd, 3 * 65536ull, &ca), e2 = alloc(cfd, 64, &cb), e3 = status_of(fd, a.handle, &cs);
		int e4 = release(fd, a.handle, 0);

		printf("@@CF KV %s child alloc3=%d alloc_more=%d inherited_status=%d inherited_release=%d\n", test, e1, e2,
		       e3, e4);
		fflush(stdout);
		_exit(e1 == 0 && e2 == -ENOSPC && e3 == -EPERM && e4 == -EPERM ? 0 : 1);	/* exit releases */
	}
	waitpid(pid, &status, 0);
	cfl_check(test, "two_processes_no_overcommit_fork_eperm", WIFEXITED(status) && WEXITSTATUS(status) == 0,
		  "second process gets the other 3 ways, then ENOSPC; inherited fd -> EPERM (status=0x%x)", status);
	show(WAYS);
	v0 = cfl_kv(CNT, "close_release", -1);
	close(fd);	/* final close discards the 4-way handle */
	cfl_check(test, "close_release", cfl_kv(CNT, "close_release", -1) == v0 + 1 &&
		  cfl_kv(WAYS, "used_way_mask", -1) == 0, "close_release %lld -> %lld used_way_mask=%lld", v0,
		  cfl_kv(CNT, "close_release", -1), cfl_kv(WAYS, "used_way_mask", -1));

	/* exec: a descriptor that survives exec has lost its handles */
	v0 = cfl_kv(CNT, "exec_release", -1);
	pid = fork();
	if (pid == 0) {
		int efd = open(CF_UAPI_DEVICE, O_RDWR);	/* deliberately without O_CLOEXEC */
		char fds[16], hs[32];

		alloc(efd, 4096, &a);
		snprintf(fds, sizeof(fds), "%d", efd);
		snprintf(hs, sizeof(hs), "%llu", (unsigned long long)a.handle);
		execl(self, self, "--exec-probe", fds, hs, (char *)NULL);
		_exit(127);
	}
	waitpid(pid, &status, 0);
	cfl_check(test, "exec_release", WIFEXITED(status) && WEXITSTATUS(status) == 0 &&
		  cfl_kv(CNT, "exec_release", -1) == v0 + 1,
		  "after exec the old handle is EBADF and the description holds none (status=0x%x exec_release %lld -> %lld)",
		  status, v0, cfl_kv(CNT, "exec_release", -1));
	show(CNT);
	cfl_check(test, "spill_counted", cfl_kv(CNT, "release_preserve", 0) == 1 && cfl_kv(CNT, "spills", 0) == 1,
		  "release_preserve=%lld spills=%lld", cfl_kv(CNT, "release_preserve", 0), cfl_kv(CNT, "spills", 0));
	cfl_check(test, "kernel_zero_spm_ops", cfl_kv(KCF "/spm_ops", NULL, -1) == 0,
		  "software model: the kernel executed spm_ops=%lld", cfl_kv(KCF "/spm_ops", NULL, -1));
	close(fd2);
	r = unload_module();
	cfl_check(test, "rmmod", r == 0, "delete_module=%d", r);
	return cfl_result(test);
}

static int exec_probe(int fd, uint64_t h)
{
	struct cf_ioc_status s;
	int r1 = status_of(fd, h, &s), r2 = status_of(fd, 0, &s);

	printf("@@CF KV DIAG_SWMODEL exec_probe old_handle_status=%d alloc_count=%llu\n", r1,
	       (unsigned long long)(r2 == 0 ? s.alloc_count : 99));
	fflush(stdout);
	return r1 == -EBADF && r2 == 0 && s.alloc_count == 0 ? 0 : 1;
}

int main(int argc, char **argv)
{
	const char *ko = "/lib/modules/cacheflex.ko";
	int rc;

	setvbuf(stdout, NULL, _IOLBF, 0);
	if (argc == 4 && !strcmp(argv[1], "--exec-probe"))
		return exec_probe(atoi(argv[2]), strtoull(argv[3], NULL, 0));
	if (argc == 3 && !strcmp(argv[1], "--ko"))
		ko = argv[2];
	cfl_mark("BEGIN T16 pid=%d uid=%d", getpid(), getuid());
	rc = t16(ko);
	cfl_mark("BEGIN DIAG_SWMODEL");
	rc |= diag_swmodel(ko, argv[0][0] == '/' ? argv[0] : "/usr/bin/cf_uapi_test");
	return rc;
}
