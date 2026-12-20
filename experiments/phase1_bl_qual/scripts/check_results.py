#!/usr/bin/env python3
"""Fail-closed consistency check of the Phase-1 results tree (results/phase1).

  check_results.py [--res DIR] [--allow-partial]

Every claim under results/phase1 must be backed by artifacts present in the tree
(VERIFICATION_SPEC.md section 6: no PASS with missing artifacts or mismatched hashes;
owner rulings SPE-149/150 on aggregates):

1. a width directory holds either the complete receipt set (manifest.json,
   core_subset.json, build_receipt.json, qualification.json and receipts/<test>.json
   for every test, plus run_results.json) or no receipt at all (not run, or invalidated
   for a rerun: its cells are NOT_RUN); without --allow-partial all five widths must be
   complete;
2. every receipt passes contracts/validate_receipt.py (schema + registry, PASS
   artifacts hashed on disk relative to the receipt's directory), and every listed
   artifact of every receipt, PASS or FAIL, exists with the recorded SHA-256;
3. qualification.json agrees with the width and per-test receipts and records the
   path and SHA-256 of every receipt it summarizes (source_receipts); every test
   receipt names the ELF/image its run record says ran, every launch loaded exactly
   those on the build receipt's simulator, no record is stale, and a non-FAIL receipt
   comes from an oracle that exited 0 without error (run_binding_problems);
4. the aggregates (bl_qualification_summary.json, readiness_matrix.json,
   bl_qualification_report.md) exist; the summary lists every required cell (CELLS at
   every width) exactly once with an explicit status that matches its receipt (NOT_RUN
   only where there is none); the readiness matrix covers every width; summary and
   matrix record the path and SHA-256 of every source receipt, each present and
   unchanged, and the report lists them all; the G1 full-RVV gate is OPEN, with no
   "does not block G1" wording, unless every width's full-RVV verdict is PASS;
5. the widths with receipts are an ascending prefix of 128 256 512 1024 2048, and each
   ran after, and against, the current receipt of the width before it (SYS-22).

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

sys.path.insert(0, os.path.join(ROOT, "contracts"))
import validate_receipt as vr  # noqa: E402

RES_REL = os.path.join("results", "phase1")   # recorded paths are repo-relative: results/phase1/...
STATUSES = ("PASS", "FAIL", "BLOCKED", "NOT_RUN", "UNSUPPORTED")
CELLS = ["build_only", "full_rvv", "core_subset"] + list(ALL_TESTS)
CELL_FILES = dict(build_only="build_receipt.json", full_rvv="manifest.json", core_subset="core_subset.json",
                  **{t: f"receipts/{t}.json" for t in ALL_TESTS})
RECEIPT_FILES = list(CELL_FILES.values()) + ["qualification.json"]
QUAL_SOURCES = ["build_receipt.json"] + [f"receipts/{t}.json" for t in ALL_TESTS] + \
               ["manifest.json", "core_subset.json", "run_results.json"]
NOT_BLOCKING = re.compile(r"(do(es)? not|don't|doesn't|never|not) block[^.]{0,60}\bG1\b|non-?blocking[^.]{0,60}\bG1\b",
                          re.I)


def load(p, problems):
    try:
        return json.load(open(p))
    except (OSError, ValueError) as e:
        problems.append(f"{p}: unreadable ({e})")
        return None


def receipt_problems(path, reg, schema):
    rel = os.path.relpath(path, ROOT)
    out = [f"{rel}: {e}" for e in vr.check_one(path, reg, schema, None, None)]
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
    """Recorded source paths read results/phase1/<...>; resolve them in the tree being checked."""
    return os.path.normpath(os.path.join(res, os.path.relpath(path or "", RES_REL)))


def check_sources(name, sources, required, res, problems):
    """Every recorded source exists with its SHA-256; every required path is recorded."""
    seen = set()
    for s in sources or []:
        p = res_path(s.get("path"), res)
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
    an oracle that exited 0 without error (CHG-26)."""
    out = []
    bp = os.path.join(d, "build_receipt.json")
    sim = json.load(open(bp))["build"]["simulator_sha256"] if os.path.isfile(bp) else None
    for t in ALL_TESTS:
        p = os.path.join(d, "receipts", f"{t}.json")
        r = (runs.get("tests") or {}).get(t)
        if not os.path.isfile(p):
            continue
        if not r:
            out.append(f"{name}/receipts/{t}.json: no run record in run_results.json")
            continue
        rec, wl = json.load(open(p)), json.load(open(p)).get("workload") or {}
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
    return out


