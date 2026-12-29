/*
 * U50-LNX-03/cf - /dev/cacheflex on a kernel with CacheFlex hardware present (OS_LINUX_SPEC.md LNX-015..022, LNX-T07b;
 * ISA_ABI_SPEC.md section 5): capabilities, windows, bridges, error codes, quota, ownership, user-mode privilege,
 * precise SPM faults and release.  The fail-closed half (no hardware, boot mode off) is sw/linux/tests/cf_uapi_test.c.
 */
#include <errno.h>
#include <fcntl.h>
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/ioctl.h>
#include <sys/mman.h>
#include <sys/wait.h>
#include <ucontext.h>
#include <unistd.h>

#include "cacheflex.h"
#include "cf_lnx.h"
#include "cf_umode_probes.h"
#include "rvv_guest.h"

#define T "U50-LNX-03/cf"

static unsigned vlenb;
static struct spm_win win;

static int copy(int in, uint64_t h, uint64_t off, void *va, uint64_t bytes)
{
	struct cf_ioc_copy c;

	memset(&c, 0, sizeof(c));
	c.uapi_version = CF_UAPI_VERSION;
	c.handle = h;
	c.spm_off = off;
	c.user_addr = (uint64_t)va;
	c.bytes = bytes;
	return cf_ioctl_raw(in ? CF_IOC_COPY_IN : CF_IOC_COPY_OUT, &c);
}

static size_t popcount(unsigned v)
{
	size_t n = 0;

	for (; v; v &= v - 1)
		n++;
	return n;
}

/* slots of [off, off + n * 64) of the window that are not zero */
static unsigned nonzero(uint64_t base, unsigned n, unsigned step)
{
	uint64_t b[8] __attribute__((aligned(64)));
	unsigned i, k, bad = 0;

	for (i = 0; i < n; i++) {
		memset(b, 0xA5, sizeof(b));
		spmu_wb(base + (uint64_t)i * step * SPM_SLOT, b);
		spmu_fence();
		for (k = 0; k < 8 && !b[k]; k++)
			;
		bad += k != 8;
	}
	return bad;
}

static void test_caps(void)
{
	cf_caps_t c;
	int r = cf_query_caps(&c);
	unsigned lg = 0;

	while ((8u * vlenb) >> (lg + 1))
		lg++;
	cfl_check(T, "query_caps", r == 0 && (c.flags & (CF_CAP_RVV | CF_CAP_SPM | CF_CAP_LINUX_UAPI)) ==
		  (CF_CAP_RVV | CF_CAP_SPM | CF_CAP_LINUX_UAPI) && c.vlen_bits == 8 * vlenb && c.spm_slot_bytes == SPM_SLOT &&
		  c.max_l2_ways == 8 && c.active_spm_ways == 0 && c.hardware_profile_id == (2u << 8 | lg),
		  "rc=%d flags=0x%x vlen=%u profile=0x%x spm_isa=0x%x ways=%u/%u slot=%u", r, c.flags, c.vlen_bits,
		  c.hardware_profile_id, c.spm_isa_version, c.active_spm_ways, c.max_l2_ways, c.spm_slot_bytes);
}

static void test_window(void)
{
	unsigned live = 0, nz;
	int r = spm_win_alloc(2 * SPM_WAY, &win), used = spm_ways_used(&live);
	int ok = r == 0 && win.bound - win.base == 2 * SPM_WAY && win.base >= SPM_WAY && win.base % SPM_WAY == 0 &&
		used == (int)(3u << (win.base / SPM_WAY)) && live == 1;

	cfl_check(T, "alloc_window", ok, "rc=%d window=[0x%lx,0x%lx) used_ways=0x%x handles=%u", r, win.base, win.bound, used,
		  live);
	nz = r ? 0 : nonzero(win.base, 32, 63);
	cfl_check(T, "alloc_reads_zero", !r && nz == 0, "slots=32 nonzero=%u", nz);
}

