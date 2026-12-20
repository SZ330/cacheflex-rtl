"""One regression test per CHG-37 finding, named after it.

  python3 -m pytest experiments/phase1_bl_qual/selftest -q

CHG-37.1  make_receipts.py removed width N's manifest.json before opening the build cache: a
          missing build_timing.json aborted the reissue with the wider widths' receipts still
          bound to the deleted manifest (SPE-150, SYS-22).
CHG-37.2  firtool_recheck.py rewrote vlen_N/firtool_determinism.json without invalidating the
          receipts that hash it (build_receipt.json -> manifest.json -> wider widths) or the
          parent aggregates (VERIFICATION_SPEC section 6, SPE-150).
CHG-37.3  check_results.py checked the report's source paths and hashes but not its statuses:
          a vstart cell edited from FAIL to PASS passed (SPE-150).
"""
import hashlib
import json
import os
import shutil
import subprocess
import sys

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPTS = os.path.join(os.path.dirname(HERE), "scripts")
sys.path.insert(0, SCRIPTS)

import check_results  # noqa: E402
import firtool_recheck  # noqa: E402
import make_receipts  # noqa: E402
import run_suite  # noqa: E402

RES = os.path.join(check_results.ROOT, "results", "phase1")
WIDER = (256, 512, 1024, 2048)


@pytest.fixture(scope="module")
def tree(tmp_path_factory):
    dst = tmp_path_factory.mktemp("p1c37") / "phase1"
    shutil.copytree(RES, dst)
    return str(dst)


@pytest.fixture()
def res(tree, tmp_path):
    dst = tmp_path / "phase1"
    shutil.copytree(tree, dst)
    return str(dst)


def snapshot(d):
    return {os.path.relpath(os.path.join(r, f), d): hashlib.sha256(open(os.path.join(r, f), "rb").read()).hexdigest()
            for r, _, fs in os.walk(d) for f in fs}


def has(res, vl, n):
    return os.path.exists(os.path.join(res, f"vlen_{vl}", n))


# --- CHG-37.1 -------------------------------------------------------------------------
@pytest.mark.parametrize("cache", ["absent", "no_build_products"])
def test_chg37_1_missing_build_cache_refuses_before_anything_is_removed(res, tmp_path, cache):
    out = tmp_path / "p1_out"
    if cache == "no_build_products":      # timing, test manifest and run record readable; simulator/sources gone
        os.makedirs(out / "vlen_128" / "tests")
        json.dump(dict(history=[dict(start_epoch=0, end_epoch=1, rc=0)]), open(out / "vlen_128" / "build_timing.json", "w"))
        json.dump(dict(tests={}), open(out / "vlen_128" / "tests" / "tests_manifest.json", "w"))
    before = snapshot(res)
    assert make_receipts.main(["--vlen", "128", "--out", str(out), "--res", res]) == 2
    assert snapshot(res) == before                                 # manifest, wider receipts, aggregates kept
    assert check_results.check(res) == []


class ReadyWidth:
    def __init__(self, vlen, out, res_root):
        self.res = os.path.join(res_root, f"vlen_{vlen}")

    def missing_inputs(self):
        return []


def test_chg37_1_aborted_reissue_leaves_no_receipt_bound_to_the_removed_manifest(res, monkeypatch):
    published = []
    monkeypatch.setattr(make_receipts, "Width", ReadyWidth)
    monkeypatch.setattr(make_receipts, "publish_aggregates", lambda *a: published.append(a))

    def abort(W, a):
        raise OSError("build_timing.json vanished mid-reissue")
    monkeypatch.setattr(make_receipts, "reissue", abort)
    with pytest.raises(OSError):
        make_receipts.main(["--vlen", "128", "--out", "unused", "--res", res])
    assert not any(has(res, 128, n) for n in ("manifest.json", "core_subset.json", "build_receipt.json", "receipts"))
    assert has(res, 128, "run_results.json")                          # run records kept for the reissue
    for vl in WIDER:                                                   # nothing still names the removed manifest
        assert not any(has(res, vl, n) for n in ("manifest.json", "receipts", "qualification.json", "run_results.json"))
    assert not any(os.path.exists(os.path.join(res, n)) for n in run_suite.AGGREGATES) and published == []
    assert check_results.check(res, allow_partial=True) == [
        f"aggregates missing: {list(run_suite.AGGREGATES)} (rerun make_report.py)"]


@pytest.mark.parametrize("changed", [False, True])
def test_chg37_1_wider_widths_survive_a_reissue_only_with_an_identical_manifest(res, monkeypatch, changed):
    pm = os.path.join(res, "vlen_128", "manifest.json")
    old = open(pm, "rb").read()
    published = []
    monkeypatch.setattr(make_receipts, "Width", ReadyWidth)
    monkeypatch.setattr(make_receipts, "publish_aggregates", lambda *a: published.append(a))

    def rewrite(W, a):
        assert not os.path.exists(pm)                                 # removed before the reissue writes
        open(pm, "wb").write(old + (b"\n" if changed else b""))
        return 0
    monkeypatch.setattr(make_receipts, "reissue", rewrite)
    assert make_receipts.main(["--vlen", "128", "--out", "unused", "--res", res]) == 0
    assert all(has(res, vl, "manifest.json") and has(res, vl, "run_results.json") for vl in WIDER) is not changed
    assert published == [("make_receipts", res)]


# --- CHG-37.2 -------------------------------------------------------------------------
LONG = f"chipyard.TestHarness.{run_suite.CONFIGS[128]}"


