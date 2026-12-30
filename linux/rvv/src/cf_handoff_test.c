/*
 * LNX-T13 - host <-> Linux guest handoff through the reserved HOST_SHARED region (OS_LINUX_SPEC.md section 3,
 * ISA_ABI_SPEC.md section 5).  The host's side is `u50-run --handoff N`; layout and protocol: host/include/u50_handoff.h.
 *
 *   cf_handoff_test [--wait SECONDS] [--skip N] [--spm]
 *
 * --wait  how long to wait for each step of the host (default 120)
 * --skip  negative control: the module leaves out the discard (1) or the clean (2) of the data; the exchange must then fail
 * --spm   keep a /dev/cacheflex allocation across the exchange and verify its contents after each DMA round
 *
 * The program needs no vector unit.  It loads the test-only module cf_hostshm.ko itself and removes it at the end.
 */
#include <errno.h>
#include <fcntl.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/ioctl.h>
#include <sys/mman.h>
#include <sys/stat.h>
#include <sys/syscall.h>
#include <sys/wait.h>
#include <time.h>
#include <unistd.h>

#include "cacheflex.h"
#include "cacheflex_memmap.h"
#include "cf_hostshm_uapi.h"
#include "cf_lnx.h"
#include "u50_handoff.h"

#define T "LNX-T13/handoff"
#define KO "/lib/modules/cf_hostshm.ko"
#define DEV "/dev/" CF_HOSTSHM_NAME
#define END ((uint32_t)CF_MM_HOST_SHARED_SIZE)

static int fd = -1;
static unsigned wait_s = 120;

/* ------------------------------------------------------------------ device */
static int get(uint32_t off, void *p, uint32_t n)
{
	ssize_t r = pread(fd, p, n, off);

	return r == (ssize_t)n ? 0 : r < 0 ? -errno : -EIO;
}

static int put(uint32_t off, const void *p, uint32_t n)
{
	ssize_t r = pwrite(fd, p, n, off);

	return r == (ssize_t)n ? 0 : r < 0 ? -errno : -EIO;
}

static int cache(unsigned long cmd, uint32_t off, uint32_t n)
{
	struct cf_hostshm_range r = { off, n };

	return ioctl(fd, cmd, &r) ? -errno : 0;
}

static int hash(uint32_t off, uint32_t n, uint8_t out[32])
{
	struct cf_hostshm_hash h = { .range = { off, n } };

	if (ioctl(fd, CF_HOSTSHM_HASH, &h))
		return -errno;
	memcpy(out, h.sha256, 32);
	return 0;
}

static void hex(const uint8_t sha[32], char out[65])
{
	int i;

	for (i = 0; i < 32; i++)
		sprintf(out + 2 * i, "%02x", sha[i]);
}

/* ------------------------------------------------------------------ protocol */
static int publish(uint32_t state, uint32_t round, uint32_t rounds, uint32_t stale, const uint8_t *h2g, const uint8_t *g2h)
{
	u50_ho_block_t b;
	int r;

	memset(&b, 0, sizeof(b));
	b.magic = U50_HO_GUEST_MAGIC;
	b.version = U50_HO_VERSION;
	b.state = state;
	b.round = round;
	b.rounds = rounds;
	b.bytes = u50_ho_bytes(round);
	b.stale = stale;
	if (h2g)
		memcpy(b.h2g_sha, h2g, 32);
	if (g2h)
		memcpy(b.g2h_sha, g2h, 32);
	b.sum = u50_ho_sum(&b);
	r = put(U50_HO_GUEST_CTL, &b, sizeof(b));
	return r ? r : cache(CF_HOSTSHM_CLEAN, U50_HO_GUEST_CTL, sizeof(b));
}

/* wait until the host has published `state` of `round`: 0, or -errno with the last valid block in *b */
static int await(uint32_t state, uint32_t round, u50_ho_block_t *b)
{
	const uint64_t end = cfl_now_ns() + wait_s * 1000000000ull;
	const struct timespec ms = { 0, 1000000 };
	u50_ho_block_t n;
	int r;

	memset(b, 0, sizeof(*b));
	for (;;) {
		/* the copy of the last look would hide the new block */
		r = cache(CF_HOSTSHM_DISCARD, U50_HO_HOST_CTL, sizeof(n));
		if (!r)
			r = get(U50_HO_HOST_CTL, &n, sizeof(n));
		if (r)
			return r;
		if (n.magic == U50_HO_HOST_MAGIC && n.sum == u50_ho_sum(&n)) {
			*b = n;
			if (n.version != U50_HO_VERSION)
				return -EPROTO;
			if (n.state == U50_HO_ABORT)
				return -ECONNABORTED;
			if (n.state == state && n.round == round)
				return 0;
		}
		if (cfl_now_ns() > end)
			return -ETIMEDOUT;
		nanosleep(&ms, NULL);
	}
}

