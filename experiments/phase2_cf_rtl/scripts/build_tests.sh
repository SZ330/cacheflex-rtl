#!/bin/bash
# Build the Phase-2 CacheFlex bare-metal test images for one VLEN.
#
#   build_tests.sh <vlen> [name ...]      (default: every test of scripts/p2catalog.py)
#
# Products in $P2_OUT/vlen_<N>/tests/: <test>.elf/.bin/.hex/.dis/.syms.json and tests_manifest.json (ELF/BIN/HEX
# SHA-256 per image).  Same toolchain, flags and image conversion as Phase 1 (experiments/phase1_bl_qual), plus
# the Phase-2 runtime (tests/common/cf_rt.c, cf_mode.S) and the generated contract headers
# (contracts/generated/cacheflex_isa.h): all CacheFlex encodings/CSR/field constants come from the registry.
# Workload images (catalog "sw"/"gen", tests/cf_gemm.c, tests/cf_attn.c) also link the CacheFlex SW stack exactly as
# sw/Makefile builds it for the guest (USER_SRCS + PRIV_SRCS minus the guest firmware, same flags, -O3, the
# CF_VARIANT_CF / CF_PRIVILEGED split) behind tests/common/cf_sw_platform.c, plus a generated input header
# (scripts/p2workloads.py).
set -euo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/../env.sh"

VLEN="${1:?usage: build_tests.sh <vlen> [name...]}"
shift || true
T="$P2_OUT/vlen_$VLEN/tests"
mkdir -p "$T"

MARCH=rv64imafdv
CFLAGS=(-march=$MARCH -mabi=lp64d -mcmodel=medany -O2 -g
        -ffreestanding -fno-builtin -fno-tree-vectorize -fno-common
        -nostdlib -nostartfiles -static -mno-relax
        -Wall -Wno-unused-function
        -DVLEN_BITS="$VLEN" -DP1_OUT_BYTES='(4u << 20)'
        -I"$P2_DIR/tests/common" -I"$P1_DIR/tests/common" -I"$P2_ROOT/contracts/generated"
        -ffile-prefix-map="$P2_ROOT"=. -ffile-prefix-map="$P2_OUT"=P2_OUT)
LDFLAGS=(-Wl,--no-warn-rwx-segments -T "$P1_DIR/tests/common/link.ld")
RT=("$P1_DIR/tests/common/crt.S" "$P1_DIR/tests/common/p1_rt.c" "$P2_DIR/tests/common/cf_rt.c"
    "$P2_DIR/tests/common/cf_mode.S")
SW="$P2_ROOT/sw"
SWINC=(-I"$P2_ROOT/contracts/generated" -I"$SW/compiler" -I"$SW/firmware" -I"$SW/runtime" -I"$SW/kernels"
       -I"$SW/apps" -I"$T/gen")
# sw/Makefile GUEST_CFLAGS (+ -O3 of its optimized images); the console define is unused (no guest firmware)
SWFLAGS=(-march=$MARCH -mabi=lp64d -mcmodel=medany -std=gnu11 -ffreestanding -fno-common -fno-math-errno
         -ffp-contract=off -fno-pic -g -Wall -Wextra -Werror -Wno-unused-parameter -O3 -DCF_ENV_NAME='"rtl_sim"'
         -DCF_CONSOLE_HTIF=0 -ffile-prefix-map="$P2_ROOT"=.)
mkdir -p "$T/gen"
python3 "$SW/compiler/cacheflex_asm.py" gen-header --out "$T/gen/cf_registry_gen.h"
cd "$P2_DIR"

