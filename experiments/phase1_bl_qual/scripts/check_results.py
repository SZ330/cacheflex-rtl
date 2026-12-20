#!/usr/bin/env python3
"""Fail-closed consistency check of the Phase-1 results tree (results/phase1).

  check_results.py [--res DIR] [--allow-partial]

Every claim under results/phase1 must be backed by artifacts present in the tree
(VERIFICATION_SPEC.md section 6: no PASS with missing artifacts or mismatched hashes;
owner rulings SPE-149/150 on aggregates):

1. a width directory holds either the complete receipt set (manifest.json,
   core_subset.json, build_receipt.json, qualification.json,
   qualification.details.json and receipts/<test>.json for every test, plus
   run_results.json) or no receipt at all (not run, or invalidated for a rerun: its
   cells are NOT_RUN); without --allow-partial all five widths must be complete;
2. every receipt passes contracts/validate_receipt.py (schema + registry, PASS
   artifacts hashed on disk relative to the receipt's directory) and the landed
   independent validator tests/oracle/cforacle/receipts.py, and every listed
   artifact of every receipt, PASS or FAIL, exists with the recorded SHA-256;
3. every aggregate JSON (vlen_N/qualification.json, bl_qualification_summary.json,
   readiness_matrix.json) is a cforacle-aggregate/1 document the landed validator
   accepts with every required cell of its scope (p1agg.py; validate_aggregate: one
   entry per cell with an explicit status, each referenced receipt present with its
   SHA-256), and is field for field what p1agg builds from the receipts present; each
   *.details.json binds the current SHA-256 of its aggregate;
   qualification.details.json agrees with the width and per-test receipts and records
   the path and SHA-256 of every receipt and run record it was derived from (inputs);
   every test receipt names the ELF/image its run record says ran, every launch loaded
   exactly those on the build receipt's simulator, no record is stale, and a non-FAIL
   receipt comes from an oracle that exited 0 without error (run_binding_problems);
4. the aggregates (run_suite.AGGREGATES: summary and readiness matrix with their
   details, bl_qualification_report.md) exist; the summary details list every required
   cell (CELLS at every width) exactly once with an explicit status that matches its
   receipt (NOT_RUN only where there is none); the readiness matrix covers every width;
   both details documents record the path and SHA-256 of every source, each present and
   unchanged, and the report lists them all; the G1 full-RVV gate is OPEN, with no
   "does not block G1" wording, unless every width's full-RVV verdict is PASS;
5. the widths with receipts are an ascending prefix of 128 256 512 1024 2048, and each
   ran after, and against, the current receipt of the width before it (SYS-22);
6. binding rulings: classifications (128/256 DIAGNOSTIC_BRINGUP; 512..2048 full RVV
   and test/build receipts PROJECT_EXTENSION, core subset FUNCTIONAL_SUBSET); a test
   receipt is never better than its run record (PASS needs a run record that PASSed
   with at least one launch); a core-subset PASS reconciles every excluded check to
   the six SPE-113..116 ext gaps (EXT_GAPS); a firtool determinism report belongs to
   the build it is attached to; each width receipt (manifest.json, core_subset.json)
   binds every test receipt, the build receipt and the run record as hashed artifacts
   and lists every test with the status its receipt has (SPE-150); a width with a
   NOT_RUN test receipt is FAIL in both and names those tests (not_run_tests);
7. the readiness matrix holds every Phase-1 row (READINESS_ROWS), each answer/level
   follows from its per-width statuses, and a width is NOT_RUN there iff it has no
   receipts or the row's tests were not run there; CPU-03's per-width evidence (build
   status, vlenb read) is its receipt files' and its note claims no other width; the
   summary's per-test statuses match qualification.details.json;
8. every recorded path (cell receipt, source receipt) is the expected one inside the
   results tree; a malformed document is a reported problem, never a crash;
9. the summary and readiness matrix are, field for field, what make_report.aggregates
   builds from the receipts present (check_rebuilt: e.g. a per-width build_status that
   contradicts its build receipt); the report's cell table gives every required cell
   once with its receipt's status, core status, path and SHA-256, and the whole report
   is exactly what make_report.render produces from the checked summary, matrix and
   receipts (check_report: no edited status anywhere in the report);
10. a test receipt's own full_rvv_status, and its qualification.details.json status, equal its
   status;
11. while a width has no receipts, no aggregate carries the full-run narratives that
   cite observations at named widths (narrative_problems).

  check_results.py --gates   also prints the Phase-1 gate status derived from the receipts

exit 0: consistent; 1: problems (listed on stdout).
"""
import argparse
import json
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from run_suite import AGGREGATES, ALL_TESTS, ROOT, WIDTHS, sha256  # noqa: E402
import p1agg  # noqa: E402
from p1agg import CELL_FILES, CELLS, WIDTH_AGGREGATE, WIDTH_DETAILS  # noqa: E402

sys.path.insert(0, os.path.join(ROOT, "contracts"))
import validate_receipt as vr  # noqa: E402

RES_REL = os.path.join("results", "phase1")   # recorded paths are repo-relative: results/phase1/...
STATUSES = ("PASS", "FAIL", "BLOCKED", "NOT_RUN", "UNSUPPORTED")
WIDTH_DOCS = (WIDTH_AGGREGATE, WIDTH_DETAILS)
RECEIPT_FILES = list(CELL_FILES.values()) + list(WIDTH_DOCS)
# the per-width files the summary/readiness details are derived from (make_report.load_widths, cell_table)
SUMMARY_INPUTS = list(CELL_FILES.values()) + [WIDTH_DETAILS]
QUAL_SOURCES = ["build_receipt.json"] + [f"receipts/{t}.json" for t in ALL_TESTS] + \
               ["manifest.json", "core_subset.json", "run_results.json"]
