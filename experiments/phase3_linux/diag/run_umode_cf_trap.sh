#!/usr/bin/env bash
# Run umode_cf_trap.c on the unmodified Phase-1 BL simulators, all given widths at once.
#
#   run_umode_cf_trap.sh OUT_DIR [VLEN ...]      (default 128 256 512 1024 2048)
#
# Uses the Phase-1 start-up code, console and linker script read-only, and writes only to OUT_DIR:
# vlen_N.console.log, vlen_N.harness.log and inputs.sha256.  Exits 0 if every width reports verdict=PASS and
# rtl_errors=0.  A diagnostic, never a qualification receipt.
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="$(cd "$HERE/../../.." && pwd)"
mkdir -p "${1:?usage: run_umode_cf_trap.sh OUT_DIR [VLEN ...]}"
OUT="$(cd "$1" && pwd)"
shift
[ $# -gt 0 ] || set -- 128 256 512 1024 2048
# shellcheck disable=SC1091
source "$ROOT/experiments/phase1_bl_qual/env.sh"

declare -A CONFIG=([128]=SmallBobcatV128Config [256]=SmallBobcatConfig [512]=SmallBobcatV512Config
                   [1024]=SmallBobcatV1024Config [2048]=SmallBobcatV2048Config)
C="$P1_DIR/tests/common"
W="$OUT/build"
mkdir -p "$W"
: > "$OUT/inputs.sha256"
declare -A PID
for v in "$@"; do
  sim="$P1_OUT/vlen_$v/simulator-${CONFIG[$v]}"
  want="$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["build"]["simulator_sha256"])' \
          "$ROOT/results/phase1/vlen_$v/build_receipt.json")"
  echo "$want  $sim" | sha256sum -c --quiet
  elf="$W/umode_cf_trap_$v.elf"
  "$RV_GCC" -march=rv64imafdv_zifencei -mabi=lp64d -mcmodel=medany -O2 -ffreestanding -fno-builtin -fno-tree-vectorize \
    -nostdlib -nostartfiles -static -Wall -Wextra -DVLEN_BITS="$v" -I"$C" -I"$ROOT/sw/linux/include" \
    -I"$ROOT/contracts/generated" -Wl,--no-warn-rwx-segments -T "$C/link.ld" -o "$elf" \
    "$C/crt.S" "$C/p1_rt.c" "$HERE/umode_cf_trap.c"
  "$RV_OBJCOPY" -O binary "$elf" "${elf%.elf}.bin"
  python3 "$P1_DIR/scripts/elf2hex.py" "${elf%.elf}.bin" "${elf%.elf}.hex"
  (cd "$OUT" && sha256sum "build/umode_cf_trap_$v.bin") >> "$OUT/inputs.sha256"
  echo "$want  simulator-${CONFIG[$v]}" >> "$OUT/inputs.sha256"
  sym() { "$RV_NM" "$elf" | awk -v s="$1" '$3 == s { print $1 }'; }
  "$sim" +loadmem="${elf%.elf}.hex" +loadmem_addr=80000000 +tohost="$(sym tohost)" +fromhost="$(sym fromhost)" \
    +progress="$(sym p1_progress)" +max-cycles=20000000 \
    > "$OUT/vlen_$v.console.log" 2> "$OUT/vlen_$v.harness.log" &
  PID[$v]=$!
done
rc=0
for v in "$@"; do
  wait "${PID[$v]}" || true
  line="$(grep "RESULT verdict=" "$OUT/vlen_$v.harness.log" || echo "no RESULT line")"
  echo "VLEN=$v $line"
  case "$line" in *verdict=PASS*rtl_errors=0*) ;; *) rc=1 ;; esac
done
exit $rc
