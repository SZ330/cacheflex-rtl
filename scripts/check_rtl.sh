#!/usr/bin/env bash
# Fresh verification run for Phase2-Compiler-Kernels 3 (TASK-16): comment only, no behavior change.
# V3 rtl-sim check (OCELOT_JOBS<=8): Verilator 5.026, pinned canonical CPU sources, generated Scala
# contracts and fail-closed rtl-* entry points; then the tests/rtl domain suite, which must pass once
# it exists.  hw/ or a change to boom, rocket-chip, sifive-cache, generators/chipyard or the chipyard
# Makefile (vs contracts/domain_baseline.json) without tests/rtl exits 3 (NOT_RUN); before the rtl
# domain starts its gates are reported NOT_RUN and the check exits 0.  A failing preflight or domain
# test exits 1.
# tests/rtl holds the Phase-1 BL qualification suite (results/phase1 consistency, receipts and
# cforacle-aggregate/1 aggregates accepted by the landed validator tests/oracle/cforacle/receipts.py, the
# rtl-bl-<w> flow).  The check then prints each gate's status as the Phase-1 receipts record it
# (experiments/phase1_bl_qual/scripts/check_results.py --gates; an inconsistent results/phase1 exits 1):
# passing this check claims no gate PASS.
set -uo pipefail
CF_CHECK_NAME=check_rtl
# fresh-check: Phase2-Ordering-CD012-Align (TASK-20) r2
# shellcheck source=lib/common.sh
source "$(dirname "${BASH_SOURCE[0]}")/lib/common.sh"
# shellcheck source=lib/domain_check.sh
source "$(dirname "${BASH_SOURCE[0]}")/lib/domain_check.sh"
cf_domain_check_pinned rtl tests/preflight/test_rtl_preflight.py tests/rtl "TT-02..07, BUILD-02..04" hw
if [ -d "${CF_ROOT}/results/phase1" ]; then
  cf_log "-- Phase-1 BL gate status (from the results/phase1 receipts)"
  cf_python "${CF_ROOT}/experiments/phase1_bl_qual/scripts/check_results.py" --gates \
    || cf_die "results/phase1 is inconsistent (experiments/phase1_bl_qual/scripts/check_results.py)"
fi
# fresh-check: Phase1-Ocelot-BL-Qual-3 (orphan-details sweep)
