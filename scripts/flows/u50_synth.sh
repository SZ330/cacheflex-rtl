#!/usr/bin/env bash
# make u50-synth-<w> (BUILD_REPRO_SPEC.md section 4), reached through scripts/run_u50.sh synth <w>:
# the per-width full-SoC BUILD-06 gate (U50_FPGA_HOST_SPEC.md section 2).  Delegates to
# fpga/u50/scripts/run_u50_flow.py, which runs Vivado 2025.1 out-of-context synthesis of the U50
# platform shell (U50-P01: post-synthesis utilization + timing estimate; shell-only DIAGNOSTIC_BRINGUP
# receipt) and then builds the width's BL / CF SoC from the export tree CF_U50_SOC_ROOT; without that tree
# the BUILD-06 receipts are BLOCKED, never replaced by the shell-only result.
# Exit: 0 = BUILD-06 PASS, 2 = BUILD-06 BLOCKED or UNSUPPORTED (the width does not fit), 1 = a build FAIL or an invalid receipt.
# Receipts: ${CF_OUT_ROOT:-out}/<date>/<run_id>/...; Vivado work under $TMPDIR, <= OCELOT_JOBS (<= 8) threads.
set -uo pipefail
CF_CHECK_NAME=u50_synth
# shellcheck source=../lib/common.sh
source "$(dirname "${BASH_SOURCE[0]}")/../lib/common.sh"
cd "${CF_ROOT}" || exit 1
case "${1:-}" in 128|256|512|1024|2048) ;; *) cf_die "usage: $0 <128|256|512|1024|2048>" ;; esac
exec env -u PYTHONPATH -u PYTHONHOME python3 fpga/u50/scripts/run_u50_flow.py synth --vlen "$1" --build-gate \
  --out-root "${CF_OUT_ROOT:-${CF_ROOT}/out}" --threads "${OCELOT_JOBS}"
