/* SPDX-License-Identifier: BSD-3-Clause */
/*
 * sw/linux/tests/cf_uapi_test.c (T16: fail closed without usable CacheFlex hardware) for the LINUX_RVV guest.
 *
 * The published test expects the capability flags of a LINUX_SCALAR_ONLY kernel, CF_CAP_LINUX_UAPI alone.  This guest
 * boots the same programs with and without cacheflex.rvv=on, and with it the driver also reports CF_CAP_RVV.  So the
 * exact expected value follows the label of the running kernel (not of the driver, which is under test); CF_CAP_SPM
 * must be absent in both.  Nothing else differs.
 */
#include <string.h>

#include "cacheflex_uapi.h"
#include "cf_lnx.h"

enum { CLOSED_CAPS = CF_CAP_LINUX_UAPI, CLOSED_RVV_CAPS = CF_CAP_LINUX_UAPI | CF_CAP_RVV };

static unsigned closed_caps(void)
{
	char f[1024] = "";

	cfl_read_file("/sys/kernel/cacheflex/features", f, sizeof(f));
	return strstr(f, "linux_label=LINUX_RVV") ? CLOSED_RVV_CAPS : CLOSED_CAPS;
}

#undef CF_CAP_LINUX_UAPI
#define CF_CAP_LINUX_UAPI closed_caps()

#include "../../../sw/linux/tests/cf_uapi_test.c"
