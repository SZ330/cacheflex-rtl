#!/usr/bin/env bash
# make u50-route-<w> (BUILD_REPRO_SPEC.md section 4), reached through scripts/run_u50.sh route <w>:
# the per-width full-SoC BUILD-07a / BUILD-07b gate (U50_FPGA_HOST_SPEC.md section 2).  Delegates to
# fpga/u50/scripts/run_u50_flow.py, which runs Vivado 2025.1 opt / place / route of the U50 platform
# shell (synthesizing it first; U50-P01 + U50-P02, the routed WNS/TNS >= 0 sign-off at ap_clk 300 MHz;
# shell-only DIAGNOSTIC_BRINGUP receipts) and then builds the width's BL / CF SoC from the export tree
# CF_U50_SOC_ROOT (BUILD-07a, out of context).  Without that tree BUILD-07a is BLOCKED, never replaced by the shell-only
# result.  BUILD-07b judges the v++ --link of link_u50.py (timing and CDC inside the shell, achieved clocks, digests); it is
# BLOCKED while there is none, and names what this host lacks for one: the U50 platform, or a complete Vitis 2025.1 (an
# installation without scripts/xsd/k2f.xsl cannot link an RTL kernel; contracts/host_tools.json, vitis_rtl_link).
# Exit: 0 = both PASS, 2 = BLOCKED or a width that does not fit (UNSUPPORTED), 1 = a build FAIL or an invalid receipt.
# Receipts: ${CF_OUT_ROOT:-out}/<date>/<run_id>/...; Vivado work under $TMPDIR, <= OCELOT_JOBS (<= 8) threads.
set -uo pipefail
CF_CHECK_NAME=u50_route
# shellcheck source=../lib/common.sh
source "$(dirname "${BASH_SOURCE[0]}")/../lib/common.sh"
cd "${CF_ROOT}" || exit 1
case "${1:-}" in 128|256|512|1024|2048) ;; *) cf_die "usage: $0 <128|256|512|1024|2048>" ;; esac
exec env -u PYTHONPATH -u PYTHONHOME python3 fpga/u50/scripts/run_u50_flow.py route --vlen "$1" --build-gate \
  --out-root "${CF_OUT_ROOT:-${CF_ROOT}/out}" --threads "${OCELOT_JOBS}"
