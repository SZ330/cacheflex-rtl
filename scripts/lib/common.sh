# shellcheck shell=bash
# Shared helpers for scripts/check_*.sh and scripts/run_*.sh (source, do not execute).
#
# Server safety (BUILD_REPRO_SPEC): bounded parallelism and a project TMPDIR.  Nothing is
# installed: pytest is discovered among interpreters already present on the server.

CF_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
export CF_ROOT

# TMPDIR must live on /data2 (never the small system /tmp).
if [ -z "${TMPDIR:-}" ] || [ "${TMPDIR}" = "/tmp" ] || [ "${TMPDIR#/tmp/}" != "${TMPDIR}" ]; then
  export TMPDIR=/workspace/tmp
fi
mkdir -p "${TMPDIR}" 2>/dev/null || true
export SBT_OPTS="-Xmx8g -Xss8m"
# Never unbounded: clamp OCELOT_JOBS / CF_JOBS to 1..8.
cf_clamp_jobs() {
  local j="${1:-8}"
  case "$j" in ''|*[!0-9]*) j=8 ;; esac
  [ "$j" -lt 1 ] && j=1
  [ "$j" -gt 8 ] && j=8
  echo "$j"
}
OCELOT_JOBS="$(cf_clamp_jobs "${OCELOT_JOBS:-8}")"
CF_JOBS="$(cf_clamp_jobs "${CF_JOBS:-8}")"
export OCELOT_JOBS CF_JOBS

export PYTHONDONTWRITEBYTECODE=1
export PYTHONNOUSERSITE=1

cf_log()  { printf '[%s] %s\n' "${CF_CHECK_NAME:-cacheflex}" "$*"; }
cf_warn() { printf '[%s] WARN: %s\n' "${CF_CHECK_NAME:-cacheflex}" "$*" >&2; }
cf_die()  { printf '[%s] FAIL: %s\n' "${CF_CHECK_NAME:-cacheflex}" "$*" >&2; exit 1; }

# Interpreters that already exist on this server, in preference order.  Override with
# CF_PYTEST_PYTHON=/path/to/python3 (must already provide pytest).
cf_python_candidates() {
  [ -n "${CF_PYTEST_PYTHON:-}" ] && echo "${CF_PYTEST_PYTHON}"
  command -v python3 2>/dev/null
  command -v python3.11 2>/dev/null
  command -v python3.12 2>/dev/null
  command -v python3.13 2>/dev/null
  local p
  for p in /opt/eda_tools/cadence/IC251/tools.lnx86/atlas/python3.12/bin/python3 \
           /opt/eda_tools/cadence/*/tools.lnx86/atlas/python3*/bin/python3 \
           /opt/eda_tools/cadence/*/tools.lnx86/voltus_components/xp_services/python3*/bin/python3; do
    [ -x "$p" ] && echo "$p"
  done
}

# Prints the first interpreter (>= 3.8) that can import pytest; returns 1 if none.
cf_find_pytest_python() {
  local py
  while IFS= read -r py; do
    [ -n "$py" ] || continue
    if env -u PYTHONPATH -u PYTHONHOME "$py" -c \
        'import sys, pytest; sys.exit(0 if sys.version_info >= (3, 8) else 1)' >/dev/null 2>&1; then
      echo "$py"
      return 0
    fi
  done < <(cf_python_candidates | awk '!seen[$0]++')
  return 1
}

# cf_pytest <pytest args...>: run real pytest; fails closed if pytest is unavailable or
# collects nothing (pytest exit 5).
cf_pytest() {
  local py rc
  if ! py="$(cf_find_pytest_python)"; then
    cf_warn "no interpreter with pytest found (set CF_PYTEST_PYTHON); refusing to report PASS"
    return 2
  fi
  cf_log "pytest via ${py} ($(env -u PYTHONPATH -u PYTHONHOME "$py" -c 'import pytest,sys;print("pytest",pytest.__version__,"python",sys.version.split()[0])'))"
  (cd "${CF_ROOT}" && env -u PYTHONPATH -u PYTHONHOME "$py" -m pytest -p no:cacheprovider -rs -q "$@")
  rc=$?
  if [ "$rc" -eq 5 ]; then
    cf_warn "pytest collected no tests"
  fi
  return "$rc"
}

# Host python for generator / audit scripts (stdlib only).
cf_python() {
  local py
  py="$(command -v python3 || true)"
  [ -n "$py" ] || cf_die "python3 not found"
  env -u PYTHONPATH -u PYTHONHOME "$py" "$@"
}

# cf_domain_tests <name> <test dir> <source dir>...: run domain tests when present; a domain
# with sources but no tests fails closed.  Prints NOT_RUN when the domain does not exist yet.
cf_domain_tests() {
  local name="$1" tdir="$2"; shift 2
  local src have_src=0
  for src in "$@"; do
    [ -e "${CF_ROOT}/${src}" ] && have_src=1
  done
  if [ -d "${CF_ROOT}/${tdir}" ] && compgen -G "${CF_ROOT}/${tdir}/test_*.py" >/dev/null; then
    cf_log "${name}: running domain tests in ${tdir}"
    cf_pytest "${tdir}"
    return $?
  fi
  if [ "$have_src" -eq 1 ]; then
    cf_warn "${name}: sources exist ($*) but ${tdir}/test_*.py is missing"
    return 1
  fi
  cf_log "${name}: NOT_RUN (no ${name} sources or ${tdir} yet; no PASS claimed for this gate)"
  return 0
}