static void test_bridges(uint8_t *buf)
{
	const size_t n = 8192, at = 4096;
	long long b0 = spm_counter("bridges"), o0 = kcf_counter("spm_ops"), b1, o1;
	uint64_t *in = (uint64_t *)buf, *out = (uint64_t *)(buf + n), v[VCTX_MAX_VLENB / 8] __attribute__((aligned(64)));
	uint64_t s[8] __attribute__((aligned(64))), w[8] __attribute__((aligned(64)));
	size_t i, k, bad = 0;
	int r1, r2;

	for (i = 0; i < n / 64; i++)
		spm_pattern(in + 8 * i, 0x101, i);
	r1 = copy(1, win.h, at, in, n);
	r2 = copy(0, win.h, at, out, n);
	b1 = spm_counter("bridges");
	o1 = kcf_counter("spm_ops");
	/* each COPY first binds the window to the calling thread, which the driver counts as one more SPM operation */
	cfl_check(T, "copy_in_out", !r1 && !r2 && !memcmp(in, out, n) && b1 - b0 == 2 * (long long)n / 64 &&
		  o1 - o0 == b1 - b0 + 2, "bytes=%zu rc=%d/%d equal=%d bridges=+%lld spm_ops=+%lld", n, r1, r2,
		  !memcmp(in, out, n), b1 - b0, o1 - o0);

	/* the user instructions and the driver see the same SPM */
	for (i = 0; i < 16; i++) {
		uint64_t off = at + i * 7 * SPM_SLOT;

		off -= off % vlenb;
		spmu_ld(v, win.base + off);
		bad += memcmp(v, buf + (off - at), vlenb) != 0;
		spm_pattern(s, 0x202, i);
		spmu_cp(s, win.base + at + i * SPM_SLOT);
	}
	for (i = 0; i < 8; i++) {
		for (k = 0; k < vlenb / 8; k++)
			v[k] = rvv_mix(i * 100 + k);
		spmu_st(win.base + at + 2048 + i * vlenb, v);
	}
	spmu_fence();
	r1 = copy(0, win.h, at, out, 4096);
	for (i = 0; i < 16; i++) {
		spm_pattern(s, 0x202, i);
		bad += memcmp(s, out + 8 * i, 64) != 0;
		spmu_wb(win.base + at + i * SPM_SLOT, w);
		spmu_fence();
		bad += memcmp(s, w, 64) != 0;
	}
	for (i = 0; i < 8 * vlenb / 8; i++)
		bad += out[256 + i] != rvv_mix(i / (vlenb / 8) * 100 + i % (vlenb / 8));
	cfl_check(T, "user_ops_and_driver_agree", !r1 && !bad,
		  "spm_ld/spm_st/spm_cp/spm_wb against COPY_IN/COPY_OUT: bad=%zu", bad);
}

static void test_status(void)
{
	struct cf_ioc_status s;
	struct cf_ioc_handle f;
	int r, r2;

	memset(&s, 0, sizeof(s));
	memset(&f, 0, sizeof(f));
	s.uapi_version = f.uapi_version = CF_UAPI_VERSION;
	s.handle = f.handle = win.h;
	r2 = cf_ioctl_raw(CF_IOC_FENCE, &f);
	r = cf_ioctl_raw(CF_IOC_STATUS, &s);
	cfl_check(T, "fence_status", !r && !r2 && s.active_ways == 3u << (win.base / SPM_WAY) && s.pending_bridges == 0 &&
		  s.alloc_count == 1 && s.bridge_count >= 256 && (s.spm_status & 0xffff) == vlenb,
		  "rc=%d/%d active_ways=0x%llx pending=%llu bridge_count=%llu spm_status=0x%llx", r2, r,
		  (unsigned long long)s.active_ways, (unsigned long long)s.pending_bridges,
		  (unsigned long long)s.bridge_count, (unsigned long long)s.spm_status);
}

