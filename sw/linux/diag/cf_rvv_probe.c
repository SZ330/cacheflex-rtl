/*
 * LNX-T10 diagnostic: what a Linux user program sees of RVV on this kernel.
 *
 * Built outside the scanned BL userspace (it contains vector instructions on purpose).
 * On a LINUX_SCALAR_ONLY kernel (no V in the DT, cacheflex_rvv_key off) user sstatus.VS
 * stays Off, so the first vector CSR read or vsetvli must raise SIGILL; the hardware
 * vlenb is still reported by the kernel's own S-mode probe (/sys/kernel/cacheflex/features).
 * Printed as test "T10_DIAG"; the LNX-T10 receipt is BLOCKED (LINUX_SCALAR_ONLY) regardless.
 */
#include <setjmp.h>
#include <signal.h>
#include <stdio.h>
#include <string.h>

#include "cf_lnx.h"

static sigjmp_buf jb;
static volatile sig_atomic_t sig_seen;

static void on_sig(int sig)
{
	sig_seen = sig;
	siglongjmp(jb, 1);
}

static int try(void (*fn)(unsigned long *), unsigned long *out)
{
	struct sigaction sa;

	memset(&sa, 0, sizeof(sa));
	sa.sa_handler = on_sig;
	sa.sa_flags = SA_NODEFER;
	sigaction(SIGILL, &sa, NULL);
	sig_seen = 0;
	if (!sigsetjmp(jb, 1))
		fn(out);
	return sig_seen;
}

static void rd_vlenb(unsigned long *v) { __asm__ volatile("csrr %0, 0xc22" : "=r"(*v)); }
static void do_vsetvli(unsigned long *v)
{
	__asm__ volatile(".option push\n.option arch, +v\nvsetvli %0, zero, e8, m1, ta, ma\n.option pop" : "=r"(*v));
}

int main(void)
{
	char feat[512];
	unsigned long v = 0;
	int s1, s2, rvv_on;
	long long hw = cfl_kv("/sys/kernel/cacheflex/features", "hw_vlenb", -1);

	setvbuf(stdout, NULL, _IOLBF, 0);
	cfl_read_file("/sys/kernel/cacheflex/features", feat, sizeof(feat));
	rvv_on = strstr(feat, "rvv=enabled") != NULL;
	s1 = try(rd_vlenb, &v);
	s2 = try(do_vsetvli, &v);
	cfl_mark("KV T10_DIAG kernel_features=\"%s\"", feat);
	cfl_check("T10_DIAG", "kernel_hw_vlenb", hw == 16 || hw == 32 || hw == 64 || hw == 128 || hw == 256,
		  "hw_vlenb=%lld (S-mode probe of the vlenb CSR)", hw);
	cfl_check("T10_DIAG", "user_rvv_off_sigill", !rvv_on && s1 == SIGILL && s2 == SIGILL,
		  "rvv=%s csrr vlenb -> sig %d, vsetvli -> sig %d (LINUX_SCALAR_ONLY: user VS=Off)",
		  rvv_on ? "enabled" : "off", s1, s2);
	cfl_mark("LABEL T10 %s", rvv_on ? "LINUX_RVV" : "LINUX_SCALAR_ONLY");
	return cfl_result("T10_DIAG");
}
