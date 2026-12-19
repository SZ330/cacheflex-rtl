#!/usr/bin/env bash
# check-sources (TT-01, PLAT-01..06): validate parent and nested gitlinks, pinned checkouts and a
# clean working tree against contracts/source_lock.json.  Read-only with respect to submodules.
#   bash scripts/check_sources.sh [--allow-dirty]   validate (exit 0 PASS, 1 FAIL, 2 BLOCKED)
#   bash scripts/check_sources.sh --write-lock      regenerate contracts/source_lock.json
set -uo pipefail
CF_CHECK_NAME=check_sources
# shellcheck source=lib/common.sh
source "$(dirname "${BASH_SOURCE[0]}")/lib/common.sh"
cd "${CF_ROOT}" || exit 1
GIT_OPTIONAL_LOCKS=0 cf_python scripts/lib/source_lock.py "$@"
