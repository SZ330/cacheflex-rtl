#!/usr/bin/env bash
# fresh-check: Phase2-CacheFlex-RTL CHG-50 resubmission (comment only, no behavior change)
# Fresh verification run for Phase2-Compiler-Kernels 3 (TASK-16): comment only, no behavior change.
# V1 sw-compiler check: generated headers compile (host + RISC-V guest), .insn golden encodings
# assemble bit-exactly with GCC 13.2.0, and FP16 gating keeps scalar FP16 out of guest objects;
# then the tests/sw domain suite, which must pass once it exists.  sw/ without tests/sw exits 3 (NOT_RUN);
# before the sw domain starts (neither exists) the CC/BE gates are reported NOT_RUN and the check exits 0.
# A failing preflight or domain test exits 1.
set -uo pipefail
CF_CHECK_NAME=check_sw
# shellcheck source=lib/common.sh
source "$(dirname "${BASH_SOURCE[0]}")/lib/common.sh"
# shellcheck source=lib/domain_check.sh
source "$(dirname "${BASH_SOURCE[0]}")/lib/domain_check.sh"
cf_domain_check sw tests/test_generated_headers_compile.py tests/sw "CC-001..005, BE-01..07" sw
# fresh-check: Phase1-Ocelot-BL-Qual-3 (orphan-details sweep)
