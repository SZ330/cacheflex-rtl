#!/usr/bin/env bash
# Self-check for the G4 harness: frozen-manifest drift check, the unit suite (at least one test must
# pass; skips never count), a live host preflight, and validation of every published run under
# results/arm_reference_gem5/.  Exit 0 only when all of them hold.  Never runs gem5.
set -uo pipefail
CF_CHECK_NAME=check_arm_reference
# shellcheck source=../../scripts/lib/common.sh
source "$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)/scripts/lib/common.sh"
cd "${CF_ROOT}" || exit 1

cli=experiments/arm_reference_gem5/armref_cli.py
fail=0
cf_log "-- frozen 191-cell manifest vs pinned 3rdparty/cacheflex-ae"
cf_python -I "$cli" manifest --check || fail=1
cf_log "-- unit tests (experiments/arm_reference_gem5/tests)"
cf_pytest_strict experiments/arm_reference_gem5/tests || fail=1
cf_log "-- host preflight (informational: BLOCKED is an honest result, not a check failure)"
probe_dir="$(mktemp -d "${TMPDIR}/armref-check.XXXXXX")"
cf_python -I "$cli" preflight --jobs 8 --probe-dir "${probe_dir}"
rc=$?
rm -rf -- "${probe_dir}"
[ "$rc" -eq 0 ] || [ "$rc" -eq 2 ] || fail=1
runs=()
for d in results/arm_reference_gem5/*/; do
  [ -f "${d}manifest.json" ] && runs+=("${d%/}")
done
if [ "${#runs[@]}" -gt 0 ]; then
  cf_log "-- published runs: ${runs[*]}"
  cf_python -I "$cli" validate "${runs[@]}" || fail=1
fi
[ "$fail" -eq 0 ] || cf_die "arm reference harness check FAILED"
cf_log "PASS: arm reference harness (manifest frozen, tests green, published receipts valid)"
