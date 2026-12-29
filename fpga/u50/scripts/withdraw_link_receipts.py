#!/usr/bin/env python3
"""Receipts of a platform link (BUILD-07b) whose .xo, link.cfg or .xclbin are no longer where the receipt says.

  withdraw_link_receipts.py MANIFEST... --search DIR [--where TEXT]

VERIFICATION_SPEC.md section 6 rejects a PASS with a missing artifact.  The files of a link are too large for git, so a receipt names
them by path and SHA-256; when they lay in a task worktree, they went away with it.  For every MANIFEST (a PASS):

  * a missing file is looked for below DIR by its SHA-256, never by its name: a second v++ --link of the same kernel gives a file with
    the same name and other bytes.  A file that is found is named by its place there (link.cfg is small and is copied into reports/);
  * if all are found, the receipt stays a PASS with the new paths;
  * otherwise it becomes BLOCKED.  config.withdrawn names every lost file with the path and digest it had, the blocker says what was
    searched, and nothing is claimed about a bitstream any more.  The measurements stay: their reports are in the receipt's directory;
  * the receipt that landed is kept beside the new one, byte for byte, as manifest_as_landed.json, and is an artifact of the new one.

No digest is computed for a file that is not there, and no other link is put in the place of the lost one: a later link has a receipt of
its own.
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
from collections import OrderedDict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import run_u50_flow as flow  # noqa: E402

LANDED = "manifest_as_landed.json"
STAYS_OUTSIDE_GIT = ("kernel_object", "bitstream")


def index_store(root: Path, suffixes: set[str]) -> dict[str, Path]:
    """{SHA-256: path} of every file below root with one of these suffixes"""
    found: dict[str, Path] = {}
    for d, _, names in sorted(os.walk(root)):
        for n in sorted(names):
            p = Path(d) / n
            if p.suffix in suffixes and p.is_file():
                found.setdefault(flow.sha256_file(p), p)
    return found


def rename(node, sha: str, path: str) -> None:
    """every {path, sha256} record of this file gets the new path"""
    if isinstance(node, dict):
        if node.get("sha256") == sha and "path" in node:
            node["path"] = path
        for v in node.values():
            rename(v, sha, path)
    elif isinstance(node, list):
        for v in node:
            rename(v, sha, path)


def withdraw(manifest: Path, store: dict[str, Path], root: Path, where: str, reg: dict) -> str:
    landed = manifest.read_bytes()
    r = json.loads(landed, object_pairs_hook=OrderedDict)
    if r["status"] != "PASS" or r["test_id"] != "BUILD-07b":
        raise SystemExit(f"{manifest}: {r['test_id']} {r['status']}, not a PASS of BUILD-07b")
    missing = []
    for a in r["artifacts"]:
        p = manifest.parent / a["path"]
        if not p.is_file() and Path(a["path"]).is_absolute():
            missing.append(a)
        elif not p.is_file() or flow.sha256_file(p) != a["sha256"]:
            raise SystemExit(f"{manifest}: {a['path']} is missing or differs from its SHA-256; that is not a lost link file")
    if not missing:
        return "unchanged, every artifact is there"
    lost = [a for a in missing if a["sha256"] not in store]
    for a in missing:
        if a not in lost:
            src = store[a["sha256"]]
            if a["kind"] in STAYS_OUTSIDE_GIT:
                rename(r, a["sha256"], str(src))
            else:
                shutil.copyfile(src, manifest.parent / "reports" / src.name)
                rename(r, a["sha256"], f"reports/{src.name}")
    (manifest.parent / LANDED).write_bytes(landed)
    sha, now = flow.sha256_file(manifest.parent / LANDED), flow.now_utc()
    r["artifacts"] = [a for a in r["artifacts"] if a not in lost] + [OrderedDict([
        ("path", LANDED), ("sha256", sha), ("kind", "landed_receipt"), ("description", "this receipt as it landed (PASS), byte for byte")])]
    if lost:
        names = " and ".join(Path(a["path"]).name for a in lost)
        r["status"] = "BLOCKED"
        r["config"]["withdrawn"] = OrderedDict([
            ("withdrawn_utc", now), ("rule", "VERIFICATION_SPEC.md section 6: reject any PASS with missing artifacts"),
            ("landed_receipt", OrderedDict([("path", LANDED), ("sha256", sha), ("status", "PASS")])),
            ("lost", [OrderedDict((k, a[k]) for k in ("kind", "path", "sha256")) for a in lost])])
        r["measurements"]["fpga"].update(bitstream=None, fpga_category=None)
        r["blockers"] = [flow.blocker(
            f"this run has no finished v++ --link that can still be checked: {names} of {r['build_profile']} were kept only in {where}",
            "the files with the recorded SHA-256; a new v++ --link makes files with other digests, which are a run of their own",
            "recorded by the receipt that landed and not verifiable any more: "
            + "; ".join(f"{a['kind']} {a['path']} SHA-256 {a['sha256']}" for a in lost)
            + f".  No file below {root} has one of these digests ({now}; every {' / '.join(sorted({Path(a['path']).suffix for a in lost}))} "
            "file there was hashed).  The reports of the sign-off are in reports/ and unchanged",
            f"if a copy with the recorded digest turns up, restore {LANDED} with the path of that copy; otherwise judge a link whose files "
            "are kept outside every task worktree (link_signoff.py) and give it a receipt of its own")]
    errs = flow.write_receipt(reg, r, manifest.parent)
    if errs:
        manifest.write_bytes(landed)
        (manifest.parent / LANDED).unlink()
        raise SystemExit(f"{manifest}: not changed, the new receipt is not valid: {errs}")
    return f"BLOCKED, lost {', '.join(a['kind'] for a in lost)}" if lost else "PASS, every missing file was found by its SHA-256"


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("manifests", nargs="+", type=Path)
    ap.add_argument("--search", type=Path, required=True, help="the durable place where link files are kept")
    ap.add_argument("--where", default="a place that no longer exists", help="where the files were, for the blocker")
    a = ap.parse_args(argv)
    if not a.search.is_dir():
        raise SystemExit(f"--search {a.search} is not a directory")
    wanted = {Path(x["path"]).suffix for m in a.manifests for x in json.loads(m.read_text())["artifacts"]
              if Path(x["path"]).is_absolute() and not Path(x["path"]).is_file()}
    store = index_store(a.search, wanted)
    reg = flow.load_registry()
    for m in a.manifests:
        print(f"{m}: {withdraw(m, store, a.search, a.where, reg)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
