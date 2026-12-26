/*
 * u50_result_fmt.h - raw results and run parameters exchanged through HOST_SHARED (HOST-ORACLE-01).
 *
 * The console (CFRES lines in the log ring) is telemetry; a numerical PASS needs the raw output bytes.
 * A guest program therefore writes them into the host-configured result buffer [RESULT_ADDR, +RESULT_SIZE)
 * as one self-describing "CFRB" image, the host downloads it and recomputes every reference itself
 * (host/src/u50_oracle.c).  The same header is compiled into the guest (sw/apps/cf_app.c).
 *
 *   RESULT_ADDR + 0       u50_rb_header_t, then up to 31 u50_rb_section_t (one 4 KiB page)
 *   RESULT_ADDR + 4096..  section data, each 64-byte aligned, exactly the bytes the program computed
 *
 * The header page is written with state OPEN first and COMPLETE last.  The host zeroes that page before
 * START, so a buffer of an earlier run is never read as the result of this one.
 *
 * Run parameters (host -> guest): the reserved page RUN_PARAMS between HOST_SHARED and the mailbox holds a
 * "CFPB" block of name / value pairs the host writes before START.  It names the workload of a run and the
 * configured result buffer, which the guest cannot read from the host registers.  Without a valid block the
 * compiled-in defaults apply, with HOST_SHARED as the result buffer.  Address, magic and layout are frozen in the
 * registry (memory_map.run_param_layout); the U50_PB_* names below are its generated constants.
 *
 * All fields are little-endian.  The CFRB image is a convention of these programs, not part of the registry: it
 * lives in the result buffer, whose contents the registry leaves to the program.
 */
#ifndef U50_RESULT_FMT_H
#define U50_RESULT_FMT_H

#include <stddef.h>
#include <stdint.h>

#include "cacheflex_memmap.h"

#ifndef CF_STATIC_ASSERT
#ifdef __cplusplus
#define CF_STATIC_ASSERT(c, m) static_assert(c, m)
#else
#define CF_STATIC_ASSERT(c, m) _Static_assert(c, m)
#endif
#endif

/* ---- result image ---------------------------------------------------------------------------- */
#define U50_RB_MAGIC 0x42524643u /* "CFRB" */
#define U50_RB_VERSION 1u
#define U50_RB_STATE_OPEN 1u
#define U50_RB_STATE_COMPLETE 2u
#define U50_RB_PAGE_BYTES 4096u
#define U50_RB_ALIGN 64u
#define U50_RB_NAME_BYTES 48u
#define U50_RB_DIMS 6u
#define U50_RB_MAX_SECTIONS 31u
#define U50_RB_SEED 0x5EEDC0DEull /* canonical seed of every U50 run (CF_SEED) */

typedef struct u50_rb_header {
  uint32_t magic, version, state, sections;
  uint32_t dropped;    /* sections that did not fit: the run is then incomplete */
  uint32_t vlen_bits;  /* vlenb * 8 read by the guest */
  uint32_t variant;    /* 0 BL image, 1 CF image */
  uint32_t reserved0;
  uint64_t total_bytes; /* header page + data */
  uint64_t seed;        /* seed of the canonical input stream */
  uint64_t reserved1[2];
} u50_rb_header_t;

typedef struct u50_rb_section {
  char name[U50_RB_NAME_BYTES]; /* NUL-terminated */
  uint32_t kind, elem_bytes;
  uint64_t offset, bytes; /* offset from RESULT_ADDR */
  uint64_t dims[U50_RB_DIMS];
  uint64_t reserved;
} u50_rb_section_t;

CF_STATIC_ASSERT(sizeof(u50_rb_header_t) == 64, "CFRB header");
CF_STATIC_ASSERT(sizeof(u50_rb_section_t) == 128, "CFRB section");
CF_STATIC_ASSERT(sizeof(u50_rb_header_t) + U50_RB_MAX_SECTIONS * sizeof(u50_rb_section_t) <= U50_RB_PAGE_BYTES, "CFRB page");

