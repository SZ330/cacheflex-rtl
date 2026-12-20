#!/bin/bash
# Generate and build the Phase-1 bare-metal RV64+RVV test images for one VLEN.
#
#   build_tests.sh <vlen> [seed]
#
# Products in $P1_OUT/vlen_<N>/tests/: gen/ (generated sources, operand pools,
# case lists), <test>.elf/.hex/.dis/.syms.json and tests_manifest.json.
#
# ISA: -march=rv64imafdv (GCC 13 implies zicsr via f/d; MICROARCH_HW_SPEC §1
# FP16 ISA policy). No Zfh/Zfhmin/Zvfh: BOOM's scalar FPU has no
# half-precision ops and the core does not advertise Zvfh (DTS riscv,isa =
# rv64imafdcvZicsr_Zifencei_Zihpm). FP16 vector ops are
# written as plain V mnemonics in inline asm on uint16_t data (GNU as accepts
# vf*.vv/.vf without Zvfh; SEW is a run-time vtype property) and .vf scalars are
# NaN-boxed via fmv.d.x, so the compiler can never emit flh/fsh/fcvt.*.h.
set -euo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/../env.sh"

VLEN="${1:?usage: build_tests.sh <vlen> [seed]}"
SEED="${2:-0xCAFEF1E5}"
T="$P1_OUT/vlen_$VLEN/tests"
# SPE-150: rebuilt images make this width's receipts and run records, every wider
# width's, and the parent aggregates stale: invalidate them first (archives untouched).
python3 "$P1_DIR/scripts/run_suite.py" --vlen "$VLEN" --invalidate-only --clear-runs
GEN="$T/gen"
rm -rf "$T"
mkdir -p "$GEN"

python3 "$P1_DIR/scripts/gen_tests.py" --vlen "$VLEN" --outdir "$GEN" --seed "$((SEED))"

MARCH=rv64imafdv
CFLAGS=(-march=$MARCH -mabi=lp64d -mcmodel=medany -O2 -g
        -ffreestanding -fno-builtin -fno-tree-vectorize -fno-common
        -nostdlib -nostartfiles -static
        -Wall -Wno-unused-function
        -DVLEN_BITS="$VLEN"
        -I"$P1_DIR/tests/common" -I"$P1_DIR/tests" -I"$GEN"
        -Wa,-I,"$GEN"
        -ffile-prefix-map="$P1_ROOT"=. -ffile-prefix-map="$P1_OUT"=P1_OUT)
LDFLAGS=(-Wl,--no-warn-rwx-segments -T "$P1_DIR/tests/common/link.ld")
RT=("$P1_DIR/tests/common/crt.S" "$P1_DIR/tests/common/p1_rt.c")
# Fixed cwd (DW_AT_comp_dir) and fixed object paths: a one-step gcc
# compile+link names its temporary objects /tmp/ccXXXXXX.o in the ELF symbol
# table, so the ELF would differ from build to build.
cd "$P1_DIR"

# name test_id sources... (extra -D flags as leading -D args)
# Loaded image: the ELF's PT_LOAD contents as a flat binary at 0x80000000
# (objcopy -O binary), then hex words (elf2hex.py) for the harness +loadmem
# backing-store preload; tests_manifest.json records the ELF, .bin and .hex
# SHA-256 of every test.
build() {
  local name="$1" id="$2"; shift 2
  local srcs=() defs=() objs=() s o
  for a in "$@"; do
    case "$a" in -D*) defs+=("$a") ;; *) srcs+=("$a") ;; esac
  done
  mkdir -p "$T/obj/$name"
  for s in "${RT[@]}" "${srcs[@]}"; do
    o="$T/obj/$name/$(basename "$s").o"
    "$RV_GCC" "${CFLAGS[@]}" "${defs[@]}" -DP1_TEST_ID="$id" -c -o "$o" "$s"
    objs+=("$o")
  done
  "$RV_GCC" "${CFLAGS[@]}" "${LDFLAGS[@]}" -o "$T/$name.elf" "${objs[@]}"
  "$RV_OBJDUMP" -d "$T/$name.elf" > "$T/$name.dis"
  "$RV_OBJCOPY" -O binary "$T/$name.elf" "$T/$name.bin"
  python3 "$P1_DIR/scripts/elf2hex.py" "$T/$name.bin" "$T/$name.hex"
  # Symbols the runner needs (+tohost/+progress/+dump/+poke)
  "$RV_NM" "$T/$name.elf" | python3 -c '
