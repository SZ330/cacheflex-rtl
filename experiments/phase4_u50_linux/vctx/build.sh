#!/bin/bash
# Build the S-mode vector-context image: build.sh <vlen> <outdir> [kernel patch]
# Same toolchain, flags, runtime and image conversion as the Phase-1/2 bare-metal tests.
set -euo pipefail
VLEN="${1:?usage: build.sh <vlen> <outdir> [kernel patch]}"
T="${2:?outdir}"
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
source "$HERE/../../phase1_bl_qual/env.sh"
PATCH="${3:-$P1_ROOT/linux/patches/linux/0001-riscv-cacheflex-core.patch}"
mkdir -p "$T"
python3 "$HERE/extract_kernel_code.py" "$PATCH" "$T/vctx_kernel.h"
"$RV_GCC" -march=rv64imafdv -mabi=lp64d -mcmodel=medany -O2 -g -ffreestanding -fno-builtin -fno-tree-vectorize -fno-common \
  -nostdlib -nostartfiles -static -mno-relax -Wall -Wno-unused-function -DVLEN_BITS="$VLEN" -DP1_TEST_ID=200 \
  -DP1_OUT_BYTES='(1u << 20)' -I"$T" -I"$P1_DIR/tests/common" -Wl,--no-warn-rwx-segments -T "$P1_DIR/tests/common/link.ld" \
  -o "$T/vctx.elf" "$P1_DIR/tests/common/crt.S" "$P1_DIR/tests/common/p1_rt.c" "$HERE/vctx_entry.S" "$HERE/vctx.c"
"$RV_OBJDUMP" -d "$T/vctx.elf" > "$T/vctx.dis"
"$RV_OBJCOPY" -O binary "$T/vctx.elf" "$T/vctx.bin"
python3 "$P1_DIR/scripts/elf2hex.py" "$T/vctx.bin" "$T/vctx.hex"
"$RV_NM" "$T/vctx.elf" | awk '$3 ~ /^(tohost|fromhost|p1_progress|p1_outbuf)$/ {print $3, $1}' > "$T/vctx.syms"
cat "$T/vctx.syms"
