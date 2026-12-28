/* SPDX-License-Identifier: BSD-3-Clause */
/*
 * sw/linux/tests/cf_uapi_test.c (T16: fail closed without usable CacheFlex hardware) for the LINUX_RVV guest.
 *
 * The published test expects the capability flags of a LINUX_SCALAR_ONLY kernel, CF_CAP_LINUX_UAPI alone.  A kernel
 * booted with cacheflex.rvv=on also reports CF_CAP_RVV, so here the exact expected value has that bit too; CF_CAP_SPM
 * must still be absent.  Nothing else differs.
 */
#include "cacheflex_uapi.h"

enum { RVV_KERNEL_CAPS = CF_CAP_LINUX_UAPI | CF_CAP_RVV };
#undef CF_CAP_LINUX_UAPI
#define CF_CAP_LINUX_UAPI ((unsigned)RVV_KERNEL_CAPS)

#include "../../../sw/linux/tests/cf_uapi_test.c"
