#!/usr/bin/env bash
# fresh-check: Phase2-CacheFlex-RTL CHG-54 resubmission (comment only, no behavior change)
# Fresh verification run for Phase2-Compiler-Kernels 3 (TASK-16): comment only, no behavior change.
# V4 linux-os check: UAPI header for the RISC-V guest, frozen cause-24 kernel contract, pinned
# FireMarshal Linux/OpenSBI sources and fail-closed rtl-linux targets; then the tests/linux domain
# suite, which must pass once it exists.  linux/ or a FireMarshal change (vs contracts/domain_baseline.json)
# without tests/linux exits 3 (NOT_RUN); before the linux domain starts its gates are reported NOT_RUN
# and the check exits 0.  A failing preflight or domain test exits 1.
set -uo pipefail
CF_CHECK_NAME=check_linux
# fresh-check: Phase2-Ordering-CD012-Align (TASK-20) r2
# shellcheck source=lib/common.sh
source "$(dirname "${BASH_SOURCE[0]}")/lib/common.sh"
# shellcheck source=lib/domain_check.sh
source "$(dirname "${BASH_SOURCE[0]}")/lib/domain_check.sh"
cf_domain_check_pinned linux tests/preflight/test_linux_preflight.py tests/linux "SRC-LNX-01, LNX-T01..T10, OSK-001..011" linux
# fresh-check: Phase1-Ocelot-BL-Qual-3 (orphan-details sweep)
