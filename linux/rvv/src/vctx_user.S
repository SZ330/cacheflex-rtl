/*
 * User-mode access to the complete architectural vector state for the RVV context tests, plus the few vector
 * operations those tests need.  Everything vector in the test programs is in this file, in spm_user.S and in the
 * sw/kernels objects, so between vctx_set and vctx_get the process executes no vector instruction and any change
 * of the state is the kernel's.
 *
 * struct vctx_img { u64 vl, vtype, vstart, vcsr; u8 data[32 * vlenb]; }
 */
	.option push
	.option arch, +v
	.text

/* void vctx_set(const struct vctx_img *img) */
	.globl vctx_set
	.type vctx_set, @function
vctx_set:
	csrr	t0, vlenb
	slli	t0, t0, 3
	addi	t1, a0, 32
	csrwi	vstart, 0
	vl8re8.v v0, (t1)
	add	t1, t1, t0
	vl8re8.v v8, (t1)
	add	t1, t1, t0
	vl8re8.v v16, (t1)
	add	t1, t1, t0
	vl8re8.v v24, (t1)
	ld	t2, 0(a0)
	ld	t3, 8(a0)
	vsetvl	x0, t2, t3
	ld	t2, 24(a0)
	csrw	vcsr, t2
	ld	t2, 16(a0)
	csrw	vstart, t2
	ret
	.size vctx_set, .-vctx_set

/* void vctx_get(struct vctx_img *img): vstart is 0 afterwards */
	.globl vctx_get
	.type vctx_get, @function
vctx_get:
	csrr	t0, vstart
	sd	t0, 16(a0)
	csrr	t0, vcsr
	sd	t0, 24(a0)
	csrr	t0, vl
	sd	t0, 0(a0)
	csrr	t0, vtype
	sd	t0, 8(a0)
	csrwi	vstart, 0
	csrr	t0, vlenb
	slli	t0, t0, 3
	addi	t1, a0, 32
	vs8r.v	v0, (t1)
	add	t1, t1, t0
	vs8r.v	v8, (t1)
	add	t1, t1, t0
	vs8r.v	v16, (t1)
	add	t1, t1, t0
	vs8r.v	v24, (t1)
	ret
	.size vctx_get, .-vctx_get

/* u64 vctx_vsetvl(u64 avl, u64 vtype): the resulting vl, or ~0 if vtype is not supported */
	.globl vctx_vsetvl
	.type vctx_vsetvl, @function
vctx_vsetvl:
	vsetvl	a0, a0, a1
	csrr	t0, vtype
	bgez	t0, 1f
	li	a0, -1
1:	ret
	.size vctx_vsetvl, .-vctx_vsetvl

/* u64 vctx_vlenb(void) */
	.globl vctx_vlenb
	.type vctx_vlenb, @function
vctx_vlenb:
	csrr	a0, vlenb
	ret
	.size vctx_vlenb, .-vctx_vlenb

/* void vctx_copy(void *dst, const void *src, u64 n): e8, m8, strip-mined; both 8-byte aligned */
	.globl vctx_copy
	.type vctx_copy, @function
vctx_copy:
	beqz	a2, 2f
1:	vsetvli	t0, a2, e8, m8, ta, ma
	vle8.v	v8, (a1)
	vse8.v	v8, (a0)
	add	a0, a0, t0
	add	a1, a1, t0
	sub	a2, a2, t0
	bnez	a2, 1b
2:	ret
	.size vctx_copy, .-vctx_copy

	.option pop
	.section .note.GNU-stack, "", @progbits
