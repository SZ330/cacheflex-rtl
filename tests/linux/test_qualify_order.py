"""qualify.py order check (SPEC.md section 4, SYS-22) for G5L-RTL.

The ascending rule: VLEN N runs only after VLEN N-1 is PASS.  The research widths 512/1024/2048 may
also run in parallel once 128 and 256 are PASS, but only when the SPEC.md section 4 in force carries
that rule (human owner approval 2026-12-22, Spec-SYS22-G5L-Parallel).
"""
import importlib.util
import json

import pytest
from conftest import ROOT

spec = importlib.util.spec_from_file_location("qualify", ROOT / "experiments/phase3_linux/scripts/qualify.py")
qualify = importlib.util.module_from_spec(spec)
spec.loader.exec_module(qualify)

RULE_LINE = "- G5L-RTL (normal-L2 BL Linux): once 128 and 256 PASS, 512/1024/2048 may run in parallel.\n"


def results(tmp_path, statuses):
    res = tmp_path / "results"
    for vl, st in statuses.items():
        d = res / ("vlen_%d" % vl)
        d.mkdir(parents=True)
        (d / "qualification.details.json").write_text(json.dumps({"g5l_rtl_width_status": st, "g5l_rtl_cells": {}}))
    return res


def spec_file(tmp_path, with_rule):
    text = (ROOT / "specs_cacheflex/SPEC.md").read_text()
    if with_rule:
        head, sep, tail = text.partition("\n## 5.")
        text = head.rstrip("\n") + "\n" + RULE_LINE + "\n" + sep + tail
    p = tmp_path / ("SPEC_rule.md" if with_rule else "SPEC.md")
    p.write_text(text)
    return p


def test_current_spec_has_no_parallel_rule():
    assert not qualify.parallel_rule(qualify.SPEC)["in_force"]


@pytest.mark.parametrize("vlen,prior,allowed", [
    (128, {}, True),
    (256, {}, False),
    (256, {128: "PASS"}, True),
    (512, {128: "PASS"}, False),
    (512, {128: "PASS", 256: "FAIL"}, False),
    (512, {128: "PASS", 256: "PASS"}, True),
    (1024, {128: "PASS", 256: "PASS"}, False),            # ascending rule: 512 not PASS yet
    (1024, {128: "PASS", 256: "PASS", 512: "PASS"}, True),
    (2048, {128: "PASS", 256: "PASS", 512: "PASS", 1024: "FAIL"}, False),
])
def test_ascending_rule_without_the_parallel_rule(tmp_path, vlen, prior, allowed):
    rec = qualify.order_check(vlen, results(tmp_path, prior), spec_file(tmp_path, False))
    assert rec["allowed"] is allowed, rec["reason"]


@pytest.mark.parametrize("vlen", [512, 1024, 2048])
def test_parallel_research_widths_once_128_and_256_pass(tmp_path, vlen):
    rec = qualify.order_check(vlen, results(tmp_path, {128: "PASS", 256: "PASS"}), spec_file(tmp_path, True))
    assert rec["allowed"]
    # 512 follows 256 under the ascending rule itself; 1024 and 2048 need the parallel rule
    assert rec["rule"] == (qualify.PARALLEL_RULE if vlen > 512 else qualify.order_check(128, tmp_path)["rule"])
    par = rec["parallel_research_widths"]
    assert par["spec"]["in_force"] and len(par["spec"]["section4_sha256"]) == 64
    assert {k: v["status"] for k, v in par["prerequisites"].items()} == {"128": "PASS", "256": "PASS"}


@pytest.mark.parametrize("prior", [{128: "PASS"}, {128: "PASS", 256: "FAIL"}, {256: "PASS"}])
def test_parallel_rule_still_needs_128_and_256(tmp_path, prior):
    for vlen in (1024, 2048):
        rec = qualify.order_check(vlen, results(tmp_path / str(vlen), prior), spec_file(tmp_path, True))
        assert not rec["allowed"], (vlen, rec["reason"])


def test_parallel_rule_never_reorders_the_diagnostic_widths(tmp_path):
    rec = qualify.order_check(256, results(tmp_path, {}), spec_file(tmp_path, True))
    assert not rec["allowed"] and "parallel_research_widths" not in rec
