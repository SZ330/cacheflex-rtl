"""Conformance of results/phase1 with the landed RESULT_SCHEMA validator (VERIFICATION_SPEC.md section 6,
SPE-150; tests/oracle/cforacle/receipts.py).

  python3 -m pytest experiments/phase1_bl_qual/selftest -q

1. Every receipt is accepted by cforacle.validate_receipt_file, and every aggregate JSON (the documents the
   landed rules call aggregates: an ``aggregate_schema`` or ``source_receipts`` key) is a
   ``cforacle-aggregate/1`` document that validate_aggregate accepts with every required cell of its scope:
   vlen_N/qualification.json (14 cells), bl_qualification_summary.json and readiness_matrix.json (70). The
   *.details.json companions are neither receipts nor aggregates to cforacle.
2. A dropped, misreported or receipt-less cell, and an edited aggregate, are rejected by the landed
   validator and by check_results.py; a details document whose aggregate changed is stale.
3. A width without receipts is accounted for cell by cell (NOT_RUN, receipt null) in the republished
   aggregates, which the landed validator accepts with the full 70-cell scope.
4. run_suite.invalidate leaves nothing that cforacle.invalidate_for_rerun (the landed reference rule for
   in-place reruns) would still remove, for every width and rerun kind, and no *.details.json companion
   whose parent aggregate is gone -- also after the landed rule removed the parents but not their companions
   -- while immutable out/<date>/<run_id>/ archives stay untouched.
5. make_receipts.py --rebind-only converts a width published in the pre-cforacle layout (one detailed
   qualification.json carrying source_receipts) without touching a receipt.
"""
import glob
import json
import os
import shutil
import sys

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "scripts"))

import check_results  # noqa: E402
import make_receipts  # noqa: E402
import make_report  # noqa: E402
import p1agg  # noqa: E402
import run_suite  # noqa: E402
from p1agg import CR  # noqa: E402

RES = os.path.join(check_results.ROOT, "results", "phase1")


@pytest.fixture(scope="module")
def tree(tmp_path_factory):
    dst = tmp_path_factory.mktemp("p1cf") / "phase1"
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


def classified(res):
    """{relative path: 'receipt' | 'aggregate' | None} for every JSON under res, by the landed rules."""
    out = {}
    for p in glob.glob(os.path.join(res, "**", "*.json"), recursive=True):
        obj = CR.load_json_strict(p)
        out[os.path.relpath(p, res)] = ("aggregate" if CR.is_aggregate_json(obj) else
                                        "receipt" if CR.is_receipt_json(obj) else None)
    return out


AGGREGATE_SCOPES = dict({f"vlen_{vl}/qualification.json": p1agg.width_cells(vl) for vl in run_suite.WIDTHS},
                        **{p1agg.SUMMARY: p1agg.all_cells(), p1agg.MATRIX: p1agg.all_cells()})


# --- 1 --------------------------------------------------------------------------------
def test_every_receipt_and_aggregate_is_accepted_by_the_landed_validator():
    kinds = classified(RES)
    receipts = sorted(p for p, k in kinds.items() if k == "receipt")
    aggregates = sorted(p for p, k in kinds.items() if k == "aggregate")
    assert len(receipts) == len(run_suite.WIDTHS) * len(p1agg.CELLS)
    assert sorted(aggregates) == sorted(AGGREGATE_SCOPES)
    for p in receipts:
        assert CR.validate_receipt_file(os.path.join(RES, p)) == [], p
    for p in aggregates:
        assert CR.validate_aggregate_file(os.path.join(RES, p), required_scope=p1agg.scope(AGGREGATE_SCOPES[p])) == [], p
    details = [f"vlen_{vl}/{p1agg.WIDTH_DETAILS}" for vl in run_suite.WIDTHS] + [p1agg.SUMMARY_DETAILS,
                                                                                 p1agg.MATRIX_DETAILS]
    assert all(kinds[d] is None for d in details)


