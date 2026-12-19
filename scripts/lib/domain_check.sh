# shellcheck shell=bash
# Shared body of check_{sw,rtl,linux,host_sw,fpga}.sh: real pytest preflight, then the domain suite.
#
# cf_domain_check <name> <preflight pytest target> <domain tests dir> <gates> <source dir>...
#   For domains whose sources live only in parent-owned directories (sw/, host/, fpga/).
# cf_domain_check_pinned <same arguments>
#   For domains that also own sources inside pinned submodules (rtl, linux); those must match the frozen
#   Phase-0 baseline in contracts/domain_baseline.json (scripts/lib/domain_state.py).
#
# Once the domain suite exists the check exits 0 only when the preflight passes AND at least one domain
# test passes with none failing (otherwise exit 1).  Without a suite:
#   * domain started (a source dir exists, or a pinned source differs from the baseline or cannot be
#     verified): exit 3 (NOT_RUN: the gates are unimplemented, never PASS), so sources without tests
#     fail closed;
#   * domain not started: a passing preflight exits 0 and the domain gates are reported NOT_RUN, with no
#     PASS claimed for them.
# A failing preflight always exits 1.
CF_EXIT_NOT_RUN=3
_CF_DOMAIN_LIB="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

_cf_domain_check() {
  local pinned="$1" name="$2" pre="$3" tdir="$4" gates="$5"; shift 5
  local fail=0 state rc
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
  state="$(cf_python "${_CF_DOMAIN_LIB}/domain_state.py" --root "${CF_ROOT}" --domain "${name}" --dirs "$@" \
    ${pinned:+--baseline-required})"
  rc=$?
  cf_log "${state}"
  if [ "$rc" -eq 0 ]; then
    cf_log "PASS: ${name} preflight only; domain gates ${gates} NOT_RUN (domain not started; no ${tdir};" \
      "no PASS claimed for these gates)"
    return 0
  fi
  printf '[%s] NOT_RUN: %s gates %s have no domain tests (%s/test_*.py missing; sources: %s); preflight passed, refusing to report PASS\n' \
    "${CF_CHECK_NAME:-cacheflex}" "${name}" "${gates}" "${tdir}" "$*" >&2
  exit "${CF_EXIT_NOT_RUN}"
}

cf_domain_check() {
  _cf_domain_check "" "$@"
}

cf_domain_check_pinned() {
  _cf_domain_check 1 "$@"
}