/* ------------------------------------------------------------------ tests */
static int test_module(unsigned skip)
{
	struct stat st;
	char args[32];
	int ko = open(KO, O_RDONLY | O_CLOEXEC), r = -1;

	snprintf(args, sizeof(args), "skip=%u", skip);
	if (ko >= 0) {
		r = syscall(SYS_finit_module, ko, args, 0) == 0 ? 0 : -errno;
		close(ko);
	}
	memset(&st, 0, sizeof(st));
	if (r == 0 && stat(DEV, &st) == 0)
		fd = open(DEV, O_RDWR | O_CLOEXEC);
	return cfl_check(T, "module", fd >= 0 && S_ISCHR(st.st_mode) && (st.st_mode & 07777) == 0600 && st.st_uid == 0,
			 "finit_module=%d mode=%o fd=%d skip=%u", r, (unsigned)st.st_mode & 07777, fd, skip);
}

/* the exit code of the child is the errno of its open() as another user */
static int open_as_user(void)
{
	int status = -1, f;
	pid_t pid = fork();

	if (pid == 0) {
		if (setgid(1000) || setuid(1000))
			_exit(200);
		f = open(DEV, O_RDONLY);
		_exit(f >= 0 ? 0 : errno);
	}
	if (pid < 0 || waitpid(pid, &status, 0) != pid || !WIFEXITED(status))
		return -1;
	return WEXITSTATUS(status);
}

static void test_isolation(void)
{
	static const struct { uint32_t off, n; } host[] = {	/* what a guest must not be able to write */
		{ 0, 8 }, { U50_HO_HOST_CTL, 8 }, { U50_HO_GUEST_CTL - 8, 16 }, { U50_HO_GUEST_CTL + U50_HO_PAGE - 8, 16 },
		{ U50_HO_H2G, 8 }, { U50_HO_G2H - 8, 16 }, { U50_HO_G2H + U50_HO_WINDOW - 8, 16 }, { U50_HO_END, 8 },
		{ END - 8, 8 },
	};
	static const struct { int64_t off; uint32_t n; } out[] = {	/* RUN_PARAMS and MAILBOX follow the region */
		{ END, 1 }, { END - 4, 8 }, { (int64_t)END + 0x1000, 8 }, { 0x7fffffffffffff00ll, 8 }, { -8, 8 },
	};
	struct stat st;
	uint8_t b[16] = { 0 }, sha[32];
	unsigned i, bad = 0;
	int user = open_as_user(), a, c, d, e, g;
	void *m;

	errno = 0;
	a = stat("/dev/mem", &st) ? errno : 0;
	c = open("/dev/kmem", O_RDONLY) < 0 ? errno : 0;
	cfl_check(T, "no_dev_mem", a == ENOENT && c == ENOENT, "mem=%d kmem=%d", a, c);
	cfl_check(T, "root_only", user == EACCES, "open_as_uid_1000=%d", user);

	errno = 0;
	m = mmap(NULL, 4096, PROT_READ, MAP_SHARED, fd, 0);
	cfl_check(T, "no_mmap", m == MAP_FAILED && errno == ENODEV, "errno=%d", errno);

	for (i = 0; i < sizeof(out) / sizeof(out[0]); i++) {
		bad += pread(fd, b, out[i].n, out[i].off) != -1 || errno != EINVAL;
		bad += pwrite(fd, b, out[i].n, out[i].off) != -1 || errno != EINVAL;
	}
	d = cache(CF_HOSTSHM_DISCARD, END, 64);
	e = cache(CF_HOSTSHM_DISCARD, 0xffffffc0u, 128);
	g = hash(END - 64, 128, sha);
	cfl_check(T, "bounds", !bad && d == -EINVAL && e == -EINVAL && g == -EINVAL, "accepted=%u discard=%d wrap=%d hash=%d",
		  bad, d, e, g);

	bad = 0;
	for (i = 0; i < sizeof(host) / sizeof(host[0]); i++)
		bad += put(host[i].off, b, host[i].n) != -EPERM;
	d = cache(CF_HOSTSHM_CLEAN, U50_HO_H2G, 64);
	e = cache(CF_HOSTSHM_DISCARD, U50_HO_G2H, 64);
	g = cache(CF_HOSTSHM_DISCARD, U50_HO_H2G + 8, 64);
	cfl_check(T, "one_writer", !bad && d == -EPERM && e == -EPERM && g == -EINVAL,
		  "accepted=%u clean_host=%d discard_own=%d unaligned=%d", bad, d, e, g);
}

