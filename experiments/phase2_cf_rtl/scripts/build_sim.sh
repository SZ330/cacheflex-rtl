#!/bin/bash
# Build the Phase-2 CacheFlex (CF) Verilator simulator for one VLEN.
#
#   build_sim.sh <vlen> [stage ...]
#   stages (default: all, in order): tree elab verilog verilate compile
#
# tree     : prepare_tree.sh: $P2_CY = pinned 3rdparty/chipyard + hw/cacheflex/overlay (fail-closed provenance)
# elab     : sbt Chisel elaboration of U50CacheFlexVLEN<N>Config from the overlay tree (unmodified
#            Chipyard Makefile, `firrtl` target)
# verilog  : firtool + uniquify + MacroCompiler (unmodified Chipyard Makefile,
#            `verilog` target, firtool through scripts/bin/firtool shim)
# verilate : Verilator 5.026 C++ generation with the fesvr-free Phase-1 TSI host
#            (phase1 harness p1_tsi.cc/p1_stubs.cc) and the Phase-2 main/DRAM/counter
#            files (harness/p2_*.cc: CacheFlex counter dump, DRAM bus-fault injection)
# compile  : C++ compile of the verilated model (make -j$OCELOT_JOBS)
#
# Products: $P2_OUT/vlen_<N>/ ; per-stage timing in build_timing.json. The BL simulators are the
# Phase-1 ones (experiments/phase1_bl_qual, untouched pinned tree, supplied configs).
set -euo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/../env.sh"
CY_DIR="$P2_CY"

VLEN="${1:?usage: build_sim.sh <vlen> [stage...]}"
shift || true
case "$VLEN" in
  128|256|512|1024|2048) CONFIG="U50CacheFlexVLEN${VLEN}Config" ;;
  *) echo "unsupported VLEN $VLEN" >&2; exit 2 ;;
esac
STAGES=("$@")
[ ${#STAGES[@]} -eq 0 ] && STAGES=(tree elab verilog verilate compile)
for s in "${STAGES[@]}"; do
  case "$s" in tree|elab|verilog|verilate|compile|relink) ;; *) echo "unknown stage $s" >&2; exit 2 ;; esac
done

W="$P2_OUT/vlen_$VLEN"
GEN="$W/generated-src"
LONG=chipyard.TestHarness.$CONFIG
BUILD="$GEN/$LONG"
MODEL_DIR="$W/model"
SIM_BIN="$W/simulator-$CONFIG"
TIMING="$W/build_timing.json"
mkdir -p "$W" "$W/logs"
export P1_FIRTOOL_LOG="$W/logs/firtool_argv.log"
H1="$P1_DIR/harness"
H2="$P2_DIR/harness"

# -j1: host GNU make 4.2.1 predates grouped targets (`&:`, make >= 4.3), so a
# parallel make would launch the multi-output sbt/firtool recipes once per
# output concurrently (observed: duplicate sbt servers, "Address already in
# use"). sbt/firtool are internally multi-threaded; JVM heap is capped by
# SBT_OPTS/JAVA_TOOL_OPTIONS.
# ENABLE_CUSTOM_FIRRTL_PASS=1 (official Chipyard switch): the Scala FIRRTL
# compiler lowers to Low FIRRTL (and replaces seq-mems) before firtool. The
# CHIRRTL path cannot be used with firtool-1.99.1, which only accepts FIRRTL
# >= 2.0.0, where partial connects (`<-`, emitted by Chisel 3.5.6) are gone.
CY_MAKE=(env -u MAKEFLAGS make -C "$CY_DIR/sims/verilator" -j1
         CONFIG="$CONFIG" gen_dir="$GEN" SBT_BIN=sbt ENABLE_CUSTOM_FIRRTL_PASS=1)

record() { # stage start end rc log
  python3 - "$TIMING" "$1" "$2" "$3" "$4" "$5" <<'EOF'
import json, sys, os
path, stage, t0, t1, rc, log = sys.argv[1], sys.argv[2], float(sys.argv[3]), float(sys.argv[4]), int(sys.argv[5]), sys.argv[6]
d = json.load(open(path)) if os.path.exists(path) else {}
e = {"start_epoch": t0, "end_epoch": t1, "seconds": round(t1 - t0, 1), "rc": rc}
# An up-to-date make re-run ("Nothing to be done") must not replace the
# timing of the run that actually built the stage.
e["noop"] = rc == 0 and "Nothing to be done" in open(log, errors="replace").read()
d.setdefault("history", []).append(dict(e, stage=stage))
if not (e["noop"] and d.get(stage, {}).get("rc") == 0):
    d[stage] = e
json.dump(d, open(path, "w"), indent=2, sort_keys=True)
EOF
}

run_stage() { # name cmd...
  local name="$1"; shift
  local log="$W/logs/build_$name.log"
  local t0 t1 rc
  echo "[build_sim] VLEN=$VLEN stage=$name log=$log"
  t0=$(date +%s.%N)
  set +e
  ( "$@" ) >"$log" 2>&1
  rc=$?
  set -e
  t1=$(date +%s.%N)
  record "$name" "$t0" "$t1" "$rc" "$log"
  echo "[build_sim] VLEN=$VLEN stage=$name rc=$rc ($(python3 -c "print(round($t1-$t0,1))") s)"
  if [ $rc -ne 0 ]; then tail -40 "$log"; exit $rc; fi
}

