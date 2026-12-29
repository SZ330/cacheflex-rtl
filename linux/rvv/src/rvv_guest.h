/*
 * Shared declarations of the LINUX_RVV guest programs (linux/rvv): U50-LNX-02..05 of VERIFICATION_SPEC.md
 * section 5, run on a kernel booted with cacheflex.rvv=on.
 */
#ifndef RVV_GUEST_H
#define RVV_GUEST_H

#include <stddef.h>
#include <stdint.h>

/* ---- vctx_user.S: the only vector instructions of the context tests ------------------------------------------ */
struct vctx_img {
	uint64_t vl, vtype, vstart, vcsr;
	uint8_t data[];		/* v0..v31, vlenb bytes each */
};
#define VCTX_MAX_VLENB 256u
#define VCTX_IMG_MAX (sizeof(struct vctx_img) + 32u * VCTX_MAX_VLENB)

void vctx_set(const struct vctx_img *img);
void vctx_get(struct vctx_img *img);
uint64_t vctx_vsetvl(uint64_t avl, uint64_t vtype);
uint64_t vctx_vlenb(void);
void vctx_copy(void *dst, const void *src, uint64_t n);

/* ---- rvvops_user.S: vector operations on n elements, see there ------------------------------------------------ */
#define RVVO(name) void rvvo_##name(size_t n, const uint32_t *x, const uint32_t *y, uint32_t *r, size_t half)
RVVO(add_m1);
RVVO(add_m2);
RVVO(add_m4);
RVVO(add_m8);
RVVO(fmacc);
RVVO(strided);
RVVO(indexed);
RVVO(scatter);
RVVO(masked_add);
RVVO(masked_store);
RVVO(tail_add);

/* ---- spm_user.S: the only CacheFlex instructions written by hand ------------------------------------------------ */
void spmu_st(uint64_t spm_off, const void *src);	/* one vector register */
void spmu_ld(void *dst, uint64_t spm_off);
void spmu_cp(const void *va, uint64_t spm_off);		/* one 64-byte slot, both 64-byte aligned */
void spmu_wb(uint64_t spm_off, void *va);
void spmu_fence(void);

/* ---- lnx_state.c: what the driver and the kernel publish ------------------------------------------------------ */
#define KCF "/sys/kernel/cacheflex/"			/* kernel counters */
#define DCF "/sys/class/misc/cacheflex/counters"	/* driver counters */
#define WAYS_FILE "/sys/class/misc/cacheflex/ways"
int spm_ways_used(unsigned *live);			/* used way mask, or -1 */
long long spm_counter(const char *key);			/* driver counter, or -1 */
long long kcf_counter(const char *name);		/* kernel counter, or -1 */

/* ---- spm_util.c: windows and precise faults for the CacheFlex tests ------------------------------------------- */
#define SPM_WAY 65536ul
#define SPM_SLOT 64ul
#define SPM_QUOTA_WAYS 4u		/* default quota_ways of the driver */
#define SPM_WAYS_TOTAL 7u		/* way 0 always stays a normal L2 way */

struct spm_win {
	uint64_t h, base, bound;	/* handle (0: none), absolute SPM window */
};
int spm_win_alloc(uint64_t bytes, struct spm_win *w);	/* 0 or -errno */
int spm_win_release(struct spm_win *w, unsigned flags);

/* user operations, numbered like op_id of the spm_fault stval (ISA_ABI_SPEC.md) */
enum spm_op { SPM_OP_LD = 3, SPM_OP_ST, SPM_OP_CP, SPM_OP_WB };
enum { SPMF_BOUNDS = 1, SPMF_ALIGN, SPMF_OWNER_DISABLED, SPMF_BRIDGE_XLATE = 8 };
struct spm_sig {
	int signo, code;		/* signo 0: the operation completed */
	uint64_t addr, pc;
};
/* one user SPM operation with SIGSEGV / SIGBUS / SIGILL caught; returns the signal number */
int spm_try(enum spm_op op, uint64_t off, void *va, struct spm_sig *s);
/* 1 if s is the precise signal of `subcode` for that operation: signal, si_code, full stval in si_addr, sepc */
int spm_sig_is(const struct spm_sig *s, enum spm_op op, unsigned subcode, uint64_t operand);

/* 8 words of slot data, never all zero */
void spm_pattern(uint64_t out[8], uint64_t seed, uint64_t slot);

/* ---- rt_linux.c: runtime interface of the sw/kernels objects ------------------------------------------------ */
int cf_spm_window(uint64_t h, uint64_t *abs_off, uint64_t *bytes);
void *cf_heap_alloc(size_t bytes, size_t align);
size_t cf_heap_mark(void);
void cf_heap_release(size_t mark);
size_t cf_heap_free_bytes(void);

/* ---- helpers ------------------------------------------------------------------------------------------------- */
static inline uint64_t rvv_mix(uint64_t x)		/* SplitMix64 finalizer */
{
	x += 0x9E3779B97F4A7C15ull;
	x = (x ^ (x >> 30)) * 0xBF58476D1CE4E5B9ull;
	x = (x ^ (x >> 27)) * 0x94D049BB133111EBull;
	return x ^ (x >> 31);
}

#endif /* RVV_GUEST_H */
