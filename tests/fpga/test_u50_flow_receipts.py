"""Vivado 2025.1 U50 flow receipts (BUILD-06 / BUILD-07, TT-09, VERIFICATION_SPEC.md U50-P01/P02, U50-B01..B08;
U50_FPGA_HOST_SPEC.md sections 1-2 shell-only (pre-SoC) receipts):

* every committed receipt under fpga/u50/evidence validates against RESULT_SCHEMA (generated JSON Schema +
  contracts/cfcontracts/receipt.py, artifact hashes checked on disk);
* the latest evidence run synthesized AND routed cf_u50_shell_top on XCU50-FSVH2104-2-E for every VLEN in
  ascending order 128 -> 2048, each with zero black boxes, every clock constrained, report_cdc clean, real
  per-SLR LUT / FF / DSP / BRAM / URAM, and post-route WNS / TNS / WHS / THS >= 0 - built from exactly the
  RTL and XDC files in this tree (hashes recorded in the receipts);
* those receipts are honestly labelled (build_profile none, variant U50-SHELL-GUEST-STUB, DIAGNOSTIC_BRINGUP,
  no bitstream claim); U50-P01 carries a post-synthesis timing estimate only (shell FPGA_SYNTHESIS_PASS) and
  U50-P02 is the routed 300 MHz ap_clk sign-off (shell FPGA_TIMING_PASS);
* BUILD-06 / BUILD-07 for the real BL / CF profiles are BLOCKED - also through make u50-synth-<w> /
  u50-route-<w> (scripts/flows/u50_<step>.sh -> run_u50_flow.py --build-gate), which never substitutes the
  shell result - and the U50-B01..B08 board preflight is BLOCKED: nothing claims a u50_board PASS;
* the receipt gates fail closed (negative slack, black boxes, CDC findings -> FAIL).
"""

import argparse
import shutil
from collections import defaultdict

import pytest

import fpga_harness as h

from cfcontracts.registry import load_registry, profile_by_id

REG = load_registry()
VLENS = [128, 256, 512, 1024, 2048]
MANIFESTS = h.evidence_manifests()


@pytest.mark.parametrize("path", MANIFESTS or ["<no evidence>"], ids=lambda p: str(p).split("evidence/")[-1])
def test_evidence_receipt_valid(path):
    assert path != "<no evidence>", "fpga/u50/evidence has no receipts"
    errs = h.flow.validate_file(REG, path)
    assert not errs, errs


def _by_run():
    runs = defaultdict(list)
    for p in MANIFESTS:
        r = h.load(p)
        runs[r["run_id"]].append((p, r))
    return runs


def _latest_shell_run():
    best = None
    for run_id, items in _by_run().items():
        shells = [(p, r) for p, r in items if r["cell_id"].startswith("u50-shell-stub/")]
        if shells and (best is None or max(r["timestamp_utc"] for _, r in shells) > best[0]):
            best = (max(r["timestamp_utc"] for _, r in shells), run_id, items)
    assert best, "no shell synthesis / route receipts in fpga/u50/evidence"
    return best[1], best[2]


def _shell(stage):
    _, items = _latest_shell_run()
    out = {}
    for p, r in items:
        if r["cell_id"].startswith("u50-shell-stub/") and r["measurements"]["fpga"]["stage"] == stage:
            out[r["vector"]["VLEN_bits"]] = (p, r)
    return out


def test_no_receipt_claims_a_board_pass():
    for p in MANIFESTS:
        r = h.load(p)
        if r["environment"] == "u50_board":
            assert r["status"] != "PASS", p


@pytest.mark.parametrize("stage,env,test_id", [("synth", "fpga_synthesis", "U50-P01"),
                                               ("route", "fpga_placed_routed", "U50-P02")])
