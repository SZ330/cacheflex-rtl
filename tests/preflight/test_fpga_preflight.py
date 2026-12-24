"""FPGA preflight (check_fpga.sh): Vivado/Vitis 2025.1 recorded, timing-closure rules fail closed,
and u50-synth/route entry points return BLOCKED until the U50 flow exists."""

import json
import sys

import pytest

from blocked import run_blocked
from conftest import CONTRACTS, REPO_ROOT

sys.path.insert(0, str(REPO_ROOT / "scripts" / "lib"))
import host_probe  # noqa: E402


def test_vivado_vitis_recorded():
    tools = {t["name"]: t for t in json.loads((CONTRACTS / "host_tools.json").read_text())["tools"]}
    for name in ("vivado", "vitis"):
        assert tools[name]["expected_version"] == "2025.1"
        assert tools[name]["path"].startswith("/opt/eda_tools/AMD/2025.1/")


def test_timing_rules_frozen(reg):
    routed = reg["result_schema"]["pass_rules"]["by_environment"]["fpga_placed_routed"]
    assert routed["numeric_min"] == {"measurements.fpga.wns_ns": 0.0, "measurements.fpga.tns_ns": 0.0}
    assert "measurements.fpga.cdc_clean" in routed["true_flags"]
    u50 = reg["result_schema"]["pass_rules"]["by_environment"]["u50_board"]
    assert u50["allowed_values"]["config.board.sku"] == ["A-U50-P00G-PQ-G", "A-U50-P00G-LV-G"]


@pytest.mark.parametrize("step,width,env", [("synth", "512", "fpga_synthesis"),
                                            ("route", "2048", "fpga_placed_routed")])
def test_u50_build_blocked(tmp_path, step, width, env):
    if (REPO_ROOT / ("scripts/flows/u50_%s.sh" % step)).exists():
        pytest.skip("real u50_%s flow exists; covered by tests/fpga" % step)
    r = run_blocked(tmp_path, "run_u50.sh", step, width, expected_environment=env)
    assert r["runtime_mode"] == "none"


def _vitis(root, vpp=True, k2f=True):
    d = root / "2025.1" / "Vitis"
    for name, there in (("bin/v++", vpp), ("scripts/xsd/k2f.xsl", k2f)):
        if there:
            (d / name).parent.mkdir(parents=True, exist_ok=True)
            (d / name).write_text("x")
    return d


def test_link_probe_needs_the_whole_vitis(tmp_path):
    """v++ alone (Vitis for HLS, which comes with Vivado ML Standard) cannot link an RTL kernel"""
    hls, full, none = _vitis(tmp_path / "hls", k2f=False), _vitis(tmp_path / "full"), tmp_path / "none/2025.1/Vitis"
    rec = tmp_path / "hls/.xinstall/2025.1/data/instRecord.dat"
    rec.parent.mkdir(parents=True)
    rec.write_text("<latestInstalledPackage>VivadoMLStandardEdition</latestInstalledPackage>")
    t = host_probe.probe_vitis_link([none, hls])
    assert not t["ok"] and not t["present"] and t["installation"] == str(hls)
    assert "scripts/xsd/k2f.xsl" in t["blocked_reason"] and "VivadoMLStandardEdition" in t["blocked_reason"]
    assert "BUILD-07b" in t["blocked_reason"] and t["searched"] == [str(none), str(hls)]
    t = host_probe.probe_vitis_link([hls, full])          # a complete one is used wherever it is in the list
    assert t["ok"] and t["installation"] == str(full) and "blocked_reason" not in t
    t = host_probe.probe_vitis_link([none])
    assert not t["ok"] and t["installation"] is None and "no Vitis 2025.1 found" in t["blocked_reason"]


def test_recorded_link_capability_is_consistent():
    """host_tools.json says either which installation links RTL kernels, or which file is missing; other hosts are not guessed"""
    d = json.loads((CONTRACTS / "host_tools.json").read_text())
    t = {t["name"]: t for t in d["tools"]}["vitis_rtl_link"]
    assert t["requires"] == ["bin/v++", "scripts/xsd/k2f.xsl"] and t["ok"] == t["present"]
    assert ("vitis_rtl_link" in d["blocked_capabilities"]) == (not t["ok"])
    if not t["ok"]:
        assert "scripts/xsd/k2f.xsl" in d["blocked_capabilities"]["vitis_rtl_link"]
    assert t["other_hosts"]["u50-board-host"].startswith("not probed")
