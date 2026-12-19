"""Host-SW preflight (check_host_sw.sh): host register header builds with gcc-toolset-14 C++,
register map matches the registry, and u50-run entry points fail closed without a card."""

import os
import subprocess

import pytest

from blocked import run_blocked
from conftest import GENERATED, REPO_ROOT, parse_c_defines
from cfcontracts.registry import to_int

GXX14 = "/opt/rh/gcc-toolset-14/root/usr/bin/g++"


@pytest.mark.skipif(not os.path.exists(GXX14), reason="gcc-toolset-14 not installed")
def test_host_regs_cxx(tmp_path, reg):
    src = tmp_path / "host.cpp"
    lines = ['#include "cacheflex_host_regs.h"', '#include "cacheflex_runtime.h"', "#include <cstdint>"]
    for r in reg["host_registers"]["registers"]:
        lines.append('static_assert(CF_HREG_%s == %su, "%s");' % (r["name"], r["offset"], r["name"]))
    lines.append("int main() { return CF_HREG_ADDR(CF_HOST_REG_BASE_FLOW_A_AP_CTRL_HS, CF_HREG_CONTROL) "
                 "== 0x110u ? 0 : 1; }")
    src.write_text("\n".join(lines) + "\n")
    exe = tmp_path / "host"
    r = subprocess.run([GXX14, "-std=c++17", "-Wall", "-Wextra", "-Werror", "-I", str(GENERATED), str(src), "-o",
                        str(exe)], capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    assert subprocess.run([str(exe)]).returncode == 0


def test_host_map_aperture(reg):
    hr = reg["host_registers"]
    hdr = parse_c_defines(GENERATED / "cacheflex_host_regs.h")
    assert hdr["CF_HREG_DEVICE_ID_MAGIC"] == to_int(hr["device_id"])
    assert max(to_int(r["offset"]) for r in hr["registers"]) + 4 <= hdr["CF_HREG_APERTURE_BYTES"]


@pytest.mark.parametrize("what", ["scalar", "cf"])
def test_u50_run_blocked(tmp_path, what):
    if (REPO_ROOT / "scripts/flows/u50_run.sh").exists():
        pytest.skip("real u50_run flow exists; covered by tests/host")
    run_blocked(tmp_path, "run_u50.sh", "run", what, expected_environment="u50_board")
