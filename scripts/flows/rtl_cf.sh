#!/usr/bin/env bash
# rtl-cf-<width> flow (BUILD_REPRO_SPEC.md section 4), run by `make rtl-cf-<width>` through
#   bash scripts/run_rtl.sh cf <width>   ->   bash scripts/flows/rtl_cf.sh <width> <profile>
# Phase-2 CacheFlex RTL qualification of one width (experiments/phase2_cf_rtl):
#   1. the profile must be the width's CF profile U50CacheFlexVLEN<w>, and the ascending-order / prerequisite check
#      must pass (VLEN N-1's width receipt published, the Phase-1 BL simulator of this width present) before
#      anything is touched;
#   2. build_sim.sh <width>: pinned 3rdparty/chipyard + hw/cacheflex/overlay -> U50CacheFlexVLEN<w>Config Verilator
#      simulator (OCELOT_JOBS<=8);
#   3. qualify_width.sh <width>: directed CF suites (V-001..V-025, O-01..O-12), GEMM W1-W7 / attention CF and BL
#      images, oracle verdicts, receipts under results/phase2/vlen_<width>/, aggregates, immutable archive
#      out/<date>/<run_id>/<profile>/.
# exit 0: width receipt PASS; 1: FAIL (receipts written); 2: refused or not completed.
set -uo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
P2="$ROOT/experiments/phase2_cf_rtl/scripts"
width="${1:-}"
case "$width" in
  128|256|512|1024|2048) want="U50CacheFlexVLEN${width}" ;;
  *) echo "usage: rtl_cf.sh <128|256|512|1024|2048> [profile]" >&2; exit 2 ;;
esac
profile="${2:-$want}"
if [ "$profile" != "$want" ]; then
  echo "[rtl_cf] VLEN=${width}: profile ${profile} is not the CF profile ${want}; nothing run" >&2
  exit 2
fi
bash "$P2/qualify_width.sh" "$width" --order-check-only || exit 2
bash "$P2/build_sim.sh" "$width" || exit 2
bash "$P2/qualify_width.sh" "$width"
rc=$?
[ "$rc" -le 1 ] || exit 2
status="$(python3 -c 'import json, sys; print(json.load(open(sys.argv[1]))["status"])' \
  "$ROOT/results/phase2/vlen_${width}/manifest.json")" || exit 2
echo "[rtl_cf] VLEN=${width} ${profile}: width receipt ${status} (results/phase2/vlen_${width}/manifest.json)"
[ "$status" = "PASS" ] && exit 0
exit 1
