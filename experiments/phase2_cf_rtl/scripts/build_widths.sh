#!/bin/bash
# Build the CF simulators of several widths one after the other (they share the overlay tree $P2_CY):
#   build_widths.sh <vlen> [<vlen> ...]
# Each width's stage output goes to $P2_OUT/vlen_<N>/logs/build_widths.log; exit status = number of failed widths.
set -uo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/../env.sh"
fail=0
for v in "$@"; do
  mkdir -p "$P2_OUT/vlen_$v/logs"
  if bash "$P2_DIR/scripts/build_sim.sh" "$v" > "$P2_OUT/vlen_$v/logs/build_widths.log" 2>&1; then
    echo "[build_widths] VLEN=$v ok"
  else
    echo "[build_widths] VLEN=$v FAILED (see $P2_OUT/vlen_$v/logs/build_widths.log)"
    fail=$((fail + 1))
  fi
done
exit "$fail"
