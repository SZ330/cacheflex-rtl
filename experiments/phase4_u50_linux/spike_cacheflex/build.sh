#!/bin/sh
# Build the Spike extension:  build.sh OUT_DIR   (SPIKE_INC = include directory of the installed Spike)
set -e
here=$(cd "$(dirname "$0")" && pwd)
inc=${SPIKE_INC:-/opt/tools/riscv-tools/include}
mkdir -p "$1"
g++ -std=c++17 -O2 -Wall -Wno-unused -Wno-sign-compare -fPIC -shared -I"$inc" -I"$inc/riscv" \
	-o "$1/libcacheflex_spike.so" "$here/cacheflex_spike.cc"
