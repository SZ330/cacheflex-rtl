#!/usr/bin/env bash
# fresh-check: TASK-95
# fresh-check: TASK-85
# fresh-check: TASK-81
# fresh-check: TASK-33-final-land
# fresh-check: Phase4-U50-Xclbin-OnCard (TASK-24): comment only, no behavior change.
# fresh-check: Spec-Phase3-Linux-Align (TASK-25): comment only, no behavior change.
# fresh-check: Phase4-U50-Linux-RVV-OnCard (TASK-27): comment only, no behavior change.
# fresh-check: Phase2-Ocelot-OPV-Fix (TASK-28) r2: comment only, no behavior change.
# V0 contracts gate: registry JSON validity, zero generator drift, ISA/CSR/cause conflict audit,
# and the contract + receipt-schema pytest suites.  Runs without submodules checked out.
set -uo pipefail
CF_CHECK_NAME=check_contracts
# shellcheck source=lib/common.sh
source "$(dirname "${BASH_SOURCE[0]}")/lib/common.sh"
cd "${CF_ROOT}" || exit 1

fail=0
step() {
  local name="$1"; shift
  cf_log "-- ${name}"
  if "$@"; then
    cf_log "   ok: ${name}"
  else
    cf_warn "step failed: ${name}"
    fail=1
  fi
}

json_files=(
  contracts/interface_registry.json
  contracts/conflict_audit.json
  contracts/source_lock.json
  contracts/host_tools.json
  contracts/readiness_matrix.json
  contracts/generated/cacheflex_asm_table.json
  contracts/generated/result_receipt.schema.json
  contracts/generated/image_manifest.schema.json
)
check_json() {
  local f rc=0
  for f in "${json_files[@]}"; do
    if [ ! -f "$f" ]; then
      cf_warn "missing ${f}"; rc=1; continue
    fi
    cf_python -c 'import json,sys; json.load(open(sys.argv[1]))' "$f" || { cf_warn "invalid JSON: ${f}"; rc=1; }
  done
  return "$rc"
}

step "JSON validity" check_json
step "generator drift (gen_contracts.py --check)" cf_python contracts/gen_contracts.py --check
step "conflict audit (audit_isa_conflicts.py --check)" cf_python contracts/audit_isa_conflicts.py --check
step "pytest contracts + receipt schema" cf_pytest tests/test_contracts.py tests/test_receipt_schema.py

if [ "$fail" -ne 0 ]; then
  cf_die "contracts gate FAILED"
fi
cf_log "PASS: contracts gate (zero drift, audit consistent, tests green)"
# fresh-check: Phase4-U50-Deploy-G5 (TASK-22) r6
