#!/usr/bin/env python3
"""Phase-1 aggregates in the landed RESULT_SCHEMA aggregate format (VERIFICATION_SPEC.md section 6,
SPE-150; tests/oracle/cforacle/receipts.py, format ``cforacle-aggregate/1``).

Every aggregate JSON published under results/phase1 is a strict ``cforacle-aggregate/1`` document built
and checked by the landed validator (cforacle.receipts.build_aggregate / validate_aggregate):

  vlen_N/qualification.json        kind qualification_summary: the 14 cells of width N
  bl_qualification_summary.json    kind qualification_summary: the 70 cells of all five widths
  readiness_matrix.json            kind readiness_matrix: the 70 cells its CPU rows are derived from

Each required cell (CELLS at a width) is one scope item identified by the test_id, cell_id, environment,
vlen_bits and variant its receipt carries (identity(); fixed by the suite roster, so a cell without a
receipt is still listed, NOT_RUN with receipt null); its entry takes the receipt's status, path and
SHA-256 (relative to the aggregate's directory) and a note derived from that receipt alone.  The format
admits no other top-level key, so the narrative and per-test detail of each aggregate is published in a
companion ``<stem>.details.json`` that binds its aggregate by path and SHA-256 (key ``aggregate``) and
lists every file it was derived from (key ``inputs``).  A details document is neither a receipt nor an
aggregate to cforacle; run_suite.invalidate removes it before the aggregate it names.
"""
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from run_suite import ALL_TESTS, ROOT, WIDTHS, sha256, write_json  # noqa: E402,F401  (write_json re-exported)

sys.path.insert(0, os.path.join(ROOT, "tests", "oracle"))
from cforacle import receipts as CR  # noqa: E402

CELLS = ["build_only", "full_rvv", "core_subset"] + list(ALL_TESTS)
CELL_FILES = dict(build_only="build_receipt.json", full_rvv="manifest.json", core_subset="core_subset.json",
                  **{t: f"receipts/{t}.json" for t in ALL_TESTS})
WIDTH_AGGREGATE, WIDTH_DETAILS = "qualification.json", "qualification.details.json"
SUMMARY, SUMMARY_DETAILS = "bl_qualification_summary.json", "bl_qualification_summary.details.json"
MATRIX, MATRIX_DETAILS = "readiness_matrix.json", "readiness_matrix.details.json"

with open(os.path.join(ROOT, "contracts", "interface_registry.json")) as _f:
    PROFILE_ID = {p["vlen_bits"]: p["id"] for p in json.load(_f)["hardware_profiles"]["profiles"] if p["mode"] == "BL"}


def identity(vl, cell):
    """Scope identity of a required cell; equal to what its receipt carries (make_receipts.py)."""
    prof = PROFILE_ID[vl]
    if cell == "build_only":
        test_id, cell_id, env = "BUILD-03", f"{prof}/BL/build", "build_only"
    elif cell in ("full_rvv", "core_subset"):
        test_id, cell_id, env = ("TT-03" if vl == 128 else "TT-04"), f"{prof}/BL" + ("/core" if cell == "core_subset"
                                                                                       else ""), "rtl_sim"
    else:
        test_id, cell_id, env = f"P1-BL-{cell}", f"{prof}/BL/{cell}", "rtl_sim"
    return dict(test_id=test_id, cell_id=cell_id, environment=env, vlen_bits=vl, variant="BL")


def width_cells(vl):
    return [(vl, c) for c in CELLS]


def all_cells():
    return [(vl, c) for vl in WIDTHS for c in CELLS]


def receipt_note(vl, cell, rec):
    """What the receipt itself says about its scope (core vs full RVV), for the aggregate entry note."""
    if rec is None:
        return "no receipt (not run, or invalidated for a rerun)"
    st, cls = rec.get("status"), rec.get("classification")
    if cell == "build_only":
        return f"build_only {st}: elaboration -> Verilator simulator; no functional claim"
    if cell == "full_rvv":
        return f"full-RVV width receipt {st} ({cls}); the G1 full-RVV gate stays OPEN unless PASS at every width"
    if cell == "core_subset":
        return f"kernel-required core subset {st} ({cls}); does not close G1"
    q = rec.get("qualification") or {}
    if st == "NOT_RUN":
        return "NOT_RUN: no run record at this width"
    note = f"full RVV {st}; core {q.get('core_status')} ({q.get('core')} core checks); ext {q.get('ext')}"
    return note + (f"; diagnostic probes OK {q.get('diag')}" if q.get("diag") not in (None, "n/a") else "")


def _load(p):
    with open(p) as f:
        return json.load(f)


def build(base_dir, res, cells, kind, description, generated_utc, note=None):
    """cforacle-aggregate/1 document over `cells` [(vlen, cell)] published in base_dir, from the receipts
    present under res. Fails closed (ValueError) on any receipt the landed validator rejects or whose
    identity is not its cell's. note(vl, cell, receipt or None) -> extra note text or None."""
    paths, recs = [], {}
    for vl, c in cells:
        p = os.path.abspath(os.path.join(res, f"vlen_{vl}", CELL_FILES[c]))
        if os.path.isfile(p):
            paths.append(p)
            recs[(vl, c)] = _load(p)
    doc = CR.build_aggregate(paths, [identity(vl, c) for vl, c in cells], base_dir, kind=kind,
                             description=description, generated_utc=generated_utc)
    for (vl, c), e in zip(cells, doc["entries"]):
        rec = recs.get((vl, c))
        text = "; ".join(x for x in (receipt_note(vl, c, rec), note(vl, c, rec) if note else None) if x)
        e["note"] = text
    return doc


def width_aggregate(res, vl, generated_utc):
    d = os.path.join(res, f"vlen_{vl}")
    return build(d, res, width_cells(vl), "qualification_summary",
                 f"Phase-1 BL RVV qualification at VLEN={vl} ({PROFILE_ID[vl]}): the build_only, full-RVV width, "
                 f"core-subset and per-test receipt cells of this width (SYS-22 order 128 -> 2048); narrative and "
                 f"per-test detail in {WIDTH_DETAILS}", generated_utc)


def binding(agg_path, details_dir):
    """The details document's reference to its aggregate."""
    return dict(path=os.path.relpath(agg_path, details_dir).replace(os.sep, "/"), sha256=sha256(agg_path))


def scope(cells):
    return [identity(vl, c) for vl, c in cells]


def aggregate_problems(path, cells, name):
    """Landed-validator verdict on a published aggregate, with every required cell in its scope."""
    return [f"{name}: {e}" for e in CR.validate_aggregate_file(path, required_scope=scope(cells))]


def receipt_problems(path, name):
    """Landed-validator verdict on one receipt (artifacts hashed relative to its directory)."""
    return [f"{name}: cforacle: {e}" for e in CR.validate_receipt_file(path)]
