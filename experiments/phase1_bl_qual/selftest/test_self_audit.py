"""Regression tests for the TASK-14 self-audit findings (one test per finding, named after it).

  python3 -m pytest experiments/phase1_bl_qual/selftest -q

A1  vstart: an empty probe list (or a final launch that did not complete) gave a vacuous
    full-RVV PASS.
A2  a runner exception left a run record make_receipts.py could not turn into a receipt (the
    cell would be dropped); it is now a FAIL receipt that validates.
A3  qualify_width.sh invalidated width N (and wider) before the SYS-22 check refused the rerun.
A4  rebuilds (build_sim.sh, build_tests.sh) did not invalidate the receipts, run records,
    determinism report and aggregates they make stale (SPE-150).
A5  nothing wrote the immutable out/<date>/<run_id>/<profile>/ archive BUILD_REPRO_SPEC
    section 4 requires (and SPE-150 preserves); archive_run.py does, and reruns leave it alone.
A6  check_results.py gaps: a cell's recorded receipt path, source paths outside results/phase1,
    readiness rows/answers/levels, the summary's per-test statuses, classification rulings,
    receipt-vs-run-record status, the core subset's ext-gap reconciliation, a stale
    determinism report, and malformed documents (crash instead of a reported problem).
A7  SPE-150 (approved text: "all dependent mutable aggregate summaries ... wherever they are
    published"): a partial (--tests) rerun kept the receipt-derived files under vlen_N/logs/ --
    the width-wide assertions.log summary, per-test assertion summaries, build-log copies, DTS.
A8  SPE-150 on the width receipts themselves: manifest.json / core_subset.json aggregate the
    test receipts, so each must bind every source receipt and list every test with its status.
"""
import json
import os
import shutil
import stat
import sys

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPTS = os.path.join(os.path.dirname(HERE), "scripts")
sys.path.insert(0, SCRIPTS)

import archive_run  # noqa: E402
import check_results  # noqa: E402
import make_receipts  # noqa: E402
import run_suite  # noqa: E402

RES = os.path.join(check_results.ROOT, "results", "phase1")


@pytest.fixture(scope="module")
def tree(tmp_path_factory):
    dst = tmp_path_factory.mktemp("p1a") / "phase1"
    shutil.copytree(RES, dst)
    return str(dst)


@pytest.fixture()
def res(tree, tmp_path):
    dst = tmp_path / "phase1"
    shutil.copytree(tree, dst)
    return str(dst)


def jload(*p):
    return json.load(open(os.path.join(*p)))


def jsave(doc, *p):
    json.dump(doc, open(os.path.join(*p), "w"), indent=1)


def code_lines(path):
    return [x for x in open(path).read().splitlines() if x.strip() and not x.lstrip().startswith("#")]


def first(lines, s):
    return next(i for i, x in enumerate(lines) if s in x)


# --- A1 -------------------------------------------------------------------------------
@pytest.mark.parametrize("oc,final,asserts,image_errors,want", [
    ({}, "PASS", [], [], "FAIL"),                                   # no probe ran: never a vacuous PASS
    (None, "PASS", [], [], "FAIL"),
    ({"OK": 12}, "HANG", [], [], "FAIL"),                           # final launch did not complete
    ({"OK": 12}, "PASS", ["LoadGen.sv:870 LoadGen"], [], "FAIL"),   # RTL assertion fired
    ({"OK": 12}, "PASS", [], ["launch 0: other image"], "FAIL"),
    ({"OK": 11, "HANG": 1}, "PASS", [], [], "FAIL"),
    ({"OK": 12}, "PASS", [], [], "PASS"),
])
def test_a1_vstart_full_pass_needs_probes_that_all_ran_ok(oc, final, asserts, image_errors, want):
    status, core, full = run_suite.vstart_status("DIAGNOSTIC", oc, image_errors, final, asserts)
    assert full == want
    assert (status, core) == (("FAIL", "FAIL") if image_errors else ("DIAGNOSTIC", "DIAGNOSTIC"))


# --- A2 -------------------------------------------------------------------------------
class StubWidth:
    def __init__(self, res, vlen):
        self.vlen, self.res = vlen, res
        self.prof = make_receipts.PROFILE[vlen]
        self.man = dict(tests={t: dict(elf_sha256="e" * 64, image_sha256="i" * 64) for t in run_suite.ALL_TESTS})


