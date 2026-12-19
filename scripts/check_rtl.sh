#!/usr/bin/env bash
# V3 rtl-sim check (OCELOT_JOBS<=8): Verilator 5.026, pinned canonical CPU sources, generated Scala
# contracts and fail-closed rtl-* entry points; then the tests/rtl domain suite, which must exist
# and pass (exit 3 NOT_RUN while it is missing).
set -uo pipefail
CF_CHECK_NAME=check_rtl
# shellcheck source=lib/common.sh
source "$(dirname "${BASH_SOURCE[0]}")/lib/common.sh"
# shellcheck source=lib/domain_check.sh
source "$(dirname "${BASH_SOURCE[0]}")/lib/domain_check.sh"
cf_domain_check rtl tests/preflight/test_rtl_preflight.py tests/rtl "TT-02..07, BUILD-02..04" hw
