#!/usr/bin/env bash
# V6 fpga-u50 check (OCELOT_JOBS<=8): Vivado/Vitis 2025.1 recorded, timing-closure receipt rules
# fail closed, u50-synth/route return BLOCKED; then the tests/fpga domain suite, which must pass once
# it exists.  fpga/ without tests/fpga exits 3 (NOT_RUN); before the fpga domain starts (neither
# exists) its gates are reported NOT_RUN and the check exits 0.
set -uo pipefail
CF_CHECK_NAME=check_fpga
# shellcheck source=lib/common.sh
source "$(dirname "${BASH_SOURCE[0]}")/lib/common.sh"
# shellcheck source=lib/domain_check.sh
source "$(dirname "${BASH_SOURCE[0]}")/lib/domain_check.sh"
cf_domain_check_bootstrap fpga tests/preflight/test_fpga_preflight.py tests/fpga "BUILD-05..09, TT-09" fpga
