#!/bin/bash
# Phase-1 BL qualification of one width (after its simulator is built):
#   qualify_width.sh <vlen> [--no-receipts]
# 1. rebuild the test images (reproducible ELF -> flat image -> hex),
# 2. clear the width's previous run outputs under results/phase1/vlen_N,
# 3. run the full suite incl. the directed checks and the ext-tier arith_div
#    (run_suite.py refuses unless width N-1's run completed: SYS-22),
# 4. write the receipts (make_receipts.py).
# Run widths strictly in ascending order: 128 256 512 1024 2048.
set -euo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/../env.sh"
VLEN="${1:?usage: qualify_width.sh <vlen> [--no-receipts]}"
R="$P1_ROOT/results/phase1/vlen_$VLEN"
bash "$P1_DIR/scripts/build_tests.sh" "$VLEN"
rm -rf "$R/logs" "$R/verdicts" "$R/receipts"
rm -f "$R"/run_results.json "$R"/diag_*.json "$R"/qualification.json "$R"/build_receipt.json "$R"/manifest*.json
mkdir -p "$R"
rc=0
python3 "$P1_DIR/scripts/run_suite.py" --vlen "$VLEN" --jobs "$OCELOT_JOBS" || rc=$?
if [ "${2:-}" != "--no-receipts" ]; then
  python3 "$P1_DIR/scripts/make_receipts.py" --vlen "$VLEN"
fi
echo "[qualify_width] VLEN=$VLEN run_suite rc=$rc"
