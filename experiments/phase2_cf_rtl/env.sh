# Phase-2 CacheFlex RTL environment (source this file; bash only).
#
# Reuses the Phase-1 toolchain pins and server-safety caps (experiments/phase1_bl_qual/env.sh) and adds
# the Phase-2 build products.  CacheFlex (CF) profiles are compiled from an overlay tree
#   $P2_OUT/chipyard = pristine 3rdparty/chipyard (pinned gitlinks, untouched) + hw/cacheflex/overlay/**
# (BUILD_REPRO_SPEC.md section 1: "or via versioned overlays in hw/"); the BL profiles stay the Phase-1
# simulators built from the untouched pinned tree.
P2_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=../phase1_bl_qual/env.sh
source "$P2_DIR/../phase1_bl_qual/env.sh"
P2_ROOT="$P1_ROOT"
P2_HW="$P2_ROOT/hw/cacheflex"
if [ -z "${P2_OUT:-}" ]; then
  if [ -n "${SOLACE_BUILD_CACHE:-}" ]; then
    P2_OUT="$SOLACE_BUILD_CACHE/phase2_cf_rtl"
  else
    P2_OUT="$P2_ROOT/out/phase2_cf_rtl"
  fi
fi
P2_CY="$P2_OUT/chipyard"
export P2_DIR P2_ROOT P2_HW P2_OUT P2_CY
# Phase-2 firtool front shim (drops SFC-applied BoringUtils wiring annotations, then the Phase-1 shim).
export PATH="$P2_DIR/scripts/bin:$PATH"
mkdir -p "$P2_OUT"
