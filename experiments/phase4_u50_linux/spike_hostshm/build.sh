#!/bin/sh
# Build the Spike devices of LNX-T13:  build.sh OUT_DIR   (SPIKE_INC = include directory of the installed Spike)
set -e
here=$(cd "$(dirname "$0")" && pwd)
root=$(cd "$here/../../.." && pwd)
inc=${SPIKE_INC:-/opt/tools/riscv-tools/include}
own="-I$root/host/include -I$root/host/src -I$root/contracts/generated -I$1"
mkdir -p "$1"
python3 "$root/host/tools/gen_u50_registry.py" "$root/contracts/interface_registry.json" "$1/u50_registry_gen.h"
for f in u50_handoff u50_util; do
	gcc -std=gnu11 -O2 -Wall -Werror -fPIC $own -c -o "$1/$f.o" "$root/host/src/$f.c"
done
g++ -std=c++17 -O2 -Wall -Wno-unused -Wno-sign-compare -fPIC -shared -I"$inc" -I"$inc/riscv" $own \
	-o "$1/libhostshm_spike.so" "$here/hostshm_spike.cc" "$1/u50_handoff.o" "$1/u50_util.o"
