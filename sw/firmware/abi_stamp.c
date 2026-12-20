/*
 * abi_stamp.c - IC-001 ABI stamp (section .cacheflex.abi), compiled once per hardware profile.
 * The Makefile passes the profile from contracts/generated/cacheflex_profiles.h and the provenance
 * strings; the monitor fails closed when the running hardware does not match.
 */
#include "cacheflex_runtime.h"
#include "cf_registry_gen.h" /* CF_RESULT_SCHEMA_VERSION from versions.result_schema_version */

#ifndef CF_STAMP_PROFILE_CODE
#error "CF_STAMP_PROFILE_CODE (hardware profile code) required"
#endif
#ifndef CF_STAMP_VLEN_BITS
#error "CF_STAMP_VLEN_BITS required"
#endif
#ifndef CF_STAMP_SOURCE_SHA
#define CF_STAMP_SOURCE_SHA "0000000000000000000000000000000000000000"
#endif
#ifndef CF_STAMP_BUILD_ID
#define CF_STAMP_BUILD_ID "unknown"
#endif
#ifndef CF_STAMP_SCHEMA_VERSION
#define CF_STAMP_SCHEMA_VERSION CF_RESULT_SCHEMA_VERSION
#endif
#ifndef CF_VARIANT_CF
#error "CF_VARIANT_CF required"
#endif

#define CF_STAMP_VERSION 1u

__attribute__((section(".cacheflex.abi"), used, aligned(8))) const cf_abi_stamp_t cf_abi_stamp = {
    CF_ABI_STAMP_MAGIC,
    CF_STAMP_VERSION,
    CF_PROJECT_ABI_VERSION,
    CF_VARIANT_CF ? CF_SPM_ISA_VERSION : 0u, /* BL images contain no SPM ops (manifest 0x0000) */
    CF_STAMP_PROFILE_CODE,
    CF_STAMP_VLEN_BITS,
    CF_STAMP_SOURCE_SHA,
    CF_STAMP_BUILD_ID,
    CF_STAMP_SCHEMA_VERSION,
};