/* Section kinds.  Inputs are never exported: both sides generate them from the seed (SplitMix64 stream of
 * VERIFICATION_SPEC.md section 1; element i of a stream is mix(seed + (i + 1) * gamma)).
 *
 * GEMM_FP16       {M, N, K, M_full, N_full, K_full}: C[M][N], FP16.  A[i][k] is stream element i * K_full + k,
 *                 B[k][j] element M_full * K_full + k * N_full + j, both in the registry GEMM range.
 * ATTENTION_FP16  {T, H, d, br, qb_count, qb_step}: O[H][T][d], FP16.  Q, K, V are the stream elements from 0, n,
 *                 2n (n = H*T*d) in the attention range.  qb_count != 0: only query blocks 0, step, 2*step, ...
 *                 of br rows were computed and every other row still holds 0xFFFF.
 * FP16_FMA        {n, ops}: n FP16 results for each operation 0..ops-1 (U50_FMA_*).  a, b, c are the low 16 bits
 *                 of the raw stream elements 3i, 3i+1, 3i+2: every bit pattern, NaN and subnormals included.
 * SCALAR_U64      {n}: 64-bit result i of scalar operation i % U50_SCALAR_OPS on the raw stream elements 2i and
 *                 2i+1 (U50_SCALAR_*).
 * COPY_U64        {n, base}: raw stream elements base..base+n-1 after a trip through the vector unit.
 * VEC_U32         {n, cases}: n 32-bit results for each case (U50_VEC_*).  x_i and y_i are the low and high half
 *                 of raw stream element i, p_i = ~x_i is what the destination held before; m = VLEN / 32 is one
 *                 register of elements.
 * VSTART          {n}: n bytes for each EEW 8, 16, 32, 64.  The destination held ~s_i (s: the bytes of the raw
 *                 stream); each LMUL 8 store writes one register group of g = VLEN bytes, and of every
 *                 U50_VSTART_GROUPS groups: 0 starts at element U50_VSTART_ELEM, 1 starts U50_VSTART_ELEM elements
 *                 after byte max(64, VLEN / 8) (the first element of a later register that also starts a 64-byte
 *                 store beat), 2 and 3 do the same under a mask, whose bit k is bit k % 8 of byte k / 8 of the
 *                 group's own source.  Only active elements from vstart on are s_i.
 * LAYER_FP16      {T, D, N, A}: C[T][N] = A * W, FP16, where A[t][h * d + e] = O[h][t][e] is section number A, an
 *                 ATTENTION_FP16 of the same image with H * d = D, and W[D][N] are the stream elements from 0 in
 *                 the GEMM range.
 * VSTART_BEAT     {cases, slot}: stores that restart at a register after the first of a register group (U50-V09b),
 *                 one slot of 8 registers of bytes (slot = VLEN) for each case.  A 64-byte store beat carries 64 / vlenb
 *                 registers of the group (4 at VLEN 128, 2 at VLEN 256), so most cases restart inside a beat; the kind
 *                 does not exist from VLEN 512 on, where no register does.  Slots held ~s_i (s: the bytes of the raw
 *                 stream, over all slots).  Cases run in the order of these loops, m = VLEN / EEW elements a register:
 *                   op U50_BEAT_UNIT (vse), U50_BEAT_STRIDED (vsse, stride EEW / 8), U50_BEAT_INDEXED (vsuxei with
 *                      indices of EEW bits, i * EEW / 8), so all three write element i to byte i * EEW / 8 of the slot;
 *                   EEW 8, 16, 32, 64;  LMUL 2, 4, 8 (only 8 for strided and indexed);
 *                   q = 1 .. LMUL - 1, the register that holds element vstart;
 *                   v = 0 .. 3 (only v = q % 4 for strided and indexed): v & 1 ? vstart = q * m + 1, vl = LMUL * m - m / 4
 *                      : vstart = q * m, vl = LMUL * m;  v & 2: masked, with the mask rule of VSTART.
 *                 Only active elements from vstart to vl - 1 are s_i.  EEW 8, LMUL 8, vstart 32, vl > 32 is q = 2 at
 *                 VLEN 128 and q = 1 at VLEN 256.
 */
#define U50_RB_GEMM_FP16 1u
#define U50_RB_ATTENTION_FP16 2u
#define U50_RB_FP16_FMA 3u
#define U50_RB_SCALAR_U64 4u
#define U50_RB_COPY_U64 5u
#define U50_RB_VEC_U32 6u
#define U50_RB_VSTART 7u
#define U50_RB_LAYER_FP16 8u
#define U50_RB_VSTART_BEAT 9u

#define U50_FMA_MACC 0u  /* vfmacc.vv   (a * b) + c */
#define U50_FMA_NMACC 1u /* vfnmacc.vv -(a * b) - c */
#define U50_FMA_MSAC 2u  /* vfmsac.vv   (a * b) - c */
#define U50_FMA_NMSAC 3u /* vfnmsac.vv -(a * b) + c */
#define U50_FMA_OPS 4u

