#!/usr/bin/env bash
# rtl-{bl,cf,linux}-<width> entry point (BUILD_REPRO_SPEC.md section 4).
#   bash scripts/run_rtl.sh <bl|cf|linux> <128|256|512|1024|2048>
# Delegates to scripts/flows/rtl_<kind>.sh once that flow exists; until then it writes an
# actionable BLOCKED receipt to out/<date>/<run_id>/<profile>/manifest.json and exits 2.
set -uo pipefail
CF_CHECK_NAME=run_rtl
# shellcheck source=lib/common.sh
source "$(dirname "${BASH_SOURCE[0]}")/lib/common.sh"
cd "${CF_ROOT}" || exit 1

kind="${1:-}"; width="${2:-}"
case "$width" in 128|256|512|1024|2048) ;; *) cf_die "usage: run_rtl.sh <bl|cf|linux> <128|256|512|1024|2048>" ;; esac
case "$kind" in
  bl)
    case "$width" in 128|256) profile="OcelotReference${width}" ;; *) profile="U50CacheBaselineVLEN${width}" ;; esac
    mode=bare_metal; test_id="TT-0$([ "$width" -eq 128 ] && echo 3 || echo 4)"
    prereq="Phase-1 flow scripts/flows/rtl_bl.sh: Verilator build of the supplied SmallBobcat VLEN=${width} config (OCELOT_JOBS<=8) with vlenb/RVV/FP16 oracle checks"
    evidence="contracts/readiness_matrix.json CPU-03, CPU-14; contracts/host_tools.json (verilator 5.026 present)"
    ;;
  cf)
    profile="U50CacheFlexVLEN${width}"; mode=bare_metal; test_id="TT-07"
    prereq="CacheFlex RTL (InclusiveCache X-state ways, SPM LSQ, bridges; contracts/l2_topology_adr.md) and scripts/flows/rtl_cf.sh"
    evidence="contracts/readiness_matrix.json CPU-06, CPU-07, CPU-09 = NO"
    ;;
  linux)
    profile="U50CacheFlexVLEN${width}"; mode=linux_guest; test_id="SRC-LNX-01"
    prereq="RV64 Linux boot bundle (linux/: OpenSBI medeleg[24] overlay, DTB, /dev/cacheflex driver) and CacheFlex RTL; scripts/flows/rtl_linux.sh"
    evidence="contracts/readiness_matrix.json CPU-17, CPU-18"
    ;;
  *) cf_die "usage: run_rtl.sh <bl|cf|linux> <width>" ;;
esac

flow="scripts/flows/rtl_${kind}.sh"
if [ -x "$flow" ]; then
  exec bash "$flow" "$width" "$profile"
fi
cf_python scripts/lib/emit_receipt.py --out-root "${CF_OUT_ROOT:-${CF_ROOT}/out}" --status BLOCKED --environment rtl_sim --runtime-mode "$mode" \
  --profile "$profile" --test-id "$test_id" \
  --reason "rtl-${kind}-${width} flow not implemented yet (${flow} missing)" \
  --prerequisite "$prereq" --evidence "$evidence" \
  --next-action "Implement ${flow} in the owning phase; rerun 'make rtl-${kind}-${width}'"
