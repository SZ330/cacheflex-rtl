# shellcheck shell=bash
# cf_domain_check <name> <preflight pytest target> <domain tests dir> <gates> <source dir>...
# Shared body of check_{sw,rtl,linux,host_sw,fpga}.sh: real pytest preflight, then the domain suite.
# Fails closed: the check exits 0 only when the preflight passes AND the domain suite exists and at
# least one domain test passes with none failing.  A missing domain suite exits 3 (NOT_RUN: the gates
# are unimplemented, never PASS); preflight or domain test failures exit 1.
CF_EXIT_NOT_RUN=3

cf_domain_check() {
  local name="$1" pre="$2" tdir="$3" gates="$4"; shift 4
  local fail=0
  cd "${CF_ROOT}" || return 1
  cf_log "-- preflight: ${pre}"
  cf_pytest "${pre}" || fail=1
  cf_log "-- domain tests: ${tdir}"
  if cf_has_tests "${tdir}"; then
    cf_pytest_strict "${tdir}" || fail=1
  else
    [ "$fail" -eq 0 ] || cf_die "${name} preflight FAILED"
    printf '[%s] NOT_RUN: %s gates %s have no domain tests (%s/test_*.py missing; sources: %s); preflight passed, refusing to report PASS\n' \
      "${CF_CHECK_NAME:-cacheflex}" "${name}" "${gates}" "${tdir}" "$*" >&2
    exit "${CF_EXIT_NOT_RUN}"
  fi
  [ "$fail" -eq 0 ] || cf_die "${name} check FAILED"
  cf_log "PASS: ${name} preflight + domain tests (${tdir})"
}
