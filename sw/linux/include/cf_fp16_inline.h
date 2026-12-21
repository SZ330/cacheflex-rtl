/*
 * FP16 <-> binary32/64 conversions shared by libcacheflex and the test programs
 * (bit-exact with tests/oracle/cforacle/numerics.py float_to_fp16 / fp16_to_float).
 * Header-only so libcacheflex.so exports no helper symbols.
 */
#ifndef CF_FP16_INLINE_H
#define CF_FP16_INLINE_H

#include <stdint.h>
#include <string.h>

/* IEEE binary16, round to nearest, ties to even */
static inline uint16_t cf_f64_to_fp16(double x)
{
	uint64_t b, full, q, rem, half;
	uint16_t sign;
	int e, shift, hexp;

	memcpy(&b, &x, sizeof(b));
	sign = (uint16_t)((b >> 48) & 0x8000);
	if (((b >> 52) & 0x7ff) == 0x7ff)
		return sign | 0x7c00 | ((b & ((1ull << 52) - 1)) ? 0x200 : 0);
	if (((b >> 52) & 0x7ff) == 0)
		return sign;	/* FP64 zero / subnormal: far below the FP16 range */
	e = (int)((b >> 52) & 0x7ff) - 1023;
	if (e > 15)
		return sign | 0x7c00;
	full = (b & ((1ull << 52) - 1)) | (1ull << 52);
	if (e >= -14) {
		shift = 42;
		hexp = e + 15;
	} else {
		shift = 42 + (-14 - e);
		hexp = 0;
		if (shift > 60)
			return sign;
	}
	q = full >> shift;
	rem = full & ((1ull << shift) - 1);
	half = 1ull << (shift - 1);
	if (rem > half || (rem == half && (q & 1)))
		q++;
	if (hexp) {
		if (q >= 2048) {
			q >>= 1;
			if (++hexp >= 31)
				return sign | 0x7c00;
		}
		return sign | (uint16_t)(hexp << 10) | (uint16_t)(q & 0x3ff);
	}
	return sign | (uint16_t)q;	/* q == 1024 is the smallest normal, encoded alike */
}

static inline float cf_fp16_to_f32(uint16_t h)
{
	uint32_t s = (uint32_t)(h & 0x8000) << 16, e = (h >> 10) & 0x1f, m = h & 0x3ff, u;
	float f;

	if (e == 0x1f) {
		u = s | 0x7f800000 | (m << 13);
	} else if (e) {
		u = s | ((e + 112) << 23) | (m << 13);
	} else if (m) {	/* subnormal: renormalise */
		e = 113;
		while (!(m & 0x400)) {
			m <<= 1;
			e--;
		}
		u = s | (e << 23) | ((m & 0x3ff) << 13);
	} else {
		u = s;
	}
	memcpy(&f, &u, sizeof(f));
	return f;
}

#endif /* CF_FP16_INLINE_H */
