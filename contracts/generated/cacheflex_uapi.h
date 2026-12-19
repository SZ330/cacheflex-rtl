/*
 * GENERATED FILE - DO NOT EDIT.
 * Source: contracts/interface_registry.json v1.0.0
 * Registry SHA-256: caaf7972117e982331e18c8b3bcc7313f46ca155688e3412036c497b015df23b
 * Regenerate: python3 contracts/gen_contracts.py --generate ; verify: --check
 */
#ifndef CACHEFLEX_UAPI_H
#define CACHEFLEX_UAPI_H

#if defined(__KERNEL__) || defined(__linux__)
#include <linux/types.h>
#include <linux/ioctl.h>
typedef __u32 cf_u32;
typedef __u64 cf_u64;
#else
#include <stdint.h>
typedef uint32_t cf_u32;
typedef uint64_t cf_u64;
#endif

#ifndef CF_STATIC_ASSERT
#if defined(__cplusplus)
#define CF_STATIC_ASSERT(c, m) static_assert(c, m)
#else
#define CF_STATIC_ASSERT(c, m) _Static_assert(c, m)
#endif
#endif

/* /dev/cacheflex Linux UAPI (ABI-LNX-01, ABI-LNX-02, ABI-LNX-03) */
#define CF_UAPI_DEVICE "/dev/cacheflex"
#define CF_UAPI_VERSION 0x00010000u
#define CF_UAPI_VERSION_MAJOR 1u
#define CF_UAPI_VERSION_MINOR 0u
#define CF_IOC_TYPE 0xCEu

struct cf_caps {
    cf_u32 abi_version;
    cf_u32 spm_isa_version;
    cf_u32 hardware_profile_id;
    cf_u32 vlen_bits;
    cf_u32 max_l2_ways;
    cf_u32 active_spm_ways;
    cf_u32 spm_slot_bytes;
    cf_u32 flags;
};
typedef struct cf_caps cf_caps_t;
CF_STATIC_ASSERT(sizeof(struct cf_caps) == 32, "cf_caps size");
CF_STATIC_ASSERT(__builtin_offsetof(struct cf_caps, abi_version) == 0, "cf_caps.abi_version offset");
CF_STATIC_ASSERT(__builtin_offsetof(struct cf_caps, spm_isa_version) == 4, "cf_caps.spm_isa_version offset");
CF_STATIC_ASSERT(__builtin_offsetof(struct cf_caps, hardware_profile_id) == 8, "cf_caps.hardware_profile_id offset");
CF_STATIC_ASSERT(__builtin_offsetof(struct cf_caps, vlen_bits) == 12, "cf_caps.vlen_bits offset");
CF_STATIC_ASSERT(__builtin_offsetof(struct cf_caps, max_l2_ways) == 16, "cf_caps.max_l2_ways offset");
CF_STATIC_ASSERT(__builtin_offsetof(struct cf_caps, active_spm_ways) == 20, "cf_caps.active_spm_ways offset");
CF_STATIC_ASSERT(__builtin_offsetof(struct cf_caps, spm_slot_bytes) == 24, "cf_caps.spm_slot_bytes offset");
CF_STATIC_ASSERT(__builtin_offsetof(struct cf_caps, flags) == 28, "cf_caps.flags offset");

