# Phase-3 guest Linux build environment (source this file; bash only).
#
# Pins the toolchains and the server-safety caps (BUILD_REPRO_SPEC.md §4) for the
# out-of-tree OpenSBI / Linux / BusyBox / userspace builds of the RV64 guest boot
# bundle.  Nothing here writes inside 3rdparty/: every source tree is exported from
# its pinned gitlink into $P3_OUT/src and patched there (linux/scripts/bundle.py).

P3_LINUX_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
P3_ROOT="$(cd "$P3_LINUX_DIR/.." && pwd)"
export P3_LINUX_DIR P3_ROOT

# --- server safety ---------------------------------------------------------
export OCELOT_JOBS="${OCELOT_JOBS:-8}"
if [ "$OCELOT_JOBS" -gt 16 ]; then OCELOT_JOBS=16; fi
export TMPDIR="${TMPDIR:-/workspace/tmp}"
case "$TMPDIR" in /data2/*) ;; *) TMPDIR=/workspace/tmp ;; esac
mkdir -p "$TMPDIR"

# --- build products (outside tracked trees) --------------------------------
if [ -z "${P3_OUT:-}" ]; then
  if [ -n "${SOLACE_BUILD_CACHE:-}" ]; then
    P3_OUT="$SOLACE_BUILD_CACHE/phase3_linux"
  else
    P3_OUT="$P3_ROOT/out/phase3_linux"
  fi
fi
export P3_OUT

# Phase-1 BL simulators (built by experiments/phase1_bl_qual, reused unmodified)
if [ -z "${P1_OUT:-}" ]; then
  if [ -n "${SOLACE_BUILD_CACHE:-}" ]; then
    P1_OUT="$SOLACE_BUILD_CACHE/phase1_bl_qual"
  else
    P1_OUT="$P3_ROOT/out/phase1_bl_qual"
  fi
fi
export P1_OUT

# --- guest Linux toolchain ---------------------------------------------------
# Chipyard's pinned riscv-tools 1.0.3 (conda-reqs/riscv-tools.yaml, ucb-bar
# riscv-tools-feedstock; pkgversion g2ee5e430018): riscv64-unknown-linux-gnu GCC
# 12.2.0 + binutils 2.39 + glibc 2.33 sysroot -- the toolchain FireMarshal builds
# its Linux 6.2 / OpenSBI / BusyBox with.  Its cc1 links the conda mpfr/gmp/mpc
# libraries and its ar links libfl (flex), which live next to it in the same
# package cache.  Versions and hashes: linux/toolchain.lock.json, which bundle.py checks before
# it builds.
export P3_CONDA_PKGS="${P3_CONDA_PKGS:-/workspace/.conda/pkgs}"
export P3_LINUX_TC="${P3_LINUX_TC:-$P3_CONDA_PKGS/riscv-tools-1.0.3-0_h1234567_ga1b1b14/riscv-tools}"
export P3_CROSS="$P3_LINUX_TC/bin/riscv64-unknown-linux-gnu-"
export P3_SYSROOT="$P3_LINUX_TC/sysroot"
export P3_TC_LIBS="$P3_CONDA_PKGS/mpfr-4.2.2-ha2cb11d_1/lib:$P3_CONDA_PKGS/gmp-6.3.0-hfd2156b_3/lib:$P3_CONDA_PKGS/mpc-1.4.1-ha2cb11d_0/lib:$P3_CONDA_PKGS/flex-2.6.4-h58526e2_1004/lib"
case ":${LD_LIBRARY_PATH:-}:" in
  *":$P3_TC_LIBS:"*) ;;
  *) export LD_LIBRARY_PATH="$P3_TC_LIBS${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}" ;;
esac

# host C compiler for kernel host tools / unit tests (gcc-toolset-14)
export P3_HOSTCC="${P3_HOSTCC:-/opt/rh/gcc-toolset-14/root/usr/bin/gcc}"
[ -x "$P3_HOSTCC" ] || P3_HOSTCC=gcc

# Verilator runtime is statically linked into the Phase-1 simulators; nothing to add.
