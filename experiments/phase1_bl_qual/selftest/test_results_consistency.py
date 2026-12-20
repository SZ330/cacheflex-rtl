"""Results-tree consistency regression tests (reviews of CHG-27, owner rulings SPE-149/150).

  python3 -m pytest experiments/phase1_bl_qual/selftest -q

1. The committed results/phase1 tree is consistent (check_results.py): every receipt's
   artifacts are present with their recorded SHA-256, all five widths are complete, and
   the aggregates list every required cell and every source receipt, unchanged.
2. A PASS receipt whose artifacts were cleared (the CHG-27 vlen_1024/core_subset.json
   case) is reported.
3. A stale aggregate (a source receipt changed since), a missing or misreported cell, and
   "does not block G1" wording while the G1 full-RVV gate is open are reported.
4. Rerun hygiene: invalidating a width removes the parent aggregates, its receipts and
   every wider width's receipts and run records (lower widths untouched); the republished
   aggregates list the invalidated cells NOT_RUN and pass the partial check.
"""
import json
import os
import shutil
import sys

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "scripts"))

import check_results  # noqa: E402
import run_suite  # noqa: E402

RES = os.path.join(check_results.ROOT, "results", "phase1")


@pytest.fixture(scope="module")
def tree(tmp_path_factory):
    dst = tmp_path_factory.mktemp("p1") / "phase1"
    shutil.copytree(RES, dst)
    return str(dst)


def fresh(tree, tmp_path):
    dst = tmp_path / "phase1"
    shutil.copytree(tree, dst)
    return str(dst)


def summary(res):
    return os.path.join(res, "bl_qualification_summary.details.json")


def test_committed_results_are_consistent():
    assert check_results.check(RES) == []


def test_pass_receipt_with_cleared_artifacts_is_reported(tree, tmp_path):
    res = fresh(tree, tmp_path)
    vl = next(v for v in check_results.WIDTHS
              if json.load(open(os.path.join(res, f"vlen_{v}", "core_subset.json")))["status"] == "PASS")
    d = os.path.join(res, f"vlen_{vl}")
    os.remove(os.path.join(d, "build_receipt.json"))
    shutil.rmtree(os.path.join(d, "receipts"))
    problems = check_results.check(res)
    assert any(f"vlen_{vl}/core_subset.json: artifact build_receipt.json is missing (PASS receipt)" in p
               for p in problems)
    assert any(f"vlen_{vl}: incomplete receipt set" in p for p in problems)


def test_stale_summary_and_not_blocking_wording_are_reported(tree, tmp_path):
    res = fresh(tree, tmp_path)
    for n in ("qualification.json", "qualification.details.json"):
        with open(os.path.join(res, "vlen_128", n), "a") as f:
            f.write(" ")
    s = json.load(open(summary(res)))
    s["phase1_g1"] = "These gaps keep the full-RVV verdict FAIL but do not block Phase-1 G1"
    json.dump(s, open(summary(res), "w"))
    problems = check_results.check(res)
    assert any("vlen_128/qualification.details.json SHA-256 differs (stale bl_qualification_summary.details.json)"
               in p for p in problems)
    assert any("vlen_128/qualification.details.json SHA-256 differs (stale readiness_matrix.details.json)" in p
               for p in problems)
    assert any(p.startswith("vlen_128/qualification.details.json: aggregate binding") and "(stale details)" in p
               for p in problems)
    assert any("G1 is OPEN but the text says" in p for p in problems)


def test_every_required_cell_is_listed_with_its_receipt_status(tree, tmp_path):
    res = fresh(tree, tmp_path)
    s = json.load(open(summary(res)))
    assert len(s["cells"]) == len(check_results.WIDTHS) * len(check_results.CELLS) == s["required_cells"]["count"]
    s["cells"] = [c for c in s["cells"] if (c["vlen"], c["cell"]) != (2048, "vstart")]
    flip = next(c for c in s["cells"] if c["status"] == "FAIL")
    flip["status"] = "PASS"
    json.dump(s, open(summary(res), "w"))
    problems = check_results.check(res)
    assert any("summary omits required cell vlen_2048/vstart" in p for p in problems)
    assert any(f"vlen_{flip['vlen']}/{flip['cell']}: status PASS differs from its receipt" in p for p in problems)


def test_invalidation_removes_dependents_and_republishes_not_run(tree, tmp_path):
    import make_report
    res = fresh(tree, tmp_path)
    keep = {p: open(os.path.join(res, "vlen_256", p), "rb").read() for p in ("manifest.json", "run_results.json")}
    removed = run_suite.invalidate(512, res=res)
    rel = {os.path.relpath(os.path.join(check_results.ROOT, p), res) for p in removed}
    assert set(run_suite.AGGREGATES) <= rel
    assert {"vlen_512/manifest.json", "vlen_512/core_subset.json", "vlen_512/receipts",
            "vlen_1024/receipts", "vlen_1024/run_results.json", "vlen_2048/logs"} <= rel
    assert os.path.isfile(os.path.join(res, "vlen_512", "run_results.json"))      # partial reruns keep run records
    assert not any(p.startswith(("vlen_128", "vlen_256")) for p in rel)
    assert keep == {p: open(os.path.join(res, "vlen_256", p), "rb").read() for p in keep}
    assert check_results.check(res, allow_partial=True)[0].startswith("aggregates missing")
    assert make_report.generate(res, allow_partial=True) == 0
    s = json.load(open(summary(res)))
    assert {c["status"] for c in s["cells"] if c["vlen"] >= 512} == {"NOT_RUN"}
    assert all(c["status"] != "NOT_RUN" for c in s["cells"] if c["vlen"] < 512)
    assert len(s["cells"]) == s["required_cells"]["count"]
    assert check_results.check(res, allow_partial=True) == []
    assert any("all of" in p for p in check_results.check(res))