struct cf_ioc_alloc {
    cf_u32 uapi_version;
    cf_u32 flags;
    cf_u64 bytes;
    cf_u64 handle;
    cf_u64 spm_base;
    cf_u64 spm_bound;
    cf_u64 reserved[3];
};
CF_STATIC_ASSERT(sizeof(struct cf_ioc_alloc) == 64, "cf_ioc_alloc size");
CF_STATIC_ASSERT(__builtin_offsetof(struct cf_ioc_alloc, uapi_version) == 0, "cf_ioc_alloc.uapi_version offset");
CF_STATIC_ASSERT(__builtin_offsetof(struct cf_ioc_alloc, flags) == 4, "cf_ioc_alloc.flags offset");
CF_STATIC_ASSERT(__builtin_offsetof(struct cf_ioc_alloc, bytes) == 8, "cf_ioc_alloc.bytes offset");
CF_STATIC_ASSERT(__builtin_offsetof(struct cf_ioc_alloc, handle) == 16, "cf_ioc_alloc.handle offset");
CF_STATIC_ASSERT(__builtin_offsetof(struct cf_ioc_alloc, spm_base) == 24, "cf_ioc_alloc.spm_base offset");
CF_STATIC_ASSERT(__builtin_offsetof(struct cf_ioc_alloc, spm_bound) == 32, "cf_ioc_alloc.spm_bound offset");
CF_STATIC_ASSERT(__builtin_offsetof(struct cf_ioc_alloc, reserved) == 40, "cf_ioc_alloc.reserved offset");

struct cf_ioc_copy {
    cf_u32 uapi_version;
    cf_u32 flags;
    cf_u64 handle;
    cf_u64 spm_off;
    cf_u64 user_addr;
    cf_u64 bytes;
    cf_u64 reserved[3];
};
CF_STATIC_ASSERT(sizeof(struct cf_ioc_copy) == 64, "cf_ioc_copy size");
CF_STATIC_ASSERT(__builtin_offsetof(struct cf_ioc_copy, uapi_version) == 0, "cf_ioc_copy.uapi_version offset");
CF_STATIC_ASSERT(__builtin_offsetof(struct cf_ioc_copy, flags) == 4, "cf_ioc_copy.flags offset");
CF_STATIC_ASSERT(__builtin_offsetof(struct cf_ioc_copy, handle) == 8, "cf_ioc_copy.handle offset");
CF_STATIC_ASSERT(__builtin_offsetof(struct cf_ioc_copy, spm_off) == 16, "cf_ioc_copy.spm_off offset");
CF_STATIC_ASSERT(__builtin_offsetof(struct cf_ioc_copy, user_addr) == 24, "cf_ioc_copy.user_addr offset");
CF_STATIC_ASSERT(__builtin_offsetof(struct cf_ioc_copy, bytes) == 32, "cf_ioc_copy.bytes offset");
CF_STATIC_ASSERT(__builtin_offsetof(struct cf_ioc_copy, reserved) == 40, "cf_ioc_copy.reserved offset");

struct cf_ioc_handle {
    cf_u32 uapi_version;
    cf_u32 flags;
    cf_u64 handle;
    cf_u64 reserved[2];
};
CF_STATIC_ASSERT(sizeof(struct cf_ioc_handle) == 32, "cf_ioc_handle size");
CF_STATIC_ASSERT(__builtin_offsetof(struct cf_ioc_handle, uapi_version) == 0, "cf_ioc_handle.uapi_version offset");
CF_STATIC_ASSERT(__builtin_offsetof(struct cf_ioc_handle, flags) == 4, "cf_ioc_handle.flags offset");
CF_STATIC_ASSERT(__builtin_offsetof(struct cf_ioc_handle, handle) == 8, "cf_ioc_handle.handle offset");
CF_STATIC_ASSERT(__builtin_offsetof(struct cf_ioc_handle, reserved) == 16, "cf_ioc_handle.reserved offset");

