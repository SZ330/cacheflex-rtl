/* cf_hello: smallest RV64 Linux user ELF (LNX-T02 "real user ELF execution" evidence).
 * Built twice: statically and dynamically linked against the guest glibc sysroot.
 * --caps also reports cf_query_caps() through libcacheflex (shared in the .dyn build). */
#include <stdio.h>
#include <string.h>
#include <unistd.h>
#include <sys/utsname.h>

#include "cacheflex.h"

int main(int argc, char **argv)
{
	struct utsname u;

	if (uname(&u) != 0)
		return 1;
	printf("@@CF ELF name=%s pid=%d ppid=%d uid=%d machine=%s release=%s\n",
	       argc > 0 ? argv[0] : "?", (int)getpid(), (int)getppid(), (int)getuid(), u.machine, u.release);
	if (argc > 1 && !strcmp(argv[1], "--caps")) {
		cf_caps_t c;
		int r = cf_query_caps(&c);

		printf("@@CF LIBCAPS name=%s rc=%d (%s) abi_version=0x%08x flags=0x%x\n", argv[0], r, cf_strerror(r),
		       r == CF_OK ? c.abi_version : 0, r == CF_OK ? c.flags : 0);
	}
	return 0;
}
