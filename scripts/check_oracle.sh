#!/usr/bin/env bash
# fresh-check: TASK-95
# fresh-check: TASK-85
# fresh-check: TASK-81
# fresh-check: TASK-33-final-land
# fresh-check: Phase4-U50-Xclbin-OnCard (TASK-24): comment only, no behavior change.
# fresh-check: Spec-Phase3-Linux-Align (TASK-25): comment only, no behavior change.
# fresh-check: Phase4-U50-Linux-RVV-OnCard (TASK-27): comment only, no behavior change.
# fresh-check: Phase2-Ocelot-OPV-Fix (TASK-28) r2: comment only, no behavior change.
# V1 verification-oracle gate: fail-closed RESULT_SCHEMA receipts, SW-009 tolerance policy,
# ISA reference decode model and contract drift, the independent oracle domain tests (tests/oracle:
# SIM-003 architectural model, FP32/FP64 numerics, SIM-006 scoreboard, V-001..V-025, cf_fuzz,
# receipt validator) and the end-to-end oracle receipt run (tests/test_oracle.py).
set -uo pipefail
CF_CHECK_NAME=check_oracle
# shellcheck source=lib/common.sh
source "$(dirname "${BASH_SOURCE[0]}")/lib/common.sh"
cd "${CF_ROOT}" || exit 1

fail=0
cf_log "-- generator drift"
cf_python contracts/gen_contracts.py --check || fail=1
cf_log "-- receipt schema + contract model tests"
cf_pytest tests/test_receipt_schema.py tests/test_contracts.py || fail=1
cf_log "-- oracle domain tests"
cf_domain_tests oracle tests/oracle oracle verif/oracle || fail=1
cf_log "-- end-to-end oracle receipts (V-001..V-025 + SIM-006 O-01..O-12, VLEN 128 -> 2048)"
cf_pytest_strict tests/test_oracle.py || fail=1

[ "$fail" -eq 0 ] || cf_die "oracle gate FAILED"
cf_log "PASS: oracle gate (receipt validator fail-closed, tolerance, ISA reference model, oracle suites and end-to-end receipts green)"
# fresh-check: Phase4-U50-Deploy-G5 (TASK-22) r6
