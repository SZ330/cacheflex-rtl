#!/usr/bin/env bash
# arm-reference-rerun (BUILD_REPRO_SPEC.md section 4): gate G4, the isolated 191-cell Arm SVE / gem5
# reference reproduction from the read-only 3rdparty/cacheflex-ae (REFERENCE_REPRODUCTION).
#
#   bash experiments/arm_reference_gem5/run_reference.sh [--jobs N] [--publish [DIR]] [--out-root DIR]
#                                                       [--run-id ID] [--timeout-hours H]
#
# exit 0 = G4 PASS, 1 = FAIL or harness error, 2 = BLOCKED (missing prerequisites; RESULT_SCHEMA BLOCKED
# receipts with probe logs and next actions under out/<date>/<run_id>/arm_reference/).  Never a fake PASS,
# and reproduce.sh re-plotting is never used in place of run_all.sh -j 8.
# Server safety: TMPDIR on /data2, parallelism clamped to 1..8, all builds out of tree.
set -uo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

if [ -z "${TMPDIR:-}" ] || [ "${TMPDIR}" = "/tmp" ] || [ "${TMPDIR#/tmp/}" != "${TMPDIR}" ]; then
  export TMPDIR="/data2/${USER:-$(id -un)}/tmp"
fi
mkdir -p "${TMPDIR}" || { echo "run_reference: cannot create TMPDIR ${TMPDIR}" >&2; exit 1; }

jobs=8
args=()
while [ "$#" -gt 0 ]; do
  case "$1" in
    -j|--jobs)
      [ "$#" -ge 2 ] || { echo "run_reference: $1 needs a value" >&2; exit 1; }
      jobs="$2"; shift 2 ;;
    -j*) jobs="${1#-j}"; shift ;;
    *) args+=("$1"); shift ;;
  esac
done
case "$jobs" in ''|*[!0-9]*) echo "run_reference: --jobs expects a positive integer" >&2; exit 1 ;; esac
if [ "$jobs" -lt 1 ]; then jobs=1; fi
if [ "$jobs" -gt 8 ]; then
  echo "run_reference: --jobs ${jobs} exceeds the -j8 server-safety cap; using 8" >&2
  jobs=8
fi

py="$(command -v python3)" || { echo "run_reference: python3 not found" >&2; exit 1; }
exec env -u PYTHONPATH -u PYTHONHOME "$py" -I "${HERE}/armref_cli.py" run --jobs "${jobs}" "${args[@]}"
