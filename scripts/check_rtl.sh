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
# V3 rtl-sim check (OCELOT_JOBS<=8): Verilator 5.026, pinned canonical CPU sources, generated Scala
# contracts and fail-closed rtl-* entry points; then the tests/rtl domain suite, which must pass once
# it exists.  hw/ or a change to boom, rocket-chip, sifive-cache, generators/chipyard or the chipyard
# Makefile (vs contracts/domain_baseline.json) without tests/rtl exits 3 (NOT_RUN); before the rtl
# domain starts its gates are reported NOT_RUN and the check exits 0.  A failing preflight or domain
# test exits 1.
# tests/rtl holds the Phase-1 BL qualification suite (results/phase1 consistency, receipts and
# cforacle-aggregate/1 aggregates accepted by the landed validator tests/oracle/cforacle/receipts.py, the
# rtl-bl-<w> flow) and the Phase-2 CacheFlex suite (tests/rtl/test_phase2_cf_rtl.py: the workload generator and
# numerical oracle, catalog coverage of V-001..V-025 / O-01..O-12 / SIM-T*, the rtl-cf-<w> flow, and results/phase2
# receipts / aggregates accepted by the landed validator; all five width receipts must be published and PASS, so an
# empty / invalidated results/phase2 fails; a gate without its RTL evidence must be BLOCKED and an unexecuted canonical
# workload run NOT_RUN, either of which keeps G3 OPEN).  The check passes on consistent, honest receipts: it does not
# require G3 PASS.  It then prints each gate's status as the Phase-1 receipts record it
# (experiments/phase1_bl_qual/scripts/check_results.py --gates; an inconsistent results/phase1 exits 1) and the Phase-2
# width / gate / G3 status as results/phase2 records it (make_receipts.py --status; an unpublished one exits 1).
set -uo pipefail
CF_CHECK_NAME=check_rtl
# fresh-check: Phase4-U50-Deploy-G5 (TASK-22) r6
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
cf_log "-- Phase-2 CacheFlex gate status (from the results/phase2 receipts)"
cf_python "${CF_ROOT}/experiments/phase2_cf_rtl/scripts/make_receipts.py" --status \
  || cf_die "results/phase2 not published or unreadable (experiments/phase2_cf_rtl/scripts/make_receipts.py --status)"
