"""Linux preflight (check_linux.sh): UAPI header consumable by a RISC-V guest, cause-24 kernel
contract frozen, Linux sources pinned, and rtl-linux entry points fail closed."""

import json
import os
import subprocess

import pytest

from blocked import run_blocked
from conftest import CONTRACTS, GENERATED, REPO_ROOT

RV = "/opt/eda_tools/vortex_tools/riscv64-gnu-toolchain/bin/riscv64-unknown-elf-gcc"


def test_cause24_kernel_contract(reg):
    lh = json.dumps(reg["exceptions"]["spm_fault"]["linux_handling"])
    for needle in ("excp_vect_table", "24", "do_trap_spm_fault", "LNX-T07"):
        assert needle in lh, needle
    assert "24" in json.dumps(reg["exceptions"]["spm_fault"]["delegation"])
    audit = json.loads((CONTRACTS / "conflict_audit.json").read_text())
    rtl01 = next(r for r in audit["rtl_changes_required"] if r["id"] == "AUDIT-RTL-01")
    assert rtl01["delegable_today"] is False  # OpenSBI overlay + CSR.scala change still required


def test_linux_pins_recorded():
    pins = {p["path"]: p for p in json.loads((CONTRACTS / "source_lock.json").read_text())["pins"]}
    for sub in ("boards/default/linux", "boards/default/firmware/opensbi", "boards/default/distros/br/buildroot",
                "wlutil/busybox"):
        p = pins["3rdparty/chipyard/software/firemarshal/" + sub]
        assert p["sha"] and len(p["sha"]) == 40


@pytest.mark.skipif(not os.path.exists(RV), reason="RISC-V GCC 13.2.0 not installed")
def test_uapi_header_riscv(tmp_path, reg):
    src = tmp_path / "uapi.c"
    src.write_text('#include "cacheflex_uapi.h"\n'
                   'CF_STATIC_ASSERT(sizeof(struct cf_caps) == 32, "caps");\n'
                   'int main(void) { struct cf_caps c = {0}; return (int)c.flags; }\n')
    r = subprocess.run([RV, "-march=%s" % reg["guest_abi"]["march"], "-mabi=lp64d", "-std=c11", "-Wall", "-Werror",
                        "-I", str(GENERATED), "-c", str(src), "-o", str(tmp_path / "uapi.o")],
                       capture_output=True, text=True)
    assert r.returncode == 0, r.stderr


def test_rtl_linux_blocked(tmp_path):
    if (REPO_ROOT / "scripts/flows/rtl_linux.sh").exists():
        pytest.skip("real rtl_linux flow exists; covered by tests/linux")
    r = run_blocked(tmp_path, "run_rtl.sh", "linux", "512", expected_environment="rtl_sim")
    assert r["runtime_mode"] == "linux_guest"
