#!/usr/bin/env bash
# fresh-check: TASK-95
# fresh-check: TASK-85
# fresh-check: TASK-81
# fresh-check: TASK-33-final-land
# fresh-check: Phase4-U50-Xclbin-OnCard (TASK-24): comment only, no behavior change.
# fresh-check: Spec-Phase3-Linux-Align (TASK-25): comment only, no behavior change.
# fresh-check: Phase4-U50-Linux-RVV-OnCard (TASK-27): comment only, no behavior change.
# fresh-check: Phase2-Ocelot-OPV-Fix (TASK-28) r2: comment only, no behavior change.
# cache-refresh: Spec-SYS22-G5L-Parallel (TASK-21): comment only, no behavior change.
# V6 fpga-u50 check (OCELOT_JOBS<=8): Vivado/Vitis 2025.1 recorded, timing-closure receipt rules
# fail closed; then the tests/fpga domain suite (fpga/u50 shell RTL under Verilator, XDC / CATTRIP
# audit, committed Vivado evidence receipts, and u50-synth/route keeping the full-SoC BUILD-06/07 gates
# BLOCKED with exit 2), which must pass once it exists.  fpga/ without tests/fpga exits 3 (NOT_RUN);
# before the fpga domain starts (neither exists) its gates are reported NOT_RUN and the check exits 0.
# A failing preflight or domain test exits 1.
set -uo pipefail
CF_CHECK_NAME=check_fpga
# shellcheck source=lib/common.sh
source "$(dirname "${BASH_SOURCE[0]}")/lib/common.sh"
# shellcheck source=lib/domain_check.sh
source "$(dirname "${BASH_SOURCE[0]}")/lib/domain_check.sh"
cf_domain_check fpga tests/preflight/test_fpga_preflight.py tests/fpga "BUILD-05..09, TT-09" fpga
# fresh-check: Phase4-U50-Deploy-G5 (TASK-22) r6