static int guards(uint8_t sha[U50_HO_GUARDS][32])
{
	uint32_t i;
	int r = 0;

	for (i = 0; i < U50_HO_GUARDS && !r; i++) {
		r = cache(CF_HOSTSHM_DISCARD, u50_ho_guard(i), U50_HO_PAGE);
		if (!r)
			r = hash(u50_ho_guard(i), U50_HO_PAGE, sha[i]);
	}
	return r;
}

/* one round; old and buf are U50_HO_WINDOW bytes */
static int exchange(uint32_t round, uint32_t rounds, uint8_t *old, uint8_t *buf)
{
	const uint32_t n = u50_ho_bytes(round);
	const int warm = u50_ho_warm(round);
	uint8_t h2g[32] = { 0 }, g2h[32] = { 0 };
	char mine[65] = "", user[65] = "", host[65] = "", reply[65] = "", ureply[65] = "";
	uint32_t i, w, stale = 0;
	u50_ho_block_t b;
	int r = cache(CF_HOSTSHM_DISCARD, U50_HO_H2G, n), ok, r2 = 0;

	/* warm: the caches hold the old data when the host writes; cold: they hold nothing of the window */
	if (!r)
		r = get(U50_HO_H2G, old, n);
	if (!r && !warm)
		r = cache(CF_HOSTSHM_DISCARD, U50_HO_H2G, n);
	if (!r)
		r = publish(U50_HO_OFFER, round, rounds, 0, NULL, NULL);
	if (!r)
		r = await(U50_HO_DATA, round, &b);
	if (!r) {
		if (warm) {
			r = get(U50_HO_H2G, buf, n);
			for (i = 0; !r && i < n; i += U50_HO_LINE)
				stale += !memcmp(old + i, buf + i, U50_HO_LINE);
		}
		/* now the window is the guest's to read: nothing of the old data may remain */
		if (!r)
			r = cache(CF_HOSTSHM_DISCARD, U50_HO_H2G, n);
		if (!r)
			r = hash(U50_HO_H2G, n, h2g);
		if (!r)
			r = get(U50_HO_H2G, buf, n);
	}
	ok = !r && b.bytes == n && !memcmp(h2g, b.h2g_sha, 32);
	if (!r) {
		hex(h2g, mine);
		hex(b.h2g_sha, host);
		cfl_sha256(buf, n, user);
		ok = ok && !strcmp(mine, user);
	}
	cfl_check(T, "host_to_guest", ok, "round=%u bytes=%u warm=%d stale_lines=%u rc=%d sha256=%s host=%s", round, n, warm,
		  stale, r, mine, host);
	if (r)
		return r;
	/* the reply is sent even for wrong data: then the host sees the wrong hash itself and says so */
	for (i = 0; i < n; i += 4) {
		memcpy(&w, buf + i, 4);
		w = u50_ho_reply(w, i / 4, round);
		memcpy(buf + i, &w, 4);
	}
	r = put(U50_HO_G2H, buf, n);
	if (!r)
		r = hash(U50_HO_G2H, n, g2h);
	if (!r)
		r = cache(CF_HOSTSHM_CLEAN, U50_HO_G2H, n);
	if (!r)
		r = publish(U50_HO_REPLY, round, rounds, stale, h2g, g2h);
	if (!r) {
		hex(g2h, reply);
		cfl_sha256(buf, n, ureply);
		r2 = await(U50_HO_ACK, round, &b);
	}
	cfl_check(T, "guest_to_host", !r && !r2 && !strcmp(reply, ureply), "round=%u bytes=%u rc=%d ack=%d sha256=%s", round, n, r,
		  r2, reply);
	return r ? r : r2;
}

