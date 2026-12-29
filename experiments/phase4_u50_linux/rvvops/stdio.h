/* bare-metal stand-in for the C library in linux/rvv/src/cf_rvvops_test.c: the first difference goes straight to the console */
#pragma once
#include <stddef.h>
#include "p1_rt.h"
#define setvbuf(...) ((void)0)
#define snprintf(msg, len, ...) (p1_printf(__VA_ARGS__), p1_printf("\n"), (msg)[0] = '!', (msg)[1] = 0)
