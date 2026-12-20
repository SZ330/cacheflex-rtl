"""Results-tree consistency regression tests (review of CHG-27).

  python3 -m pytest experiments/phase1_bl_qual/selftest -q

1. The committed results/phase1 tree is consistent (check_results.py): every receipt's
   artifacts are present with their recorded SHA-256, all five widths are complete, and
   the summary/report were generated from the current receipts.
2. A PASS receipt whose artifacts were cleared (the CHG-27 vlen_1024/core_subset.json
   case) is reported.
3. A summary/report left over from an earlier run, or "does not block G1" wording while
   the G1 full-RVV gate is open, is reported.
"""
import json
import os
import shutil
import sys

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "scripts"))

import check_results  # noqa: E402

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
    with open(os.path.join(res, "vlen_128", "qualification.json"), "a") as f:
        f.write(" ")
    sp = os.path.join(res, "bl_qualification_summary.json")
    s = json.load(open(sp))
    s["phase1_g1"] = "These gaps keep the full-RVV verdict FAIL but do not block Phase-1 G1"
    json.dump(s, open(sp, "w"))
    problems = check_results.check(res)
    assert any("not generated from the current vlen_128/qualification.json" in p for p in problems)
    assert any("G1 is OPEN but the text says" in p for p in problems)