NOT_BLOCKING = re.compile(r"(do(es)? not|don't|doesn't|never|not) block[^.]{0,60}\bG1\b|non-?blocking[^.]{0,60}\bG1\b",
                          re.I)
DIAG_WIDTHS = (128, 256)
# binding rulings: SYS-23 / contracts/cfcontracts/receipt.py (128/256), owner rulings on 512..2048
CLASSIFICATION = dict(full={vl: "DIAGNOSTIC_BRINGUP" if vl in DIAG_WIDTHS else "PROJECT_EXTENSION" for vl in WIDTHS},
                      core={vl: "DIAGNOSTIC_BRINGUP" if vl in DIAG_WIDTHS else "FUNCTIONAL_SUBSET" for vl in WIDTHS})
# the six ext-tier gaps of SPE-113..116 the core subset may exclude (make_receipts.BASELINE_GAPS)
EXT_GAPS = ("BL-GAP-NEG-STRIDE", "BL-GAP-LMUL8-VL256", "BL-GAP-MISALIGNED-VLE32", "BL-GAP-VDIV",
            "BL-GAP-SEW8-PERMUTE", "BL-GAP-FP-SEW8")
READINESS_ROWS = ("CPU-01", "CPU-02", "CPU-03", "CPU-04", "CPU-14")
MALFORMED = (KeyError, TypeError, AttributeError, ValueError, IndexError)


def load(p, problems):
    try:
        return json.load(open(p))
    except (OSError, ValueError) as e:
        problems.append(f"{p}: unreadable ({e})")
        return None


def receipt_problems(path, reg, schema):
    rel = os.path.relpath(path, ROOT)
    out = [f"{rel}: {e}" for e in vr.check_one(path, reg, schema, None, None)]
    out += p1agg.receipt_problems(path, rel)
    rec = json.load(open(path))
    base = os.path.dirname(path)
    for a in rec.get("artifacts") or []:
        p = os.path.join(base, a.get("path") or "")
        if not os.path.isfile(p):
            out.append(f"{rel}: artifact {a.get('path')} is missing ({rec.get('status')} receipt)")
        elif a.get("sha256") != sha256(p):
            out.append(f"{rel}: artifact {a.get('path')} SHA-256 differs from the receipt")
    return out


def res_path(path, res):
    """Recorded source paths read results/phase1/<...>; resolve them in the tree being checked.
    None for a path that is absolute or leaves results/phase1."""
    if not isinstance(path, str) or not path or os.path.isabs(path):
        return None
    rel = os.path.relpath(os.path.normpath(path), RES_REL)
    if rel in (os.curdir, os.pardir) or rel.startswith(os.pardir + os.sep):
        return None
    return os.path.normpath(os.path.join(res, rel))


def check_sources(name, sources, required, res, problems):
    """Every recorded source exists inside the results tree with its SHA-256; every required path
    is recorded."""
    seen = set()
    for s in sources or []:
        p = res_path(s.get("path"), res)
        if p is None:
            problems.append(f"{name}: source receipt path {s.get('path')!r} is not inside {RES_REL}")
            continue
        seen.add(p)
        if not os.path.isfile(p):
            problems.append(f"{name}: source receipt {s.get('path')} is missing")
        elif s.get("sha256") != sha256(p):
            problems.append(f"{name}: source receipt {s.get('path')} SHA-256 differs (stale {name})")
    for p in required:
        if os.path.normpath(p) not in seen:
            problems.append(f"{name}: does not record source receipt {os.path.join(RES_REL, os.path.relpath(p, res))}")


