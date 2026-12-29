/*
 * CacheFlex windows and precise SPM faults for the LINUX_RVV guest tests; not linked into the baseline programs.
 */
#include <setjmp.h>
#include <signal.h>
#include <string.h>
#include <ucontext.h>

#include "cacheflex.h"
#include "cf_lnx.h"
#include "rvv_guest.h"

int spm_win_alloc(uint64_t bytes, struct spm_win *w)
{
	struct cf_ioc_alloc a;
	int r;

	memset(&a, 0, sizeof(a));
	memset(w, 0, sizeof(*w));
	a.uapi_version = CF_UAPI_VERSION;
	a.bytes = bytes;
	r = cf_ioctl_raw(CF_IOC_ALLOC, &a);
	if (r)
		return r;
	w->h = a.handle;
	w->base = a.spm_base;
	w->bound = a.spm_bound;
	return 0;
}

int spm_win_release(struct spm_win *w, unsigned flags)
{
	struct cf_ioc_handle h;

	memset(&h, 0, sizeof(h));
	h.uapi_version = CF_UAPI_VERSION;
	h.flags = flags;
	h.handle = w->h;
	w->h = 0;
	return cf_ioctl_raw(CF_IOC_RELEASE, &h);
}

static sigjmp_buf env;
static struct spm_sig caught;

static void on_fault(int sig, siginfo_t *si, void *uc)
{
	caught.signo = sig;
	caught.code = si->si_code;
	caught.addr = (uint64_t)si->si_addr;
	caught.pc = ((ucontext_t *)uc)->uc_mcontext.__gregs[REG_PC];
	siglongjmp(env, 1);
}

extern const char spmu_ld_pc[], spmu_st_pc[], spmu_cp_pc[], spmu_wb_pc[];

int spm_try(enum spm_op op, uint64_t off, void *va, struct spm_sig *s)
{
	static const int sigs[3] = { SIGSEGV, SIGBUS, SIGILL };
	struct sigaction sa, old[3];
	int i;

	memset(&sa, 0, sizeof(sa));
	sa.sa_sigaction = on_fault;
	sa.sa_flags = SA_SIGINFO;
	for (i = 0; i < 3; i++)
		sigaction(sigs[i], &sa, &old[i]);
	memset(&caught, 0, sizeof(caught));
	if (!sigsetjmp(env, 1)) {
		switch (op) {
		case SPM_OP_LD: spmu_ld(va, off); break;
		case SPM_OP_ST: spmu_st(off, va); break;
		case SPM_OP_CP: spmu_cp(va, off); break;
		case SPM_OP_WB: spmu_wb(off, va); break;
		}
		spmu_fence();
	}
	for (i = 0; i < 3; i++)
		sigaction(sigs[i], &old[i], NULL);
	*s = caught;
	return s->signo;
}

int spm_sig_is(const struct spm_sig *s, enum spm_op op, unsigned subcode, uint64_t operand)
{
	const char *pc = op == SPM_OP_LD ? spmu_ld_pc : op == SPM_OP_ST ? spmu_st_pc : op == SPM_OP_CP ? spmu_cp_pc :
		spmu_wb_pc;
	int segv = subcode == SPMF_OWNER_DISABLED || subcode == SPMF_BRIDGE_XLATE;

	return s->signo == (segv ? SIGSEGV : SIGBUS) && s->code == (segv ? SEGV_ACCERR : BUS_ADRERR) &&
	       s->addr == ((uint64_t)subcode << 56 | (uint64_t)op << 52 | (operand & ((1ull << 48) - 1))) &&
	       s->pc == (uint64_t)pc;
}

void spm_pattern(uint64_t out[8], uint64_t seed, uint64_t slot)
{
	int i;

	for (i = 0; i < 8; i++)
		out[i] = rvv_mix(rvv_mix(seed) + slot * 8 + i) | 1;
}