static void test_errors(uint8_t *buf)
{
	long long b0 = spm_counter("bridges");
	struct cf_ioc_copy c;
	struct cf_ioc_alloc a;
	uint8_t *hole = mmap(NULL, 8192, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANONYMOUS, -1, 0);
	int r[10], n = 0, i, ok = 1;
	static const int want[10] = { -EINVAL, -EINVAL, -EINVAL, -EINVAL, -EFAULT,
				      -EFAULT, -EBADF, -EPROTO, -EINVAL, -EINVAL };

	munmap(hole + 4096, 4096);
	r[n++] = copy(1, win.h, 32, buf, 64);				/* SPM offset not slot aligned */
	r[n++] = copy(1, win.h, 0, buf + 8, 64);			/* user address not slot aligned */
	r[n++] = copy(1, win.h, 0, buf, 100);				/* size not a multiple of a slot */
	r[n++] = copy(1, win.h, 2 * SPM_WAY - 64, buf, 128);		/* past the window */
	r[n++] = copy(1, win.h, 0, hole, 8192);				/* second page unmapped: nothing moves */
	r[n++] = copy(0, win.h, 0, hole, 8192);
	r[n++] = copy(1, win.h + (1ull << 32), 0, buf, 64);		/* another generation */
	memset(&c, 0, sizeof(c));
	c.uapi_version = CF_UAPI_VERSION + (1u << 16);			/* version is checked before the rest */
	c.flags = 0xff;
	r[n++] = cf_ioctl_raw(CF_IOC_COPY_IN, &c);
	c.uapi_version = CF_UAPI_VERSION;
	r[n++] = cf_ioctl_raw(CF_IOC_COPY_IN, &c);			/* flags before the handle */
	memset(&a, 0, sizeof(a));
	a.uapi_version = CF_UAPI_VERSION;
	r[n++] = cf_ioctl_raw(CF_IOC_ALLOC, &a);			/* empty window */
	munmap(hole, 4096);
	for (i = 0; i < n; i++)
		ok &= r[i] == want[i];
	cfl_check(T, "error_codes", ok && spm_counter("bridges") == b0,
		  "align=%d,%d,%d range=%d fault=%d,%d gen=%d version=%d flags=%d empty=%d bridges=+%lld", r[0], r[1], r[2],
		  r[3], r[4], r[5], r[6], r[7], r[8], r[9], spm_counter("bridges") - b0);
}

static void test_quota(void)
{
	struct spm_win a, b;
	int r1 = spm_win_alloc((SPM_QUOTA_WAYS - 1) * SPM_WAY, &a), r2, r3, u1, u2;

	u1 = spm_ways_used(NULL);
	r2 = spm_win_alloc((SPM_QUOTA_WAYS - 2) * SPM_WAY, &b);	/* exactly the rest of the quota */
	u2 = spm_ways_used(NULL);
	r3 = r2 ? r2 : spm_win_release(&b, 0);
	cfl_check(T, "quota", r1 == -ENOSPC && popcount(u1) == 2 && !r2 && popcount(u2) == SPM_QUOTA_WAYS && !r3 &&
		  popcount(spm_ways_used(NULL)) == 2, "over=%d ways=0x%x fill=%d ways=0x%x release=%d ways=0x%x", r1, u1, r2, u2,
		  r3, spm_ways_used(NULL));
}

/* another process: the inherited descriptor and a foreign handle are refused, and it has no SPM window */
static void test_other_process(uint8_t *buf)
{
	int fd = cf_dev_fd(), st = 0;
	pid_t pid = fork();

	if (!pid) {
		struct cf_ioc_status s;
		struct spm_sig sig;
		int ok;

		memset(&s, 0, sizeof(s));
		s.uapi_version = CF_UAPI_VERSION;
		ok = ioctl(fd, CF_IOC_STATUS, &s) < 0 && errno == EPERM;
		ok |= (copy(0, win.h, 0, buf, 64) == -EBADF) << 1;		/* on a descriptor of its own */
		spm_try(SPM_OP_LD, win.base, buf, &sig);
		ok |= spm_sig_is(&sig, SPM_OP_LD, SPMF_OWNER_DISABLED, win.base) << 2;
		_exit(ok);
	}
	waitpid(pid, &st, 0);
	cfl_check(T, "other_process_refused", WIFEXITED(st) && WEXITSTATUS(st) == 7,
		  "inherited_fd_eperm=%d foreign_handle_ebadf=%d no_window_in_child=%d status=0x%x", WEXITSTATUS(st) & 1,
		  WEXITSTATUS(st) >> 1 & 1, WEXITSTATUS(st) >> 2 & 1, st);
}

