#!/usr/bin/env bash
# rtl-bl-<width> flow (BUILD_REPRO_SPEC.md section 4), run by `make rtl-bl-<width>` through
#   bash scripts/run_rtl.sh bl <width>   ->   bash scripts/flows/rtl_bl.sh <width> <profile>
# Phase-1 BL RVV/FP16 RTL qualification of one width (experiments/phase1_bl_qual):
#   1. the profile must be the width's BL profile (128/256: OcelotReference<w>, else
#      U50CacheBaselineVLEN<w>) and the SYS-22 order check must pass (VLEN N-1's run complete,
#      its width receipt written) before anything is touched;
#   2. build_sim.sh <width>: elaborate and Verilate the supplied SmallBobcat config (it first
#      invalidates the receipts it makes stale and the results/phase1 aggregates, SPE-150);
#   3. qualify_width.sh <width>: suite, receipts under results/phase1/vlen_<width>/, aggregates,
#      immutable archive out/<date>/<run_id>/<profile>/.
# exit 0: full-RVV width receipt PASS; 1: FAIL (receipts written); 2: refused or not completed.
set -uo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
P1="$ROOT/experiments/phase1_bl_qual/scripts"
width="${1:-}"
case "$width" in
  128|256) want="OcelotReference${width}" ;;
  512|1024|2048) want="U50CacheBaselineVLEN${width}" ;;
  *) echo "usage: rtl_bl.sh <128|256|512|1024|2048> [profile]" >&2; exit 2 ;;
esac
profile="${2:-$want}"
if [ "$profile" != "$want" ]; then
  echo "[rtl_bl] VLEN=${width}: profile ${profile} is not the BL profile ${want}; nothing run" >&2
  exit 2
fi
python3 "$P1/run_suite.py" --vlen "$width" --order-check-only || exit 2
bash "$P1/build_sim.sh" "$width" || exit 2
bash "$P1/qualify_width.sh" "$width" || exit 2
status="$(python3 -c 'import json, sys; print(json.load(open(sys.argv[1]))["status"])' \
  "$ROOT/results/phase1/vlen_${width}/manifest.json")" || exit 2
echo "[rtl_bl] VLEN=${width} ${profile}: full-RVV width receipt ${status} (results/phase1/vlen_${width}/manifest.json)"
[ "$status" = "PASS" ] && exit 0
exit 1
