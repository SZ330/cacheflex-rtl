/*
 * Host driver for sw/linux/include/cf_fp16_inline.h (tests/linux/test_guest_numerics.py).
 *   fp16_conv d2h   stdin: one binary64 bit pattern (hex) per line -> stdout: FP16 bits (hex)
 *   fp16_conv h2f   stdout: binary32 bits (hex) of every FP16 pattern 0x0000..0xffff
 */
#include <stdio.h>
#include <string.h>

#include "cf_fp16_inline.h"

int main(int argc, char **argv)
{
	if (argc == 2 && !strcmp(argv[1], "d2h")) {
		unsigned long long b;
		double x;

		while (scanf("%llx", &b) == 1) {
			memcpy(&x, &b, sizeof(x));
			printf("%04x\n", cf_f64_to_fp16(x));
		}
		return 0;
	}
	if (argc == 2 && !strcmp(argv[1], "h2f")) {
		unsigned h;
		uint32_t u;
		float f;

		for (h = 0; h < 0x10000; h++) {
			f = cf_fp16_to_f32((uint16_t)h);
			memcpy(&u, &f, sizeof(u));
			printf("%08x\n", u);
		}
		return 0;
	}
	fprintf(stderr, "usage: fp16_conv d2h|h2f\n");
	return 2;
}