def test_a2_runner_error_is_a_validated_fail_receipt(tmp_path):
    rec = jload(RES, "vlen_512", "receipts", "vmem.json")
    base = {k: rec[k] for k in ("schema_version", "classification", "architecture", "backend_id", "build_profile",
                                "variant", "source_revisions", "spec_revisions", "tools", "vector", "config")}
    os.makedirs(tmp_path / "receipts")
    r = run_suite.runner_error_record("vmem", dict(tests={}), OSError("simulator binary missing"))
    assert (r["status"], r["full_status"], r["core_status"], r["attempts"]) == ("FAIL", "FAIL", "FAIL", [])
    errors = []
    out = make_receipts.test_receipt(StubWidth(str(tmp_path), 512), base, "vmem", dict(r, simulator_sha256="s" * 64),
                                     "s" * 64, errors)
    assert errors == []
    assert (out["status"], out["full_status"], out["core_status"]) == ("FAIL", "FAIL", "FAIL")
    w = jload(tmp_path, "receipts", "vmem.json")
    assert w["status"] == "FAIL" and "simulator binary missing" in w["blockers"][0]["reason"]
    assert (w["workload"]["binary_sha256"], w["workload"]["loaded_image_sha256"]) == (None, None)   # nothing ran
    # a NOT_RUN test (no record) is listed with its receipt and credits no binary either
    out = make_receipts.test_receipt(StubWidth(str(tmp_path), 512), base, "vcfg", None, "s" * 64, errors)
    assert errors == [] and out["status"] == "NOT_RUN" and out["receipt"].endswith("receipts/vcfg.json")
    assert jload(tmp_path, "receipts", "vcfg.json")["workload"]["binary_sha256"] is None


# --- A3 -------------------------------------------------------------------------------
def test_a3_order_check_refuses_before_anything_is_invalidated(res):
    assert run_suite.order_check(512, res=res)[1] is None
    os.remove(os.path.join(res, "vlen_256", "run_results.json"))
    before = sorted(os.listdir(os.path.join(res, "vlen_512")))
    prev, why = run_suite.order_check(512, res=res)
    assert "SYS-22: VLEN=256 run incomplete" in why and prev["status"] == "FAIL"
    assert sorted(os.listdir(os.path.join(res, "vlen_512"))) == before        # read-only check
    os.remove(os.path.join(res, "vlen_256", "manifest.json"))
    shutil.copy(os.path.join(RES, "vlen_256", "run_results.json"), os.path.join(res, "vlen_256"))
    assert "has no width receipt" in run_suite.order_check(512, res=res)[1]
    assert run_suite.order_check(128, res=res) == (None, None)
    q = code_lines(os.path.join(SCRIPTS, "qualify_width.sh"))
    assert first(q, "--order-check-only") < first(q, "--invalidate-only") < first(q, "build_tests.sh")


# --- A4 -------------------------------------------------------------------------------
def test_a4_simulator_rebuild_invalidates_its_determinism_report_and_run_records(res):
    removed = {os.path.relpath(os.path.join(check_results.ROOT, p), res)
               for p in run_suite.invalidate(1024, runs=False, build=True, res=res)}
    assert {"vlen_1024/firtool_determinism.json", "vlen_1024/run_results.json", "vlen_1024/build_receipt.json",
            "vlen_2048/manifest.json", "vlen_2048/run_results.json"} | set(run_suite.AGGREGATES) <= removed
    assert os.path.isfile(os.path.join(res, "vlen_2048", "firtool_determinism.json"))  # other builds untouched
    assert not any(p.startswith(("vlen_128", "vlen_256", "vlen_512")) for p in removed)


@pytest.mark.parametrize("script,first_work", [("build_sim.sh", 'run_stage "$s"'), ("build_tests.sh", "gen_tests.py")])
def test_a4_rebuild_scripts_invalidate_before_building(script, first_work):
    lines = code_lines(os.path.join(SCRIPTS, script))
    inv = first(lines, "run_suite.py")
    assert "--invalidate-only" in lines[inv] and ("--build" in lines[inv] or "--clear-runs" in lines[inv])
    assert inv < first(lines, first_work)


