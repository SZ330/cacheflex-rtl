# shellcheck shell=bash
# Shared helpers for scripts/check_*.sh and scripts/run_*.sh (source this file; do not execute it).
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

_cf_py_has_pytest() {
  env -u PYTHONPATH -u PYTHONHOME "$1" -c \
    'import sys, pytest; sys.exit(0 if sys.version_info >= (3, 8) else 1)' >/dev/null 2>&1
}

# cf_find_pytest: sets the array CF_PYTEST_CMD to the first local pytest runner; returns 1 if none.
# Order: CF_PYTEST_PYTHON (authoritative when set: python >= 3.8 that imports pytest), python3 -m pytest
# (then python3.13/3.12/3.11), a pytest executable on PATH, then Python interpreters bundled with the EDA
# tools already on this server.  Nothing is installed and no network access is needed.
cf_find_pytest() {
  local py exe
  CF_PYTEST_CMD=()
  if [ -n "${CF_PYTEST_PYTHON:-}" ]; then
    if _cf_py_has_pytest "${CF_PYTEST_PYTHON}"; then
      CF_PYTEST_CMD=("${CF_PYTEST_PYTHON}" -m pytest)
      return 0
    fi
    cf_warn "CF_PYTEST_PYTHON=${CF_PYTEST_PYTHON} is not a python >= 3.8 that can import pytest"
    return 1
  fi
  for py in python3 python3.13 python3.12 python3.11; do
    py="$(command -v "$py" 2>/dev/null)" || continue
    if _cf_py_has_pytest "$py"; then
      CF_PYTEST_CMD=("$py" -m pytest)
      return 0
    fi
  done
  if exe="$(command -v pytest 2>/dev/null)" && env -u PYTHONPATH -u PYTHONHOME "$exe" --version >/dev/null 2>&1; then
    CF_PYTEST_CMD=("$exe")
    return 0
  fi
  for py in /opt/eda_tools/cadence/IC251/tools.lnx86/atlas/python3.12/bin/python3 \
            /opt/eda_tools/cadence/*/tools.lnx86/atlas/python3*/bin/python3 \
            /opt/eda_tools/cadence/*/tools.lnx86/voltus_components/xp_services/python3*/bin/python3; do
    if [ -x "$py" ] && _cf_py_has_pytest "$py"; then
      CF_PYTEST_CMD=("$py" -m pytest)
      return 0
    fi
  done
  return 1
}

# cf_pytest_describe: prints "<runner path> <pytest version>" for the discovered runner.
cf_pytest_describe() {
  cf_find_pytest || return 1
  printf '%s %s\n' "${CF_PYTEST_CMD[0]}" \
    "$(env -u PYTHONPATH -u PYTHONHOME "${CF_PYTEST_CMD[@]}" --version 2>&1 | sed -n 's/^pytest \([0-9][^ ]*\).*/\1/p' | head -n1)"
}

# cf_pytest <pytest args...>: run real pytest; fails closed if pytest is unavailable or
# collects nothing (pytest exit 5).
cf_pytest() {
  local rc
  if ! cf_find_pytest; then
    cf_warn "no local pytest found (set CF_PYTEST_PYTHON); refusing to report PASS"
    return 2
  fi
  cf_log "pytest via ${CF_PYTEST_CMD[*]} ($(env -u PYTHONPATH -u PYTHONHOME "${CF_PYTEST_CMD[@]}" --version 2>&1 | head -n1))"
  (cd "${CF_ROOT}" && env -u PYTHONPATH -u PYTHONHOME "${CF_PYTEST_CMD[@]}" -p no:cacheprovider -rs -q "$@")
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

# cf_has_tests <dir>: true if <dir> holds pytest files (test_*.py / *_test.py, any depth).
cf_has_tests() {
  [ -d "${CF_ROOT}/$1" ] && [ -n "$(find "${CF_ROOT}/$1" \( -name 'test_*.py' -o -name '*_test.py' \) -type f -print -quit)" ]
}

# cf_pytest_strict <pytest args...>: cf_pytest that also fails when no test passed (everything
# skipped or deselected), so a suite of skips can never stand in for a PASS.
cf_pytest_strict() {
  local xml rc
  xml="$(mktemp "${TMPDIR}/cf_pytest.XXXXXX.xml")" || return 1
  cf_pytest --junitxml="${xml}" "$@"
  rc=$?
  if [ "$rc" -eq 0 ]; then
    cf_python - "${xml}" <<'EOF' || rc=1
import sys
import xml.etree.ElementTree as ET
root = ET.parse(sys.argv[1]).getroot()
suites = [root] if root.tag == "testsuite" else root.findall("testsuite")
n = {k: sum(int(s.get(k, 0)) for s in suites) for k in ("tests", "failures", "errors", "skipped")}
passed = n["tests"] - n["failures"] - n["errors"] - n["skipped"]
print("[pytest-strict] %d passed, %d skipped, %d failed, %d errors" % (passed, n["skipped"], n["failures"], n["errors"]))
sys.exit(0 if passed >= 1 and n["failures"] == 0 and n["errors"] == 0 else 1)
EOF
    [ "$rc" -eq 0 ] || cf_warn "no domain test passed (all skipped or deselected); refusing to report PASS"
  fi
  rm -f "${xml}"
  return "$rc"
}

# cf_domain_tests <name> <test dir> <source dir>...: run domain tests when present (at least one must
# pass); a domain with sources but no tests fails closed.  Prints NOT_RUN and returns 0 only when the
# domain does not exist yet (bootstrap gates such as check_oracle.sh; see cf_domain_check for the
# strict domain gates).
cf_domain_tests() {
  local name="$1" tdir="$2"; shift 2
  local src have_src=0
  for src in "$@"; do
    [ -e "${CF_ROOT}/${src}" ] && have_src=1
  done
  if cf_has_tests "${tdir}"; then
    cf_log "${name}: running domain tests in ${tdir}"
    cf_pytest_strict "${tdir}"
    return $?
  fi
  if [ "$have_src" -eq 1 ]; then
    cf_warn "${name}: sources exist ($*) but ${tdir}/test_*.py is missing"
    return 1
  fi
  cf_log "${name}: NOT_RUN (no ${name} sources or ${tdir} yet; no PASS claimed for this gate)"
  return 0
}
