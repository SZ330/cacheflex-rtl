"""One regression test per cited review finding (CHG-26, CHG-27, SPE-150), named after it.

  python3 -m pytest experiments/phase1_bl_qual/selftest -q

CHG-26.1  run_suite.py ignored the oracle exit code and reloaded an existing verdict.
CHG-26.2  partial reruns kept prior records; make_receipts.py took ELF/image hashes from
          the current manifest, so an old execution could be credited to a new image.
CHG-27.1  vlen_1024/core_subset.json claimed PASS while its build receipt, run record and
          FP oracle-backed test receipt (arith_fp) were absent.
CHG-27.2  report.md:14 / summary.json:12 said ext failures do not block G1 although full
          RVV FAILs at every width (SPEC.md section 7, G1).
SPE-150.1 aggregates must list every required cell with an explicit status and the
          path + SHA-256 of every source receipt.
SPE-150.2 a per-width rerun must invalidate the width's receipts, wider widths and the
          parent aggregates before it starts.
"""
import json
import os
import shutil
import sys

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPTS = os.path.join(os.path.dirname(HERE), "scripts")
sys.path.insert(0, SCRIPTS)

import check_results  # noqa: E402
import run_suite  # noqa: E402

RES = os.path.join(check_results.ROOT, "results", "phase1")


@pytest.fixture(scope="module")
def tree(tmp_path_factory):
    dst = tmp_path_factory.mktemp("p1") / "phase1"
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


# --- CHG-26.1 -------------------------------------------------------------------------
def test_chg26_1_oracle_exit_0_without_verdict_is_fail(tmp_path):
    out = str(tmp_path / "v.json")
    json.dump(dict(status="PASS", core_status="PASS", full_status="PASS"), open(out, "w"))   # stale PASS
    verdict, orc = run_suite.run_oracle([sys.executable, "-c", "pass"], out, [dict(dump="d", dump_sha256="1" * 64)],
                                        str(tmp_path / "oracle.log"))
    assert orc["oracle_exit_code"] == 0 and orc["oracle_error"]
    assert verdict["status"] == verdict["core_status"] == verdict["full_status"] == "FAIL"


def test_chg26_1_receipt_without_clean_oracle_run_is_reported(res):
    d = os.path.join(res, "vlen_1024")
    runs = jload(d, "run_results.json")
    assert jload(d, "receipts", "arith_fp.json")["status"] == "PASS"
    runs["tests"]["arith_fp"].update(oracle_exit_code=1, oracle_error="cases JSON missing")
    jsave(runs, d, "run_results.json")
    assert any("arith_fp.json: PASS without a clean oracle run" in p
               for p in check_results.run_binding_problems(d, "vlen_1024", runs))


# --- CHG-26.2 -------------------------------------------------------------------------
def test_chg26_2_partial_rerun_flags_kept_records_stale():
    man = dict(tests=dict(a=dict(image_sha256="new"), b=dict(image_sha256="img_b")))
    prev = dict(a=dict(status="PASS", image_sha256="old", simulator_sha256="sim"),
                b=dict(status="PASS", image_sha256="img_b", simulator_sha256="sim"))
    merged = run_suite.merge_run_records(prev, dict(b=dict(status="FAIL", image_sha256="img_b")), man, "sim")
    assert merged["a"]["stale"] == ["test image rebuilt after this record was run"]
    assert merged["b"] == dict(status="FAIL", image_sha256="img_b")            # rerun record replaces the old
    assert "stale" not in prev["a"]                                              # input not mutated
    merged = run_suite.merge_run_records(prev, {}, man, "other-sim")
    assert "simulator rebuilt after this record was run" in merged["b"]["stale"]


def test_chg26_2_receipt_hashes_come_from_the_run_record(res):
    d = os.path.join(res, "vlen_1024")
    runs = jload(d, "run_results.json")
    assert check_results.run_binding_problems(d, "vlen_1024", runs) == []
    rec = jload(d, "receipts", "arith_fp.json")
    r = runs["tests"]["arith_fp"]
    assert (rec["workload"]["binary_sha256"], rec["workload"]["loaded_image_sha256"]) == \
        (r["elf_sha256"], r["image_sha256"])
    r["image_sha256"] = "0" * 64                 # the run record names another image than the receipt
    r["stale"] = ["test image rebuilt after this record was run"]
    problems = check_results.run_binding_problems(d, "vlen_1024", runs)
    assert any("arith_fp.json: ELF/image SHA-256 differ from the run record" in p for p in problems)
    assert any("arith_fp launch 0 loaded another image/ELF" in p for p in problems)
    assert any("arith_fp run record is stale" in p for p in problems)


# --- CHG-27.1 -------------------------------------------------------------------------
def test_chg27_1_core_subset_pass_with_absent_build_run_and_fp_receipts_is_reported(res):
    d = os.path.join(res, "vlen_1024")
    assert jload(d, "core_subset.json")["status"] == "PASS"
    for n in ("build_receipt.json", "run_results.json", os.path.join("receipts", "arith_fp.json")):
        os.remove(os.path.join(d, n))
    problems = check_results.check(res)
    for n in ("build_receipt.json", "run_results.json", "receipts/arith_fp.json"):
        assert any(f"vlen_1024/core_subset.json: artifact {n} is missing (PASS receipt)" in p for p in problems), n
    assert any("vlen_1024: incomplete receipt set" in p for p in problems)


