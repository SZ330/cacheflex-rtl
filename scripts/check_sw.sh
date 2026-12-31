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
# fresh-check: Phase4-U50-Deploy-G5 (TASK-22) r6
