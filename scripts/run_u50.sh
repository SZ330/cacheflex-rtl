#!/usr/bin/env bash
# u50-synth-<width>, u50-route-<width> and u50-run-<scalar|rvv|cf|linux> entry points.
#   bash scripts/run_u50.sh synth|route <128|256|512|1024|2048>
#   bash scripts/run_u50.sh run <scalar|rvv|cf|linux>
# Delegates to scripts/flows/u50_<step>.sh when present; otherwise writes an actionable BLOCKED
# receipt and exits 2 (never a fake PASS).
set -uo pipefail
CF_CHECK_NAME=run_u50
# shellcheck source=lib/common.sh
source "$(dirname "${BASH_SOURCE[0]}")/lib/common.sh"
cd "${CF_ROOT}" || exit 1

step="${1:-}"; arg="${2:-}"
case "$step" in
  synth|route)
    case "$arg" in 128|256|512|1024|2048) ;; *) cf_die "usage: run_u50.sh $step <128|256|512|1024|2048>" ;; esac
    profile="U50CacheFlexVLEN${arg}"
    env=$([ "$step" = synth ] && echo fpga_synthesis || echo fpga_placed_routed)
    mode=none; test_id=$([ "$step" = synth ] && echo BUILD-06 || echo BUILD-07)
    prereq="Synthesizable CacheFlex SoC top (hw/) plus fpga/u50 Vivado scripts, XDC and shell integration"
    evidence="contracts/readiness_matrix.json U50-CPU-01..07; Vivado 2025.1 present (contracts/host_tools.json)"
    ;;
  run)
    case "$arg" in scalar|rvv) profile="U50CacheBaselineVLEN512" ;; cf|linux) profile="U50CacheFlexVLEN512" ;;
      *) cf_die "usage: run_u50.sh run <scalar|rvv|cf|linux>" ;; esac
    env=u50_board; mode=$([ "$arg" = linux ] && echo linux_guest || echo bare_metal); test_id="TT-09"
    if lspci -d 10ee: 2>/dev/null | grep -q .; then card="Xilinx PCIe device present"; else card="no Xilinx PCIe device (lspci -d 10ee:)"; fi
    prereq="Physical Alveo U50 with XRT, a routed bitstream (u50-route-*) and host/ runtime; ${card}"
    evidence="contracts/host_tools.json u50_card/xrt; contracts/readiness_matrix.json U50-CPU-*"
    ;;
  *) cf_die "usage: run_u50.sh synth|route <width> | run <scalar|rvv|cf|linux>" ;;
esac

flow="scripts/flows/u50_${step}.sh"
if [ -x "$flow" ]; then
  exec bash "$flow" "$arg"
fi
cf_python scripts/lib/emit_receipt.py --out-root "${CF_OUT_ROOT:-${CF_ROOT}/out}" --status BLOCKED --environment "$env" --runtime-mode "$mode" \
  --profile "$profile" --test-id "$test_id" \
  --reason "u50-${step}-${arg} flow not implemented yet (${flow} missing)" \
  --prerequisite "$prereq" --evidence "$evidence" \
  --next-action "Implement ${flow} in the U50 phase; rerun 'make u50-${step}-${arg}'"