def run_binding_problems(d, name, runs):
    """Each test receipt names the ELF/image its run record says was run (not the current
    test manifest), every launch loaded exactly that image and ELF on the build receipt's
    simulator, the record is not stale (partial rerun), and a non-FAIL receipt comes from
    an oracle that exited 0 without error (CHG-26). A receipt is never better than its run
    record: PASS needs a record whose full-RVV status is PASS with at least one launch, a
    core PASS needs the record's core PASS, and NOT_RUN means no record. A NOT_RUN receipt
    without a record (a --tests run of other tests) is valid when it credits no execution:
    no ELF/image hash, launch or artifact (VERIFICATION_SPEC section 6 NOT_RUN cell)."""
    out = []
    bp = os.path.join(d, "build_receipt.json")
    sim = json.load(open(bp))["build"]["simulator_sha256"] if os.path.isfile(bp) else None
    for t in ALL_TESTS:
        p = os.path.join(d, "receipts", f"{t}.json")
        r = (runs.get("tests") or {}).get(t)
        if not os.path.isfile(p):
            continue
        rec = json.load(open(p))
        if not r:
            wl, ex = rec.get("workload") or {}, rec.get("execution") or {}
            credits = [k for k, v in (("workload.binary_sha256", wl.get("binary_sha256")),
                                      ("workload.loaded_image_sha256", wl.get("loaded_image_sha256")),
                                      ("execution.argv", ex.get("argv")), ("execution.exit_code", ex.get("exit_code")),
                                      ("artifacts", rec.get("artifacts"))) if v not in (None, [])]
            if rec.get("status") != "NOT_RUN":
                out.append(f"{name}/receipts/{t}.json: no run record in run_results.json "
                           f"({rec.get('status')} receipt; the width's run is incomplete)")
            elif credits:
                out.append(f"{name}/receipts/{t}.json: NOT_RUN without a run record but it credits an execution "
                           f"({', '.join(credits)})")
            continue
        wl = rec.get("workload") or {}
        if (wl.get("binary_sha256"), wl.get("loaded_image_sha256")) != (r.get("elf_sha256"), r.get("image_sha256")):
            out.append(f"{name}/receipts/{t}.json: ELF/image SHA-256 differ from the run record (not what ran)")
        for i, a in enumerate(r.get("attempts") or []):
            if (a.get("loaded_image_sha256"), a.get("elf_sha256")) != (r.get("image_sha256"), r.get("elf_sha256")):
                out.append(f"{name}: {t} launch {i} loaded another image/ELF than its run record names")
        if r.get("simulator_sha256") != sim:
            out.append(f"{name}: {t} ran on a simulator other than build_receipt.json's")
        if r.get("stale"):
            out.append(f"{name}: {t} run record is stale: {r['stale']}")
        if rec.get("status") != "FAIL" and (r.get("oracle_exit_code") != 0 or r.get("oracle_error")):
            out.append(f"{name}/receipts/{t}.json: {rec.get('status')} without a clean oracle run "
                       f"(exit {r.get('oracle_exit_code')}, {r.get('oracle_error')})")
        n = len(r.get("attempts") or [])
        if rec.get("status") == "PASS" and (r.get("full_status") != "PASS" or not n):
            out.append(f"{name}/receipts/{t}.json: PASS but its run record is {r.get('full_status')} "
                       f"with {n} launch(es)")
        if rec.get("status") == "NOT_RUN":
            out.append(f"{name}/receipts/{t}.json: NOT_RUN although run_results.json has a run record for it")
        if (rec.get("qualification") or {}).get("core_status") == "PASS" and r.get("core_status") != "PASS":
            out.append(f"{name}/receipts/{t}.json: core PASS but its run record's core status is "
                       f"{r.get('core_status')}")
    return out


def ruling_problems(d, vl, present):
    """Classifications, the core-subset ext-gap reconciliation and the build's determinism report
    against the binding rulings (module docstring item 6)."""
    out = []
    for n in present:
        if n in WIDTH_DOCS:
            continue
        want = CLASSIFICATION["core" if n == "core_subset.json" else "full"][vl]
        got = json.load(open(os.path.join(d, n))).get("classification")
        if got != want:
            out.append(f"vlen_{vl}/{n}: classification {got} (binding ruling: {want} at VLEN={vl})")
    if "core_subset.json" in present:
        cs = json.load(open(os.path.join(d, "core_subset.json")))
        ex = (cs.get("qualification") or {}).get("excluded_from_core") or {}
        ids = [g.get("id") for g in ex.get("gaps") or []]
        if sorted(ids) != sorted(EXT_GAPS):
            out.append(f"vlen_{vl}/core_subset.json: excluded gaps {ids} are not the SPE-113..116 ext tier "
                       f"{list(EXT_GAPS)}")
        unrec = [u for u in ex.get("unclassified") or [] if u.get("status") != "PASS"]
        if cs.get("status") == "PASS" and (ex.get("reconciled") is not True or unrec):
            out.append(f"vlen_{vl}/core_subset.json: PASS with unreconciled excluded checks {unrec[:4]}")
    # the width receipts aggregate the test receipts (SPE-150): each binds every source receipt as a hashed
    # artifact (receipt_problems checks the hashes) and lists every test with the status its receipt has
    sources = {"build_receipt.json", "run_results.json"} | {f"receipts/{t}.json" for t in ALL_TESTS}
    for n in ("manifest.json", "core_subset.json"):
        if n not in present:
            continue
        doc = json.load(open(os.path.join(d, n)))
        missing = sorted(sources - {a.get("path") for a in doc.get("artifacts") or []})
        if missing:
            out.append(f"vlen_{vl}/{n}: does not record source receipts {missing}")
        qt = (doc.get("qualification") or {}).get("tests") or {}
        if set(qt) != set(ALL_TESTS):
            out.append(f"vlen_{vl}/{n}: lists tests {sorted(qt)}, not every test of the suite")
        for t in sorted(set(qt) & set(ALL_TESTS)):
            p = os.path.join(d, "receipts", f"{t}.json")
            got = (qt[t] or {}).get("full_status")
            want = json.load(open(p)).get("status") if os.path.isfile(p) else "NOT_RUN"
            if got not in STATUSES or got != want:
                out.append(f"vlen_{vl}/{n}: test {t} status {got!r} is not its receipt's {want}")
        # owner ruling (SYS-08, SYS-22): a width with a NOT_RUN test is an incomplete qualification, FAIL (never
        # PASS or BLOCKED), and names exactly those tests
        nr = [t for t in ALL_TESTS if os.path.isfile(os.path.join(d, "receipts", f"{t}.json")) and
              json.load(open(os.path.join(d, "receipts", f"{t}.json"))).get("status") == "NOT_RUN"]
        named = (doc.get("qualification") or {}).get("not_run_tests") or []
        if (nr and doc.get("status") != "FAIL") or named != nr:
            out.append(f"vlen_{vl}/{n}: {doc.get('status')} naming NOT_RUN tests {named}, but its test receipts give "
                       f"{nr} NOT_RUN (a width with an unrun test is FAIL and names them)")
    if "build_receipt.json" in present:
        b = json.load(open(os.path.join(d, "build_receipt.json")))["build"]
        det = (b.get("lowering") or {}).get("determinism")
        if det and (det.get("inputs") or {}).get("sfc_fir_sha256") != b.get("sfc_lowfirrtl_sha256"):
            out.append(f"vlen_{vl}/build_receipt.json: its firtool determinism report was computed on another "
                       f"build's Low-FIRRTL input (stale after a rebuild)")
    return out