stage_tree() {
  bash "$P2_DIR/scripts/prepare_tree.sh"
  cp "$P2_CY/cacheflex_provenance.json" "$W/cacheflex_provenance.json"
}

stage_elab() {
  # Only the FIRRTL/annotation outputs of the Chisel generator: common.mk sets
  # SFC_LEVEL/MFC_LOWERING_OPTIONS via $(eval) inside the appended-anno recipe,
  # so that recipe must run in the same make invocation as firtool (verilog).
  "${CY_MAKE[@]}" "$BUILD/$LONG.fir"
}

stage_verilog() {
  : > "$P1_FIRTOOL_LOG"   # only the verilog stage runs firtool
  rm -f "$BUILD/$LONG.appended.anno.json"
  "${CY_MAKE[@]}" verilog
}

# C++ sources from the Chipyard sim file list that need riscv-fesvr (absent on
# this host: toolchains/riscv-tools/riscv-isa-sim is not populated) or are
# replaced by the Phase-1 harness.
P1_DROP_RE='/(emulator\.cc|SimDTM\.cc|SimSerial\.cc|testchip_tsi\.cc|testchip_tsi\.h|SimDRAM\.cc|mm_dramsim2\.cc|mm_dramsim2\.h|SimJTAG\.cc|remote_bitbang\.cc|remote_bitbang\.h|verilator\.h)$'

stage_verilate() {
  local flist="$W/p2_sim_files.f"
  grep -v -E "$P1_DROP_RE" "$BUILD/sim_files.common.f" > "$flist"
  local h
  for h in "$H1/p1_tsi.cc" "$H1/p1_stubs.cc" "$H2"/p2_*.cc; do echo "$h" >> "$flist"; done
  # Collect DPI imports for provenance (must all be satisfied by the harness)
  grep -h -o 'import "DPI-C"[^;(]*' $(grep -E '\.(s?v|sv)$' "$flist") 2>/dev/null \
    | sort -u > "$W/logs/dpi_imports.txt" || true
  rm -rf "$MODEL_DIR"; mkdir -p "$MODEL_DIR"
  local CXXF="-O2 -std=c++17 -I$CY_DIR/generators/testchipip/src/main/resources/testchipip/csrc -I$BUILD/gen-collateral -I$H1 -I$H2 -DVERILATOR -DTEST_HARNESS=VTestHarness -include $MODEL_DIR/VTestHarness.h -include $H1/p1_harness.h"
  # Lint waivers: Chipyard's VERILATOR_OPT_FLAGS, plus two Verilator-5 errors
  # the Verilator-4-era Chipyard flow never hit: --no-timing (SimJTAG.v uses
  # `#0.1` delays; NEEDTIMINGOPT) and -Wno-ENUMVALUE (Ocelot tt_id.sv:367
  # implicit logic->enum assignment, an error by default since 5.024).
  verilator --cc --exe \
    --top-module TestHarness \
    -O3 --x-assign fast --x-initial fast \
    --output-split 10000 --output-split-cfuncs 100 \
    --threads 1 --no-timing \
    --assert -Wno-fatal -Wno-ENUMVALUE \
    -Wno-PINCONNECTEMPTY -Wno-ASSIGNDLY -Wno-DECLFILENAME -Wno-UNUSED \
    -Wno-UNOPTFLAT -Wno-BLKANDNBLK -Wno-style \
    --timescale 1ns/1ps --max-num-width 1048576 \
    +define+PRINTF_COND=\$c\(\"p1_verbose\",\"\&\&\"\,\"p1_done_reset\"\) \
    +define+STOP_COND=\$c\(\"p1_done_reset\"\) \
    -I"$BUILD/gen-collateral" \
    --vpi \
    -CFLAGS "$CXXF" \
    -LDFLAGS "-lpthread" \
    "$H2/p2_counters.vlt" \
    -f "$flist" \
    -o "$SIM_BIN" -Mdir "$MODEL_DIR"
}

stage_compile() {
  # VK_PCH_I_*= : the -include'd harness headers in CXXF (needed by the
  # $c() PRINTF/STOP conditions inside the model) precede Verilator's
  # precompiled-header -include, which GCC then refuses; build without PCH.
  make -C "$MODEL_DIR" -f VTestHarness.mk -j"$OCELOT_JOBS" VM_PARALLEL_BUILDS=1 \
    VK_PCH_I_FAST= VK_PCH_I_SLOW= \
    CXX="$CXX" LINK="$CXX" OBJCACHE="${OBJCACHE:-}"
  ls -la "$SIM_BIN"
}

# relink: incremental rebuild after a harness/*.cc change (keeps the timing of
# the full `compile` stage intact).
stage_relink() { stage_compile; }

for s in "${STAGES[@]}"; do
  case "$s" in
    tree|elab|verilog|verilate|compile|relink) run_stage "$s" "stage_$s" ;;
    *) echo "unknown stage $s" >&2; exit 2 ;;
  esac
done
echo "[build_sim] VLEN=$VLEN done: ${STAGES[*]}"