build() { # name test_id [-Ddefs] [+sw=<0|1>] [+gen=<kind>:<id>] sources...
  local name="$1" id="$2"; shift 2
  local srcs=() defs=() objs=() s o sw="" gen="" v
  for a in "$@"; do
    case "$a" in -D*) defs+=("$a") ;; +sw=*) sw="${a#+sw=}" ;; +gen=*) gen="${a#+gen=}" ;; *) srcs+=("$a") ;; esac
  done
  rm -rf "$T/obj/$name"; mkdir -p "$T/obj/$name"
  if [ -n "$gen" ]; then
    python3 "$P2_DIR/scripts/p2workloads.py" "${gen%%:*}" "${gen#*:}" "$T/obj/$name/wl_inputs.h"
    defs+=(-DCF_WL_HEADER='"wl_inputs.h"' -I"$T/obj/$name")
  fi
  if [ -n "$sw" ]; then
    defs+=(-DCF_VARIANT_CF="$sw" "${SWINC[@]}")
    local priv=(); [ "$sw" = 1 ] && priv=(-DCF_PRIVILEGED)
    for v in runtime/cacheflex_rt.c:user firmware/cf_util.c:user kernels/cf_vec.c:user kernels/gemm_fp16.c:user \
             kernels/attention_fp16.c:user kernels/cf_verify.c:user firmware/monitor_svc.c:priv runtime/cacheflex_rt.c:priv; do
      s="${v%%:*}"
      [ "${v#*:}" = priv ] && [ "$sw" != 1 ] && [ "$s" = runtime/cacheflex_rt.c ] && continue
      o="$T/obj/$name/sw_$(basename "$s" .c).${v#*:}.o"
      if [ "${v#*:}" = priv ]; then
        "$RV_GCC" "${SWFLAGS[@]}" "${SWINC[@]}" -DCF_VARIANT_CF="$sw" "${priv[@]}" -c -o "$o" "$SW/$s"
      else
        "$RV_GCC" "${SWFLAGS[@]}" "${SWINC[@]}" -DCF_VARIANT_CF="$sw" -c -o "$o" "$SW/$s"
      fi
      objs+=("$o")
    done
    # the P1 runtime provides memset/memcpy/memcmp; cf_util.c's copies are kept as weak fallbacks
    "$RV_OBJCOPY" -W memset -W memcpy -W memmove -W memcmp "$T/obj/$name/sw_cf_util.user.o"
  fi
  for s in "${RT[@]}" "${srcs[@]}"; do
    o="$T/obj/$name/$(basename "$s").o"
    "$RV_GCC" "${CFLAGS[@]}" "${defs[@]}" -DP1_TEST_ID="$id" -c -o "$o" "$s"
    objs+=("$o")
  done
  "$RV_GCC" "${CFLAGS[@]}" "${LDFLAGS[@]}" -o "$T/$name.elf" "${objs[@]}"
  "$RV_OBJDUMP" -d "$T/$name.elf" > "$T/$name.dis"
  "$RV_OBJCOPY" -O binary "$T/$name.elf" "$T/$name.bin"
  python3 "$P1_DIR/scripts/elf2hex.py" "$T/$name.bin" "$T/$name.hex"
  "$RV_NM" "$T/$name.elf" | python3 -c '
import json, sys
want = {"tohost", "fromhost", "p1_progress", "p1_outbuf", "_end", "_bss_end"}
syms = {}
for line in sys.stdin:
    p = line.split()
    if len(p) == 3 and p[2] in want:
        syms[p[2]] = int(p[0], 16)
json.dump(syms, open(sys.argv[1], "w"), indent=1, sort_keys=True)
' "$T/$name.syms.json"
  echo "[build_tests] VLEN=$VLEN $name ok ($(stat -c %s "$T/$name.bin") B)"
}

mapfile -t ROWS < <(python3 "$P2_DIR/scripts/p2catalog.py" --build-rows "$@")
for row in "${ROWS[@]}"; do
  # shellcheck disable=SC2086
  build $row
done

python3 "$P2_DIR/scripts/p2catalog.py" --manifest "$T" --vlen "$VLEN" --gcc "$RV_GCC" --march "$MARCH"
echo "[build_tests] VLEN=$VLEN done -> $T"
