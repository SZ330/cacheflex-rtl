"""armref command line: manifest | preflight | run | validate | parse-comparator."""

import argparse
import json
import os
import pathlib
import sys
import tempfile
from typing import List, Optional

from . import comparator, grid, paths, preflight, receipts, runner


def _jobs(value: int) -> int:
    if value < 1:
        raise SystemExit("armref: --jobs must be >= 1")
    if value > preflight.MAX_JOBS:
        print("armref: --jobs %d exceeds the server-safety cap; using %d" % (value, preflight.MAX_JOBS), file=sys.stderr)
        return preflight.MAX_JOBS
    return value


def cmd_manifest(a) -> int:
    pin = paths.source_lock_pin()
    if a.write:
        head = paths.ae_head()
        if head != pin:
            print("armref: %s HEAD %s != pinned %s; refusing to write" % (paths.AE_REL, head, pin), file=sys.stderr)
            return 1
        m = grid.build_manifest(pin)
        errs = grid.validate_manifest(m, expected_ae_sha=pin)
        if errs:
            for e in errs:
                print("armref: MANIFEST %s" % e, file=sys.stderr)
            return 1
        paths.MANIFEST_PATH.parent.mkdir(parents=True, exist_ok=True)
        paths.MANIFEST_PATH.write_text(grid.dumps(m), encoding="utf-8")
        print("wrote %s (%d cells, cells_sha256 %s)" % (paths.MANIFEST_PATH, len(m["cells"]), m["cells_sha256"]))
        return 0
    m = grid.load_manifest()
    errs = grid.check_manifest(m, regenerate=not a.no_regenerate)
    for e in errs:
        print("armref: MANIFEST %s" % e, file=sys.stderr)
    if not errs:
        print("manifest OK: %d cells (%s), pinned cacheflex-ae %s, sha256 %s"
              % (len(m["cells"]), ", ".join("%s %d" % (s["label"], s["expected_cells"]) for s in m["suites"]),
                 m["cacheflex_ae"]["sha"], receipts.manifest_digest(m)))
    return 1 if errs else 0


def cmd_preflight(a) -> int:
    probe_dir = pathlib.Path(a.probe_dir) if a.probe_dir else pathlib.Path(
        tempfile.mkdtemp(prefix="armref-preflight-", dir=os.environ.get("TMPDIR") or None))
    pre = preflight.run_preflight(probe_dir, jobs=_jobs(a.jobs))
    if a.json:
        print(json.dumps(pre, indent=1))
    else:
        for p in pre["probes"]:
            print("%-20s %-7s %s" % (p["id"], "ok" if p["ok"] else "BLOCKER", p["detail"]))
        print("probe logs: %s" % probe_dir)
        print("preflight: %s" % ("ALL PREREQUISITES PRESENT" if pre["ok"] else "BLOCKED (%d blocker(s))" % len(pre["blockers"])))
    return 0 if pre["ok"] else 2


def cmd_run(a) -> int:
    timeout = a.timeout_hours * 3600.0 if a.timeout_hours else None
    return runner.run(sys.argv, pathlib.Path(a.out_root), _jobs(a.jobs),
                      publish=pathlib.Path(a.publish) if a.publish else None, run_id=a.run_id, timeout_s=timeout)


def cmd_validate(a) -> int:
    m = grid.load_manifest()
    rc = 0
    for d in a.run_dirs:
        errs = receipts.validate_run_dir(pathlib.Path(d), m)
        if errs:
            rc = 1
            print("%s: REJECTED" % d)
            for e in errs[:200]:
                print("  - %s" % e)
            if len(errs) > 200:
                print("  - ... %d more" % (len(errs) - 200))
        else:
            g = json.loads((pathlib.Path(d) / "manifest.json").read_text(encoding="utf-8"))
            print("%s: ACCEPTED (G4 %s, 191 cell receipts)" % (d, g["status"]))
    return rc


def cmd_parse_comparator(a) -> int:
    text = pathlib.Path(a.log).read_text(encoding="utf-8", errors="ignore") if pathlib.Path(a.log).is_file() else None
    res = comparator.parse(text, a.exit_code)
    print(json.dumps(res, indent=1))
    return 0 if res["verdict"] == comparator.PASSED else 1


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(prog="armref", description=__doc__)
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("manifest", help="check (default) or regenerate the frozen 191-cell manifest")
    p.add_argument("--check", action="store_true", help="verify the frozen manifest (the default action)")
    p.add_argument("--write", action="store_true", help="re-derive from the pinned best.json files and write")
    p.add_argument("--no-regenerate", action="store_true", help="only static invariants + pins (no git re-derivation)")
    p.set_defaults(fn=cmd_manifest)
    p = sub.add_parser("preflight", help="probe host prerequisites (exit 0 all present, 2 blocked)")
    p.add_argument("--jobs", type=int, default=preflight.MAX_JOBS)
    p.add_argument("--probe-dir")
    p.add_argument("--json", action="store_true")
    p.set_defaults(fn=cmd_preflight)
    p = sub.add_parser("run", help="arm-reference-rerun (exit 0 PASS, 1 FAIL/error, 2 BLOCKED)")
    p.add_argument("--jobs", type=int, default=preflight.MAX_JOBS)
    p.add_argument("--out-root", default=str(paths.REPO_ROOT / "out"))
    p.add_argument("--publish", nargs="?", const=str(paths.RESULTS_DIR), default=None,
                   help="also copy the run directory to DIR/<run_id> (default %s)" % paths.RESULTS_DIR)
    p.add_argument("--run-id")
    p.add_argument("--timeout-hours", type=float, default=0.0, help="run_all.sh timeout (timeout after launch = FAIL)")
    p.set_defaults(fn=cmd_run)
    p = sub.add_parser("validate", help="validate run directories (gate + 191 cells + SHA256SUMS)")
    p.add_argument("run_dirs", nargs="+")
    p.set_defaults(fn=cmd_validate)
    p = sub.add_parser("parse-comparator", help="fail-closed verdict of a comparator log")
    p.add_argument("log")
    p.add_argument("--exit-code", type=int, default=None)
    p.set_defaults(fn=cmd_parse_comparator)
    a = ap.parse_args(argv)
    return a.fn(a)
