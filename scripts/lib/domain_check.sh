# shellcheck shell=bash
# Shared body of check_{sw,rtl,linux,host_sw,fpga}.sh: real pytest preflight, then the domain suite.
#
# cf_domain_check <name> <preflight pytest target> <domain tests dir> <gates> <source dir>...
#   Strict gate (rtl, linux: their sources include pinned submodules that always exist).  Exits 0 only
#   when the preflight passes AND the domain suite exists with at least one passing test and none
#   failing.  A missing domain suite exits 3 (NOT_RUN: the gates are unimplemented, never PASS);
#   preflight or domain test failures exit 1.
#
# cf_domain_check_bootstrap <same arguments>
#   Gate for domains whose sources live only in parent-owned directories (sw/, host/, fpga/).  Same as
#   cf_domain_check once a source directory or the domain suite exists, so sources without tests still
#   exit 3.  While neither exists the domain has not started: a passing preflight exits 0 and the domain
#   gates are reported NOT_RUN, with no PASS claimed for them.
CF_EXIT_NOT_RUN=3

_cf_domain_check() {
  local bootstrap="$1" name="$2" pre="$3" tdir="$4" gates="$5"; shift 5
  local fail=0 src started=0
  cd "${CF_ROOT}" || return 1
  cf_log "-- preflight: ${pre}"
  cf_pytest "${pre}" || fail=1
  cf_log "-- domain tests: ${tdir}"
  if cf_has_tests "${tdir}"; then
    cf_pytest_strict "${tdir}" || fail=1
    [ "$fail" -eq 0 ] || cf_die "${name} check FAILED"
    cf_log "PASS: ${name} preflight + domain tests (${tdir})"
    return 0
  fi
  [ "$fail" -eq 0 ] || cf_die "${name} preflight FAILED"
  for src in "$@"; do
    [ -e "${CF_ROOT}/${src}" ] && started=1
  done
  if [ "$bootstrap" -eq 1 ] && [ "$started" -eq 0 ]; then
    cf_log "PASS: ${name} preflight only; domain gates ${gates} NOT_RUN (domain not started: no $* sources" \
      "and no ${tdir}; no PASS claimed for these gates)"
    return 0
  fi
  printf '[%s] NOT_RUN: %s gates %s have no domain tests (%s/test_*.py missing; sources: %s); preflight passed, refusing to report PASS\n' \
    "${CF_CHECK_NAME:-cacheflex}" "${name}" "${gates}" "${tdir}" "$*" >&2
  exit "${CF_EXIT_NOT_RUN}"
}

cf_domain_check() {
  _cf_domain_check 0 "$@"
}

cf_domain_check_bootstrap() {
  _cf_domain_check 1 "$@"
}