struct cf_ioc_status {
    cf_u32 uapi_version;
    cf_u32 flags;
    cf_u64 handle;
    cf_u64 spm_status;
    cf_u64 active_ways;
    cf_u64 pending_bridges;
    cf_u64 alloc_count;
    cf_u64 bridge_count;
    cf_u64 trap_count;
    cf_u64 spill_count;
    cf_u64 reserved[4];
};
CF_STATIC_ASSERT(sizeof(struct cf_ioc_status) == 104, "cf_ioc_status size");
CF_STATIC_ASSERT(__builtin_offsetof(struct cf_ioc_status, uapi_version) == 0, "cf_ioc_status.uapi_version offset");
CF_STATIC_ASSERT(__builtin_offsetof(struct cf_ioc_status, flags) == 4, "cf_ioc_status.flags offset");
CF_STATIC_ASSERT(__builtin_offsetof(struct cf_ioc_status, handle) == 8, "cf_ioc_status.handle offset");
CF_STATIC_ASSERT(__builtin_offsetof(struct cf_ioc_status, spm_status) == 16, "cf_ioc_status.spm_status offset");
CF_STATIC_ASSERT(__builtin_offsetof(struct cf_ioc_status, active_ways) == 24, "cf_ioc_status.active_ways offset");
CF_STATIC_ASSERT(__builtin_offsetof(struct cf_ioc_status, pending_bridges) == 32, "cf_ioc_status.pending_bridges offset");
CF_STATIC_ASSERT(__builtin_offsetof(struct cf_ioc_status, alloc_count) == 40, "cf_ioc_status.alloc_count offset");
CF_STATIC_ASSERT(__builtin_offsetof(struct cf_ioc_status, bridge_count) == 48, "cf_ioc_status.bridge_count offset");
CF_STATIC_ASSERT(__builtin_offsetof(struct cf_ioc_status, trap_count) == 56, "cf_ioc_status.trap_count offset");
CF_STATIC_ASSERT(__builtin_offsetof(struct cf_ioc_status, spill_count) == 64, "cf_ioc_status.spill_count offset");
CF_STATIC_ASSERT(__builtin_offsetof(struct cf_ioc_status, reserved) == 72, "cf_ioc_status.reserved offset");

/* ioctl numbers: asm-generic _IOC(dir, CF_IOC_TYPE, nr, sizeof(struct)) */
#define CF_IOC_QUERY_CAPS 0xC020CE01u
#define CF_IOC_ALLOC 0xC040CE02u
#define CF_IOC_COPY_IN 0x4040CE03u
#define CF_IOC_COPY_OUT 0x4040CE04u
#define CF_IOC_FENCE 0x4020CE05u
#define CF_IOC_RELEASE 0x4020CE06u
#define CF_IOC_STATUS 0xC068CE07u

#if defined(_IOWR) && defined(_IOW)
CF_STATIC_ASSERT(CF_IOC_QUERY_CAPS == _IOWR(CF_IOC_TYPE, 1, struct cf_caps), "CF_IOC_QUERY_CAPS encoding");
CF_STATIC_ASSERT(CF_IOC_ALLOC == _IOWR(CF_IOC_TYPE, 2, struct cf_ioc_alloc), "CF_IOC_ALLOC encoding");
CF_STATIC_ASSERT(CF_IOC_COPY_IN == _IOW(CF_IOC_TYPE, 3, struct cf_ioc_copy), "CF_IOC_COPY_IN encoding");
CF_STATIC_ASSERT(CF_IOC_COPY_OUT == _IOW(CF_IOC_TYPE, 4, struct cf_ioc_copy), "CF_IOC_COPY_OUT encoding");
CF_STATIC_ASSERT(CF_IOC_FENCE == _IOW(CF_IOC_TYPE, 5, struct cf_ioc_handle), "CF_IOC_FENCE encoding");
CF_STATIC_ASSERT(CF_IOC_RELEASE == _IOW(CF_IOC_TYPE, 6, struct cf_ioc_handle), "CF_IOC_RELEASE encoding");
CF_STATIC_ASSERT(CF_IOC_STATUS == _IOWR(CF_IOC_TYPE, 7, struct cf_ioc_status), "CF_IOC_STATUS encoding");
#endif

#define CF_IOC_RELEASE_PRESERVE (1u << 0)

/* capability flags (shared with cf_caps_t.flags) */
#define CF_CAP_RVV (1u << 0)
#define CF_CAP_SPM (1u << 1)
#define CF_CAP_FP16_VECTOR (1u << 2)
#define CF_CAP_PRECISE_VECTOR_TRAPS (1u << 3)
#define CF_CAP_LINUX_UAPI (1u << 4)

#endif /* CACHEFLEX_UAPI_H */
