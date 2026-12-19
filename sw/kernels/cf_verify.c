/*
 * cf_verify.c - SW-009 numerical verification against an independent FP64 oracle.
 * Thresholds, the relative guard and the input ranges come from contracts/interface_registry.json
 * (numerical_tolerances) through the build-generated cf_registry_gen.h; nothing is restated here.
 */
#include "cf_fp16.h"
#include "cf_kernels.h"
#include "cf_registry_gen.h"

static double dabs(double x) { return x < 0 ? -x : x; }
static double dmax(double a, double b) { return a > b ? a : b; }

const char *cf_tol_policy_name(cf_tol_policy_t p) {
  switch (p) {
  case CF_TOL_EXACT_BITWISE: return CF_TOL_EXACT_BITWISE_NAME;
  case CF_TOL_FP32_WIDENING: return CF_TOL_FP32_WIDENING_OR_SMALL_K_NAME;
  case CF_TOL_FP16_ACCUM: return CF_TOL_FP16_ACCUM_LARGE_K_NAME;
  default: return "?";
  }
}

void cf_check_init(cf_check_t *c, cf_tol_policy_t p, size_t K) {
  __builtin_memset(c, 0, sizeof(*c));
  c->policy = p;
  c->guard = CF_TOL_REL_GUARD;
  switch (p) {
  case CF_TOL_EXACT_BITWISE:
    c->atol = CF_TOL_EXACT_BITWISE_ATOL;
    c->rtol = CF_TOL_EXACT_BITWISE_RTOL;
    c->frob_max = CF_TOL_EXACT_BITWISE_FROB_MAX;
    break;
  case CF_TOL_FP32_WIDENING:
    c->atol = CF_TOL_FP32_WIDENING_OR_SMALL_K_ATOL;
    c->rtol = CF_TOL_FP32_WIDENING_OR_SMALL_K_RTOL;
    c->frob_max = CF_TOL_FP32_WIDENING_OR_SMALL_K_FROB_MAX;
    break;
  default:
    c->atol = CF_TOL_FP16_ACCUM_LARGE_K_ATOL_COEFFICIENT *
              __builtin_sqrt((double)K / (double)CF_TOL_FP16_ACCUM_LARGE_K_ATOL_K_REF);
    c->rtol = CF_TOL_FP16_ACCUM_LARGE_K_RTOL;
    c->frob_max = CF_TOL_FP16_ACCUM_LARGE_K_FROB_MAX;
    break;
  }
}

void cf_check_add(cf_check_t *c, uint16_t out, double ref) {
  double v, diff, mag;
  c->n++;
  if (!cf_f16_is_finite(out)) {
    c->nan_inf++;
    c->failing++;
    return;
  }
  v = cf_f16_to_f64(out);
  diff = dabs(v - ref);
  mag = dmax(dabs(ref), c->guard);
  c->abs_err = dmax(c->abs_err, diff);
  c->rel_err = dmax(c->rel_err, diff / mag);
  c->diff_sq += diff * diff;
  c->ref_sq += ref * ref;
  if (!(diff <= c->atol + c->rtol * mag)) c->failing++;
}

void cf_check_add_exact(cf_check_t *c, uint16_t out, uint16_t ref) {
  double r = cf_f16_to_f64(ref);
  c->n++;
  if (!cf_f16_is_finite(out)) c->nan_inf++;
  if (out != ref) {
    double diff = cf_f16_is_finite(out) ? dabs(cf_f16_to_f64(out) - r) : 1.0;
    c->failing++;
    c->abs_err = dmax(c->abs_err, diff);
    c->rel_err = dmax(c->rel_err, diff / dmax(dabs(r), c->guard));
    c->diff_sq += diff * diff;
  }
  c->ref_sq += r * r;
}

void cf_check_finish(cf_check_t *c) {
  c->frob = __builtin_sqrt(c->diff_sq) / dmax(__builtin_sqrt(c->ref_sq), c->guard);
  c->pass = c->n > 0 && c->failing == 0 && c->nan_inf == 0 && c->frob <= c->frob_max;
}