def strict_problems(path, cells, rebuild, name, problems):
    """A published cforacle-aggregate/1 document: the landed validator accepts it with every required cell in
    its scope, and it is, field for field, what rebuild(generated_utc as published) builds from the receipts
    present (p1agg). -> the document or None."""
    problems += p1agg.aggregate_problems(path, cells, name)
    doc = load(path, problems)
    if not isinstance(doc, dict):
        return None
    try:
        want = rebuild(doc.get("generated_utc"))
    except (OSError, ValueError) as e:
        problems.append(f"{name}: cannot be rebuilt from the receipts present ({e})")
        return doc
    diffs = json_diffs(doc, want)
    for path_, g, w in diffs[:8]:
        problems.append(f"{name} {path_.lstrip('.')}: {json.dumps(g)[:160]} but the receipts give "
                        f"{json.dumps(w)[:160]} (stale or edited aggregate)")
    if len(diffs) > 8:
        problems.append(f"{name}: {len(diffs) - 8} more fields differ from the receipts")
    return doc


def binding_problems(details, agg_path, name, problems):
    """A details document names the current SHA-256 of its aggregate (path relative to its own directory)."""
    want = p1agg.binding(agg_path, os.path.dirname(agg_path)) if os.path.isfile(agg_path) else None
    if details.get("aggregate") != want:
        problems.append(f"{name}: aggregate binding {details.get('aggregate')} is not "
                        f"{want or os.path.basename(agg_path) + ' (missing)'} (stale details)")


def check_width(res, vl, reg, schema, problems):
    """-> qualification.details.json of a complete width, None if the width holds no receipt."""
    d = os.path.join(res, f"vlen_{vl}")
    present = [n for n in RECEIPT_FILES if os.path.isfile(os.path.join(d, n))]
    if not present:
        return None
    missing = sorted(set(RECEIPT_FILES + ["run_results.json"]) -
                     {n for n in RECEIPT_FILES + ["run_results.json"] if os.path.isfile(os.path.join(d, n))})
    if missing:
        problems.append(f"vlen_{vl}: incomplete receipt set, missing {missing} (present: {sorted(present)})")
    for n in present:
        if n not in WIDTH_DOCS:
            problems += receipt_problems(os.path.join(d, n), reg, schema)
    problems += ruling_problems(d, vl, present)
    qa = os.path.join(d, WIDTH_AGGREGATE)
    if WIDTH_AGGREGATE in present:
        strict_problems(qa, p1agg.width_cells(vl), lambda gen: p1agg.width_aggregate(res, vl, gen),
                        f"vlen_{vl}/{WIDTH_AGGREGATE}", problems)
    q = load(os.path.join(d, WIDTH_DETAILS), problems) if WIDTH_DETAILS in present else None
    if q is None:
        return None
    binding_problems(q, qa, f"vlen_{vl}/{WIDTH_DETAILS}", problems)
    if q.get("receipt_validation_errors"):
        problems.append(f"vlen_{vl}: {WIDTH_DETAILS} records receipt validation errors")
    if q.get("classification") != dict(full_rvv=CLASSIFICATION["full"][vl], core_subset=CLASSIFICATION["core"][vl]):
        problems.append(f"vlen_{vl}: {WIDTH_DETAILS} classification {q.get('classification')} differs from "
                        f"the binding rulings")
    for n, key in (("manifest.json", "full_rvv"), ("core_subset.json", "core_subset"), ("build_receipt.json",
                                                                                        "build_status")):
        if n in present and json.load(open(os.path.join(d, n))).get("status") != q.get(key):
            problems.append(f"vlen_{vl}: {n} status differs from {WIDTH_DETAILS} {key}={q.get(key)}")
    for t in ALL_TESTS:
        p = os.path.join(d, "receipts", f"{t}.json")
        if not os.path.isfile(p):
            continue
        rec, qt = json.load(open(p)), q["tests"][t]
        core = (rec.get("qualification") or {}).get("core_status", qt.get("core_status"))
        if (rec.get("status"), core) != (qt.get("full_status"), qt.get("core_status")):
            problems.append(f"vlen_{vl}: receipts/{t}.json status/core {(rec.get('status'), core)} differs from "
                            f"{WIDTH_DETAILS} {(qt.get('full_status'), qt.get('core_status'))}")
        # a receipt's own full-RVV verdict and the width record's copy of it are its status (no FAIL receipt
        # counted as a passing cell)
        full = (rec.get("qualification") or {}).get("full_rvv_status", rec.get("status"))
        if full != rec.get("status") or qt.get("status", qt.get("full_status")) != qt.get("full_status"):
            problems.append(f"vlen_{vl}: receipts/{t}.json status {rec.get('status')} but full_rvv_status {full}, "
                            f"{WIDTH_DETAILS} status {qt.get('status')} / full_status {qt.get('full_status')}")
    rp = os.path.join(d, "run_results.json")
    if os.path.isfile(rp):
        problems += run_binding_problems(d, f"vlen_{vl}", json.load(open(rp)))
    check_sources(f"vlen_{vl}/{WIDTH_DETAILS}", q.get("inputs"), [os.path.join(d, n) for n in QUAL_SOURCES], res,
                  problems)
    return q


