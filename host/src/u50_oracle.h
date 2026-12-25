/* u50_oracle.h - independent host oracle over the raw results of a guest program (HOST-ORACLE-01). */
#ifndef U50_ORACLE_H
#define U50_ORACLE_H

#include "u50_internal.h"

#ifdef __cplusplus
extern "C" {
#endif

typedef struct u50_oracle_in {
    const uint8_t *image; /* downloaded "CFRB" result image (host/include/u50_result_fmt.h) */
    size_t bytes;         /* bytes downloaded; the image may be shorter */
    uint32_t vlen_bits;   /* VLEN the image must have been produced at (0: not checked) */
    int variant;          /* 0 BL, 1 CF, -1 not checked */
    const char *require;  /* comma-separated section names (or prefixes up to a '_') that must be present */
} u50_oracle_in_t;

/* Recompute every section of the image and compare it with the registry's SW-009 policies.  Returns 1 PASS,
 * 0 FAIL.  *report (always set) is an object with "correctness" and "workload" (receipt fields), "sections"
 * (one entry per section) and "error" (null or the reason a malformed / incomplete image was rejected).
 * Nothing in the image is trusted: offsets, sizes and shapes are bounds-checked, operands are regenerated
 * from the canonical seed, and sampled or missing sections fail. */
int u50_oracle_check(const u50_oracle_in_t *in, u50_json_t **report);

/* exact FP16 fused multiply-add of raw bit patterns, op U50_FMA_*, RISC-V rounding / NaN rules (RNE) */
uint16_t u50_oracle_fma16(unsigned op, uint16_t a, uint16_t b, uint16_t c);
double u50_oracle_f16_value(uint16_t h);
uint16_t u50_oracle_round_f16(double v); /* RNE, v finite */

#ifdef __cplusplus
}
#endif

#endif /* U50_ORACLE_H */
