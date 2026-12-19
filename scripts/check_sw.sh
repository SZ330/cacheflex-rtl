#!/usr/bin/env bash
# V1 sw-compiler check: generated headers compile (host + RISC-V guest), .insn golden encodings
# assemble bit-exactly with GCC 13.2.0, and FP16 gating keeps scalar FP16 out of guest objects;
# then the tests/sw domain suite, which must exist and pass (exit 3 NOT_RUN while it is missing).
set -uo pipefail
CF_CHECK_NAME=check_sw
# shellcheck source=lib/common.sh
source "$(dirname "${BASH_SOURCE[0]}")/lib/common.sh"
# shellcheck source=lib/domain_check.sh
source "$(dirname "${BASH_SOURCE[0]}")/lib/domain_check.sh"
cf_domain_check sw tests/test_generated_headers_compile.py tests/sw "CC-001..005, BE-01..07" sw
