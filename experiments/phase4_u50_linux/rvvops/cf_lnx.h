/* bare-metal stand-in for sw/linux/include/cf_lnx.h: one console line, one check and one progress value per cfl_check() */
#pragma once
#include "p1_rt.h"
static inline int rvvops_strcmp(const char *a, const char *b)
{
	while (*a && *a == *b)
		a++, b++;
	return *a - *b;
}
#define strcmp rvvops_strcmp
#define cfl_check(test, name, ok, ...) \
	do { \
		const int ok_ = (ok); \
		static uint64_t n_; \
		P1_CHECK(ok_, "%s", name); \
		p1_printf("[rvvops] %s %s\n", name, ok_ ? "PASS" : "FAIL"); \
		p1_set_progress(__LINE__ * 16 + ++n_); \
	} while (0)
#define cfl_kv(file, key, none) (VLEN_BITS / 8)
#define cfl_result(test) p1_finish("rvvops")
