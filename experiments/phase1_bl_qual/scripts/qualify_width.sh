#!/bin/bash
# Phase-1 BL qualification of one width (after its simulator is built):
#   qualify_width.sh <vlen> [--no-receipts]
# 0. SYS-22 order check (run_suite.py --order-check-only: width N-1's run completed and
#    its width receipt written); a refused rerun touches nothing (exit 2),
# 1. invalidate what this rerun makes stale in the mutable results/phase1 tree
#    (run_suite.invalidate: the parent summary/readiness matrix/report, this width's
#    receipts and run records, every wider width's receipts and run records) and
#    republish the aggregates with those cells NOT_RUN (SPE-149/150; immutable
#    out/<date>/<run_id>/ archives and build products are not touched),
# 2. rebuild the test images (reproducible ELF -> flat image -> hex),
# 3. run the full suite incl. the directed checks and the ext-tier arith_div
#    (exit 1 = completed with non-passing tests; anything else stops here),
# 4. write the receipts and republish the aggregates (make_receipts.py),
# 5. archive the run immutably under out/<date>/<run_id>/<profile>/ (archive_run.py).
# Run widths strictly in ascending order: 128 256 512 1024 2048 (qualify_all.sh).
set -euo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/../env.sh"
VLEN="${1:?usage: qualify_width.sh <vlen> [--no-receipts]}"
python3 "$P1_DIR/scripts/run_suite.py" --vlen "$VLEN" --order-check-only
python3 "$P1_DIR/scripts/run_suite.py" --vlen "$VLEN" --invalidate-only --clear-runs
bash "$P1_DIR/scripts/build_tests.sh" "$VLEN"
mkdir -p "$P1_ROOT/results/phase1/vlen_$VLEN"
rc=0
python3 "$P1_DIR/scripts/run_suite.py" --vlen "$VLEN" --jobs "$OCELOT_JOBS" || rc=$?
if [ "$rc" -gt 1 ]; then
  echo "[qualify_width] VLEN=$VLEN run_suite did not complete (rc=$rc); no receipts written" >&2
  exit "$rc"
fi
if [ "${2:-}" != "--no-receipts" ]; then
  python3 "$P1_DIR/scripts/make_receipts.py" --vlen "$VLEN"
  python3 "$P1_DIR/scripts/archive_run.py" --vlen "$VLEN"
fi
echo "[qualify_width] VLEN=$VLEN run_suite rc=$rc"
