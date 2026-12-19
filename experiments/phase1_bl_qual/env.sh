# Phase-1 BL qualification environment (source this file; bash only).
#
# Pins the native host toolchains named in BUILD_REPRO_SPEC.md §4 and the
# server-safety caps (bounded -j, bounded JVM heap, TMPDIR on /data2).

P1_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
P1_ROOT="$(cd "$P1_DIR/../.." && pwd)"
CY_DIR="$P1_ROOT/3rdparty/chipyard"
export P1_DIR P1_ROOT CY_DIR

# --- server safety ---------------------------------------------------------
export OCELOT_JOBS="${OCELOT_JOBS:-8}"
if [ "$OCELOT_JOBS" -gt 16 ]; then OCELOT_JOBS=16; fi
export TMPDIR="${TMPDIR:-/workspace/tmp}"
case "$TMPDIR" in /data2/*) ;; *) TMPDIR=/workspace/tmp ;; esac
mkdir -p "$TMPDIR"
export SBT_OPTS="-Xmx8g -Xss8m"
export JAVA_HEAP_SIZE=8G
export JAVA_TMP_DIR="$TMPDIR/p1_java_tmp"
mkdir -p "$JAVA_TMP_DIR"
export JAVA_TOOL_OPTIONS="-Xmx8g -Xss8m -Dsbt.supershell=false -Djava.io.tmpdir=$JAVA_TMP_DIR"

# --- build products (outside tracked trees) --------------------------------
# Default to the project's shared build cache so Phase-2 workers can reuse the
# BL simulators; fall back to the git-ignored out/ directory.
if [ -z "${P1_OUT:-}" ]; then
  if [ -n "${SOLACE_BUILD_CACHE:-}" ]; then
    P1_OUT="$SOLACE_BUILD_CACHE/phase1_bl_qual"
  else
    P1_OUT="$P1_ROOT/out/phase1_bl_qual"
  fi
fi
export P1_OUT
mkdir -p "$P1_OUT"

# --- toolchains (BUILD_REPRO_SPEC.md §4) ------------------------------------
export RISCV_GCC_ROOT=/opt/eda_tools/vortex_tools/riscv64-gnu-toolchain
# Chipyard's common.mk requires $RISCV (it only adds -I/-L paths for the
# simulator, which the Phase-1 harness does not use).
export RISCV="$RISCV_GCC_ROOT"
export RV_GCC="$RISCV_GCC_ROOT/bin/riscv64-unknown-elf-gcc"
export RV_OBJDUMP="$RISCV_GCC_ROOT/bin/riscv64-unknown-elf-objdump"
export RV_OBJCOPY="$RISCV_GCC_ROOT/bin/riscv64-unknown-elf-objcopy"
export RV_NM="$RISCV_GCC_ROOT/bin/riscv64-unknown-elf-nm"
export VERILATOR_ROOT_BIN=/opt/eda_tools/vortex_tools/verilator/bin
export GCC14_BIN=/opt/rh/gcc-toolset-14/root/usr/bin

# Chisel / Scala / firtool (prints a banner; silence it)
# shellcheck disable=SC1091
source /workspace/local_tools/bin/chisel-env.sh >/dev/null 2>&1
# chisel-env.sh overrides SBT_OPTS only when unset; re-assert the cap.
export SBT_OPTS="-Xmx8g -Xss8m"

export PATH="$P1_DIR/scripts/bin:$VERILATOR_ROOT_BIN:$GCC14_BIN:$PATH"
export CC="$GCC14_BIN/gcc"
export CXX="$GCC14_BIN/g++"

# ccache for the Verilator C++ compile (shared project cache when available)
if command -v ccache >/dev/null 2>&1; then
  export OBJCACHE=ccache
  export CCACHE_DIR="${CCACHE_DIR:-$TMPDIR/p1_ccache}"
fi