static volatile unsigned long ill_pc, ill_n;
static void on_sigill(int sig, siginfo_t *si, void *uc)
{
	(void)sig;
	(void)si;
	ill_pc = ((ucontext_t *)uc)->uc_mcontext.__gregs[REG_PC];
	ill_n++;
	((ucontext_t *)uc)->uc_mcontext.__gregs[REG_PC] += 4;
}

/* the management instructions and CSRs stay illegal in user mode although this process owns a window */
static void test_privilege(void)
{
	uint32_t *code = mmap(NULL, 4096, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANONYMOUS, -1, 0);
	const unsigned long rd = 0x5a5a1234c3c3a5a5ul;
	int used = spm_ways_used(NULL);
	struct sigaction sa, old;
	unsigned i, good = 0;

	for (i = 0; i < CF_UMODE_NUM_PROBES; i++) {
		code[2 * i] = cf_umode_probes[i].insn;
		code[2 * i + 1] = 0x00008067u;	/* ret */
	}
	mprotect(code, 4096, PROT_READ | PROT_EXEC);
	__builtin___clear_cache((char *)code, (char *)(code + 2 * i));
	memset(&sa, 0, sizeof(sa));
	sa.sa_sigaction = on_sigill;
	sa.sa_flags = SA_SIGINFO;
	sigaction(SIGILL, &sa, &old);
	for (i = 0; i < CF_UMODE_NUM_PROBES; i++) {
		unsigned long r, a1 = i == 1 ? 0x80 : 0;	/* a free way for spm_allocate */
		int ok;

		ill_n = 0;
		r = ((unsigned long (*)(unsigned long, unsigned long, unsigned long))(code + 2 * i))(rd, a1, 0);
		ok = ill_n == 1 && ill_pc == (unsigned long)(code + 2 * i) && r == rd;
		if (!ok)
			cfl_mark("KV %s umode %s sigill=%lu rd=0x%lx", T, cf_umode_probes[i].name, ill_n, r);
		good += ok;
	}
	sigaction(SIGILL, &old, NULL);
	munmap(code, 4096);
	cfl_check(T, "umode_privilege", good == CF_UMODE_NUM_PROBES && spm_ways_used(NULL) == used,
		  "%u of %u management instructions and CSR accesses raise SIGILL in user mode", good,
		  (unsigned)CF_UMODE_NUM_PROBES);
}

