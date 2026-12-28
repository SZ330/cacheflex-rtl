/*
 * CacheFlex state that the driver and the kernel publish, readable by every guest test.
 */
#include <stdio.h>
#include <string.h>

#include "cf_lnx.h"
#include "rvv_guest.h"

int spm_ways_used(unsigned *live)
{
	char buf[128], *p;
	unsigned used, n;

	if (cfl_read_file(WAYS_FILE, buf, sizeof(buf)) < 0 || !(p = strstr(buf, "used_way_mask=")) ||
	    sscanf(p, "used_way_mask=%x live_handles=%u", &used, &n) != 2)
		return -1;
	if (live)
		*live = n;
	return (int)used;
}

long long spm_counter(const char *key)
{
	return cfl_kv(DCF, key, -1);
}

long long kcf_counter(const char *name)
{
	char path[96];

	snprintf(path, sizeof(path), KCF "%s", name);
	return cfl_kv(path, NULL, -1);
}
