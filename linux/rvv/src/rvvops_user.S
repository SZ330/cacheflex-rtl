/*
 * User-mode vector operations of cf_rvvops_test.c (LNX-T10): the operations of U50-V05 (vector_ops of sw/apps/u50_accept.c),
 * and FP32 multiply-add.
 *
 * void rvvo_<op>(size_t n, const uint32_t *x, const uint32_t *y, uint32_t *r, size_t half)
 *
 * Each one takes its n elements strip by strip with the vl that vsetvli grants.  p below is the old content of r.
 */
	.option push
	.option arch, +v
	.text

	.macro FUNC name
	.globl	rvvo_\name
	.type	rvvo_\name, @function
rvvo_\name:
	.endm

/* the rest of the strip loop that starts at 1: with vl in t0; x, y and r advance by \x, \y and \r elements per element */
	.macro NEXT name, x=1, y=1, r=1
	sub	a0, a0, t0
	slli	t0, t0, 2
	.rept	\x
	add	a1, a1, t0
	.endr
	.rept	\y
	add	a2, a2, t0
	.endr
	.rept	\r
	add	a3, a3, t0
	.endr
	bnez	a0, 1b
	ret
	.size	rvvo_\name, .-rvvo_\name
	.endm

/* r = x + y at each LMUL */
	.macro SUM lmul
	FUNC	add_\lmul
1:	vsetvli	t0, a0, e32, \lmul, ta, ma
	vle32.v	v8, (a1)
	vle32.v	v16, (a2)
	vadd.vv	v24, v8, v16
	vse32.v	v24, (a3)
	NEXT	add_\lmul
	.endm
	SUM	m1
	SUM	m2
	SUM	m4
	SUM	m8

/* r = x * y + p, FP32 */
	FUNC	fmacc
1:	vsetvli	t0, a0, e32, m1, ta, ma
	vle32.v	v8, (a1)
	vle32.v	v9, (a2)
	vle32.v	v10, (a3)
	vfmacc.vv v10, v8, v9
	vse32.v	v10, (a3)
	NEXT	fmacc

/* r[i] = x[2i] */
	FUNC	strided
	li	t1, 8
1:	vsetvli	t0, a0, e32, m1, ta, ma
	vlse32.v v8, (a1), t1
	vse32.v	v8, (a3)
	NEXT	strided, 2

/* r[i] = x[y[i] / 4]: y has byte offsets */
	FUNC	indexed
1:	vsetvli	t0, a0, e32, m1, ta, ma
	vle32.v	v8, (a2)
	vluxei32.v v9, (a1), v8
	vse32.v	v9, (a3)
	NEXT	indexed, 0

/* r[y[i] / 4] = x[i] */
	FUNC	scatter
1:	vsetvli	t0, a0, e32, m1, ta, ma
	vle32.v	v8, (a2)
	vle32.v	v9, (a1)
	vsuxei32.v v9, (a3), v8
	NEXT	scatter, 1, 1, 0

/* r = x < y ? x + y : p, inactive elements undisturbed */
	FUNC	masked_add
1:	vsetvli	t0, a0, e32, m1, ta, mu
	vle32.v	v8, (a1)
	vle32.v	v9, (a2)
	vle32.v	v10, (a3)
	vmsltu.vv v0, v8, v9
	vadd.vv	v10, v8, v9, v0.t
	vse32.v	v10, (a3)
	NEXT	masked_add

/* x stored where x < y */
	FUNC	masked_store
1:	vsetvli	t0, a0, e32, m1, ta, ma
	vle32.v	v8, (a1)
	vle32.v	v9, (a2)
	vmsltu.vv v0, v8, v9
	vse32.v	v8, (a3), v0.t
	NEXT	masked_store

/* the first min(half, vl) elements of each strip are x + y, the tail is undisturbed: p */
	FUNC	tail_add
1:	vsetvli	t0, a0, e32, m1, ta, ma
	vle32.v	v8, (a1)
	vle32.v	v9, (a2)
	vle32.v	v10, (a3)
	mv	t1, a4
	bleu	t1, t0, 2f
	mv	t1, t0
2:	vsetvli	zero, t1, e32, m1, tu, ma
	vadd.vv	v10, v8, v9
	vsetvli	zero, t0, e32, m1, ta, ma
	vse32.v	v10, (a3)
	NEXT	tail_add

	.option pop
	.section .note.GNU-stack, "", @progbits