static int check_spm_pattern(cf_spm_handle_t spm, const uint8_t pattern[U50_HO_LINE], uint32_t round)
{
	_Alignas(U50_HO_LINE) uint8_t actual[U50_HO_LINE] = { 0 };
	int r = cf_spm_copy_out(actual, spm, 0, sizeof(actual));

	return cfl_check(T, "spm_pattern", !r && !memcmp(actual, pattern, sizeof(actual)), "round=%u rc=%d", round, r)
		? 0 : -EIO;
}

static void test_exchange(int use_spm)
{
	uint8_t before[U50_HO_GUARDS][32] = { { 0 } }, after[U50_HO_GUARDS][32] = { { 1 } };
	uint8_t *old = malloc(U50_HO_WINDOW), *buf = malloc(U50_HO_WINDOW);
	_Alignas(U50_HO_LINE) uint8_t pattern[U50_HO_LINE];
	cf_spm_handle_t spm = CF_SPM_HANDLE_INVALID;
	uint32_t round, done = 0, rounds = 0;
	u50_ho_block_t b;
	int r = old && buf ? await(U50_HO_READY, 0, &b) : -ENOMEM, g0, g1;

	if (!r) {
		rounds = b.rounds;
		if (rounds < 1 || rounds > U50_HO_ROUNDS_MAX)
			r = -EPROTO;
	}
	if (!cfl_check(T, "host_ready", !r, "rc=%d rounds=%u waited_at_most_s=%u", r, rounds, wait_s))
		goto out;
	if (use_spm) {
		for (size_t i = 0; i < sizeof(pattern); i++)
			pattern[i] = (uint8_t)(0xa5 ^ i);
		r = cf_spm_alloc(sizeof(pattern), 0, &spm);
		cfl_check(T, "spm_alloc", !r, "rc=%d", r);
		if (!r) {
			r = cf_spm_copy_in(spm, 0, pattern, sizeof(pattern));
			cfl_check(T, "spm_write", !r, "rc=%d", r);
		}
		if (!r)
			r = check_spm_pattern(spm, pattern, 0);
	}
	g0 = guards(before);
	for (round = 1; !r && round <= rounds; round++) {
		r = exchange(round, rounds, old, buf);
		if (!r && use_spm)
			r = check_spm_pattern(spm, pattern, round);
		if (!r)
			done = round;
	}
	g1 = guards(after);
	cfl_check(T, "guard_pages", !g0 && !g1 && !memcmp(before, after, sizeof(before)), "pages=%u rc=%d/%d", U50_HO_GUARDS, g0,
		  g1);
	if (spm != CF_SPM_HANDLE_INVALID) {
		int release = cf_spm_release(spm, 0);

		cfl_check(T, "spm_release", !release, "rc=%d", release);
		if (!r)
			r = release;
	}
	if (use_spm)
		cf_dev_close();
	/* the host stops waiting at once in both cases */
	g0 = publish(r ? U50_HO_GUEST_FAIL : U50_HO_BYE, done < rounds ? done + 1 : done, rounds, 0, NULL, NULL);
	cfl_check(T, "rounds", !r && !g0 && done == rounds, "done=%u of %u rc=%d bye=%d", done, rounds, r, g0);
out:
	free(old);
	free(buf);
}

static void test_unload(void)
{
	int busy = syscall(SYS_delete_module, "cf_hostshm", O_NONBLOCK) == 0 ? 0 : -errno, r;
	struct stat st;

	close(fd);
	r = syscall(SYS_delete_module, "cf_hostshm", O_NONBLOCK) == 0 ? 0 : -errno;
	cfl_check(T, "module_removed", busy == -EWOULDBLOCK && r == 0 && stat(DEV, &st) != 0, "in_use=%d delete_module=%d", busy,
		  r);
}

int main(int argc, char **argv)
{
	unsigned skip = 0;
	int i, use_spm = 0;

	for (i = 1; i < argc; i++) {
		if (!strcmp(argv[i], "--spm"))
			use_spm = 1;
		else if (i + 1 == argc)
			break;
		else if (!strcmp(argv[i], "--wait"))
			wait_s = strtoul(argv[++i], NULL, 0);
		else if (!strcmp(argv[i], "--skip"))
			skip = strtoul(argv[++i], NULL, 0);
		else
			break;
	}
	if (i != argc) {
		fprintf(stderr, "usage: %s [--wait SECONDS] [--skip 1|2|3] [--spm]\n", argv[0]);
		return 64;
	}
	if (test_module(skip)) {
		test_isolation();
		test_exchange(use_spm);
		test_unload();
	}
	return cfl_result(T);
}
