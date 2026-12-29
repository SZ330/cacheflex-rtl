/*
 * The user-mode CacheFlex instructions of the SPM tests (ISA_ABI_SPEC.md section 1), one routine each.  The *_pc
 * labels are the addresses that a precise spm_fault must report as sepc.  Not linked into the baseline programs.
 */
	.option push
	.option arch, +v
	.text

/* void spmu_st(u64 spm_off, const void *src) / void spmu_ld(void *dst, u64 spm_off): one full register */
	.globl spmu_st
	.type spmu_st, @function
spmu_st:
	vsetvli	t0, zero, e8, m1, ta, ma
	vle8.v	v1, (a1)
	.globl spmu_st_pc
spmu_st_pc:
	.insn r 0x0b, 1, 1, x1, a0, x0		/* spm_st v1, (a0) */
	ret
	.size spmu_st, .-spmu_st

	.globl spmu_ld
	.type spmu_ld, @function
spmu_ld:
	vsetvli	t0, zero, e8, m1, ta, ma
	.globl spmu_ld_pc
spmu_ld_pc:
	.insn r 0x0b, 0, 1, x1, a1, x0		/* spm_ld v1, (a1) */
	vse8.v	v1, (a0)
	ret
	.size spmu_ld, .-spmu_ld

/* void spmu_cp(const void *va, u64 spm_off) / void spmu_wb(u64 spm_off, void *va): one 64-byte slot */
	.globl spmu_cp
	.type spmu_cp, @function
spmu_cp:
	.globl spmu_cp_pc
spmu_cp_pc:
	.insn r 0x0b, 2, 0, x0, a0, a1
	ret
	.size spmu_cp, .-spmu_cp

	.globl spmu_wb
	.type spmu_wb, @function
spmu_wb:
	.globl spmu_wb_pc
spmu_wb_pc:
	.insn r 0x0b, 3, 0, x0, a0, a1
	ret
	.size spmu_wb, .-spmu_wb

/* void spmu_fence(void): completes every older bridge and SPM access (ISA-10) */
	.globl spmu_fence
	.type spmu_fence, @function
spmu_fence:
	fence	rw, rw
	ret
	.size spmu_fence, .-spmu_fence

	.option pop
	.section .note.GNU-stack, "", @progbits