def check_cells(res, S, problems):
    cells = S.get("cells") or []
    keys = [(c.get("vlen"), c.get("cell")) for c in cells]
    want = [(vl, c) for vl in WIDTHS for c in CELLS]
    for k in sorted(set(want) - set(keys)):
        problems.append(f"summary omits required cell vlen_{k[0]}/{k[1]}")
    for k in sorted(set(keys) - set(want), key=str):
        problems.append(f"summary lists unknown cell {k}")
    if len(keys) != len(set(keys)):
        problems.append("summary lists a cell more than once")
    for c in cells:
        if (c.get("vlen"), c.get("cell")) not in want:
            continue
        name = f"summary cell vlen_{c['vlen']}/{c['cell']}"
        if c.get("status") not in STATUSES:
            problems.append(f"{name}: status {c.get('status')!r} not one of {STATUSES}")
        p = os.path.join(res, f"vlen_{c['vlen']}", CELL_FILES[c["cell"]])
        rec = (c.get("receipt") or {})
        own = os.path.join(RES_REL, f"vlen_{c['vlen']}", CELL_FILES[c["cell"]])
        if rec.get("path") != own:
            problems.append(f"{name}: receipt path {rec.get('path')!r} is not its cell's receipt {own}")
        if os.path.isfile(p):
            if json.load(open(p)).get("status") != c.get("status"):
                problems.append(f"{name}: status {c.get('status')} differs from its receipt (stale summary)")
            if rec.get("sha256") != sha256(p):
                problems.append(f"{name}: receipt SHA-256 differs (stale summary)")
        elif c.get("status") != "NOT_RUN" or rec.get("sha256"):
            problems.append(f"{name}: claims {c.get('status')} but its receipt {CELL_FILES[c['cell']]} is missing")


REPORT_CELL = re.compile(r"^\| (\d+) \| `([a-z0-9_]+)` \| ([A-Z_]*) \| ([A-Z_/]*) \| `([^`]*)` \| `([^`]*)` \|$", re.M)


def json_diffs(got, want, path=""):
    """[(path, got, want)] where two JSON documents differ (lists of equal length element-wise)."""
    if isinstance(got, dict) and isinstance(want, dict):
        out = []
        for k in sorted(set(got) | set(want), key=str):
            out += (json_diffs(got[k], want[k], f"{path}.{k}") if k in got and k in want else
                    [(f"{path}.{k}", got.get(k, "<absent>"), want.get(k, "<absent>"))])
        return out
    if isinstance(got, list) and isinstance(want, list) and len(got) == len(want):
        return [d for i, (g, w) in enumerate(zip(got, want)) for d in json_diffs(g, w, f"{path}[{i}]")]
    return [] if got == want else [(path, got, want)]


def check_rebuilt(res, S, RM, problems):
    """The summary and readiness matrix (cforacle-aggregate/1 documents and their details) must be exactly
    what make_report.py builds from the receipts present (every field: per-width build status,
    classifications, verdicts, per-test statuses, cells, gates, sources; only generated_utc is taken as
    published; the details' aggregate binding is checked against the published aggregate). -> per-width
    documents."""
    import make_report     # imports this module: loaded here, not at the top
    for name, cells_doc in ((p1agg.SUMMARY, 0), (p1agg.MATRIX, 1)):
        strict_problems(os.path.join(res, name), p1agg.all_cells(),
                        lambda gen, i=cells_doc: make_report.strict_aggregates(res, gen)[i], name, problems)
    for name, agg, doc in ((p1agg.SUMMARY_DETAILS, p1agg.SUMMARY, S), (p1agg.MATRIX_DETAILS, p1agg.MATRIX, RM)):
        binding_problems(doc, os.path.join(res, agg), name, problems)
    want_S, want_RM, W = make_report.aggregates(res, S.get("generated_utc"))
    for name, got, want in ((p1agg.SUMMARY_DETAILS, S, want_S), (p1agg.MATRIX_DETAILS, RM, want_RM)):
        got = {k: v for k, v in got.items() if k != "aggregate"}
        diffs = json_diffs(got, json.loads(json.dumps(want)))
        for path, g, w in diffs[:8]:
            problems.append(f"{name} {path.lstrip('.')}: {json.dumps(g)[:160]} but the receipts give "
                            f"{json.dumps(w)[:160]} (stale or edited aggregate)")
        if len(diffs) > 8:
            problems.append(f"{name}: {len(diffs) - 8} more fields differ from the receipts")
    return W