def test_aggregate_entries_carry_each_receipts_identity_status_and_scope_note():
    agg = jload(RES, p1agg.SUMMARY)
    assert agg["aggregate_schema"] == CR.AGGREGATE_SCHEMA and agg["kind"] == "qualification_summary"
    by_cell = {(e["vlen_bits"], e["cell_id"]): e for e in agg["entries"]}
    for vl, c in p1agg.all_cells():
        e = by_cell[(vl, p1agg.identity(vl, c)["cell_id"])]
        rec = jload(RES, f"vlen_{vl}", p1agg.CELL_FILES[c])
        assert (e["test_id"], e["environment"], e["variant"], e["status"]) == \
            (rec["test_id"], rec["environment"], rec["variant"], rec["status"])
        assert e["receipt"]["path"] == f"vlen_{vl}/{p1agg.CELL_FILES[c]}"
    # a test receipt that is FAIL in full RVV but PASS in its core checks says so in its entry
    traps = by_cell[(512, p1agg.identity(512, "traps")["cell_id"])]
    q = jload(RES, "vlen_512", "receipts", "traps.json")["qualification"]
    assert traps["status"] == q["full_rvv_status"] == "FAIL" and q["core_status"] == "PASS"
    assert traps["note"].startswith("full RVV FAIL; core PASS")
    assert {e["classification"] for vl in (128, 256) for e in
            (jload(RES, f"vlen_{vl}", n) for n in ("manifest.json", "core_subset.json"))} == {"DIAGNOSTIC_BRINGUP"}


# --- 2 --------------------------------------------------------------------------------
@pytest.mark.parametrize("doc", ["vlen_512/qualification.json", p1agg.SUMMARY, p1agg.MATRIX])
@pytest.mark.parametrize("edit,landed", [
    ("drop_entry", "has no entry (silently omitted)"),
    ("flip_status", "disagrees with receipt status"),
    ("null_receipt", "without a source receipt"),
    ("edit_note", None),                          # valid cforacle-aggregate/1, but not what the receipts give
])
def test_edited_aggregate_is_rejected(res, doc, edit, landed):
    agg = jload(res, doc)
    i = next(i for i, e in enumerate(agg["entries"]) if e["status"] == "FAIL")
    if edit == "drop_entry":
        dropped = agg["entries"].pop(i)
        agg["source_receipts"] = [s for s in agg["source_receipts"] if s != dropped["receipt"]]
        agg["totals"]["FAIL"] -= 1
    elif edit == "flip_status":
        agg["entries"][i]["status"] = "PASS"
        agg["totals"]["FAIL"], agg["totals"]["PASS"] = agg["totals"]["FAIL"] - 1, agg["totals"]["PASS"] + 1
    elif edit == "null_receipt":
        ref = agg["entries"][i]["receipt"]
        agg["entries"][i]["receipt"] = None
        agg["source_receipts"] = [s for s in agg["source_receipts"] if s != ref]
    else:
        agg["entries"][i]["note"] = "core PASS"
    jsave(agg, res, doc)
    errs = CR.validate_aggregate_file(os.path.join(res, doc), required_scope=p1agg.scope(AGGREGATE_SCOPES[doc]))
    assert (any(landed in e for e in errs) if landed else errs == []), errs
    problems = check_results.check(res)
    assert any(p.startswith(f"{doc}") and ("stale or edited aggregate" in p or landed and landed in p)
               for p in problems), problems
    details = (p1agg.SUMMARY_DETAILS if doc == p1agg.SUMMARY else p1agg.MATRIX_DETAILS if doc == p1agg.MATRIX
               else f"vlen_512/{p1agg.WIDTH_DETAILS}")
    assert any(p.startswith(f"{details}: aggregate binding") for p in problems), problems
    assert check_results.main(["--res", res]) == 1


def test_missing_aggregate_leaves_its_width_incomplete(res):
    os.remove(os.path.join(res, "vlen_1024", "qualification.json"))
    problems = check_results.check(res)
    assert any("vlen_1024: incomplete receipt set, missing ['qualification.json']" in p for p in problems)
    assert any(p.startswith(f"vlen_1024/{p1agg.WIDTH_DETAILS}: aggregate binding") for p in problems)


# --- 3 --------------------------------------------------------------------------------
def test_width_without_receipts_is_listed_not_run_cell_by_cell(res):
    run_suite.invalidate(1024, runs=True, res=res)
    assert make_report.generate(res, allow_partial=True) == 0
    for name in (p1agg.SUMMARY, p1agg.MATRIX):
        assert CR.validate_aggregate_file(os.path.join(res, name), required_scope=p1agg.scope(p1agg.all_cells())) == []
        agg = jload(res, name)
        gone = [e for e in agg["entries"] if e["vlen_bits"] >= 1024]
        assert len(gone) == 2 * len(p1agg.CELLS)
        assert all(e["status"] == "NOT_RUN" and e["receipt"] is None for e in gone)
        assert agg["totals"]["NOT_RUN"] == len(gone)
        assert all(e["receipt"] for e in agg["entries"] if e["vlen_bits"] < 1024)
    assert check_results.check(res, allow_partial=True) == []


