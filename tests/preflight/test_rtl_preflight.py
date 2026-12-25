"""RTL preflight (check_rtl.sh): simulator present, canonical sources pinned, CacheFlex Scala
contracts consumable, and rtl-* entry points fail closed with BLOCKED receipts."""

import json
import os
import re
import subprocess

import pytest

from blocked import run_blocked
from conftest import CONTRACTS, GENERATED, REPO_ROOT
from cfcontracts import audit as cfaudit

VERILATOR = "/opt/eda_tools/vortex_tools/verilator/bin/verilator"
BOBCAT = REPO_ROOT / "3rdparty/chipyard/generators/chipyard/src/main/scala/config/BobcatConfigs.scala"


def test_verilator_version():
    if not os.path.exists(VERILATOR):
        pytest.fail("Verilator 5.026 missing at %s" % VERILATOR)
    out = subprocess.run([VERILATOR, "--version"], capture_output=True, text=True).stdout
    assert out.startswith("Verilator 5.026"), out


def test_source_lock_pins_canonical_cpu():
    lock = json.loads((CONTRACTS / "source_lock.json").read_text())
    pins = {p["path"]: p["sha"] for p in lock["pins"]}
    # generators/boom is canonical; riscv-ocelot equals it at releases and may lag in between (PLAT-02, never FAIL)
    synced = pins["3rdparty/chipyard/generators/boom"] == pins["3rdparty/riscv-ocelot"]
    assert lock["plat_checks"]["PLAT-02"]["verdict"] == ("PASS" if synced else "DIVERGED")
    for pid in ("PLAT-01", "PLAT-03", "PLAT-04", "PLAT-05", "PLAT-06"):
        assert lock["plat_checks"][pid]["verdict"] == "PASS", pid
    ls = subprocess.run(["git", "ls-tree", "HEAD", "3rdparty/chipyard"], cwd=str(REPO_ROOT), capture_output=True,
                        text=True).stdout.split()
    assert ls and ls[2] == pins["3rdparty/chipyard"]


@pytest.mark.skipif(not BOBCAT.exists(), reason="3rdparty/chipyard not checked out")
def test_supplied_configs_and_audit_live():
    text = BOBCAT.read_text()
    for w in ("V128", "", "V512", "V1024", "V2048"):
        assert re.search(r"class SmallBobcat%sConfig extends Config" % w, text)
    assert cfaudit.inputs_match(json.loads((CONTRACTS / "conflict_audit.json").read_text())) == []


def test_scala_contracts_well_formed():
    text = (GENERATED / "CacheFlexContracts.scala").read_text()
    assert text.count("{") == text.count("}") and text.count("(") == text.count(")")
    assert re.search(r"^package cacheflex\.contracts$", text, re.M)
    assert "val SPM_CTL_FAULTS_LSB: Int = 32" in text and "val SPM_STATUS_VLENB_WIDTH: Int = 16" in text


@pytest.mark.parametrize("kind,width", [("bl", "128"), ("bl", "2048"), ("cf", "512"), ("linux", "1024")])
def test_rtl_targets_blocked(tmp_path, kind, width):
    if (REPO_ROOT / ("scripts/flows/rtl_%s.sh" % kind)).exists():
        pytest.skip("real rtl_%s flow exists; covered by tests/rtl" % kind)
    r = run_blocked(tmp_path, "run_rtl.sh", kind, width, expected_environment="rtl_sim")
    assert r["vector"]["VLEN_bits"] == int(width) and r["vector"]["vlenb"] == int(width) // 8
    assert r["runtime_mode"] == ("linux_guest" if kind == "linux" else "bare_metal")


def test_rtl_target_rejects_bad_width():
    r = subprocess.run(["bash", str(REPO_ROOT / "scripts/run_rtl.sh"), "cf", "4096"], capture_output=True, text=True)
    assert r.returncode == 1