def check_report(res, S, RM, W, report, problems):
    """bl_qualification_report.md (SPE-150): its *Cells and source receipts* table gives every required
    cell exactly once with its receipt's status, the core status qualification.details.json records, the receipt
    path and SHA-256 (NOT_RUN / '—' where there is no receipt); every other line is what
    make_report.render produces from the checked summary, readiness matrix and per-width receipts, so no
    status in the verdict, per-test or readiness tables can differ from the receipts either."""
    rows = {}
    for m in REPORT_CELL.finditer(report):
        rows.setdefault((int(m.group(1)), m.group(2)), []).append(m.groups()[2:])
    for k in sorted(set(rows) - {(vl, c) for vl in WIDTHS for c in CELLS}, key=str):
        problems.append(f"bl_qualification_report.md lists unknown cell {k}")
    for vl in WIDTHS:
        d = os.path.join(res, f"vlen_{vl}")
        qp = os.path.join(d, WIDTH_DETAILS)
        q = json.load(open(qp)) if os.path.isfile(qp) else None
        for c in CELLS:
            p = os.path.join(d, CELL_FILES[c])
            want = (json.load(open(p)).get("status") if os.path.isfile(p) else "NOT_RUN",
                    ((q["tests"][c]["core_status"] if q else "NOT_RUN") if c in ALL_TESTS else ""),
                    os.path.join(RES_REL, f"vlen_{vl}", CELL_FILES[c]), sha256(p) if os.path.isfile(p) else "—")
            got = rows.get((vl, c)) or []
            if len(got) != 1:
                problems.append(f"bl_qualification_report.md lists cell vlen_{vl}/{c} {len(got)} times (once required)")
            elif got[0] != want:
                problems.append(f"bl_qualification_report.md cell vlen_{vl}/{c} (status, core, receipt, SHA-256) "
                                f"{got[0]} != {want} from its receipt")
    import make_report     # imports this module: loaded here, not at the top
    want = make_report.render(S, W, RM).splitlines()
    got = report.splitlines()
    if got != want:
        i = next((i for i, (x, y) in enumerate(zip(got, want)) if x != y), min(len(got), len(want)))
        problems.append(f"bl_qualification_report.md line {i + 1} is not what make_report.py renders from the summary, "
                        f"readiness matrix and receipts: {got[i] if i < len(got) else '<end of file>'!r} "
                        f"(expected {want[i] if i < len(want) else '<end of file>'!r})")


def answer_of(vals):
    """Readiness answer from per-width statuses (make_report.readiness rule)."""
    return "YES" if all(x == "PASS" for x in vals) else ("NO" if "FAIL" in vals else "UNKNOWN")


def status_of(vals, ok=("PASS",)):
    """Per-width row status from its tests' statuses: an unrun test is NOT_RUN, never a FAIL or a PASS."""
    if all(v in ok for v in vals):
        return "PASS"
    return "NOT_RUN" if all(v in ok or v == "NOT_RUN" for v in vals) else "FAIL"


def receipt_doc(res, vl, n):
    p = os.path.join(res, f"vlen_{vl}", n)
    return json.load(open(p)) if os.path.isfile(p) else None


def scaling_problems(res, item, problems):
    """CPU-03 (MICROARCH_HW_SPEC section 5, YES + evidence): each width's evidence is what its receipt files
    say (build_receipt.json status, the vlenb receipts/vcfg.json read; NOT_RUN / None without them), and the
    note claims elaboration, build and vlenb == VLEN/8 only at widths whose receipts show both."""
    ok = []
    for vl in WIDTHS:
        b, v = receipt_doc(res, vl, "build_receipt.json"), receipt_doc(res, vl, "receipts/vcfg.json")
        want = dict(build_status=b.get("status") if b else "NOT_RUN", vlenb_expected=vl // 8,
                    vlenb_observed=(((v or {}).get("correctness") or {}).get("vlenb_check") or {}).get("observed"))
        got = {k: (item["per_width"][str(vl)] or {}).get(k, "<absent>") for k in want}
        if got != want:
            problems.append(f"{p1agg.MATRIX_DETAILS} CPU-03 VLEN={vl}: evidence {got} but its receipts give {want}")
        if want["build_status"] == "PASS" and want["vlenb_observed"] == vl // 8:
            ok.append(vl)
    note = item.get("notes") or ""
    claimed = (set(WIDTHS) if "all five" in note else set()) | {
        int(x) for m in re.finditer(r"vlenb == VLEN/8 at VLEN ([\d, ]+)", note) for x in m.group(1).split(",")}
    if claimed - set(ok):
        problems.append(f"{p1agg.MATRIX_DETAILS} CPU-03 notes {note!r} claim VLEN {sorted(claimed - set(ok))}, "
                        f"whose receipts do not show a passing build and vlenb == VLEN/8")


