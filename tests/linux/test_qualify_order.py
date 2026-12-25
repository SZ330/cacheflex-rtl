"""qualify.py order check (SPEC.md section 4, SYS-22) for G5L-RTL.

The ascending rule: VLEN N runs only after VLEN N-1's 16 G5L-RTL cells are PASS.  The research
widths 512/1024/2048 may also run in parallel once 128 and 256 pass all 16, but only when the
SPEC.md section 4 in force carries that rule (human owner decision DEC-SYS22-G5L-PARALLEL-2026-12-22,
Spec-SYS22-G5L-Parallel).  The fixtures build both spec variants from the in-repo SPEC.md, so the
tests hold before and after that edit lands.
"""
import hashlib
import importlib.util
import json

import pytest
from conftest import ROOT

spec = importlib.util.spec_from_file_location("qualify", ROOT / "experiments/phase3_linux/scripts/qualify.py")
qualify = importlib.util.module_from_spec(spec)
spec.loader.exec_module(qualify)

# abridged from the approved SPEC.md section 4 text
RULE_TEXT = (
    "  - **Versioned Owner Decision `DEC-SYS22-G5L-PARALLEL-2026-12-22` (Human-Approved Exception for "
    "`G5L-RTL`):**\n"
    "    - *Two-step sequential diagnostic gate before parallel research widths:* Only after both `128` and "
    "`256` have sequentially passed all 16 `G5L-RTL` cells may `512`, `1024`, and `2048` run **concurrently "
    "in parallel** (3 Verilator processes total).\n")
APPROVED_CELLS = ["LNX-T01", "LNX-T02", "LNX-T03", "LNX-T04/gemm_16x16x64", "LNX-T04/gemm_W1_s64",
                  "LNX-T04/gemm_W2_s64", "LNX-T04/gemm_W3_s64", "LNX-T04/gemm_W4_s64", "LNX-T04/gemm_W5_s64",
                  "LNX-T04/gemm_W6_s64", "LNX-T04/gemm_W7_s64", "LNX-T04/attention", "LNX-T04/attention_fused",
                  "LNX-T04/l2bench", "LNX-T15", "LNX-T16"]


def results(tmp_path, statuses, drop=(), manifests=None):
    res = tmp_path / "results"
    for vl, st in statuses.items():
        d = res / ("vlen_%d" % vl)
        d.mkdir(parents=True)
        cells = {c: st for c in qualify.G5L_RTL_CELLS if c not in drop}     # make_receipts.py's details shape
        (d / "qualification.details.json").write_text(json.dumps({"g5l_rtl_width_status": st,
                                                                  "g5l_rtl_cells": cells}))
        (d / "run").mkdir()
        (d / "run/bundle_manifest.json").write_text((manifests or {}).get(vl, "this bundle"))
    return res


def spec_file(tmp_path, with_rule):
    head, sep, tail = (ROOT / "specs_cacheflex/SPEC.md").read_text().partition("\n## 5.")
    pre, h4, sec4 = head.partition("\n## 4.")
    sec4 = "".join(ln for ln in sec4.splitlines(True) if "g5l" not in ln.lower())    # pre-decision text
    sec4 = sec4.rstrip("\n") + "\n" + (RULE_TEXT if with_rule else "") + "\n"
    p = tmp_path / ("SPEC_rule.md" if with_rule else "SPEC.md")
    p.write_text(pre + h4 + sec4 + sep + tail)
    return p


def test_cells_are_the_16_of_the_decision():
    assert sorted(qualify.G5L_RTL_CELLS) == sorted(APPROVED_CELLS) and len(set(APPROVED_CELLS)) == 16


def test_committed_vlen128_passes_all_16_cells():
    st = qualify.width_status(ROOT / "results/phase3", 128)
    assert st["passed"] and st["cells_pass"] == "16/16", st["status"]


def test_rule_detection(tmp_path):
    off, on = qualify.parallel_rule(spec_file(tmp_path, False)), qualify.parallel_rule(spec_file(tmp_path, True))
    assert not off["in_force"] and off["decision"] is None
    assert on["in_force"] and on["decision"] == "DEC-SYS22-G5L-PARALLEL-2026-12-22"
    assert off["section4_sha256"] != on["section4_sha256"]
    # the in-repo SPEC.md: in force exactly when it carries the decision (before or after it lands)
    cur = qualify.parallel_rule(qualify.SPEC)
    assert cur["in_force"] == bool(cur["decision"])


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