# --- A5 -------------------------------------------------------------------------------
def test_a5_archive_is_immutable_validated_and_untouched_by_reruns(res, tmp_path):
    out = str(tmp_path / "out")
    rc, dest, msg = archive_run.archive(128, out, res=res)
    m = jload(res, "vlen_128", "manifest.json")
    assert rc == 0 and dest == os.path.join(out, m["timestamp_utc"][:10], m["run_id"], m["build_profile"]), msg
    sums = archive_run.read_sums(os.path.join(dest, "SHA256SUMS"))
    assert {"manifest.json", "core_subset.json", "run_results.json", "receipts/vcfg.json"} <= set(sums)
    assert all(archive_run.sha256(os.path.join(dest, p)) == h for p, h in sums.items())
    assert not os.stat(os.path.join(dest, "manifest.json")).st_mode & (stat.S_IWUSR | stat.S_IWGRP | stat.S_IWOTH)
    assert archive_run.vr.check_one(os.path.join(dest, "manifest.json"), archive_run.vr.load_registry(),
                                    json.load(open(archive_run.vr.SCHEMA_PATH)), None, None) == []
    assert archive_run.archive(128, out, res=res)[0] == 0                          # identical: left as it is
    run_suite.invalidate(128, runs=True, res=res)                                  # a rerun of 128 starts
    assert archive_run.read_sums(os.path.join(dest, "SHA256SUMS")) == sums        # archive untouched
    shutil.copytree(os.path.join(RES, "vlen_128"), os.path.join(res, "vlen_128"), dirs_exist_ok=True)
    with open(os.path.join(res, "vlen_128", "logs", "vcfg.log"), "a") as f:
        f.write("changed\n")
    rc, _, msg = archive_run.archive(128, out, res=res)                            # same run_id, other content
    assert rc == 1 and "immutable" in msg
    assert archive_run.read_sums(os.path.join(dest, "SHA256SUMS")) == sums


# --- A6 -------------------------------------------------------------------------------
def test_a6_cell_receipt_path_and_source_paths_are_checked(res):
    s = jload(res, "bl_qualification_summary.details.json")
    c = next(c for c in s["cells"] if (c["vlen"], c["cell"]) == (1024, "arith_fp"))
    c["receipt"]["path"] = "results/phase1/vlen_512/receipts/arith_fp.json"
    s["inputs"].append(dict(path="results/phase1/../../contracts/interface_registry.json", sha256="0"))
    jsave(s, res, "bl_qualification_summary.details.json")
    problems = check_results.check(res)
    assert any("summary cell vlen_1024/arith_fp: receipt path" in p for p in problems)
    assert any("is not inside results/phase1" in p for p in problems)
    assert check_results.res_path("/etc/passwd", res) is None
    assert check_results.res_path("results/phase1/vlen_128/manifest.json", res) == \
        os.path.join(res, "vlen_128", "manifest.json")


def test_a6_readiness_rows_answers_and_levels_are_checked(res):
    rm = jload(res, "readiness_matrix.details.json")
    rm["items"] = [i for i in rm["items"] if i["id"] != "CPU-14"]
    cpu02 = next(i for i in rm["items"] if i["id"] == "CPU-02")
    cpu02["answer"], cpu02["level"] = "YES", "RTL_SIM_READY"
    cpu02["per_width"]["2048"]["full_rvv"] = "PASS"
    jsave(rm, res, "readiness_matrix.details.json")
    problems = check_results.check(res)
    assert any("are not the Phase-1 rows" in p for p in problems)
    assert any("CPU-02 VLEN=2048: (full_rvv, core)" in p for p in problems)
    assert any("CPU-02: answer=YES but its per-width statuses give NO" in p for p in problems)
    assert any("CPU-02: level RTL_SIM_READY without a YES answer" in p for p in problems)


def test_a6_summary_per_test_statuses_are_checked(res):
    s = jload(res, "bl_qualification_summary.details.json")
    s["widths"]["512"]["tests"]["vload_lmul8"]["full_status"] = "PASS"
    jsave(s, res, "bl_qualification_summary.details.json")
    assert any("summary vlen_512 test vload_lmul8 (full, core) ('PASS', 'PASS')" in p for p in check_results.check(res))


def test_a6_classification_rulings_are_checked(res):
    for n, cls in (("manifest.json", "FUNCTIONAL_SUBSET"), ("core_subset.json", "PROJECT_EXTENSION")):
        doc = jload(res, "vlen_1024", n)
        doc["classification"] = cls
        jsave(doc, res, "vlen_1024", n)
    problems = check_results.check(res)
    assert any("vlen_1024/manifest.json: classification FUNCTIONAL_SUBSET (binding ruling: PROJECT_EXTENSION" in p
               for p in problems)
    assert any("vlen_1024/core_subset.json: classification PROJECT_EXTENSION (binding ruling: FUNCTIONAL_SUBSET" in p
               for p in problems)


def test_a6_receipt_never_better_than_its_run_record(res):
    d = os.path.join(res, "vlen_256")
    runs = jload(d, "run_results.json")
    runs["tests"]["arith_fp"].update(full_status="FAIL", core_status="FAIL")
    runs["tests"]["strip"]["attempts"] = []
    problems = check_results.run_binding_problems(d, "vlen_256", runs)
    assert any("arith_fp.json: PASS but its run record is FAIL" in p for p in problems)
    assert any("arith_fp.json: core PASS but its run record's core status is FAIL" in p for p in problems)
    assert any("strip.json: PASS but its run record is PASS with 0 launch(es)" in p for p in problems)


