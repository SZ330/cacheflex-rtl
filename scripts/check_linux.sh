#!/usr/bin/env bash
# V4 linux-os check: UAPI header for the RISC-V guest, frozen cause-24 kernel contract, pinned
# FireMarshal Linux/OpenSBI sources and fail-closed rtl-linux targets; then the tests/linux domain
# suite, which must exist and pass (exit 3 NOT_RUN while it is missing).
set -uo pipefail
CF_CHECK_NAME=check_linux
# shellcheck source=lib/common.sh
source "$(dirname "${BASH_SOURCE[0]}")/lib/common.sh"
# shellcheck source=lib/domain_check.sh
source "$(dirname "${BASH_SOURCE[0]}")/lib/domain_check.sh"
cf_domain_check linux tests/preflight/test_linux_preflight.py tests/linux "SRC-LNX-01, LNX-T01..T10, OSK-001..011" linux
