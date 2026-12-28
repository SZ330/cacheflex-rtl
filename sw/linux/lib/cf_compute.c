/*
 * libcacheflex compute entry points for the LINUX_SCALAR_ONLY guest (runtime API
 * cf_gemm_fp16 / cf_attention_fp16, contracts/generated/cacheflex_runtime.h).
 *
 * algorithm[3:0] selects the engine as in sw/kernels/cf_kernels.h: 0 = scalar, 1 = RVV_BL,
 * 2 = RVV_CF; algorithm[7:4] selects unfused (0x00) / fused flash (0x10) attention.  The
 * guest kernel gives user space no vector context (RVV traps are not precise on the
 * Phase-1 RTL), so RVV_BL and RVV_CF return CF_ERR_NOTSUP here; the scalar engine runs.
 *
 * Scalar GEMM: C[i][j] = fp16(sum over k = 0..K-1 in order of fp32 fused multiply-adds),
 * exactly cforacle.numerics.gemm_ref_fp32 rounded to FP16, so the host checks it
 * bit for bit.  Scalar attention: per head and query row, s = (q . k_j) / sqrt(d) in FP32,
 * a row softmax in FP32 and O = P V accumulated in FP32, rounded once to FP16 (compared
 * with the FP64 attention_ref under the registry tolerance); fused and unfused requests use
 * the same scalar arithmetic.
 */
#include <math.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>

#include "cacheflex.h"
#include "cf_fp16_inline.h"

#define CF_ALGO_MODE_MASK	0x0Fu
#define CF_ALGO_ATTN_MASK	0xF0u
#define CF_ALGO_SCALAR		0u
#define CF_ALGO_RVV_BL		1u
#define CF_ALGO_RVV_CF		2u
#define CF_ALGO_FUSED		0x10u

/*
 * Operands are widened to FP32 once per call (exact: every FP16 value is an FP32 value), not
 * through a 64K-entry table: in RTL simulation each guest cycle costs wall time, and a table
 * would be rebuilt by every process.
 */
static float *widen(const uint16_t *src, size_t rows, size_t cols, size_t ld)
{
	float *dst;
	size_t r, c;

	if (rows && cols > SIZE_MAX / sizeof(float) / rows)
		return NULL;
	dst = malloc(rows * cols * sizeof(float));
	if (!dst)
		return NULL;
	for (r = 0; r < rows; r++)
		for (c = 0; c < cols; c++)
			dst[r * cols + c] = cf_fp16_to_f32(src[r * ld + c]);
	return dst;
}

static int engine(unsigned algorithm, unsigned extra_mask)
{
	unsigned mode = algorithm & CF_ALGO_MODE_MASK;

	if (algorithm & ~(CF_ALGO_MODE_MASK | extra_mask))
		return CF_ERR_INVAL;
	if (mode == CF_ALGO_RVV_BL || mode == CF_ALGO_RVV_CF)
		return CF_ERR_NOTSUP;	/* LINUX_SCALAR_ONLY: no user RVV context */
	return mode == CF_ALGO_SCALAR ? CF_OK : CF_ERR_INVAL;
}

int cf_gemm_fp16(const uint16_t *A, const uint16_t *B, uint16_t *C, size_t M, size_t N, size_t K, size_t lda,
		 size_t ldb, size_t ldc, unsigned algorithm, void *workspace, size_t workspace_bytes)
{
	float *acc, *bf;
	size_t i, j, p;
	int r;

	if (!A || !B || !C || !M || !N || !K || lda < K || ldb < N || ldc < N)
		return CF_ERR_INVAL;
	r = engine(algorithm, 0);
	if (r != CF_OK)
		return r;
	if (N > SIZE_MAX / sizeof(float))
		return CF_ERR_INVAL;
	bf = widen(B, K, N, ldb);
	if (!bf)
		return CF_ERR_NOMEM;
	acc = workspace && workspace_bytes >= N * sizeof(float) ? workspace : malloc(N * sizeof(float));
	if (!acc) {
		free(bf);
		return CF_ERR_NOMEM;
	}
	for (i = 0; i < M; i++) {
		memset(acc, 0, N * sizeof(float));
		for (p = 0; p < K; p++) {
			float a = cf_fp16_to_f32(A[i * lda + p]);
			const float *b = bf + p * N;

			for (j = 0; j < N; j++)
				acc[j] = fmaf(a, b[j], acc[j]);
		}
		for (j = 0; j < N; j++)
			C[i * ldc + j] = cf_f64_to_fp16((double)acc[j]);
	}
	if (acc != workspace)
		free(acc);
	free(bf);
	return CF_OK;
}

int cf_attention_fp16(const void *Q, const void *K, const void *V, void *Out, size_t tokens, size_t heads,
		      size_t head_dim, unsigned algorithm, void *workspace, size_t workspace_bytes)
{
	const uint16_t *q16 = Q, *k16 = K, *v16 = V;
	uint16_t *o16 = Out;
	size_t h, i, j, c, need;
	float *s, *o, *qf, *kf, *vf, scale;
	int r;

	if (!Q || !K || !V || !Out || !tokens || !heads || !head_dim)
		return CF_ERR_INVAL;
	r = engine(algorithm, CF_ALGO_FUSED);
	if (r != CF_OK)
		return r;
	if (tokens > SIZE_MAX / 2 / sizeof(float) - head_dim)
		return CF_ERR_INVAL;
	need = (tokens + head_dim) * sizeof(float);
	s = workspace && workspace_bytes >= need ? workspace : malloc(need);
	if (!s)
		return CF_ERR_NOMEM;
	o = s + tokens;
	scale = 1.0f / sqrtf((float)head_dim);
	r = CF_OK;
	for (h = 0; h < heads && r == CF_OK; h++) {
		qf = widen(q16 + h * tokens * head_dim, tokens, head_dim, head_dim);
		kf = widen(k16 + h * tokens * head_dim, tokens, head_dim, head_dim);
		vf = widen(v16 + h * tokens * head_dim, tokens, head_dim, head_dim);
		if (!qf || !kf || !vf) {
			r = CF_ERR_NOMEM;
			goto next;
		}
		for (i = 0; i < tokens; i++) {
			float mx = -INFINITY, l = 0.0f;

			for (j = 0; j < tokens; j++) {
				float dot = 0.0f;

				for (c = 0; c < head_dim; c++)
					dot = fmaf(qf[i * head_dim + c], kf[j * head_dim + c], dot);
				s[j] = dot * scale;
				if (s[j] > mx)
					mx = s[j];
			}
			for (j = 0; j < tokens; j++) {
				s[j] = expf(s[j] - mx);
				l += s[j];
			}
			memset(o, 0, head_dim * sizeof(float));
			for (j = 0; j < tokens; j++)
				for (c = 0; c < head_dim; c++)
					o[c] = fmaf(s[j], vf[j * head_dim + c], o[c]);
			for (c = 0; c < head_dim; c++)
				o16[(h * tokens + i) * head_dim + c] = cf_f64_to_fp16((double)(o[c] / l));
		}
next:
		free(qf);
		free(kf);
		free(vf);
	}
	if (s != workspace)
		free(s);
	return r;
}