#define U50_SCALAR_ADD 0u
#define U50_SCALAR_SUB 1u
#define U50_SCALAR_MUL 2u
#define U50_SCALAR_MULHU 3u
#define U50_SCALAR_DIVU 4u    /* x / (y >> 40) */
#define U50_SCALAR_REMU 5u    /* x % (y >> 40) */
#define U50_SCALAR_FMADD_D 6u /* low halves of x, y as int32 -> FP64: x * y + x, rounded once */
#define U50_SCALAR_FDIV_D 7u  /* low halves of x, y as int32 -> FP64: x / (|y| + 1) */
#define U50_SCALAR_OPS 8u

#define U50_VEC_ADD_M1 0u   /* x + y, strip-mined at LMUL 1 */
#define U50_VEC_ADD_M2 1u   /* ... LMUL 2 */
#define U50_VEC_ADD_M4 2u   /* ... LMUL 4 */
#define U50_VEC_ADD_M8 3u   /* ... LMUL 8 */
#define U50_VEC_MASKED 4u   /* x < y (unsigned) ? x + y : p, mask undisturbed */
#define U50_VEC_TAIL 5u     /* i % m < m / 2 + 1 ? x + y : p, tail undisturbed */
#define U50_VEC_STRIDED 6u  /* y, by a strided load over (x, y) pairs */
#define U50_VEC_INDEXED 7u  /* x of element n - 1 - i, by an indexed load */
#define U50_VEC_SCATTER 8u  /* y of element n - 1 - i, by an indexed store */
#define U50_VEC_MSTORE 9u   /* x < y ? x : p, by a masked store */
#define U50_VEC_CASES 10u

#define U50_VSTART_ELEM 1u
#define U50_VSTART_GROUPS 4u
#define U50_VSTART_BYTE(group, vlenb) (((group) & 1u) == 0u ? 0u : (vlenb) > 64u ? (vlenb) : 64u)

#define U50_BEAT_UNIT 0u
#define U50_BEAT_STRIDED 1u
#define U50_BEAT_INDEXED 2u
#define U50_BEAT_OPS 3u
#define U50_BEAT_CASES 232u     /* 4 EEW * (1 + 3 + 7) registers * 4 + 2 ops * 4 EEW * 7 registers */
#define U50_BEAT_MAX_VLENB 32u  /* two registers in a 64-byte beat */

/* ---- run parameters --------------------------------------------------------------------------- */
#define U50_PB_MAGIC CF_PB_MAGIC_VALUE /* "CFPB" */
#define U50_PB_VERSION CF_PB_VERSION_VALUE
#define U50_PB_BYTES ((unsigned)CF_MM_RUN_PARAMS_SIZE)
#define U50_PB_GPA CF_MM_RUN_PARAMS_BASE
#define U50_PB_NAME_BYTES CF_PB_PARAM_NAME_BYTES
#define U50_PB_MAX_PARAMS CF_PB_MAX_PARAMS
#define U50_PB_RESULT_ADDR CF_PB_NAME_RESULT_ADDR
#define U50_PB_RESULT_SIZE CF_PB_NAME_RESULT_SIZE

typedef struct u50_pb_param {
  char name[U50_PB_NAME_BYTES]; /* NUL-terminated */
  uint64_t value;
} u50_pb_param_t;

typedef struct u50_pb_block {
  uint32_t magic, version, count, reserved;
  u50_pb_param_t param[U50_PB_MAX_PARAMS];
} u50_pb_block_t;

CF_STATIC_ASSERT(sizeof(u50_pb_block_t) <= U50_PB_BYTES, "CFPB page");
CF_STATIC_ASSERT(offsetof(u50_pb_block_t, magic) == CF_PB_MAGIC_OFFSET && offsetof(u50_pb_block_t, version) == CF_PB_VERSION_OFFSET &&
                     offsetof(u50_pb_block_t, count) == CF_PB_COUNT_OFFSET && offsetof(u50_pb_block_t, reserved) == CF_PB_RESERVED_OFFSET &&
                     offsetof(u50_pb_block_t, param) == CF_PB_PARAMS_OFFSET && sizeof(u50_pb_param_t) == CF_PB_PARAM_STRIDE &&
                     offsetof(u50_pb_param_t, name) == CF_PB_PARAM_NAME_OFFSET && offsetof(u50_pb_param_t, value) == CF_PB_PARAM_VALUE_OFFSET,
                 "CFPB layout of the registry");

/* default result buffer */
#define U50_RB_DEFAULT_GPA CF_MM_HOST_SHARED_BASE
#define U50_RB_DEFAULT_BYTES CF_MM_HOST_SHARED_SIZE

#endif /* U50_RESULT_FMT_H */