# --- 4 --------------------------------------------------------------------------------
@pytest.mark.parametrize("vlen", run_suite.WIDTHS)
@pytest.mark.parametrize("kw", [dict(), dict(runs=True), dict(build=True), dict(wider=False)])
def test_invalidation_covers_the_landed_rerun_rule(res, vlen, kw):
    run_suite.invalidate(vlen, res=res, **kw)
    # what the landed rule would still remove before an in-place rerun of vlen_N: nothing
    assert CR.invalidate_for_rerun(res, os.path.join(res, f"vlen_{vlen}")) == []
    left = classified(res)
    assert not any(k == "aggregate" for p, k in left.items() if os.sep not in p)            # parent aggregates gone
    assert not any(os.path.exists(os.path.join(res, n)) for n in run_suite.AGGREGATES)
    assert run_suite.orphan_details(res) == []


def all_details(res):
    return sorted(os.path.relpath(p, res) for p in glob.glob(os.path.join(res, "**", "*" + run_suite.DETAILS_SUFFIX),
                                                             recursive=True))


@pytest.mark.parametrize("vlen", run_suite.WIDTHS)
def test_details_orphaned_by_the_landed_rule_are_removed_but_archives_kept(res, vlen):
    # an immutable archive holding a details document without its aggregate (never swept)
    arch = os.path.join(res, "out", "2026-12-19", f"p1-vlen{vlen}")
    os.makedirs(arch)
    shutil.copy(os.path.join(res, f"vlen_{vlen}", p1agg.WIDTH_DETAILS), arch)
    kept = {p: run_suite.sha256(p) for p in glob.glob(os.path.join(arch, "*"))}
    # the landed rule removes the parent and width aggregates but leaves their *.details.json companions
    gone = {os.path.relpath(p, os.path.realpath(res)) for p in
            CR.invalidate_for_rerun(res, os.path.join(res, f"vlen_{vlen}"))}
    assert {p1agg.SUMMARY, p1agg.MATRIX, f"vlen_{vlen}/qualification.json"} <= gone
    orphans = {os.path.relpath(p, res) for p in run_suite.orphan_details(res)}
    assert {p1agg.SUMMARY_DETAILS, p1agg.MATRIX_DETAILS, f"vlen_{vlen}/{p1agg.WIDTH_DETAILS}"} <= orphans
    assert not any(p.startswith("out" + os.sep) for p in orphans)
    removed = {os.path.relpath(os.path.join(run_suite.ROOT, p), res) for p in run_suite.invalidate(vlen, res=res)}
    assert orphans <= removed and run_suite.orphan_details(res) == []
    # what survives: the narrower widths' companions (with their aggregates) and the archive's copy
    assert all_details(res) == sorted([f"vlen_{v}/{p1agg.WIDTH_DETAILS}" for v in run_suite.WIDTHS if v < vlen] +
                                      [os.path.relpath(os.path.join(arch, p1agg.WIDTH_DETAILS), res)])
    assert {p: run_suite.sha256(p) for p in kept} == kept


# --- 5 --------------------------------------------------------------------------------
def test_rebind_converts_the_pre_cforacle_layout_without_touching_receipts(res):
    d = os.path.join(res, "vlen_256")
    details = jload(d, p1agg.WIDTH_DETAILS)
    legacy = {k: v for k, v in details.items() if k not in ("aggregate", "inputs")}
    legacy.update(source_receipts=details["inputs"], sources_bound_utc="2026-12-20T02:08:42Z")
    os.remove(os.path.join(d, p1agg.WIDTH_DETAILS))
    jsave(legacy, d, "qualification.json")                              # the single detailed document
    before = {p: run_suite.sha256(p) for p in glob.glob(os.path.join(d, "**", "*"), recursive=True)
              if os.path.isfile(p) and os.path.basename(p) not in ("qualification.json",)}
    assert make_receipts.main(["--vlen", "256", "--res", res, "--rebind-only"]) == 0
    assert {p: run_suite.sha256(p) for p in before} == before            # no receipt or raw file rewritten
    now = jload(d, p1agg.WIDTH_DETAILS)
    assert {k: v for k, v in now.items() if k not in ("aggregate", "inputs")} == \
        {k: v for k, v in details.items() if k not in ("aggregate", "inputs")}
    assert now["inputs"] == details["inputs"]
    assert jload(d, "qualification.json")["aggregate_schema"] == CR.AGGREGATE_SCHEMA
    assert check_results.check(res) == []
    # a second rebind of a converted width is idempotent apart from generated_utc
    assert make_receipts.main(["--vlen", "256", "--res", res, "--rebind-only"]) == 0
    assert check_results.check(res) == []
