/*
 * cf_fp16.h - IEEE binary16 <-> binary32 conversions in pure integer C.
 *
 * Guest objects are compiled with -march=rv64imafdv (no Zfh/Zfhmin, CC-T10), so FP16 values live
 * in uint16_t buffers and scalar conversions are done bit-exactly here (round-to-nearest-even,
 * subnormals, Inf/NaN).  Used by the generators, oracles and verifiers - never in a kernel ROI.
 */
#ifndef CF_FP16_H
#define CF_FP16_H

#include <stdint.h>

static inline uint32_t cf_f32_bits(float f) {
  uint32_t u;
  __builtin_memcpy(&u, &f, sizeof(u));
  return u;
}

static inline float cf_bits_f32(uint32_t u) {
  float f;
  __builtin_memcpy(&f, &u, sizeof(f));
  return f;
}

static inline uint16_t cf_f32_to_f16(float f) {
  uint32_t x = cf_f32_bits(f);
  uint32_t sign = (x >> 16) & 0x8000u, exp = (x >> 23) & 0xFFu, mant = x & 0x7FFFFFu;
  int e;
  if (exp == 0xFFu) return (uint16_t)(sign | 0x7C00u | (mant ? (0x200u | (mant >> 13)) : 0u));
  e = (int)exp - 127 + 15;
  if (e >= 31) return (uint16_t)(sign | 0x7C00u);
  if (e <= 0) {
    uint32_t full, half, rem, mid;
    unsigned shift;
    if (e < -10) return (uint16_t)sign;
    full = mant | 0x800000u;
    shift = (unsigned)(14 - e);
    half = full >> shift;
    rem = full & ((1u << shift) - 1u);
    mid = 1u << (shift - 1u);
    if (rem > mid || (rem == mid && (half & 1u))) half++;
    return (uint16_t)(sign | half);
  } else {
    uint32_t h = sign | ((uint32_t)e << 10) | (mant >> 13), rem = mant & 0x1FFFu;
    if (rem > 0x1000u || (rem == 0x1000u && (h & 1u))) h++; /* carry may round up to Inf: correct */
    return (uint16_t)h;
  }
}

static inline float cf_f16_to_f32(uint16_t h) {
  uint32_t sign = ((uint32_t)h & 0x8000u) << 16, exp = ((uint32_t)h >> 10) & 0x1Fu, mant = (uint32_t)h & 0x3FFu;
  uint32_t x;
  if (exp == 0x1Fu) {
    x = sign | 0x7F800000u | (mant << 13);
  } else if (exp == 0u) {
    if (!mant) {
      x = sign;
    } else {
      int e = -1;
      do {
        mant <<= 1;
        e++;
      } while (!(mant & 0x400u));
      mant &= 0x3FFu;
      x = sign | ((uint32_t)(127 - 15 - e) << 23) | (mant << 13);
    }
  } else {
    x = sign | ((exp + 112u) << 23) | (mant << 13);
  }
  return cf_bits_f32(x);
}

static inline double cf_f16_to_f64(uint16_t h) { return (double)cf_f16_to_f32(h); }

/* Direct binary64 -> binary16 RNE (no double rounding through binary32): the oracle's FP16 output. */
static inline uint16_t cf_f64_to_f16(double d) {
  uint64_t x;
  uint32_t sign, exp;
  uint64_t mant;
  int e;
  __builtin_memcpy(&x, &d, sizeof(x));
  sign = (uint32_t)(x >> 48) & 0x8000u;
  exp = (uint32_t)(x >> 52) & 0x7FFu;
  mant = x & 0xFFFFFFFFFFFFFull;
  if (exp == 0x7FFu) return (uint16_t)(sign | 0x7C00u | (mant ? (0x200u | (uint32_t)(mant >> 42)) : 0u));
  e = (int)exp - 1023 + 15;
  if (e >= 31) return (uint16_t)(sign | 0x7C00u);
  if (e <= 0) {
    uint64_t full, half, rem, mid;
    unsigned shift;
    if (e < -10) return (uint16_t)sign;
    full = mant | (1ull << 52);
    shift = (unsigned)(43 - e);
    half = full >> shift;
    rem = full & ((1ull << shift) - 1u);
    mid = 1ull << (shift - 1u);
    if (rem > mid || (rem == mid && (half & 1u))) half++;
    return (uint16_t)(sign | (uint32_t)half);
  } else {
    uint32_t h = sign | ((uint32_t)e << 10) | (uint32_t)(mant >> 42);
    uint64_t rem = mant & ((1ull << 42) - 1u);
    if (rem > (1ull << 41) || (rem == (1ull << 41) && (h & 1u))) h++;
    return (uint16_t)h;
  }
}
static inline int cf_f16_is_finite(uint16_t h) { return (h & 0x7C00u) != 0x7C00u; }

#endif /* CF_FP16_H */
