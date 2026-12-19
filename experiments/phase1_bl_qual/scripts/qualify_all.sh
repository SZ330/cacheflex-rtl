#!/bin/bash
# Run qualify_width.sh for the given widths strictly in ascending order (SYS-22),
# stopping at the first width whose run or receipts fail to complete.
#   qualify_all.sh [vlen ...]          (default: 128 256 512 1024 2048)
# Per-width console logs: $P1_OUT/qualify_<vlen>.log; progress: $P1_OUT/qualify_all.log
set -uo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/../env.sh"
WIDTHS=("$@")
[ ${#WIDTHS[@]} -eq 0 ] && WIDTHS=(128 256 512 1024 2048)
for v in "${WIDTHS[@]}"; do
  if bash "$P1_DIR/scripts/qualify_width.sh" "$v" > "$P1_OUT/qualify_$v.log" 2>&1; then
    echo "done $v $(date -u +%FT%TZ)" >> "$P1_OUT/qualify_all.log"
  else
    echo "STOP at $v $(date -u +%FT%TZ)" >> "$P1_OUT/qualify_all.log"
    exit 1
  fi
done
echo "all done $(date -u +%FT%TZ)" >> "$P1_OUT/qualify_all.log"