static void test_precise_faults(uint8_t *buf)
{
	uint8_t *hole = mmap(NULL, 4096, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANONYMOUS, -1, 0);
	const struct { const char *name; enum spm_op op; unsigned sub; uint64_t off; void *va; int va_operand; } c[] = {
		{ "ld_below", SPM_OP_LD, SPMF_BOUNDS, win.base - SPM_WAY, buf, 0 },
		{ "st_at_bound", SPM_OP_ST, SPMF_BOUNDS, win.bound, buf, 0 },
		{ "cp_at_bound", SPM_OP_CP, SPMF_BOUNDS, win.bound, buf, 0 },
		{ "wb_below", SPM_OP_WB, SPMF_BOUNDS, win.base - SPM_SLOT, buf, 0 },
		{ "ld_align", SPM_OP_LD, SPMF_ALIGN, win.base + 8, buf, 0 },
		{ "cp_align_spm", SPM_OP_CP, SPMF_ALIGN, win.base + 32, buf, 0 },
		{ "wb_align_va", SPM_OP_WB, SPMF_ALIGN, win.base, buf + 16, 1 },
		{ "cp_unmapped", SPM_OP_CP, SPMF_BRIDGE_XLATE, win.base, hole, 1 },
		{ "wb_unmapped", SPM_OP_WB, SPMF_BRIDGE_XLATE, win.base, hole, 1 },
	};
	const unsigned n = sizeof(c) / sizeof(c[0]);
	long long t0 = kcf_counter("spm_trap");
	uint64_t s[8] __attribute__((aligned(64))), w[8] __attribute__((aligned(64)));
	unsigned i, good = 0;
	struct spm_sig sig;

	munmap(hole, 4096);
	spm_pattern(s, 0x303, 0);
	spmu_cp(s, win.base);
	spmu_fence();
	for (i = 0; i < n; i++) {
		uint64_t operand = c[i].va_operand ? (uint64_t)c[i].va : c[i].off;
		int ok;

		spm_try(c[i].op, c[i].off, c[i].va, &sig);
		ok = spm_sig_is(&sig, c[i].op, c[i].sub, operand);
		if (!ok)
			cfl_mark("KV %s fault %s signo=%d code=%d si_addr=0x%lx pc=0x%lx operand=0x%lx", T, c[i].name, sig.signo,
				 sig.code, sig.addr, sig.pc, operand);
		good += ok;
	}
	spmu_wb(win.base, w);
	spmu_fence();
	cfl_check(T, "precise_faults", good == n && !memcmp(s, w, 64) && kcf_counter("spm_trap") - t0 == n,
		  "%u of %u with exact signal, si_code, stval and pc; spm_trap=+%lld data_intact=%d", good, n,
		  kcf_counter("spm_trap") - t0, !memcmp(s, w, 64));
}

static void test_release(uint8_t *buf)
{
	uint64_t h = win.h, base = win.base, s[8] __attribute__((aligned(64)));
	long long s0 = spm_counter("spills");
	struct spm_win again = { .h = h };
	struct spm_sig sig;
	int r1 = spm_win_release(&win, 0), r2 = spm_win_release(&again, 0), used = spm_ways_used(NULL), r3, r4, r5;
	unsigned nz;

	spm_try(SPM_OP_LD, base, buf, &sig);
	cfl_check(T, "release", !r1 && r2 == -EBADF && used == 0 && spm_sig_is(&sig, SPM_OP_LD, SPMF_OWNER_DISABLED, base),
		  "rc=%d again=%d used_ways=0x%x access_after: signo=%d si_addr=0x%lx", r1, r2, used, sig.signo, sig.addr);

	r3 = spm_win_alloc(SPM_WAY, &win);
	spm_pattern(s, 0x404, 1);
	if (!r3) {
		spmu_cp(s, win.base);
		spmu_cp(s, win.bound - SPM_SLOT);
		spmu_fence();
	}
	r4 = spm_win_release(&win, CF_IOC_RELEASE_PRESERVE);
	used = spm_ways_used(NULL);
	r5 = spm_win_alloc(SPM_WAY, &win);
	nz = r5 ? 99 : nonzero(win.base, 2, SPM_WAY / SPM_SLOT - 1);
	cfl_check(T, "release_preserve", !r3 && !r4 && !r5 && used == 0 && nz == 0 && spm_counter("spills") - s0 == 1,
		  "rc=%d/%d/%d used_ways=0x%x spills=+%lld nonzero_after_realloc=%u", r3, r4, r5, used, spm_counter("spills") - s0,
		  nz);
	if (!r5)
		spm_win_release(&win, 0);
}

int main(void)
{
	uint8_t *buf;

	setvbuf(stdout, NULL, _IOLBF, 0);
	vlenb = vctx_vlenb();
	buf = mmap(NULL, 32768, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANONYMOUS, -1, 0);
	if (buf == MAP_FAILED)
		return 90;
	memset(buf, 0, 32768);
	test_caps();
	test_window();
	if (win.h) {
		test_bridges(buf);
		test_status();
		test_errors(buf);
		test_quota();
		test_other_process(buf);
		test_privilege();
		test_precise_faults(buf);
		test_release(buf);
	}
	return cfl_result(T);
}
