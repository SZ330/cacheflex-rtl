"""make u50-synth-<w> / u50-route-<w> entry points (BUILD_REPRO_SPEC.md section 4; U50_FPGA_HOST_SPEC.md
section 2 wrapper requirement):

* scripts/flows/u50_synth.sh and u50_route.sh exist, are executable, are what scripts/run_u50.sh delegates
  to, and hand the width to fpga/u50/scripts/run_u50_flow.py <step> --vlen <w> --build-gate;
* --build-gate keeps the per-width full-SoC BUILD-06 / BUILD-07a, 07b gate honest: after the shell flow it writes
  valid BLOCKED receipts for exactly that width's BL and CF profiles (citing the shell receipt as evidence,
  never substituting it) and exits 2, or 1 when the shell flow failed;
* optionally (CF_U50_LIVE_VIVADO=1) the real make-level path runs Vivado end to end.
"""

import os
import subprocess
import sys

import pytest

import fpga_harness as h

from cfcontracts.registry import load_registry, profile_by_id

REG = load_registry()
FLOWS = h.REPO_ROOT / "scripts" / "flows"
GATES = {"synth": (("BUILD-06",), "fpga_synthesis"), "route": (("BUILD-07a", "BUILD-07b"), "fpga_placed_routed")}


@pytest.mark.parametrize("step", sorted(GATES))
def test_wrapper_delegates_to_flow(step):
    p = FLOWS / ("u50_%s.sh" % step)
    assert p.is_file() and os.access(p, os.X_OK), p
    text = p.read_text()
    assert 'fpga/u50/scripts/run_u50_flow.py %s --vlen "$1" --build-gate' % step in text
    assert "lib/common.sh" in text  # TMPDIR on /data2 and OCELOT_JOBS clamped to <= 8
    run_u50 = (h.REPO_ROOT / "scripts" / "run_u50.sh").read_text()
    assert 'flow="scripts/flows/u50_${step}.sh"' in run_u50 and 'exec bash "$flow" "$arg"' in run_u50


@pytest.mark.parametrize("step", sorted(GATES))
def test_wrapper_rejects_unknown_width(step):
    r = subprocess.run(["bash", str(FLOWS / ("u50_%s.sh" % step)), "300"], capture_output=True, text=True,
                       timeout=60)
    assert r.returncode == 1 and "usage" in (r.stdout + r.stderr)


def _gate(monkeypatch, tmp_path, step, vlen, shell_rc):
    """run_u50_flow.main() for '<step> --vlen <vlen> --build-gate' with the Vivado part stubbed out."""
    flow = h.load_script("run_u50_flow")
    calls = []

    def fake(args, reg):
        calls.append((args.cmd, list(args.vlens)))
        return shell_rc
    monkeypatch.setattr(flow, "cmd_synth", fake)
    monkeypatch.setattr(flow, "cmd_route", fake)
    monkeypatch.setattr(sys, "argv", ["run_u50_flow.py", step, "--vlen", str(vlen), "--build-gate",
                                      "--run-id", "pytest-gate", "--out-root", str(tmp_path)])
    rc = flow.main()
    return flow, rc, calls


@pytest.mark.parametrize("step,vlen", [("synth", 128), ("route", 2048)])
def test_build_gate_stays_blocked(monkeypatch, tmp_path, step, vlen):
    flow, rc, calls = _gate(monkeypatch, tmp_path, step, vlen, 0)
    assert calls == [(step, [vlen])] and rc == 2
    test_ids, env = GATES[step]
    found = sorted(tmp_path.rglob("manifest.json"))
    want = {p for p, prof in profile_by_id(REG).items() if prof["vlen_bits"] == vlen}
    assert len(want) == 2  # the BL and the CF profile of this width
    got = {}
    for p in found:
        r = h.load(p)
        assert not flow.validate_file(REG, p), p
        assert r["test_id"] in test_ids and (r["environment"], r["status"]) == (env, "BLOCKED"), p
        assert r["vector"]["VLEN_bits"] == vlen and r["blockers"]
        assert "u50-shell-stub-vlen%d/%s/manifest.json" % (vlen, step) in r["blockers"][0]["evidence"]
        assert r["config"]["ooc_clock_xdc"] is None and "platform_blocker" in r["config"]
        assert "build_scope" not in r["config"]                                               # nothing was built
        got[(r["build_profile"], r["test_id"])] = r["variant"]
    assert set(got) == {(p, t) for p in want for t in test_ids} and sorted(set(got.values())) == ["BL", "CF-ON"]


@pytest.mark.parametrize("lacking", ["no .xclbin: /x/Vitis/scripts/xsd/k2f.xsl missing", None])
def test_route_gate_names_what_the_link_lacks(monkeypatch, tmp_path, lacking):
    """BUILD-07b of u50-route-<w> cites the missing scripts/xsd/k2f.xsl; config.platform_blocker is null when nothing lacks"""
    run_u50_soc = h.load_script("run_u50_soc")
    monkeypatch.setitem(sys.modules, "run_u50_soc", run_u50_soc)
    monkeypatch.setattr(run_u50_soc, "link_prerequisite", lambda: lacking)
    flow, rc, _ = _gate(monkeypatch, tmp_path, "route", 128, 0)
    got = [h.load(p) for p in tmp_path.rglob("manifest.json")]
    assert rc == 2 and len(got) == 4 and all(r["config"]["platform_blocker"] == lacking for r in got)
    for r in got:
        text = r["blockers"][0]["reason"] + r["blockers"][0]["prerequisite"]
        assert ("scripts/xsd/k2f.xsl" in text) == (r["test_id"] == "BUILD-07b"), text


def test_build_gate_reports_shell_failure(monkeypatch, tmp_path):
    _, rc, _ = _gate(monkeypatch, tmp_path, "synth", 512, 1)
    assert rc == 1
    assert all(h.load(p)["status"] == "BLOCKED" for p in tmp_path.rglob("manifest.json"))


@pytest.mark.skipif(not os.environ.get("CF_U50_LIVE_VIVADO"), reason="set CF_U50_LIVE_VIVADO=1 to rerun Vivado")
def test_live_make_u50_synth_128(tmp_path):
    """optional: bash scripts/run_u50.sh synth 128 (= make u50-synth-128) runs Vivado and stays BLOCKED."""
    env = dict(os.environ, CF_OUT_ROOT=str(tmp_path))
    r = subprocess.run(["bash", str(h.REPO_ROOT / "scripts" / "run_u50.sh"), "synth", "128"], capture_output=True,
                       text=True, env=env, timeout=7200)
    assert r.returncode == 2, r.stdout[-4000:] + r.stderr[-2000:]
    recs = [h.load(p) for p in tmp_path.rglob("manifest.json")]
    assert {(x["test_id"], x["status"]) for x in recs} == {("U50-P01", "PASS"), ("BUILD-06", "BLOCKED")}
