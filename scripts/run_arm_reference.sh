#!/usr/bin/env bash
# arm-reference-rerun: isolated 191-cell Arm SVE gem5 reproduction from 3rdparty/cacheflex-ae
# (REFERENCE_REPRODUCTION, environment arm_reference_gem5).  Requires the checked-out submodule,
# build/ARM/gem5.opt and m5op.o; otherwise writes an actionable BLOCKED receipt and exits 2.
set -uo pipefail
CF_CHECK_NAME=run_arm_reference
# shellcheck source=lib/common.sh
source "$(dirname "${BASH_SOURCE[0]}")/lib/common.sh"
cd "${CF_ROOT}" || exit 1

ae=3rdparty/cacheflex-ae
flow=scripts/flows/arm_reference.sh
if [ -x "$flow" ] && [ -x "$ae/build/ARM/gem5.opt" ]; then
  exec bash "$flow"
fi
missing=()
[ -f "$ae/run_all.sh" ] || missing+=("${ae} not checked out")
[ -x "$ae/build/ARM/gem5.opt" ] || missing+=("${ae}/build/ARM/gem5.opt not built")
[ -x "$flow" ] || missing+=("${flow} missing")
cf_python scripts/lib/emit_receipt.py --out-root "${CF_OUT_ROOT:-${CF_ROOT}/out}" --status BLOCKED --environment arm_reference_gem5 \
  --profile arm_reference --vlen 512 --test-id G4 \
  --reason "arm-reference-rerun prerequisites missing: $(printf '%s; ' "${missing[@]}")" \
  --prerequisite "Checked-out ${ae} at its pinned SHA, gem5 ARM build (build/ARM/gem5.opt + m5op.o), AArch64 GCC 15.2, QEMU 7.2.0, ~20 GB disk" \
  --evidence "contracts/source_lock.json (3rdparty/cacheflex-ae pin); contracts/host_tools.json gem5_arm" \
  --next-action "Initialise ${ae} read-only, build gem5 with -j8, then implement ${flow} (run_all.sh -j 8 + 5% comparator)"