def test_a6_core_subset_must_reconcile_the_six_ext_gaps(res):
    doc = jload(res, "vlen_512", "core_subset.json")
    ex = doc["qualification"]["excluded_from_core"]
    ex["gaps"] = [g for g in ex["gaps"] if g["id"] != "BL-GAP-FP-SEW8"]
    ex["unclassified"] = [dict(test="vmem", id=99, desc="vlse8 e8 m1", status="FAIL")]
    ex["reconciled"] = False
    jsave(doc, res, "vlen_512", "core_subset.json")
    problems = check_results.check(res)
    assert any("vlen_512/core_subset.json: excluded gaps" in p and "SPE-113..116" in p for p in problems)
    assert any("vlen_512/core_subset.json: PASS with unreconciled excluded checks" in p for p in problems)


def test_a6_stale_determinism_report_is_checked(res):
    doc = jload(res, "vlen_2048", "build_receipt.json")
    doc["build"]["lowering"]["determinism"]["inputs"]["sfc_fir_sha256"] = "0" * 64
    jsave(doc, res, "vlen_2048", "build_receipt.json")
    assert any("vlen_2048/build_receipt.json: its firtool determinism report was computed on another build" in p
               for p in check_results.check(res))


@pytest.mark.parametrize("damage", ["tests_not_a_dict", "no_sys22", "not_json"])
def test_a6_malformed_documents_are_reported_not_raised(res, damage):
    qp = os.path.join(res, "vlen_1024", "qualification.details.json")
    q = jload(qp)
    if damage == "tests_not_a_dict":
        q["tests"] = 5
    elif damage == "no_sys22":
        del q["sys22"]
    jsave(q, qp)
    if damage == "not_json":
        with open(qp, "w") as f:
            f.write("{")
    problems = check_results.check(res)          # must not raise
    assert problems
    assert check_results.main(["--res", res]) == 1


def test_a6_gate_lines_repeat_the_receipts():
    lines = check_results.gate_lines(RES)
    s = jload(RES, "bl_qualification_summary.details.json")
    assert lines[0].startswith("G1 BL RVV 128 -> 2048: " + ("OPEN" if s["g1_gate"] == "OPEN" else "full RVV PASS"))
    for vl, line in zip(check_results.WIDTHS, lines[1:]):
        assert f"full RVV {s['widths'][str(vl)]['full_rvv']} ({check_results.CLASSIFICATION['full'][vl]})" in line
    assert lines[-1].startswith("TT-06, TT-07, BUILD-04 (CacheFlex RTL): NOT_RUN")


# --- A7 -------------------------------------------------------------------------------
def test_a7_partial_rerun_removes_receipt_derived_logs_and_keeps_run_logs(res):
    logs = os.path.join(res, "vlen_512", "logs")
    derived = {"assertions.log", "vmem.assertions.log", "build_verilate.log.gz", "dts.txt",
               "firtool_donttouch_remap_report.txt"}
    run_logs = {"vmem.log", "vmem.oracle.log", "traps.log"}
    assert derived | run_logs <= set(os.listdir(logs))
    removed = {os.path.relpath(os.path.join(check_results.ROOT, p), res)
               for p in run_suite.invalidate(512, runs=False, res=res)}           # a --tests rerun of 512
    assert {f"vlen_512/logs/{n}" for n in derived} <= removed
    left = set(os.listdir(logs))
    assert not left & derived and not any(n.endswith(".assertions.log") or n.startswith("build_") for n in left)
    assert run_logs <= left and os.path.isfile(os.path.join(res, "vlen_512", "run_results.json"))
    assert os.path.isdir(os.path.join(res, "vlen_512", "verdicts"))
    assert os.path.isfile(os.path.join(res, "vlen_256", "logs", "assertions.log"))   # narrower widths untouched


# --- A8 -------------------------------------------------------------------------------
@pytest.mark.parametrize("name", ["manifest.json", "core_subset.json"])
def test_a8_width_receipt_must_bind_and_list_every_test_receipt(res, name):
    doc = jload(res, "vlen_2048", name)
    doc["artifacts"] = [a for a in doc["artifacts"] if a["path"] != "receipts/arith_div.json"]
    del doc["qualification"]["tests"]["strip"]
    doc["qualification"]["tests"]["vmem"]["full_status"] = "PASS"
    jsave(doc, res, "vlen_2048", name)
    problems = check_results.check(res)
    assert any(f"vlen_2048/{name}: does not record source receipts ['receipts/arith_div.json']" in p
               for p in problems)
    assert any(f"vlen_2048/{name}: lists tests" in p for p in problems)
    assert any(f"vlen_2048/{name}: test vmem status 'PASS' is not its receipt's FAIL" in p for p in problems)
