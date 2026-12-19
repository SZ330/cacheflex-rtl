/*
 * cf_workloads.h - canonical FP16 GEMM workloads W1-W7 (BENCHMARK_PERF_SPEC.md section 2, BLIS
 * C[M,N] = A[M,K] x B[K,N]; the spec table lists M, K, N) and the attention configurations.
 *
 * CD-012: every workload keeps its true, distinct M/K/N (never clamped); tests/sw checks this table
 * against the spec table and that no two workloads share a shape or a blocked trace signature.
 */
#ifndef CF_WORKLOADS_H
#define CF_WORKLOADS_H

/* X(id, operator, M, K, N) */
#define CF_GEMM_WORKLOADS(X)                                  \
  X(W1, "LLaMA-7B FFN (SwiGLU)", 128, 4096, 11008)            \
  X(W2, "LLaMA-3-8B attention Q/O", 256, 4096, 4096)          \
  X(W3, "LLaMA-3.2-1B attention Q/O", 256, 2048, 2048)        \
  X(W4, "BERT-Base attention proj", 512, 768, 768)            \
  X(W5, "LLaMA-3.2-1B attention Q/O (large M)", 2048, 2048, 2048) \
  X(W6, "LLaMA-3.2-1B attention QK^T", 2048, 64, 2048)        \
  X(W7, "ResNet-50 1x1 conv", 784, 256, 1024)

/* Attention benchmark configurations X(id, tokens, heads, head_dim): T = 2048 / 4096 (CD-012 K/V
 * reuse beyond the remaining normal L2) plus a short full-check configuration. */
#define CF_ATTN_CONFIGS(X)   \
  X(A2048, 2048, 1, 64)      \
  X(A4096, 4096, 1, 64)      \
  X(A256H2, 256, 2, 128)

#endif /* CF_WORKLOADS_H */