def test_shell_all_widths_pass(stage, env, test_id):
    got = _shell(stage)
    assert sorted(got) == VLENS, "missing widths: %s" % sorted(set(VLENS) - set(got))
    for vlen in VLENS:
        p, r = got[vlen]
        fp = r["measurements"]["fpga"]
        assert r["status"] == "PASS", (p, fp["status_reasons"])
        assert (r["environment"], r["test_id"], r["runtime_mode"]) == (env, test_id, "none")
        assert (r["build_profile"], r["variant"], r["backend_id"], r["classification"]) == \
            ("none", "U50-SHELL-GUEST-STUB", "none", "DIAGNOSTIC_BRINGUP")
        assert r["config"]["fpga"]["part"] == "XCU50-FSVH2104-2-E"
        assert r["config"]["fpga"]["generics"]["VLEN_BITS"] == vlen
        assert fp["black_boxes"] == 0 and fp["cdc_clean"] is True
        assert fp["check_timing"]["no_clock"] == 0 and fp["check_timing"]["unconstrained_internal_endpoints"] == 0
        for slr in ("SLR0", "SLR1"):
            assert fp["per_slr"][slr]["LUT"] > 0 and fp["per_slr"][slr]["FF"] > 0, fp["per_slr"]
            assert set(fp["per_slr"][slr]) == {"LUT", "FF", "DSP", "BRAM", "URAM"}
        assert "BLOCKED" in fp["bitstream"]
        so = fp["timing_signoff"]
        if stage == "synth":
            # an estimate only: no top-level slack a consumer could mistake for the sign-off
            assert fp["fpga_category"] == "FPGA_SYNTHESIS_PASS"
            assert "wns_ns" not in fp and "tns_ns" not in fp and so["applicable"] is False
            assert isinstance(fp["timing_estimate"]["wns_ns"], (int, float))
        else:
            assert fp["fpga_category"] == "FPGA_TIMING_PASS"
            assert so["applicable"] is True and so["met"] is True and so["clock"] == "ap_clk"
            assert so["target_mhz"] == 300.0 and abs(r["config"]["clock_hz"] - 300e6) < 1e5
            assert min(fp["wns_ns"], fp["tns_ns"], fp["whs_ns"], fp["ths_ns"]) >= 0
            assert fp["unrouted_nets"] == 0
        text = h.json.dumps(r)
        assert "U50_SCALAR_READY" not in text and "U50_RVV_" not in text and "FPGA_FUNCTIONAL_PASS" not in text


def test_widths_ran_in_ascending_order():
    for stage in ("synth", "route"):
        got = _shell(stage)
        starts = [got[v][1]["execution"]["start_utc"] for v in VLENS if v in got]
        assert starts == sorted(starts), (stage, starts)


def test_receipts_built_from_this_tree():
    xsha, _ = h.flow.xdc_sha256()
    for stage in ("synth", "route"):
        for vlen, (p, r) in _shell(stage).items():
            cfg = r["config"]["fpga"]
            assert cfg["xdc_sha256"] == xsha, "%s: XDCs changed since the Vivado run - rerun the flow" % p
            for f in cfg["rtl_files"]:
                cur = h.flow.sha256_file(h.REPO_ROOT / f["path"])
                assert cur == f["sha256"], "%s: %s changed since the Vivado run - rerun the flow" % (p, f["path"])


def test_full_soc_builds_blocked():
    _, items = _latest_shell_run()
    blocked = {(r["build_profile"], r["test_id"]): r for _, r in items if r["test_id"] in ("BUILD-06", "BUILD-07")}
    for prof in profile_by_id(REG):
        for tid in ("BUILD-06", "BUILD-07"):
            r = blocked.get((prof, tid))
            assert r is not None, (prof, tid)
            assert r["status"] == "BLOCKED" and r["blockers"], r


def test_board_preflight_blocked():
    _, items = _latest_shell_run()
    pre = {r["test_id"]: r for _, r in items if r["environment"] == "u50_board"}
    assert sorted(pre) == ["U50-B0%d" % i for i in range(1, 9)]
    assert all(r["status"] == "BLOCKED" and r["blockers"] for r in pre.values())


def test_preflight_and_soc_blocked_emit_valid_receipts(tmp_path):
    r = h.run_py([h.SCRIPTS / "run_u50_flow.py", "preflight", "--run-id", "pytest-pre", "--out-root", tmp_path],
                 timeout=600)
    assert r.returncode == 0, r.stdout + r.stderr
    r = h.run_py([h.SCRIPTS / "run_u50_flow.py", "soc-blocked", "--all", "--run-id", "pytest-soc",
                  "--out-root", tmp_path], timeout=600)
    assert r.returncode == 0, r.stdout + r.stderr
    found = sorted(tmp_path.rglob("manifest.json"))
    assert len(found) == 8 + 2 * len(profile_by_id(REG))
    for p in found:
        rec = h.load(p)
        assert rec["status"] == "BLOCKED", p
        assert not h.flow.validate_file(REG, p)


def _fake_workdir(tmp_path, stage):
    """a Vivado work directory rebuilt from the reports committed with the latest receipt of this stage."""
    got = _shell(stage)
    assert got, "no %s receipts in fpga/u50/evidence" % stage
    p, r = got[min(got)]
    wd = tmp_path / "wd"
    shutil.copytree(p.parent / "reports", wd)
    s = "synth" if stage == "synth" else "routed"
    (wd / ("cf_u50_shell_top_%s_funcsim.v" % s)).write_text("// netlist stand-in\n")
    args = argparse.Namespace(out_root=str(tmp_path / "out"), date="2000-01-01", run_id="pytest-gate",
                              timeout=60, threads=8)
    return wd, args, r


