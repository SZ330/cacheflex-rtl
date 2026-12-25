#!/usr/bin/env bash
# check-host: probe RISC-V GCC 13.2.0, Verilator 5.026, chisel-env (firtool 1.99.1), Vivado/Vitis
# 2025.1 (and whether that Vitis can link an RTL kernel: scripts/xsd/k2f.xsl), gcc14, python3/pytest, XRT/U50/gem5 and /data2 disk space.  Installs nothing.
#   bash scripts/check_host.sh [--write]   (--write refreshes contracts/host_tools.json)
set -uo pipefail
CF_CHECK_NAME=check_host
# shellcheck source=lib/common.sh
source "$(dirname "${BASH_SOURCE[0]}")/lib/common.sh"
cd "${CF_ROOT}" || exit 1
cf_python scripts/lib/host_probe.py "$@"
