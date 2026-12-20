#!/usr/bin/env python3
"""Fail-closed consistency check of the Phase-1 results tree (results/phase1).

  check_results.py [--res DIR] [--allow-partial]

Every claim under results/phase1 must be backed by artifacts present in the tree
(VERIFICATION_SPEC.md section 6: no PASS with missing artifacts or mismatched hashes):

1. a width directory holds either the complete receipt set (manifest.json,
   core_subset.json, build_receipt.json, qualification.json, run_results.json and
   receipts/<test>.json for every test) or none of it (a width cleared for a rerun);
   without --allow-partial all five widths must be complete;
2. every receipt passes contracts/validate_receipt.py (schema + registry, PASS
   artifacts hashed on disk relative to the receipt's directory), and every listed
   artifact of every receipt, PASS or FAIL, exists with the recorded SHA-256;
3. qualification.json agrees with the width and per-test receipts;
4. bl_qualification_summary.json, readiness_matrix.json and bl_qualification_report.md
   exist, were generated from exactly the width receipts present (receipt SHA-256s
   recorded by make_report.py, repeated in the report), and report the G1 full-RVV
   gate OPEN, with no "does not block G1" wording, unless every width's full-RVV
   verdict is PASS;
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
from run_suite import ALL_TESTS, ROOT, WIDTHS, sha256  # noqa: E402

sys.path.insert(0, os.path.join(ROOT, "contracts"))
import validate_receipt as vr  # noqa: E402

WIDTH_RECEIPTS = ("manifest.json", "core_subset.json", "build_receipt.json")
BOUND_FILES = WIDTH_RECEIPTS + ("qualification.json", "run_results.json")
TOP_FILES = ("bl_qualification_summary.json", "readiness_matrix.json", "bl_qualification_report.md")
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


def check_width(res, vl, reg, schema, problems):
    """-> qualification.json of a complete width, None if the width holds no receipt."""
    d = os.path.join(res, f"vlen_{vl}")
    names = list(BOUND_FILES) + [os.path.join("receipts", f"{t}.json") for t in ALL_TESTS]
    present = [n for n in names if os.path.isfile(os.path.join(d, n))]
    if not present:
        return None
    missing = sorted(set(names) - set(present))
    if missing:
        problems.append(f"vlen_{vl}: incomplete receipt set, missing {missing} (present: {sorted(present)})")
    for n in present:
        if n.endswith(".json") and n not in ("qualification.json", "run_results.json"):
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
    return q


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

    top = {n: os.path.join(res, n) for n in TOP_FILES}
    missing = [n for n, p in top.items() if not os.path.isfile(p)]
    if missing:
        problems.append(f"consolidated outputs missing: {missing} (rerun make_report.py)")
        return problems
    S = load(top["bl_qualification_summary.json"], problems)
    report = open(top["bl_qualification_report.md"]).read()
    if S is None:
        return problems
    if f"Generated {S.get('generated_utc')}" not in report:
        problems.append("bl_qualification_report.md was not generated with bl_qualification_summary.json")
    for vl in WIDTHS:
        sw = (S.get("widths") or {}).get(str(vl)) or {}
        q = Q[vl]
        if q is None:
            if sw.get("full_rvv") != "NOT_RUN" or sw.get("core_subset") != "NOT_RUN":
                problems.append(f"summary reports vlen_{vl} verdicts but the width has no receipts")
            continue
        if (sw.get("full_rvv"), sw.get("core_subset")) != (q["full_rvv"], q["core_subset"]):
            problems.append(f"summary vlen_{vl} verdicts differ from qualification.json")
        d = os.path.join(res, f"vlen_{vl}")
        bound = sw.get("receipts") or {}
        for n in BOUND_FILES:
            p = os.path.join(d, n)
            h = sha256(p) if os.path.isfile(p) else None
            if bound.get(n) != h:
                problems.append(f"summary was not generated from the current vlen_{vl}/{n} (stale summary)")
            elif h not in report:
                problems.append(f"bl_qualification_report.md does not cite vlen_{vl}/{n} SHA-256 (stale report)")
    g1_open = any(Q[vl] is None or Q[vl]["full_rvv"] != "PASS" for vl in WIDTHS)
    if S.get("g1_gate") != ("OPEN" if g1_open else "PASS"):
        problems.append(f"summary g1_gate={S.get('g1_gate')} but full-RVV verdicts say "
                        f"{'OPEN' if g1_open else 'PASS'}")
    if g1_open:
        for n in TOP_FILES:
            for m in NOT_BLOCKING.finditer(open(top[n]).read()):
                problems.append(f"{n}: G1 is OPEN but the text says {m.group(0)!r}")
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
