/*
 * U50-LNX-03/module - driver life cycle on a kernel with CacheFlex hardware (OS_LINUX_SPEC.md LNX-015..022).
 *
 *   cf_module_test load     load /lib/modules/cacheflex.ko; it must bind to the hardware and own no way
 *   cf_module_test unload   refused while a process holds a window; after that process is killed the unload succeeds
 *                           and removes the device
 */
#include <errno.h>
#include <fcntl.h>
#include <signal.h>
#include <stdio.h>
#include <string.h>
#include <sys/stat.h>
#include <sys/syscall.h>
#include <sys/wait.h>
#include <unistd.h>

#include "cacheflex.h"
#include "cf_lnx.h"
#include "rvv_guest.h"

#define T "U50-LNX-03/module"
#define KO "/lib/modules/cacheflex.ko"

static int unload(void)
{
	return syscall(SYS_delete_module, "cacheflex", O_NONBLOCK) == 0 ? 0 : -errno;
}

static int test_load(void)
{
	struct stat st;
	cf_caps_t c;
	int fd = open(KO, O_RDONLY | O_CLOEXEC), r = -1, q;
	unsigned live = 99;

	if (fd >= 0) {
		r = syscall(SYS_finit_module, fd, "", 0) == 0 ? 0 : -errno;
		close(fd);
	}
	cfl_check(T, "insmod", r == 0 && stat(CF_UAPI_DEVICE, &st) == 0 && S_ISCHR(st.st_mode), "finit_module=%d", r);
	memset(&c, 0, sizeof(c));
	q = cf_query_caps(&c);
	cfl_check(T, "bound_to_hardware", q == 0 && (c.flags & CF_CAP_SPM), "query=%d flags=0x%x", q, (unsigned)c.flags);
	r = spm_ways_used(&live);
	cfl_check(T, "no_way_owned", r == 0 && live == 0, "used_ways=0x%x live_handles=%u", r, live);
	return cfl_result(T);
}

static int test_unload(void)
{
	struct spm_win w;
	struct stat st;
	int p[2], r = -1, busy, used, status = 0, rm;
	unsigned live = 99;
	pid_t pid;

	if (pipe(p))
		return 90;
	fflush(stdout);
	pid = fork();
	if (pid == 0) {
		r = spm_win_alloc(2 * SPM_WAY, &w);
		if (write(p[1], &r, sizeof(r)) != sizeof(r))
			_exit(1);
		for (;;)
			pause();
	}
	if (pid < 0 || read(p[0], &r, sizeof(r)) != sizeof(r))
		r = -1;
	busy = unload();
	cfl_check(T, "rmmod_busy", r == 0 && (busy == -EWOULDBLOCK || busy == -EBUSY), "alloc=%d delete_module=%d", r, busy);
	kill(pid, SIGKILL);
	waitpid(pid, &status, 0);
	used = spm_ways_used(&live);
	rm = unload();
	cfl_check(T, "rmmod", WIFSIGNALED(status) && used == 0 && live == 0 && rm == 0 && stat(CF_UAPI_DEVICE, &st) != 0,
		  "used_ways=0x%x live_handles=%u delete_module=%d", used, live, rm);
	return cfl_result(T);
}

int main(int argc, char **argv)
{
	setvbuf(stdout, NULL, _IOLBF, 0);
	if (argc == 2 && !strcmp(argv[1], "load"))
		return test_load();
	if (argc == 2 && !strcmp(argv[1], "unload"))
		return test_unload();
	fprintf(stderr, "usage: cf_module_test load|unload\n");
	return 2;
}
