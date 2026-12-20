#!/bin/bash
# Qualify several widths in ascending order, stopping at the first width whose receipt is not PASS:
#   qualify_widths.sh <vlen> [<vlen> ...]
# Each width's output goes to $P2_OUT/vlen_<N>/logs/qualify_width.log (qualify_width.sh does the order check).
# exit: the first non-zero qualify_width.sh status, else 0.
set -uo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/../env.sh"
for v in "$@"; do
  mkdir -p "$P2_OUT/vlen_$v/logs"
  echo "[qualify_widths] VLEN=$v start $(date -u +%FT%TZ)"
  bash "$P2_DIR/scripts/qualify_width.sh" "$v" > "$P2_OUT/vlen_$v/logs/qualify_width.log" 2>&1
  rc=$?
  echo "[qualify_widths] VLEN=$v rc=$rc $(date -u +%FT%TZ) (log $P2_OUT/vlen_$v/logs/qualify_width.log)"
  [ "$rc" -eq 0 ] || exit "$rc"
done
exit 0
