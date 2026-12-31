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
# V1 host-sw check: host register header with gcc-toolset-14 C++, register map parity and
# fail-closed u50-run targets without a card; then the tests/host domain suite, which must pass once
# it exists.  host/ without tests/host exits 3 (NOT_RUN); before the host domain starts (neither
# exists) its gates are reported NOT_RUN and the check exits 0.  A failing preflight or domain test
# exits 1.
set -uo pipefail
CF_CHECK_NAME=check_host_sw
# shellcheck source=lib/common.sh
source "$(dirname "${BASH_SOURCE[0]}")/lib/common.sh"
# shellcheck source=lib/domain_check.sh
source "$(dirname "${BASH_SOURCE[0]}")/lib/domain_check.sh"
cf_domain_check host_sw tests/preflight/test_host_sw_preflight.py tests/host "U50 host XRT/PCIe library + CLI" host
# fresh-check: Phase4-U50-Deploy-G5 (TASK-22) r6
