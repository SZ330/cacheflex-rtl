"""FPGA preflight (check_fpga.sh): Vivado/Vitis 2025.1 recorded, timing-closure rules fail closed,
and u50-synth/route entry points return BLOCKED until the U50 flow exists."""

import json

import pytest

from blocked import run_blocked
from conftest import CONTRACTS, REPO_ROOT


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
