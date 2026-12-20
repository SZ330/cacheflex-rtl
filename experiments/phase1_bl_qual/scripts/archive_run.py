#!/usr/bin/env python3
"""Immutable evidence archive of one width's Phase-1 run (BUILD_REPRO_SPEC.md section 4).

  archive_run.py --vlen N [--out-root DIR]

Copies results/phase1/vlen_N (width and test receipts, run records, verdicts, logs, coverage,
in the layout the receipts' relative artifact paths assume) plus the raw result dumps its run
records name into

  <out-root>/<date>/<run_id>/<profile>/

with run_id, date (the timestamp_utc day) and profile (build_profile) taken from
vlen_N/manifest.json, the width receipt; that manifest.json validates against
VERIFICATION_SPEC section 6 in the archive (contracts/validate_receipt.py) before the archive
is published. SHA256SUMS lists every archived file and archive.json the provenance; files
are read-only. An archive is never modified: one with identical contents is left as it is
(exit 0) and one with other contents is refused (exit 1). run_suite.invalidate() never
touches <out-root>. Default out-root: $CF_OUT_ROOT, else <repo>/out (git-ignored).
"""
import argparse
import datetime
import json
import os
import shutil
import stat
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from run_suite import RES_ROOT, ROOT, WIDTHS, sha256  # noqa: E402

sys.path.insert(0, os.path.join(ROOT, "contracts"))
import validate_receipt as vr  # noqa: E402


def collect(src):
    """-> ({archive-relative path: source path}, [dumps not archived]) for one width directory."""
    files = {}
    for dp, _, fn in os.walk(src):
        for f in fn:
            p = os.path.join(dp, f)
            files[os.path.relpath(p, src)] = p
    skipped = []
    runs = json.load(open(os.path.join(src, "run_results.json")))
    for t, r in sorted((runs.get("tests") or {}).items()):
        for a in r.get("attempts") or []:
            d = a.get("dump")
            if not d:
                continue
            if os.path.isfile(d) and sha256(d) == a.get("dump_sha256"):
                files[os.path.join("raw", "dumps", os.path.basename(d))] = d
            else:       # rebuilt or rerun since: not this run's output, so never archived as such
                skipped.append(dict(test=t, dump=d, sha256=a.get("dump_sha256")))
    return files, skipped


def read_sums(path):
    out = {}
    for line in open(path):
        h, rel = line.rstrip("\n").split("  ", 1)
        out[rel] = h
    return out


def archive(vlen, out_root, res=RES_ROOT):
    """-> (exit code, archive directory, message)."""
    src = os.path.join(res, f"vlen_{vlen}")
    m = json.load(open(os.path.join(src, "manifest.json")))
    dest = os.path.join(out_root, m["timestamp_utc"][:10], m["run_id"], m["build_profile"])
    files, skipped = collect(src)
    sums = {rel: sha256(p) for rel, p in files.items()}
    if os.path.lexists(dest):
        sp = os.path.join(dest, "SHA256SUMS")
        if os.path.isfile(sp) and read_sums(sp) == sums:
            return 0, dest, "already archived with identical contents"
        return 1, dest, "an archive with other contents exists for this run; archives are immutable (not modified)"
    tmp = f"{dest}.partial-{os.getpid()}"
    shutil.rmtree(tmp, ignore_errors=True)
    for rel, p in sorted(files.items()):
        os.makedirs(os.path.dirname(os.path.join(tmp, rel)), exist_ok=True)
        shutil.copyfile(p, os.path.join(tmp, rel))
    errs = vr.check_one(os.path.join(tmp, "manifest.json"), vr.load_registry(), json.load(open(vr.SCHEMA_PATH)),
                        None, None)
    if errs:
        shutil.rmtree(tmp)
        return 1, dest, f"archived manifest.json does not validate: {errs[:4]}"
    with open(os.path.join(tmp, "SHA256SUMS"), "w") as f:
        f.writelines(f"{h}  {rel}\n" for rel, h in sorted(sums.items()))
    git = subprocess.run(["git", "rev-parse", "HEAD"], cwd=ROOT, capture_output=True, text=True).stdout.strip()
    json.dump(dict(vlen_bits=vlen, run_id=m["run_id"], build_profile=m["build_profile"], status=m["status"],
                   classification=m["classification"], source=os.path.relpath(src, ROOT), parent_commit=git or None,
                   archived_utc=datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                   files=len(sums), dumps_not_archived=skipped,
                   rule="immutable: written once by experiments/phase1_bl_qual/scripts/archive_run.py, never "
                        "modified or removed by reruns (run_suite.invalidate)"),
              open(os.path.join(tmp, "archive.json"), "w"), indent=1)
    for dp, _, fn in os.walk(tmp):
        for f in fn:
            os.chmod(os.path.join(dp, f), stat.S_IRUSR | stat.S_IRGRP | stat.S_IROTH)
    os.makedirs(os.path.dirname(dest), exist_ok=True)
    os.rename(tmp, dest)
    return 0, dest, f"archived {len(sums)} files" + (f" ({len(skipped)} dumps changed since the run, not archived)"
                                                       if skipped else "")


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--vlen", type=int, required=True, choices=WIDTHS)
    ap.add_argument("--out-root", default=os.environ.get("CF_OUT_ROOT") or os.path.join(ROOT, "out"))
    a = ap.parse_args(argv)
    rc, dest, msg = archive(a.vlen, a.out_root)
    print(f"[archive_run] VLEN={a.vlen} {os.path.relpath(dest, ROOT)}: {msg}")
    return rc


if __name__ == "__main__":
    sys.exit(main())
