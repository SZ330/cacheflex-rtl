#!/bin/bash
# Phase-1 BL qualification of one width (after its simulator is built):
#   qualify_width.sh <vlen> [--no-receipts]
# 1. rebuild the test images (reproducible ELF -> flat image -> hex),
# 2. clear the width's previous run outputs and receipts under results/phase1/vlen_N,
#    the receipts and run outputs of every wider width (their SYS-22 record names
#    this width's receipt) and the consolidated summary/report, so a partially
#    rerun tree claims nothing (check_results.py),
# 3. run the full suite incl. the directed checks and the ext-tier arith_div
#    (run_suite.py refuses unless width N-1's run completed: SYS-22),
# 4. write the receipts (make_receipts.py).
# Run widths strictly in ascending order: 128 256 512 1024 2048; qualify_all.sh
# then regenerates the summary/report (make_report.py).
set -euo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/../env.sh"
VLEN="${1:?usage: qualify_width.sh <vlen> [--no-receipts]}"
RES="$P1_ROOT/results/phase1"
R="$RES/vlen_$VLEN"
bash "$P1_DIR/scripts/build_tests.sh" "$VLEN"
rm -f "$RES"/bl_qualification_summary.json "$RES"/bl_qualification_report.md "$RES"/readiness_matrix.json
for v in 128 256 512 1024 2048; do
  [ "$v" -lt "$VLEN" ] && continue
  rm -rf "$RES/vlen_$v/logs" "$RES/vlen_$v/verdicts" "$RES/vlen_$v/receipts" "$RES/vlen_$v/coverage"
  rm -f "$RES/vlen_$v"/run_results.json "$RES/vlen_$v"/diag_*.json "$RES/vlen_$v"/qualification.json \
        "$RES/vlen_$v"/build_receipt.json "$RES/vlen_$v"/manifest*.json "$RES/vlen_$v"/core_subset.json
done
mkdir -p "$R"
rc=0
python3 "$P1_DIR/scripts/run_suite.py" --vlen "$VLEN" --jobs "$OCELOT_JOBS" || rc=$?
if [ "${2:-}" != "--no-receipts" ]; then
  python3 "$P1_DIR/scripts/make_receipts.py" --vlen "$VLEN"
fi
echo "[qualify_width] VLEN=$VLEN run_suite rc=$rc"
