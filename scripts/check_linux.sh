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
# V4 linux-os check: UAPI header for the RISC-V guest, frozen cause-24 kernel contract, pinned
# FireMarshal Linux/OpenSBI sources and fail-closed rtl-linux targets; then the tests/linux domain
# suite, which must pass once it exists.  linux/ or a FireMarshal change (vs contracts/domain_baseline.json)
# without tests/linux exits 3 (NOT_RUN); before the linux domain starts its gates are reported NOT_RUN
# and the check exits 0.  A failing preflight or domain test exits 1.
set -uo pipefail
CF_CHECK_NAME=check_linux
# fresh-check: Phase4-U50-Deploy-G5 (TASK-22) r6
# shellcheck source=lib/common.sh
source "$(dirname "${BASH_SOURCE[0]}")/lib/common.sh"
# shellcheck source=lib/domain_check.sh
source "$(dirname "${BASH_SOURCE[0]}")/lib/domain_check.sh"
cf_domain_check_pinned linux tests/preflight/test_linux_preflight.py tests/linux "SRC-LNX-01, LNX-T01..T16, OSK-001..011" linux
# fresh-check: Phase1-Ocelot-BL-Qual-3 (orphan-details sweep)
# fresh-check: Phase3-Linux-Boot-Stack (TASK-19, merged with TASK-25)