def check_readiness(res, RM, Q, problems):
    """Every Phase-1 row; per-width statuses derived from qualification.details.json (NOT_RUN iff the width
    has no receipts or the row's tests were not run there); answer and level follow from them (no
    readiness level without a YES); CPU-03's evidence is its receipts' (scaling_problems)."""
    items = RM.get("items") or []
    ids = [i.get("id") for i in items]
    if sorted(ids, key=str) != sorted(READINESS_ROWS):
        problems.append(f"{p1agg.MATRIX_DETAILS} rows {ids} are not the Phase-1 rows {list(READINESS_ROWS)}")
    for item in items:
        rid, pw = item.get("id"), item.get("per_width") or {}
        if set(pw) != {str(vl) for vl in WIDTHS} or any(
                v.get("full_rvv") not in STATUSES or v.get("core") not in STATUSES for v in pw.values()):
            problems.append(f"{p1agg.MATRIX_DETAILS} {rid}: per_width must give every width an explicit status")
            continue
        if rid == "CPU-03":
            scaling_problems(res, item, problems)
        for vl in WIDTHS:
            q, v, ts = Q[vl], pw[str(vl)], item.get("tests") or []
            want = ("NOT_RUN", "NOT_RUN") if q is None else (
                status_of([q["tests"][t]["full_status"] for t in ts]),
                status_of([q["tests"][t]["core_status"] for t in ts], ("PASS", "N/A")))
            if (v["full_rvv"], v["core"]) != want:
                problems.append(f"{p1agg.MATRIX_DETAILS} {rid} VLEN={vl}: (full_rvv, core) "
                                f"{(v['full_rvv'], v['core'])} != {want} from {WIDTH_DETAILS}")
        for key, akey, lkey in (("full_rvv", "answer", "level"), ("core", "core_subset_answer", "core_subset_level")):
            ans = answer_of([pw[str(vl)][key] for vl in WIDTHS])
            if item.get(akey) != ans:
                problems.append(f"{p1agg.MATRIX_DETAILS} {rid}: {akey}={item.get(akey)} but its per-width "
                                f"statuses give {ans}")
            if item.get(lkey) == "RTL_SIM_READY" and ans != "YES":
                problems.append(f"{p1agg.MATRIX_DETAILS} {rid}: {lkey} RTL_SIM_READY without a YES {akey}")


def narrative_problems(Q, S, RM, report, problems):
    """Without the complete five-width receipt set (a width invalidated or not yet run) no aggregate carries
    the full-run narratives, which cite observations at named widths: the G1_STATUS gap narrative, the
    confirmed KNOWN_BL_GAPS, the BASELINE_GAPS triggers and RTL sites, and the report's run, elaboration and
    root-cause notes (the per-width receipts keep their own copies)."""
    missing = [vl for vl in WIDTHS if Q[vl] is None]
    if not missing:
        return
    import make_report     # imports this module: loaded here, not at the top
    name = f"without receipts at VLEN {missing}"
    for doc, d in ((p1agg.SUMMARY_DETAILS, S), (p1agg.MATRIX_DETAILS, RM)):
        if make_report.G1_STATUS in str(d.get("g1_status")):
            problems.append(f"{doc} g1_status gives the full-run gap narrative {name}")
        if d.get("known_bl_gaps"):
            problems.append(f"{doc} lists confirmed known_bl_gaps {name}")
    for g in S.get("baseline_gaps") or []:
        if g.get("trigger") is not None or g.get("rtl_site") is not None:
            problems.append(f"{p1agg.SUMMARY_DETAILS} baseline_gaps {g.get('id')} gives an observed trigger "
                            f"or RTL site {name}")
    notes = (make_report.RUN_NOTES + make_report.DIV_NOTE + make_report.LMUL8_NOTE + make_report.VLSE_NOTE +
             make_report.ELAB_NOTE).splitlines()
    texts = ([make_report.G1_STATUS] + [k["gap"] for k in make_report.KNOWN_BL_GAPS] +
             [g["trigger"] for g in make_report.BASELINE_GAPS] + [x.strip() for x in notes if len(x.strip()) > 40])
    for x in texts:
        if x in report:
            problems.append(f"bl_qualification_report.md gives full-run narrative {x[:80]!r} {name}")


def check(res, allow_partial=False):
    """-> problems (empty: consistent). A malformed document is reported, never raised."""
    problems = []
    try:
        _check(res, allow_partial, problems)
    except MALFORMED + (OSError,) as e:
        problems.append(f"malformed results tree ({type(e).__name__}: {e})")
    return problems


