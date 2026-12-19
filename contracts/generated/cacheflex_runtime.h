/*
 * GENERATED FILE - DO NOT EDIT.
 * Source: contracts/interface_registry.json v1.0.0
 * Registry SHA-256: 1170317e218da6d1362c3e36cfbdd385b1972f31d2a2f420bc7de9b11e5dfa7d
 * Regenerate: python3 contracts/gen_contracts.py --generate ; verify: --check
 */
#ifndef CACHEFLEX_RUNTIME_H
#define CACHEFLEX_RUNTIME_H

#include <stddef.h>
#include <stdint.h>

#ifndef CF_STATIC_ASSERT
#if defined(__cplusplus)
#define CF_STATIC_ASSERT(c, m) static_assert(c, m)
#else
#define CF_STATIC_ASSERT(c, m) _Static_assert(c, m)
#endif
#endif

#include "cacheflex_isa.h"
#include "cacheflex_uapi.h"

#ifdef __cplusplus
extern "C" {
#endif

#define CF_RUNTIME_API_VERSION 0x00010000u

/* Error codes (negative Linux errno values, identical on bare metal and Linux) */
#define CF_OK (0)
#define CF_ERR_PERM (-1)
#define CF_ERR_IO (-5)
#define CF_ERR_BADHANDLE (-9)
#define CF_ERR_NOMEM (-12)
#define CF_ERR_FAULT (-14)
#define CF_ERR_BUSY (-16)
#define CF_ERR_INVAL (-22)
#define CF_ERR_NOSPC (-28)
#define CF_ERR_PROTO (-71)
#define CF_ERR_NOTSUP (-95)
#define CF_ERR_TIMEDOUT (-110)

/* cf_caps_t (struct cf_caps, 32 bytes) and CF_CAP_* flags come from cacheflex_uapi.h: Phase-0 ratified (Manager + independent review): single 32-byte record shared 1:1 by cf_query_caps() and the /dev/cacheflex CF_IOC_QUERY_CAPS ioctl */
CF_STATIC_ASSERT(sizeof(cf_caps_t) == 32, "cf_caps_t size");

/* Handle: bits[31:0] = slot index + 1 (0 invalid), bits[63:32] = generation */
typedef uint64_t cf_spm_handle_t;
#define CF_SPM_HANDLE_INVALID ((cf_spm_handle_t)0)

/* Guest ABI ABI-A: global -march/-mabi. zvfh/zfhmin/zfh must never appear in a global -march or ISA string. */
#define CF_GUEST_MARCH "rv64imafdv"
#define CF_GUEST_MABI "lp64d"

/* IC-001 ABI stamp, placed in section .cacheflex.abi */
#define CF_ABI_STAMP_SECTION ".cacheflex.abi"
#define CF_ABI_STAMP_MAGIC 0x42414643u
typedef struct {
    uint32_t magic;
    uint32_t stamp_version;
    uint32_t project_abi_version;
    uint32_t spm_isa_version;
    uint32_t hardware_profile_code;
    uint32_t vlen_bits;
    char source_sha[40];
    char build_id[32];
    char schema_version[16];
} cf_abi_stamp_t;
CF_STATIC_ASSERT(sizeof(cf_abi_stamp_t) == 112, "cf_abi_stamp_t size");

/* Runtime API (ISA_ABI_SPEC.md section 5, COMPILER_SW_SPEC.md section 3) */
int cf_query_caps(cf_caps_t *caps);
int cf_spm_alloc(size_t bytes, unsigned flags, cf_spm_handle_t *out);
int cf_spm_release(cf_spm_handle_t handle, unsigned preserve);
int cf_spm_copy_in(cf_spm_handle_t h, size_t spm_off, const void *regular_src, size_t bytes);
int cf_spm_copy_out(void *regular_dst, cf_spm_handle_t h, size_t spm_off, size_t bytes);
int cf_spm_load_vector(cf_spm_handle_t h, size_t spm_off, void *vector_result, size_t active_bytes);
int cf_spm_store_vector(cf_spm_handle_t h, size_t spm_off, const void *vector_src, size_t active_bytes);
int cf_spm_fence(cf_spm_handle_t h);
int cf_gemm_fp16(const uint16_t *A, const uint16_t *B, uint16_t *C, size_t M, size_t N, size_t K, size_t lda, size_t ldb, size_t ldc, unsigned algorithm, void *workspace, size_t workspace_bytes);
int cf_attention_fp16(const void *Q, const void *K, const void *V, void *Out, size_t tokens, size_t heads, size_t head_dim, unsigned algorithm, void *workspace, size_t workspace_bytes);

#ifdef __cplusplus
}
#endif

#endif /* CACHEFLEX_RUNTIME_H */
