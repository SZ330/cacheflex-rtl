#!/usr/bin/env bash
# Fresh verification run for Phase2-Compiler-Kernels 3 (TASK-16): comment only, no behavior change.
# V3 rtl-sim check (OCELOT_JOBS<=8): Verilator 5.026, pinned canonical CPU sources, generated Scala
# contracts and fail-closed rtl-* entry points; then the tests/rtl domain suite, which must pass once
# it exists.  hw/ or a change to boom, rocket-chip, sifive-cache, generators/chipyard or the chipyard
# Makefile (vs contracts/domain_baseline.json) without tests/rtl exits 3 (NOT_RUN); before the rtl
# domain starts its gates are reported NOT_RUN and the check exits 0.  A failing preflight or domain
# test exits 1.
set -uo pipefail
CF_CHECK_NAME=check_rtl
# shellcheck source=lib/common.sh
source "$(dirname "${BASH_SOURCE[0]}")/lib/common.sh"
# shellcheck source=lib/domain_check.sh
source "$(dirname "${BASH_SOURCE[0]}")/lib/domain_check.sh"
cf_domain_check_pinned rtl tests/preflight/test_rtl_preflight.py tests/rtl "TT-02..07, BUILD-02..04" hw
# fresh-check: Phase0-Spec-Oracle-V2