def test_previous_width_needs_all_16_cells(tmp_path):
    rec = qualify.order_check(256, results(tmp_path, {128: "PASS"}, drop=("LNX-T16",)), spec_file(tmp_path, False))
    assert not rec["allowed"] and rec["previous_width_cells_pass"] == "15/16", rec["reason"]


@pytest.mark.parametrize("vlen", [512, 1024, 2048])
def test_parallel_research_widths_once_128_and_256_pass(tmp_path, vlen):
    rec = qualify.order_check(vlen, results(tmp_path, {128: "PASS", 256: "PASS"}), spec_file(tmp_path, True))
    assert rec["allowed"]
    # 512 follows 256 under the ascending rule itself; 1024 and 2048 need the parallel rule
    assert rec["rule"] == (qualify.PARALLEL_RULE if vlen > 512 else qualify.order_check(128, tmp_path)["rule"])
    par = rec["parallel_research_widths"]
    assert par["spec"]["in_force"] and len(par["spec"]["section4_sha256"]) == 64
    assert par["spec"]["decision"] == "DEC-SYS22-G5L-PARALLEL-2026-12-22"
    assert {k: (v["status"], v["cells_pass"]) for k, v in par["prerequisites"].items()} == \
        {"128": ("PASS", "16/16"), "256": ("PASS", "16/16")}


@pytest.mark.parametrize("prior,drop", [({128: "PASS"}, ()), ({128: "PASS", 256: "FAIL"}, ()), ({256: "PASS"}, ()),
                                        ({128: "PASS", 256: "PASS"}, ("LNX-T04/l2bench",))])
def test_parallel_rule_still_needs_128_and_256(tmp_path, prior, drop):
    for vlen in (1024, 2048):
        rec = qualify.order_check(vlen, results(tmp_path / str(vlen), prior, drop), spec_file(tmp_path, True))
        assert not rec["allowed"], (vlen, rec["reason"])


def test_parallel_rule_never_reorders_the_diagnostic_widths(tmp_path):
    rec = qualify.order_check(256, results(tmp_path, {}), spec_file(tmp_path, True))
    assert not rec["allowed"] and "parallel_research_widths" not in rec


def test_prerequisites_must_have_run_this_bundle(tmp_path):
    """after a guest change, results of the previous guest do not count and the sequence starts again at 128"""
    this = hashlib.sha256(b"this bundle").hexdigest()
    rule = spec_file(tmp_path, True)
    done = {128: "PASS", 256: "PASS", 512: "PASS"}

    def check(vlen, name, old):
        res = results(tmp_path / name, done, manifests={v: "older bundle" for v in old})
        return qualify.order_check(vlen, res, rule, this)

    same = check(256, "same", ())
    assert same["allowed"] and same["previous_width_same_bundle"] and same["bundle_manifest_sha256"] == this
    rec = check(256, "stale128", (128,))
    assert not rec["allowed"] and "with another bundle" in rec["reason"]
    for vlen in (512, 1024, 2048):
        assert check(vlen, "r%d" % vlen, (512,))["allowed"], vlen       # 512 is no prerequisite of the parallel widths
        for old in ((128, 512), (256, 512)):
            assert not check(vlen, "r%d_%d" % (vlen, old[0]), old)["allowed"], (vlen, old)
    assert check(128, "first", (128, 256))["allowed"]


def test_simulator_must_be_the_phase1_build(tmp_path):
    sim = tmp_path / "simulator"
    sim.write_bytes(b"verilated")
    receipt = tmp_path / "build_receipt.json"
    receipt.write_text(json.dumps({"build": {"simulator_sha256": hashlib.sha256(b"verilated").hexdigest()}}))
    assert qualify.phase1_simulator(512, sim, receipt)["unmodified"]
    sim.write_bytes(b"rebuilt")
    assert not qualify.phase1_simulator(512, sim, receipt)["unmodified"]
    assert not qualify.phase1_simulator(512, tmp_path / "missing", receipt)["unmodified"]
