"""rtl domain suite (check_rtl.sh): Phase-1 BL RVV/FP16 qualification, VLEN 128 -> 2048.

The committed evidence under results/phase1 is checked, not re-simulated (each width's suite is a
Verilator run of up to an hour; the rtl-bl-<w> flow below reruns it):
  * check_results.py: every receipt and aggregate consistent, all five widths present in
    ascending SYS-22 order, binding classification rulings, G1 OPEN while full RVV fails;
  * every receipt validates against RESULT_SCHEMA (contracts/validate_receipt.py), and every receipt and
    aggregate is accepted by the landed independent validator tests/oracle/cforacle/receipts.py (the
    aggregates are cforacle-aggregate/1 documents accounting for every required cell);
  * the experiments/phase1_bl_qual/selftest regression suite passes;
  * make rtl-bl-<w> runs the Phase-1 flow (scripts/flows/rtl_bl.sh) in fail-closed order.
"""
import glob
import json
import os
import pathlib
import subprocess
import sys

import pytest

from conftest import REPO_ROOT

P1 = REPO_ROOT / "experiments" / "phase1_bl_qual"
RES = REPO_ROOT / "results" / "phase1"
FLOW = REPO_ROOT / "scripts" / "flows" / "rtl_bl.sh"
sys.path.insert(0, str(P1 / "scripts"))

import check_results  # noqa: E402
import p1agg  # noqa: E402

WIDTHS = check_results.WIDTHS


def test_results_tree_consistent():
    assert check_results.check(str(RES)) == []


def test_every_receipt_validates():
    paths = sorted(p for vl in WIDTHS for n in ("manifest.json", "core_subset.json", "build_receipt.json",
                                                 "receipts/*.json") for p in glob.glob(str(RES / f"vlen_{vl}" / n)))
    assert len(paths) == len(WIDTHS) * (3 + len(check_results.ALL_TESTS))
    r = subprocess.run([sys.executable, str(REPO_ROOT / "contracts" / "validate_receipt.py"), *paths],
                       capture_output=True, text=True)
    assert r.returncode == 0, r.stdout[-2000:] + r.stderr[-2000:]
    assert r.stdout.count(": ACCEPTED") == len(paths)


def test_every_receipt_and_aggregate_is_accepted_by_the_landed_validator():
    cells = [(vl, c) for vl in WIDTHS for c in p1agg.CELLS]
    for vl, c in cells:
        assert p1agg.CR.validate_receipt_file(str(RES / f"vlen_{vl}" / p1agg.CELL_FILES[c])) == [], (vl, c)
    aggregates = {RES / f"vlen_{vl}" / "qualification.json": p1agg.width_cells(vl) for vl in WIDTHS}
    aggregates.update({RES / "bl_qualification_summary.json": cells, RES / "readiness_matrix.json": cells})
    for path, scope in aggregates.items():
        assert p1agg.CR.validate_aggregate_file(str(path), required_scope=p1agg.scope(scope)) == [], path
    found = {pathlib.Path(p) for p in glob.glob(str(RES / "**" / "*.json"), recursive=True)
             if p1agg.CR.is_aggregate_json(p1agg.CR.load_json_strict(p))}
    assert found == set(aggregates)


def test_width_receipts_follow_the_binding_rulings():
    summary = json.loads((RES / "bl_qualification_summary.details.json").read_text())
    full = []
    for vl in WIDTHS:
        m = json.loads((RES / f"vlen_{vl}" / "manifest.json").read_text())
        c = json.loads((RES / f"vlen_{vl}" / "core_subset.json").read_text())
        assert m["vector"]["VLEN_bits"] == vl and m["vector"]["vlenb"] == vl // 8
        assert m["environment"] == "rtl_sim" and m["variant"] == "BL"
        assert m["classification"] == ("DIAGNOSTIC_BRINGUP" if vl in (128, 256) else "PROJECT_EXTENSION")
        assert c["classification"] == ("DIAGNOSTIC_BRINGUP" if vl in (128, 256) else "FUNCTIONAL_SUBSET")
        full.append(m["status"])
    assert summary["g1_gate"] == ("PASS" if set(full) == {"PASS"} else "OPEN")


def test_phase1_selftests_pass():
    r = subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", str(P1 / "selftest")],
                       capture_output=True, text=True, cwd=str(REPO_ROOT))
    assert r.returncode == 0, r.stdout[-4000:] + r.stderr[-2000:]


def test_rtl_bl_flow_runs_the_phase1_qualification_in_order():
    assert os.access(FLOW, os.X_OK)
    lines = [x for x in FLOW.read_text().splitlines() if not x.lstrip().startswith("#")]
    idx = lambda s: next(i for i, x in enumerate(lines) if s in x)  # noqa: E731
    assert idx("--order-check-only") < idx("build_sim.sh") < idx("qualify_width.sh")
    q = [x for x in (P1 / "scripts" / "qualify_width.sh").read_text().splitlines() if not x.lstrip().startswith("#")]
    qi = lambda s: next(i for i, x in enumerate(q) if s in x)  # noqa: E731
    assert qi("--order-check-only") < qi("--invalidate-only") < qi("build_tests.sh") < qi("make_receipts.py") \
        < qi("archive_run.py")


@pytest.mark.parametrize("args", [["512", "OcelotReference512"], ["4096"], []])
def test_rtl_bl_flow_refuses_bad_arguments_without_touching_results(args):
    before = {p: os.path.getmtime(p) for p in glob.glob(str(RES / "*.json"))}
    r = subprocess.run(["bash", str(FLOW), *args], capture_output=True, text=True, cwd=str(REPO_ROOT))
    assert r.returncode == 2, r.stdout + r.stderr
    assert before == {p: os.path.getmtime(p) for p in glob.glob(str(RES / "*.json"))}


def test_run_rtl_bl_delegates_to_the_flow():
    text = (REPO_ROOT / "scripts" / "run_rtl.sh").read_text()
    assert 'flow="scripts/flows/rtl_${kind}.sh"' in text and 'exec bash "$flow" "$width" "$profile"' in text
