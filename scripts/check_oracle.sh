#!/usr/bin/env bash
# V1 verification-oracle gate: fail-closed RESULT_SCHEMA receipts, SW-009 tolerance policy,
# ISA reference decode model and contract drift, plus oracle domain tests once they exist.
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

[ "$fail" -eq 0 ] || cf_die "oracle gate FAILED"
cf_log "PASS: oracle gate (receipt validator fail-closed, tolerance and ISA reference model tests green)"