def _rerun(wd, args, stage, vlen):
    return h.flow.shell_receipt(args, REG, stage, vlen, 1, "xcu50-fsvh2104-2-e", wd,
                                (0, ["vivado"], "2000-01-01T00:00:00Z", "2000-01-01T00:00:01Z"), None)


@pytest.mark.parametrize("stage", ["synth", "route"])
def test_gate_consistent_with_committed_reports(tmp_path, stage):
    """re-deriving the receipt from the committed reports gives the committed status and measurements."""
    wd, args, committed = _fake_workdir(tmp_path, stage)
    r, out_dir, errs = _rerun(wd, args, stage, committed["vector"]["VLEN_bits"])
    assert not errs, errs
    assert r["status"] == committed["status"] == "PASS", r["measurements"]["fpga"]["status_reasons"]
    keys = ("timing_estimate",) if stage == "synth" else ("wns_ns", "tns_ns", "whs_ns", "ths_ns", "timing_signoff")
    for k in ("per_slr", "total", "cdc", "check_timing", "drc", "fpga_category") + keys:
        assert r["measurements"]["fpga"][k] == committed["measurements"]["fpga"][k], k


@pytest.mark.parametrize("what", ["negative_wns", "negative_whs", "black_box", "cdc_warning", "unconstrained",
                                  "unrouted"])
def test_route_gate_fails_closed(tmp_path, what):
    wd, args, committed = _fake_workdir(tmp_path, "route")
    if what in ("negative_wns", "negative_whs"):
        t = (wd / "timing_summary_routed.rpt").read_text().splitlines()
        i = next(k for k, ln in enumerate(t) if ln.strip().startswith("WNS(ns)")) + 2
        vals = t[i].split()
        j = 0 if what == "negative_wns" else 4
        vals[j], vals[j + 1] = "-0.125", "-3.500"
        t[i] = "    " + "  ".join(vals)
        (wd / "timing_summary_routed.rpt").write_text("\n".join(t) + "\n")
        reason = "wns_ns" if what == "negative_wns" else "whs_ns"
    elif what == "unrouted":
        f = h.load(wd / "facts_routed.json")
        f["unrouted_nets"] = 2
        (wd / "facts_routed.json").write_text(h.json.dumps(f))
        reason = "unrouted"
    elif what == "black_box":
        f = h.load(wd / "facts_routed.json")
        f["black_boxes"] = 1
        (wd / "facts_routed.json").write_text(h.json.dumps(f))
        reason = "black boxes"
    elif what == "cdc_warning":
        (wd / "cdc_routed.rpt").write_text((wd / "cdc_routed.rpt").read_text() +
                                           "\nCDC-1   Critical      1  1-bit unknown CDC circuitry\n")
        reason = "report_cdc"
    else:
        t = (wd / "check_timing_routed.rpt").read_text()
        (wd / "check_timing_routed.rpt").write_text(t.replace("checking no_clock (0)", "checking no_clock (4)"))
        reason = "no_clock"
    r, _, errs = _rerun(wd, args, "route", committed["vector"]["VLEN_bits"])
    assert not errs, errs
    assert r["status"] == "FAIL" and r["measurements"]["fpga"]["fpga_category"] is None
    assert r["measurements"]["fpga"]["timing_signoff"]["met"] is (what not in ("negative_wns", "negative_whs"))
    assert any(reason in x for x in r["measurements"]["fpga"]["status_reasons"]), r["measurements"]["fpga"]["status_reasons"]


@pytest.mark.skipif(not h.os.environ.get("CF_U50_LIVE_VIVADO"), reason="set CF_U50_LIVE_VIVADO=1 to rerun Vivado")
def test_live_vivado_synth_128(tmp_path):
    """optional: a fresh Vivado 2025.1 OOC synthesis at VLEN 128 still passes every receipt gate."""
    r = h.run_py([h.SCRIPTS / "run_u50_flow.py", "synth", "--vlen", "128", "--run-id", "pytest-live-" + tmp_path.name,
                  "--out-root", tmp_path], timeout=7200)
    assert r.returncode == 0, r.stdout[-4000:] + r.stderr[-2000:]
    (p,) = tmp_path.rglob("manifest.json")
    assert h.load(p)["status"] == "PASS" and not h.flow.validate_file(REG, p)