def fake_cache(tmp_path, monkeypatch):
    gen = tmp_path / "p1_out" / "vlen_128" / "generated-src" / LONG
    os.makedirs(gen)
    (gen / f"{LONG}.sfc.fir").write_text("FIRRTL version 1.1.0\ncircuit TestHarness :\n")
    (gen / f"{LONG}.sfc.anno.json").write_text("[]")
    tool = tmp_path / "firtool"
    tool.write_text("#!/bin/sh\n")
    monkeypatch.setattr(firtool_recheck, "FIRTOOL", str(tool))
    return str(tmp_path / "p1_out")


def dependents_left(res):
    return sorted([f"vlen_128/{n}" for n in ("build_receipt.json", "manifest.json", "core_subset.json",
                                              "qualification.json") if has(res, 128, n)] +
                  [f"vlen_{vl}/{n}" for vl in WIDER for n in ("manifest.json", "run_results.json") if has(res, vl, n)] +
                  [n for n in run_suite.AGGREGATES if os.path.exists(os.path.join(res, n))])


def test_chg37_2_recheck_without_inputs_refuses_and_removes_nothing(res, tmp_path):
    before = snapshot(res)
    assert firtool_recheck.main(["--vlen", "128", "--out", str(tmp_path / "none"), "--res", res]) == 2
    assert snapshot(res) == before


@pytest.mark.parametrize("firtool_rc", [1, 0])
def test_chg37_2_recheck_invalidates_every_dependent_before_firtool_runs(res, tmp_path, monkeypatch, firtool_rc):
    out = fake_cache(tmp_path, monkeypatch)
    det = os.path.join(res, "vlen_128", "firtool_determinism.json")
    old_sha = run_suite.sha256(det)
    assert old_sha in open(os.path.join(res, "vlen_128", "build_receipt.json")).read()
    seen = []

    def fake_run(argv, env=None, **kw):
        seen.append(dependents_left(res))
        open(env["P1_FIRTOOL_LOG"], "w").write("argv\n")
        o = argv[argv.index("-o") + 1]
        open(os.path.join(o, "TestHarness.sv"), "w").write("module TestHarness; endmodule\n")
        return subprocess.CompletedProcess(argv, firtool_rc, "", "")
    monkeypatch.setattr(firtool_recheck.subprocess, "run", fake_run)
    argv = ["--vlen", "128", "--out", out, "--res", res]
    if firtool_rc:
        with pytest.raises(SystemExit):
            firtool_recheck.main(argv)
    else:
        assert firtool_recheck.main(argv) == 0
    assert seen and seen[0] == []                 # every dependent receipt and aggregate gone before firtool ran
    assert has(res, 128, "run_results.json")      # the recheck does not touch the simulation run records
    if not firtool_rc:                            # report replaced; no receipt still names its old SHA-256
        assert run_suite.sha256(det) != old_sha and json.load(open(det))["deterministic"] is True
        assert not any(old_sha in open(os.path.join(r, f), errors="replace").read()
                       for r, _, fs in os.walk(res) for f in fs if f.endswith(".json"))


# --- CHG-37.3 -------------------------------------------------------------------------
VSTART_128 = "| 128 | `vstart` | FAIL | DIAGNOSTIC | `results/phase1/vlen_128/receipts/vstart.json` |"


def edit_report(res, old, new, count=1):
    p = os.path.join(res, "bl_qualification_report.md")
    text = open(p).read()
    assert old in text
    open(p, "w").write(text.replace(old, new, count))
    return text.splitlines().index(next(x for x in text.splitlines() if old in x)) + 1


def test_chg37_3_cell_status_edited_in_the_report_is_reported(res):
    line = edit_report(res, VSTART_128, VSTART_128.replace("| FAIL |", "| PASS |"))
    problems = check_results.check(res)
    assert any("bl_qualification_report.md cell vlen_128/vstart" in p and "'PASS'" in p and "'FAIL'" in p
               for p in problems), problems
    assert any(f"bl_qualification_report.md line {line} " in p for p in problems)
    assert check_results.main(["--res", res]) == 1


@pytest.mark.parametrize("old,new", [
    ("| PASS | **FAIL** | **PASS** (DIAGNOSTIC_BRINGUP)", "| PASS | **PASS** | **PASS** (DIAGNOSTIC_BRINGUP)"),   # verdicts
    ("| `vstart` | FAIL / DIAGNOSTIC", "| `vstart` | PASS / DIAGNOSTIC"),                                     # per-test
    ("| Full RVV + FP16 arithmetic verified against oracle | NO | NOT_EVALUATED |",
     "| Full RVV + FP16 arithmetic verified against oracle | YES | RTL_SIM_READY |"),                         # readiness
])
def test_chg37_3_status_edited_in_any_report_table_is_reported(res, old, new):
    line = edit_report(res, old, new)
    assert any(f"bl_qualification_report.md line {line} " in p for p in check_results.check(res))


@pytest.mark.parametrize("dup", [False, True])
def test_chg37_3_cell_row_missing_or_repeated_is_reported(res, dup):
    p = os.path.join(res, "bl_qualification_report.md")
    lines = open(p).read().splitlines(keepends=True)
    i = next(i for i, x in enumerate(lines) if x.startswith(VSTART_128))
    lines[i:i + 1] = [lines[i]] * (2 if dup else 0)
    open(p, "w").write("".join(lines))
    want = f"bl_qualification_report.md lists cell vlen_128/vstart {2 if dup else 0} times"
    assert any(want in x for x in check_results.check(res))
