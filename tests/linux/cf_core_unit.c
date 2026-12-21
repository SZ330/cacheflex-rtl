/*
 * Host unit test of the /dev/cacheflex policy core (linux/driver/cf_core.c), the
 * same source the guest module links.  Exits 0 when every check passes and prints
 * one "ok"/"FAIL" line per check (tests/linux/test_cf_core.py runs it).
 */
#include <stdio.h>
#include <string.h>

#include "cf_core.h"

static int failures;

#define CHECK(cond, ...)                                        \
	do {                                                    \
		if (cond) {                                     \
			printf("ok   ");                        \
		} else {                                        \
			printf("FAIL ");                        \
			failures++;                             \
		}                                               \
		printf(__VA_ARGS__);                            \
		printf("\n");                                   \
	} while (0)

static const struct cfc_geom ref = { 8, 65536, 1, 7, 4 };

int main(void)
{
	static struct cfc_state s;
	struct cfc_geom g = ref;
	struct cfc_handle *h1, *h2, *h3, *hx;
	cfc_u64 v1, v2, lo, hi, res[3] = { 0, 0, 0 };
	cfc_u32 mask;
	int err;

	/* geometry */
	CHECK(cfc_init(&s, &ref) == 0, "reference geometry 8 ways x 64 KiB accepted");
	CHECK(s.spm_way_mask == 0xfe, "way 0 stays normal (min_normal_ways=1): spm_way_mask=0x%02x", s.spm_way_mask);
	CHECK(s.g.quota_ways == 4, "quota_ways=4 kept");
	g.min_normal_ways = 8;
	CHECK(cfc_init(&s, &g) == -EINVAL, "min_normal_ways == l2_ways rejected");
	g = ref;
	g.quota_ways = 99;
	cfc_init(&s, &g);
	CHECK(s.g.quota_ways == 7, "quota capped at the 7 convertible ways");

	/* version word (EPROTO, LNX-T16) */
	CHECK(cfc_check_version(0x00010000u) == 0, "uapi 1.0 accepted");
	CHECK(cfc_check_version(0x00010001u) == -EPROTO, "newer minor 1.1 -> EPROTO");
	CHECK(cfc_check_version(0x00020000u) == -EPROTO, "major 2 -> EPROTO");
	CHECK(cfc_check_version(0x00000000u) == -EPROTO, "major 0 -> EPROTO");
	CHECK(cfc_check_version(0xffffffffu) == -EPROTO, "garbage -> EPROTO");
	CHECK(cfc_reserved_zero(res, 3) == 0, "zero reserved words accepted");
	res[2] = 1;
	CHECK(cfc_reserved_zero(res, 3) == -EINVAL, "non-zero reserved word -> EINVAL");

	/* allocation, quota, windows */
	cfc_init(&s, &ref);
	CHECK(cfc_alloc(&s, 0x100, 7, 0, 0, &hx) == -EINVAL && !hx, "zero bytes -> EINVAL");
	CHECK(cfc_alloc(&s, 0x100, 7, 1, 64, &hx) == -EINVAL, "unknown alloc flag -> EINVAL");
	CHECK(cfc_alloc(&s, 0x100, 7, 0, 8ull * 65536 + 1, &hx) == -EINVAL, "larger than the SPM namespace -> EINVAL");
	CHECK(cfc_alloc(&s, 0x100, 7, 0, 5ull * 65536, &hx) == -ENOSPC, "5 ways > quota 4 -> ENOSPC");
	err = cfc_alloc(&s, 0x100, 7, 0, 100, &h1);
	CHECK(err == 0 && h1 && h1->first_way == 1 && h1->nways == 1, "100 B -> one way, first convertible way 1");
	CHECK(h1->win == 128, "window rounded up to 64 B slots (128)");
	CHECK(cfc_handle_base(&s, h1) == 65536, "spm_base = way 1 * 64 KiB");
	v1 = cfc_handle_value(&s, h1);
	CHECK((v1 & 0xffffffffu) == 1 && (v1 >> 32) == h1->gen && h1->gen, "handle = gen << 32 | (index + 1)");
	err = cfc_alloc(&s, 0x100, 7, 0, 3ull * 65536, &h2);
	CHECK(err == 0 && h2->first_way == 2 && h2->nways == 3, "second allocation contiguous: ways 2..4");
	CHECK(cfc_alloc(&s, 0x100, 7, 0, 1, &hx) == -ENOSPC, "process at quota (4 ways) -> ENOSPC");
	cfc_tgid_span(&s, 7, &lo, &hi);
	CHECK(lo == 65536 && hi == 5 * 65536ull, "process window [64 KiB, 320 KiB)");
	CHECK(cfc_count(&s, 0x100, 0, &mask) == 2 && mask == 0x1e, "owner holds 2 handles, ways 0x1e");

	/* another process: never inside the first process's span, never over the total */
	err = cfc_alloc(&s, 0x200, 9, 0, 3ull * 65536, &h3);
	CHECK(err == 0 && h3->first_way == 5, "second process gets ways 5..7");
	CHECK(cfc_alloc(&s, 0x200, 9, 0, 65536, &hx) == -ENOSPC, "all 7 convertible ways used -> ENOSPC");
	CHECK(s.used_way_mask == 0xfe, "never overcommitted: used 0x%02x", s.used_way_mask);

	/* handles are per owner; stale generations are EBADF */
	CHECK(cfc_lookup(&s, 0x100, v1, &err) == h1 && !err, "owner looks its handle up");
	CHECK(!cfc_lookup(&s, 0x200, v1, &err) && err == -EBADF, "other description's handle -> EBADF");
	CHECK(!cfc_lookup(&s, 0x100, 0, &err) && err == -EBADF, "handle 0 -> EBADF");
	CHECK(!cfc_lookup(&s, 0x100, 65ull | (1ull << 32), &err) && err == -EBADF, "index out of range -> EBADF");
	CHECK(!cfc_lookup(&s, 0x100, v1 & 0xffffffffu, &err) && err == -EBADF, "generation 0 -> EBADF");
	cfc_release(&s, h1);
	CHECK(!cfc_lookup(&s, 0x100, v1, &err) && err == -EBADF, "released handle is stale -> EBADF");
	CHECK(s.used_way_mask == 0xfc, "way 1 free again");
	err = cfc_alloc(&s, 0x100, 7, 0, 64, &h1);
	v2 = cfc_handle_value(&s, h1);
	CHECK(err == 0 && (v2 & 0xffffffffu) == (v1 & 0xffffffffu) && v2 != v1, "slot reuse gets a new generation");
	CHECK(!cfc_lookup(&s, 0x100, v1, &err) && err == -EBADF, "old generation stays stale after reuse");

	/* a hole inside a process span is not given to another process */
	cfc_init(&s, &ref);
	cfc_alloc(&s, 0x100, 7, 0, 65536, &h1);	/* way 1 */
	cfc_alloc(&s, 0x100, 7, 0, 65536, &h2);	/* way 2 */
	cfc_alloc(&s, 0x100, 7, 0, 65536, &h3);	/* way 3 */
	cfc_release(&s, h2);			/* hole at way 2 inside [1, 3] */
	err = cfc_alloc(&s, 0x200, 9, 0, 65536, &hx);
	CHECK(err == 0 && hx->first_way == 4, "foreign process skips the hole: way %u", hx ? hx->first_way : 99);
	err = cfc_alloc(&s, 0x100, 7, 0, 65536, &h2);
	CHECK(err == 0 && h2->first_way == 2, "owner may refill its own hole");

	/* copy window and alignment (spm.access) */
	cfc_init(&s, &ref);
	cfc_alloc(&s, 0x100, 7, 0, 4096, &h1);
	CHECK(cfc_check_copy(h1, 0, 0x1000, 4096) == 0, "full window copy accepted");
	CHECK(cfc_check_copy(h1, 64, 0x1000, 4032) == 0, "tail copy accepted");
	CHECK(cfc_check_copy(h1, 64, 0x1000, 4096) == -EINVAL, "copy past the window -> EINVAL");
	CHECK(cfc_check_copy(h1, 4096, 0x1000, 64) == -EINVAL, "offset at the bound -> EINVAL");
	CHECK(cfc_check_copy(h1, 32, 0x1000, 64) == -EINVAL, "spm_off %% 64 != 0 -> EINVAL");
	CHECK(cfc_check_copy(h1, 0, 0x1020, 64) == -EINVAL, "user_addr %% 64 != 0 -> EINVAL");
	CHECK(cfc_check_copy(h1, 0, 0x1000, 0) == -EINVAL, "zero bytes -> EINVAL");
	CHECK(cfc_check_copy(h1, 0, 0x1000, 100) == -EINVAL, "bytes %% 64 != 0 -> EINVAL");
	CHECK(cfc_check_copy(h1, 0xffffffffffffffc0ull, 0x1000, 128) == -EINVAL, "offset overflow -> EINVAL");
	CHECK(cfc_check_copy(h1, 0, 0xffffffffffffffc0ull, 128) == -EFAULT, "user range wraps -> EFAULT");

	/* handle table exhaustion */
	g = ref;
	g.way_bytes = 64;	/* tiny ways so 64 handles fit the way budget check order */
	cfc_init(&s, &g);
	for (err = 0, mask = 0; mask < 7 && !err; mask++)
		err = cfc_alloc(&s, 0x100 + mask, 100 + mask, 0, 64, &hx);
	CHECK(!err && cfc_alloc(&s, 0x300, 300, 0, 64, &hx) == -ENOSPC, "8th process with no free way -> ENOSPC");

	printf("%s: %d failure(s)\n", failures ? "FAIL" : "PASS", failures);
	return failures ? 1 : 0;
}