def test_chg27_1_rerun_never_leaves_a_pass_receipt_without_its_artifacts(res):
    run_suite.invalidate(1024, runs=True, res=res)
    d = os.path.join(res, "vlen_1024")
    assert not any(os.path.exists(os.path.join(d, n)) for n in
                   ("core_subset.json", "manifest.json", "build_receipt.json", "receipts", "run_results.json"))
    assert check_results.check(res, allow_partial=True)[0].startswith("aggregates missing")


# --- CHG-27.2 -------------------------------------------------------------------------
def test_chg27_2_committed_aggregates_keep_g1_open():
    s, rm = jload(RES, "bl_qualification_summary.details.json"), jload(RES, "readiness_matrix.details.json")
    report = open(os.path.join(RES, "bl_qualification_report.md")).read()
    assert all(s["widths"][str(v)]["full_rvv"] == "FAIL" for v in check_results.WIDTHS)
    assert s["g1_gate"] == rm["g1_gate"] == "OPEN"
    assert "**G1 full-RVV qualification gate is OPEN**" in report
    assert next(i for i in rm["items"] if i["id"] == "CPU-02")["answer"] == "NO"
    for n in check_results.AGGREGATES:
        assert not check_results.NOT_BLOCKING.search(open(os.path.join(RES, n)).read()), n


WORDING = "These gaps keep the full-RVV verdict FAIL but do not block Phase-1 G1"


@pytest.mark.parametrize("name", ["bl_qualification_report.md", "bl_qualification_summary.details.json",
                                  "readiness_matrix.details.json", "bl_qualification_summary.json"])
def test_chg27_2_not_blocking_wording_is_reported(res, name):
    if name.endswith(".json"):                   # in a field, as summary.json:12 `phase1_g1` had it
        doc = jload(res, name)
        doc["phase1_g1"] = WORDING
        jsave(doc, res, name)
    else:                                        # in the verdict section, as report.md:14 had it
        with open(os.path.join(res, name), "a") as f:
            f.write(f"\n{WORDING}.\n")
    assert any(f"{name}: G1 is OPEN but the text says" in p for p in check_results.check(res))


def test_chg27_2_wording_is_reported_even_when_the_aggregate_does_not_parse(res):
    with open(os.path.join(res, "bl_qualification_summary.json"), "a") as f:
        f.write(WORDING)
    problems = check_results.check(res)
    assert any("bl_qualification_summary.json: G1 is OPEN but the text says" in p for p in problems)
    assert any("bl_qualification_summary.json: unreadable" in p for p in problems)


# --- SPE-150.1 ------------------------------------------------------------------------
def test_spe150_1_every_cell_and_source_receipt_is_recorded():
    s = jload(RES, "bl_qualification_summary.details.json")
    assert sorted((c["vlen"], c["cell"]) for c in s["cells"]) == \
        sorted((v, c) for v in check_results.WIDTHS for c in check_results.CELLS)
    assert all(c["status"] in check_results.STATUSES and c["receipt"]["sha256"] for c in s["cells"])
    paths = {x["path"] for x in s["inputs"]}
    assert {c["receipt"]["path"] for c in s["cells"]} <= paths
    assert {f"results/phase1/vlen_{v}/qualification.details.json" for v in check_results.WIDTHS} <= paths
    assert jload(RES, "readiness_matrix.details.json")["inputs"] == s["inputs"]
    # the cforacle-aggregate/1 summary binds the same cell receipts (paths relative to results/phase1)
    agg = jload(RES, "bl_qualification_summary.json")
    assert {os.path.join("results", "phase1", x["path"]) for x in agg["source_receipts"]} == \
        {c["receipt"]["path"] for c in s["cells"]}


def test_spe150_1_changed_source_receipt_is_reported(res):
    p = os.path.join(res, "vlen_2048", "receipts", "vstart.json")
    with open(p, "a") as f:
        f.write(" ")
    problems = check_results.check(res)
    assert any("vlen_2048/receipts/vstart.json SHA-256 differs (stale bl_qualification_summary.details.json)" in p
               for p in problems)
    for name in ("bl_qualification_summary.json", "readiness_matrix.json", "vlen_2048/qualification.json"):
        assert any(p.startswith(f"{name}: ") and "source receipt SHA-256 differs" in p and "receipts/vstart.json" in p
                   for p in problems), name
    assert any("summary cell vlen_2048/vstart: receipt SHA-256 differs" in p for p in problems)


# --- SPE-150.2 ------------------------------------------------------------------------
def test_spe150_2_qualify_width_invalidates_before_building_or_running():
    lines = open(os.path.join(SCRIPTS, "qualify_width.sh")).read().splitlines()
    idx = lambda s: next(i for i, x in enumerate(lines) if s in x and not x.lstrip().startswith("#"))  # noqa: E731
    assert idx("--invalidate-only --clear-runs") < idx("build_tests.sh") < idx('--jobs "$OCELOT_JOBS"') \
        < idx("make_receipts.py")


def test_spe150_2_invalidation_removes_parent_aggregates_and_wider_widths(res):
    removed = {os.path.relpath(os.path.join(check_results.ROOT, p), res)
               for p in run_suite.invalidate(1024, runs=True, res=res)}
    assert set(run_suite.AGGREGATES) <= removed
    assert {"vlen_2048/manifest.json", "vlen_2048/run_results.json"} <= removed
    assert not any(p.startswith(("vlen_128", "vlen_256", "vlen_512")) for p in removed)
