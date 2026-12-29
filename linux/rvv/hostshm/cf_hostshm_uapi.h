/* SPDX-License-Identifier: GPL-2.0 */
/*
 * /dev/cf_hostshm - TEST ONLY.  The guest's side of LNX-T13 (OS_LINUX_SPEC.md section 3): the HOST_SHARED region as a
 * file, with the two cache operations that a handoff to and from non-coherent host DMA needs.
 *
 * read/pread, write/pwrite  offsets are relative to CF_MM_HOST_SHARED_BASE and go through the caches.  A range that is
 *                           not wholly inside the region is EINVAL, nothing is copied.  Only what the guest owns
 *                           (GUEST_CTL and G2H of host/include/u50_handoff.h) can be written; the rest is EPERM.
 * CF_HOSTSHM_CLEAN          write the guest's lines back to memory, for the host to read (guest-owned ranges only)
 * CF_HOSTSHM_DISCARD        drop the guest's copies of what the host wrote (ranges the guest does not own only)
 * CF_HOSTSHM_HASH           SHA-256 of a range as the guest sees it
 * There is no mmap.
 */
#ifndef CF_HOSTSHM_UAPI_H
#define CF_HOSTSHM_UAPI_H

#include <linux/ioctl.h>
#include <linux/types.h>

#define CF_HOSTSHM_NAME "cf_hostshm"

struct cf_hostshm_range {	/* CLEAN, DISCARD: both multiples of 64 */
	__u32 off;
	__u32 bytes;
};

struct cf_hostshm_hash {
	struct cf_hostshm_range range;
	__u8 sha256[32];
};

#define CF_HOSTSHM_CLEAN _IOW('H', 1, struct cf_hostshm_range)
#define CF_HOSTSHM_DISCARD _IOW('H', 2, struct cf_hostshm_range)
#define CF_HOSTSHM_HASH _IOWR('H', 3, struct cf_hostshm_hash)

#endif /* CF_HOSTSHM_UAPI_H */
