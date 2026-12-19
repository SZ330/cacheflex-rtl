# shellcheck shell=bash
# cf_domain_check <name> <preflight pytest target> <domain tests dir> <gates> <source dir>...
# Shared body of check_{sw,rtl,linux,host_sw,fpga}.sh: real pytest preflight, then the domain suite
# once the domain exists.  Unimplemented gates are reported NOT_RUN, never PASS.
cf_domain_check() {
  local name="$1" pre="$2" tdir="$3" gates="$4"; shift 4
  local fail=0
  cd "${CF_ROOT}" || return 1
  cf_log "-- preflight: ${pre}"
  cf_pytest "${pre}" || fail=1
  cf_log "-- domain tests"
  cf_domain_tests "${name}" "${tdir}" "$@" || fail=1
  [ "$fail" -eq 0 ] || cf_die "${name} check FAILED"
  if [ -d "${tdir}" ] && compgen -G "${tdir}/test_*.py" >/dev/null; then
    cf_log "PASS: ${name} preflight + domain tests"
  else
    cf_log "PREFLIGHT_OK: ${name} preflight tests passed; gates ${gates} are NOT_RUN (no PASS claimed)"
  fi
}