import json, sys
want = {"tohost", "fromhost", "p1_progress", "p1_outbuf", "gen_first", "traps_skip", "_end", "_bss_end"}
syms = {}
for line in sys.stdin:
    p = line.split()
    if len(p) == 3 and p[2] in want:
        syms[p[2]] = int(p[0], 16)
json.dump(syms, open(sys.argv[1], "w"), indent=1, sort_keys=True)
' "$T/$name.syms.json"
  # Scalar half-precision must never appear (BOOM FPU lacks Zfh/Zfhmin): the only
  # permitted encodings are the explicit .word probes in scalar.c.
  if grep -E $'\t(flh|fsh|fcvt\\.[sdh]\\.h|fcvt\\.h\\.[sd]|fmv\\.x\\.h|fmv\\.h\\.x)\\b' "$T/$name.dis" \
      | grep -v -E '^ *[0-9a-f]+:\s+(00031007|40200053)\s' >/dev/null; then
    echo "error: $name.elf contains scalar FP16 instructions" >&2; exit 1
  fi
  echo "[build_tests] VLEN=$VLEN $name ok ($(stat -c %s "$T/$name.bin") B)"
}

build scalar 1 "$P1_DIR/tests/scalar.c" "$GEN/scalar_pool.S"
build vcfg 2 "$P1_DIR/tests/vcfg.c"
build traps 3 "$P1_DIR/tests/traps.c"
gm="$P1_DIR/tests/gen_main.c"
build arith_int 4 "$gm" "$GEN/arith_int_gen.c" "$GEN/arith_int_pool.S" -DP1_TEST=arith_int
build arith_fp 5 "$gm" "$GEN/arith_fp_gen.c" "$GEN/arith_fp_pool.S" -DP1_TEST=arith_fp
build strip 6 "$gm" "$GEN/strip_gen.c" "$GEN/strip_pool.S" -DP1_TEST=strip
build vmem 7 "$gm" "$GEN/vmem_gen.c" "$GEN/vmem_pool.S" -DP1_TEST=vmem -DP1_HAS_STRESS
build vstart 8 "$gm" "$GEN/vstart_gen.c" "$GEN/vstart_pool.S" -DP1_TEST=vstart
build vload_lmul8 9 "$P1_DIR/tests/diag_lmul8.c"
build vlse_directed 10 "$P1_DIR/tests/diag_vlse.c"
# integer vdiv*/vrem* (ext): own image, shares arith_int's operand pool
build arith_div 11 "$gm" "$GEN/arith_div_gen.c" "$GEN/arith_int_pool.S" -DP1_TEST=arith_div

MARCH="$MARCH" python3 - "$T" "$VLEN" "$SEED" "$RV_GCC" <<'PYEOF'
import hashlib, json, os, subprocess, sys
t, vlen, seed, gcc = sys.argv[1], int(sys.argv[2]), sys.argv[3], sys.argv[4]
ver = subprocess.run([gcc, "--version"], capture_output=True, text=True).stdout.splitlines()[0]
sha = lambda p: hashlib.sha256(open(p, "rb").read()).hexdigest()  # noqa: E731
tests = {}
names = ["scalar", "vcfg", "traps", "arith_int", "arith_fp", "strip", "vmem", "vstart",
         "vload_lmul8", "vlse_directed", "arith_div"]
for i, n in enumerate(names, 1):
    elf = os.path.join(t, n + ".elf")
    tests[n] = dict(test_id=i, elf=elf, bin=os.path.join(t, n + ".bin"), hex=os.path.join(t, n + ".hex"),
                    elf_sha256=sha(elf), bin_sha256=sha(os.path.join(t, n + ".bin")),
                    image_sha256=sha(os.path.join(t, n + ".hex")),
                    syms=json.load(open(os.path.join(t, n + ".syms.json"))))
    tests[n]["sha256"] = tests[n]["elf_sha256"]
conv = ("ELF PT_LOAD segments -> flat binary at 0x80000000 (riscv64-unknown-elf-objcopy -O binary) -> "
        "64-bit little-endian hex words (scripts/elf2hex.py) -> simulator +loadmem=<hex> +loadmem_addr=80000000 "
        "(preload of the testchipip SimDRAM backing store before reset; boot by TSI write of MSIP, "
        "tohost/fromhost polled over TSI)")
json.dump(dict(vlen=vlen, seed=seed, gcc=ver, march=os.environ["MARCH"], mabi="lp64d",
               image_conversion=conv, tests=tests,
               gen_summary=json.load(open(os.path.join(t, "gen", "gen_summary.json")))),
          open(os.path.join(t, "tests_manifest.json"), "w"), indent=1)
PYEOF
echo "[build_tests] VLEN=$VLEN done -> $T"
