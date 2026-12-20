#!/bin/bash
# Phase-2 CacheFlex qualification of one width (after build_sim.sh <vlen>):
#   qualify_width.sh <vlen> [--order-check-only | --no-receipts]
# 0. order / prerequisite check, before anything is touched (refused: exit 2): widths run strictly ascending
#    128 -> 256 -> 512 -> 1024 -> 2048, so VLEN N-1's width receipt results/phase2/vlen_<N-1>/manifest.json must
#    exist with status PASS; the CF simulator of this width and the Phase-1 BL simulator (BL halves of the workload pairs) must exist;
# 1. invalidate what this rerun makes stale (make_receipts.py --invalidate: the summary, this width's and every
#    wider width's receipts and aggregates; immutable out/<date>/<run_id>/ archives are never touched),
# 2. rebuild the test images (directed CF suites, GEMM W1-W7 / attention CF and BL images),
# 3. run every CF image on the CF simulator and every BL image on the Phase-1 BL simulator (one pool of $CF_JOBS <= 8
#    simulators, longest images first; each run judged by its oracle),
# 4. publish the receipts and aggregates and archive the width (make_receipts.py --vlen N --archive).
# exit: 0 width receipt PASS, 1 FAIL (receipts written), 2 refused / not completed.
set -euo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/../env.sh"
VLEN="${1:?usage: qualify_width.sh <vlen> [--order-check-only|--no-receipts]}"
MODE="${2:-}"
S="$P2_DIR/scripts"
JOBS="${CF_JOBS:-${OCELOT_JOBS:-8}}"
[ "$JOBS" -gt 8 ] && JOBS=8
case "$VLEN" in
  128) PREV="" ;; 256) PREV=128 ;; 512) PREV=256 ;; 1024) PREV=512 ;; 2048) PREV=1024 ;;
  *) echo "[qualify_width] unsupported VLEN $VLEN" >&2; exit 2 ;;
esac
if [ -n "$PREV" ]; then
  PREV_MAN="$P2_ROOT/results/phase2/vlen_$PREV/manifest.json"
  if [ ! -f "$PREV_MAN" ]; then
    echo "[qualify_width] VLEN=$VLEN refused: VLEN $PREV has no width receipt (results/phase2/vlen_$PREV/manifest.json);" \
         "qualify the widths in ascending order" >&2
    exit 2
  fi
  PREV_STATUS="$(python3 -c 'import json, sys; print(json.load(open(sys.argv[1])).get("status"))' "$PREV_MAN")"
  if [ "$PREV_STATUS" != "PASS" ]; then
    echo "[qualify_width] VLEN=$VLEN refused: the VLEN $PREV width receipt is $PREV_STATUS, not PASS" \
         "(results/phase2/vlen_$PREV/manifest.json); a wider width runs only after its predecessor passed" >&2
    exit 2
  fi
fi
BLSIM="$(python3 -c 'import sys; sys.path.insert(0, sys.argv[1]); import p2lib; print(p2lib.simulator(int(sys.argv[2]), "BL"))' "$S" "$VLEN")"
if [ ! -x "$BLSIM" ]; then
  echo "[qualify_width] VLEN=$VLEN refused: Phase-1 BL simulator missing ($BLSIM); run 'make rtl-bl-$VLEN' first" >&2
  exit 2
fi
if [ "$MODE" = "--order-check-only" ]; then
  echo "[qualify_width] VLEN=$VLEN order/prerequisite check passed"
  exit 0
fi
CFSIM="$P2_OUT/vlen_$VLEN/simulator-U50CacheFlexVLEN${VLEN}Config"
if [ ! -x "$CFSIM" ]; then
  echo "[qualify_width] VLEN=$VLEN refused: CF simulator missing ($CFSIM); run build_sim.sh $VLEN" >&2
  exit 2
fi
python3 "$S/make_receipts.py" --invalidate "$VLEN"
bash "$S/build_tests.sh" "$VLEN"
rc=0
python3 "$S/run_tests.py" --vlen "$VLEN" --variant ALL --jobs "$JOBS" --fresh || rc=$?
echo "[qualify_width] VLEN=$VLEN runs complete (rc=$rc)"
[ "$MODE" = "--no-receipts" ] && exit 0
python3 "$S/make_receipts.py" --vlen "$VLEN" --archive