def check_width(res, vl, reg, schema, problems):
    """-> qualification.json of a complete width, None if the width holds no receipt."""
    d = os.path.join(res, f"vlen_{vl}")
    present = [n for n in RECEIPT_FILES if os.path.isfile(os.path.join(d, n))]
    if not present:
        return None
    missing = sorted(set(RECEIPT_FILES + ["run_results.json"]) -
                     {n for n in RECEIPT_FILES + ["run_results.json"] if os.path.isfile(os.path.join(d, n))})
    if missing:
        problems.append(f"vlen_{vl}: incomplete receipt set, missing {missing} (present: {sorted(present)})")
    for n in present:
        if n != "qualification.json":
            problems += receipt_problems(os.path.join(d, n), reg, schema)
    q = load(os.path.join(d, "qualification.json"), problems) if "qualification.json" in present else None
    if q is None:
        return None
    if q.get("receipt_validation_errors"):
        problems.append(f"vlen_{vl}: qualification.json records receipt validation errors")
    for n, key in (("manifest.json", "full_rvv"), ("core_subset.json", "core_subset")):
        if n in present and json.load(open(os.path.join(d, n))).get("status") != q.get(key):
            problems.append(f"vlen_{vl}: {n} status differs from qualification.json {key}={q.get(key)}")
    for t in ALL_TESTS:
        p = os.path.join(d, "receipts", f"{t}.json")
        if os.path.isfile(p) and json.load(open(p)).get("status") != q["tests"][t].get("full_status"):
            problems.append(f"vlen_{vl}: receipts/{t}.json status differs from qualification.json")
    rp = os.path.join(d, "run_results.json")
    if os.path.isfile(rp):
        problems += run_binding_problems(d, f"vlen_{vl}", json.load(open(rp)))
    check_sources(f"vlen_{vl}/qualification.json", q.get("source_receipts"),
                  [os.path.join(d, n) for n in QUAL_SOURCES], res, problems)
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
        if os.path.isfile(p):
            if json.load(open(p)).get("status") != c.get("status"):
                problems.append(f"{name}: status {c.get('status')} differs from its receipt (stale summary)")
            if rec.get("sha256") != sha256(p):
                problems.append(f"{name}: receipt SHA-256 differs (stale summary)")
        elif c.get("status") != "NOT_RUN" or rec.get("sha256"):
            problems.append(f"{name}: claims {c.get('status')} but its receipt {CELL_FILES[c['cell']]} is missing")


def check(res, allow_partial=False):
    problems = []
    reg = vr.load_registry()
    schema = json.load(open(vr.SCHEMA_PATH))
    Q = {vl: check_width(res, vl, reg, schema, problems) for vl in WIDTHS}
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
        return problems
    g1_open = any(Q[vl] is None or Q[vl]["full_rvv"] != "PASS" for vl in WIDTHS)
    if g1_open:     # raw text, so it is checked even when an aggregate does not parse (CHG-27)
        for n in AGGREGATES:
            for m in NOT_BLOCKING.finditer(open(top[n]).read()):
                problems.append(f"{n}: G1 is OPEN but the text says {m.group(0)!r}")
    S = load(top["bl_qualification_summary.json"], problems)
    RM = load(top["readiness_matrix.json"], problems)
    report = open(top["bl_qualification_report.md"]).read()
    if S is None or RM is None:
        return problems
    if f"Generated {S.get('generated_utc')}" not in report:
        problems.append("bl_qualification_report.md was not generated with bl_qualification_summary.json")
    check_cells(res, S, problems)
    required = [os.path.join(res, f"vlen_{vl}", n) for vl in done for n in RECEIPT_FILES]
    check_sources("bl_qualification_summary.json", S.get("source_receipts"), required, res, problems)
    check_sources("readiness_matrix.json", RM.get("source_receipts"), required, res, problems)
    for s in S.get("source_receipts") or []:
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
    for item in RM.get("items") or []:
        pw = item.get("per_width") or {}
        if set(pw) != {str(vl) for vl in WIDTHS} or any(
                v.get("full_rvv") not in STATUSES or v.get("core") not in STATUSES for v in pw.values()):
            problems.append(f"readiness_matrix.json {item.get('id')}: per_width must give every width an "
                            f"explicit status")
    for name, doc in (("bl_qualification_summary.json", S), ("readiness_matrix.json", RM)):
        if doc.get("g1_gate") != ("OPEN" if g1_open else "PASS"):
            problems.append(f"{name} g1_gate={doc.get('g1_gate')} but full-RVV verdicts say "
                            f"{'OPEN' if g1_open else 'PASS'}")
    return problems


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--res", default=os.path.join(ROOT, "results", "phase1"))
    ap.add_argument("--allow-partial", action="store_true", help="do not require all five widths")
    a = ap.parse_args(argv)
    problems = check(a.res, a.allow_partial)
    for p in problems:
        print("PROBLEM", p)
    print(f"[check_results] {a.res}: {'consistent' if not problems else f'{len(problems)} problem(s)'}")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
