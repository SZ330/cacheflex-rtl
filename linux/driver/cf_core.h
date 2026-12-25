/* SPDX-License-Identifier: GPL-2.0 */
/*
 * /dev/cacheflex policy core: version, handle-generation, quota, way and window
 * bookkeeping for the frozen UAPI (contracts/generated/cacheflex_uapi.h,
 * interface_registry.json linux_uapi.policies).
 *
 * Pure C with no kernel dependencies: the module (cf_main.c) and the host unit
 * tests (tests/linux/test_cf_core.py) compile this same file.  The caller
 * serialises every call (the module holds its device mutex).
 */
#ifndef CF_CORE_H
#define CF_CORE_H

#ifdef __KERNEL__
#include <linux/types.h>
#include <linux/errno.h>
typedef u32 cfc_u32;
typedef u64 cfc_u64;
#else
#include <errno.h>
#include <stdint.h>
typedef uint32_t cfc_u32;
typedef uint64_t cfc_u64;
#endif

#define CFC_MAX_WAYS		8	/* spm.geometry.l2_ways (way bitmap is 8 bits) */
#define CFC_MAX_HANDLES		64	/* live handles across all files */
#define CFC_SLOT_BYTES		64	/* spm_cp/spm_wb bridge granularity */

struct cfc_geom {
	cfc_u32 l2_ways;		/* 8 */
	cfc_u32 way_bytes;		/* 65536 */
	cfc_u32 min_normal_ways;	/* 1: never converted */
	cfc_u32 max_spm_ways;		/* 7 */
	cfc_u32 quota_ways;		/* per process (tgid) */
};

struct cfc_handle {
	cfc_u32 gen;			/* generation of the live allocation; 0 = free slot */
	cfc_u32 first_way;
	cfc_u32 nways;
	cfc_u32 pad;
	cfc_u64 owner;			/* opaque file key */
	cfc_u64 tgid;			/* owning process (quota and window accounting) */
	cfc_u64 bytes;			/* requested size */
	cfc_u64 win;			/* window = bytes rounded up to 64 B slots */
	cfc_u64 bridges;		/* 64 B lines moved by COPY_IN/COPY_OUT */
};

struct cfc_state {
	struct cfc_geom g;
	cfc_u32 spm_way_mask;		/* ways that may ever be converted */
	cfc_u32 used_way_mask;		/* ways currently allocated */
	cfc_u32 next_gen;
	cfc_u32 pad;
	struct cfc_handle h[CFC_MAX_HANDLES];
};

/* 0, or -EINVAL for an impossible geometry (min_normal_ways would be violated) */
int cfc_init(struct cfc_state *s, const struct cfc_geom *g);

/* version word: a different major or a newer minor is -EPROTO (fail closed) */
int cfc_check_version(cfc_u32 version);

/* the same rule for a driver that supports `supported`: equal or older minors are accepted */
int cfc_version_compat(cfc_u32 version, cfc_u32 supported);

/* copy bytes from user address uaddr; non-zero if any of them is unreadable */
typedef int (*cfc_copy_in_fn)(void *dst, cfc_u64 uaddr, cfc_u32 bytes);

/* what the caller of an ioctl is and asks for */
struct cfc_request {
	int owner;		/* it is the process that opened the fd */
	int query;		/* the command is QUERY_CAPS */
	int backend;		/* a backend (hardware, or the diagnostic model) is present */
	cfc_u32 bytes;		/* size of the request struct; 0 = unknown command */
	cfc_u64 uaddr;		/* user address of the request struct */
};

/*
 * Admit an ioctl in the order of ABI-LNX-04; the first step that fails decides:
 *   1. fd ownership: -EPERM for any command, before any user byte is read
 *      (then -ENOTTY for an unknown command, which has no version word to read)
 *   2. the version word: -EFAULT if unreadable, -EPROTO if not compatible
 *   3. no backend: -EOPNOTSUPP, except QUERY_CAPS
 *   4. operation privilege: none of the seven commands needs a capability beyond opening and
 *      owning the fd, so nothing is checked here; a future privileged command is checked at this point
 *   5. the rest of the struct: -EFAULT if unreadable
 * On 0, buf holds the request: the version word that was checked (it is not read again)
 * and the rest of the struct, or for QUERY_CAPS the version word only.  The caller then
 * validates flags, reserved words, handles, windows and quota.
 */
int cfc_check_request(const struct cfc_request *r, cfc_copy_in_fn copy_in, void *buf);

/* 0 if all n reserved words are zero, else -EINVAL */
int cfc_reserved_zero(const cfc_u64 *r, unsigned int n);

/*
 * Allocate bytes of SPM for (owner, tgid): -EINVAL for flags != 0, bytes == 0 or
 * bytes larger than the SPM namespace; -ENOSPC when the process quota, the free
 * ways or the handle table cannot satisfy it.  Ways of one process always form a
 * single run that no other process's run overlaps, so the per-thread spm_base /
 * spm_bound window covers only that process's own ways (spm.namespace.window).
 */
int cfc_alloc(struct cfc_state *s, cfc_u64 owner, cfc_u64 tgid, cfc_u32 flags, cfc_u64 bytes,
	      struct cfc_handle **out);

/* handle value: bits [31:0] = table index + 1, bits [63:32] = generation */
cfc_u64 cfc_handle_value(const struct cfc_state *s, const struct cfc_handle *h);

/* live handle of this owner, or NULL with *err = -EBADF (invalid or stale) */
struct cfc_handle *cfc_lookup(struct cfc_state *s, cfc_u64 owner, cfc_u64 handle, int *err);

/*
 * COPY_IN/COPY_OUT window and alignment check (spm.access): bytes > 0 and a
 * multiple of 64, spm_off % 64 == 0, user_addr % 64 == 0, [spm_off, spm_off +
 * bytes) inside the handle window without overflow -> 0, else -EINVAL; a user
 * range that wraps the address space is -EFAULT.
 */
int cfc_check_copy(const struct cfc_handle *h, cfc_u64 spm_off, cfc_u64 user_addr, cfc_u64 bytes);

/* absolute SPM byte offset of the handle's window (spm_base) */
cfc_u64 cfc_handle_base(const struct cfc_state *s, const struct cfc_handle *h);
cfc_u32 cfc_handle_way_mask(const struct cfc_handle *h);

/* free the ways and the slot; the handle value becomes stale */
void cfc_release(struct cfc_state *s, struct cfc_handle *h);

/* live handles / ways of an owner (file) or, with owner == 0, of a tgid */
unsigned int cfc_count(const struct cfc_state *s, cfc_u64 owner, cfc_u64 tgid, cfc_u32 *way_mask);

/* window [lo, hi) of all ways of a process (0, 0 if it has none) */
void cfc_tgid_span(const struct cfc_state *s, cfc_u64 tgid, cfc_u64 *lo, cfc_u64 *hi);

#endif /* CF_CORE_H */