def _check(res, allow_partial, problems):
    reg = vr.load_registry()
    schema = json.load(open(vr.SCHEMA_PATH))
    Q = {}
    for vl in WIDTHS:
        try:
            Q[vl] = check_width(res, vl, reg, schema, problems)
        except MALFORMED as e:
            problems.append(f"vlen_{vl}: malformed receipt, qualification or run record ({type(e).__name__}: {e})")
            Q[vl] = None
    done = [vl for vl in WIDTHS if Q[vl] is not None]
    if done != WIDTHS[:len(done)]:
        problems.append(f"widths with receipts {done} are not an ascending prefix of {WIDTHS} (SYS-22)")
    if not allow_partial and done != WIDTHS:
        problems.append(f"widths with complete receipts {done}; all of {WIDTHS} are required")
    for prev, vl in zip(done, done[1:]):
        s, ps = Q[vl]["sys22"], Q[prev]["sys22"]["this_width"]
        at_run = s.get("previous_width_receipt_at_run") or {}
        pm = os.path.join(res, f"vlen_{prev}", "manifest.json")
        if at_run.get("sha256") != (sha256(pm) if os.path.isfile(pm) else None):
            problems.append(f"vlen_{vl} ran against a vlen_{prev}/manifest.json other than the current one "
                            f"(SYS-22: rerun vlen_{vl} after vlen_{prev})")
        if not (ps.get("run_finished_utc") or "~") < (s["this_width"].get("run_started_utc") or ""):
            problems.append(f"vlen_{vl} run started before the current vlen_{prev} run finished (SYS-22)")
        if not all((s.get("checks") or {False: False}).values()):
            problems.append(f"vlen_{vl} sys22 checks not all true: {s.get('checks')}")

    top = {n: os.path.join(res, n) for n in AGGREGATES}
    missing = [n for n, p in top.items() if not os.path.isfile(p)]
    if missing:
        problems.append(f"aggregates missing: {missing} (rerun make_report.py)")
        return
    g1_open = any(Q[vl] is None or Q[vl]["full_rvv"] != "PASS" for vl in WIDTHS)
    if g1_open:     # raw text, so it is checked even when an aggregate does not parse (CHG-27)
        for n in AGGREGATES:
            for m in NOT_BLOCKING.finditer(open(top[n]).read()):
                problems.append(f"{n}: G1 is OPEN but the text says {m.group(0)!r}")
    S = load(top[p1agg.SUMMARY_DETAILS], problems)
    RM = load(top[p1agg.MATRIX_DETAILS], problems)
    report = open(top["bl_qualification_report.md"]).read()
    if S is None or RM is None:
        return
    if f"Generated {S.get('generated_utc')}" not in report:
        problems.append(f"bl_qualification_report.md was not generated with {p1agg.SUMMARY_DETAILS}")
    check_cells(res, S, problems)
    required = [os.path.join(res, f"vlen_{vl}", n) for vl in done for n in SUMMARY_INPUTS]
    check_sources(p1agg.SUMMARY_DETAILS, S.get("inputs"), required, res, problems)
    check_sources(p1agg.MATRIX_DETAILS, RM.get("inputs"), required, res, problems)
    for s in S.get("inputs") or []:
        if f"`{s.get('path')}` `{s.get('sha256')}`" not in report and \
                not re.search(re.escape(f"`{s.get('path')}`") + r" \| `" + re.escape(str(s.get("sha256"))), report):
            problems.append(f"bl_qualification_report.md does not list source {s.get('path')} with its SHA-256")
    for vl in WIDTHS:
        sw = (S.get("widths") or {}).get(str(vl)) or {}
        want = (Q[vl]["full_rvv"], Q[vl]["core_subset"]) if Q[vl] else ("NOT_RUN", "NOT_RUN")
        if (sw.get("full_rvv"), sw.get("core_subset")) != want:
            problems.append(f"summary vlen_{vl} verdicts {(sw.get('full_rvv'), sw.get('core_subset'))} != {want}")
        if set(sw.get("tests") or {}) != set(ALL_TESTS):
            problems.append(f"summary vlen_{vl} does not list every test")
            continue
        for t in ALL_TESTS:
            got = ((sw["tests"][t] or {}).get("full_status"), (sw["tests"][t] or {}).get("core_status"))
            exp = ((Q[vl]["tests"][t]["full_status"], Q[vl]["tests"][t]["core_status"]) if Q[vl]
                   else ("NOT_RUN", "NOT_RUN"))
            if got != exp:
                problems.append(f"summary vlen_{vl} test {t} (full, core) {got} != {WIDTH_DETAILS} {exp}")
    check_readiness(res, RM, Q, problems)
    narrative_problems(Q, S, RM, report, problems)
    W = check_rebuilt(res, S, RM, problems)
    check_report(res, S, RM, W, report, problems)
    for name, doc in ((p1agg.SUMMARY_DETAILS, S), (p1agg.MATRIX_DETAILS, RM)):
        if doc.get("g1_gate") != ("OPEN" if g1_open else "PASS"):
            problems.append(f"{name} g1_gate={doc.get('g1_gate')} but full-RVV verdicts say "
                            f"{'OPEN' if g1_open else 'PASS'}")


def gate_lines(res):
    """Phase-1 gate status read from the per-width receipts (printed by check_rtl.sh). A consistent
    tree makes no gate PASS by itself: each line repeats what the receipts say."""
    rows, open_at = [], []
    for vl in WIDTHS:
        d = os.path.join(res, f"vlen_{vl}")
        st = {n: (json.load(open(os.path.join(d, n))).get("status") if os.path.isfile(os.path.join(d, n))
                  else "NOT_RUN") for n in ("build_receipt.json", "receipts/scalar.json", "manifest.json",
                                            "core_subset.json")}
        if st["manifest.json"] != "PASS":
            open_at.append(str(vl))
        rows.append(f"VLEN={vl}: BUILD-03 build_only {st['build_receipt.json']}; TT-02 scalar "
                    f"{st['receipts/scalar.json']}; {'TT-03' if vl == 128 else 'TT-04'} full RVV "
                    f"{st['manifest.json']} ({CLASSIFICATION['full'][vl]}); core subset {st['core_subset.json']} "
                    f"({CLASSIFICATION['core'][vl]}; does not close G1)")
    g1 = (f"G1 BL RVV 128 -> 2048: OPEN (full RVV not PASS at VLEN {', '.join(open_at)})" if open_at else
          "G1 BL RVV 128 -> 2048: full RVV PASS at every width")
    return [g1] + rows + ["TT-06, TT-07, BUILD-04 (CacheFlex RTL): NOT_RUN (Phase 2)"]


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--res", default=os.path.join(ROOT, "results", "phase1"))
    ap.add_argument("--allow-partial", action="store_true", help="do not require all five widths")
    ap.add_argument("--gates", action="store_true", help="also print the Phase-1 gate status of a consistent tree")
    a = ap.parse_args(argv)
    problems = check(a.res, a.allow_partial)
    for p in problems:
        print("PROBLEM", p)
    print(f"[check_results] {a.res}: {'consistent' if not problems else f'{len(problems)} problem(s)'}")
    if a.gates and not problems:
        for line in gate_lines(a.res):
            print(f"[check_results] {line}")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
