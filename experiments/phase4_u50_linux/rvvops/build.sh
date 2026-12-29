#!/bin/bash
# Bare-metal image of the vector operations of the guest program cf_rvvops_test (LNX-T10): build.sh <vlen> <outdir>
# The C and the assembly files are those of linux/rvv/src; the headers in this directory stand in for libc and cf_lnx.h.
# Run it with ../vctx/run.py --name rvvops.
set -euo pipefail
VLEN="${1:?usage: build.sh <vlen> <outdir>}"
T="${2:?outdir}"
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
source "$HERE/../../phase1_bl_qual/env.sh"
SRC="$P1_ROOT/linux/rvv/src"
mkdir -p "$T"
"$RV_GCC" -march=rv64imafdv -mabi=lp64d -mcmodel=medany -O2 -g -std=gnu11 -ffreestanding -fno-builtin -fno-tree-vectorize \
  -fno-common -nostdlib -nostartfiles -static -mno-relax -Wall -Wno-unused-function -DVLEN_BITS="$VLEN" -DP1_TEST_ID=201 \
  -DP1_OUT_BYTES='(1u << 16)' -DN="${RVVOPS_N:-259}u" -I"$HERE" -I"$P1_DIR/tests/common" -Wl,--no-warn-rwx-segments \
  -T "$P1_DIR/tests/common/link.ld" -o "$T/rvvops.elf" "$P1_DIR/tests/common/crt.S" "$P1_DIR/tests/common/p1_rt.c" \
  "$SRC/vctx_user.S" "$SRC/rvvops_user.S" "$SRC/cf_rvvops_test.c"
"$RV_OBJCOPY" -O binary "$T/rvvops.elf" "$T/rvvops.bin"
python3 "$P1_DIR/scripts/elf2hex.py" "$T/rvvops.bin" "$T/rvvops.hex"
"$RV_NM" "$T/rvvops.elf" | awk '$3 ~ /^(tohost|fromhost|p1_progress|p1_outbuf)$/ {print $3, $1}' > "$T/rvvops.syms"
