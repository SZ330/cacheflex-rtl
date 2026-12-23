#!/usr/bin/env python3
"""CacheFlex RTL overlay tool (hw/cacheflex/overlay over the pinned 3rdparty/chipyard tree).

The CacheFlex RTL lives in hw/cacheflex/overlay/<chipyard-relative path>: whole replacement files for
upstream sources plus new files.  hw/cacheflex/overlay_manifest.json records, for every replaced file,
the git blob SHA of the pinned upstream file it was derived from, so the overlay is tied to the exact
pinned sources (an upstream bump that touches an overlaid file fails closed instead of silently
reverting the upstream change).

  overlay.py add <chipyard-rel-path>...   copy the pinned upstream file into the overlay, record its base
  overlay.py new <chipyard-rel-path>...   register a new (overlay-only) file
  overlay.py verify                       every base blob still matches the pinned tree; no stray files
  overlay.py apply <dest-chipyard>        copy the overlay files over a pristine copy (mtime-preserving)
  overlay.py hash                         print the overlay SHA-256 (sorted path + file SHA-256)
  overlay.py diff                         unified diff of every replaced file against its pinned base
"""

import difflib
import hashlib
import json
import os
import shutil
import subprocess
import sys

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", ".."))
CY = os.path.join(ROOT, "3rdparty", "chipyard")
HW = os.path.join(ROOT, "hw", "cacheflex")
OVL = os.path.join(HW, "overlay")
MANIFEST = os.path.join(HW, "overlay_manifest.json")
# Nested repositories (deepest first) inside 3rdparty/chipyard that overlay files may belong to.
REPOS = ["generators/rocket-chip", "generators/sifive-cache", "generators/boom", ""]


def load():
    if os.path.exists(MANIFEST):
        with open(MANIFEST) as f:
            return json.load(f)
    return {"schema": "cacheflex-overlay/1", "chipyard": "3rdparty/chipyard", "files": {}}


def save(m):
    m["files"] = dict(sorted(m["files"].items()))
    with open(MANIFEST, "w") as f:
        json.dump(m, f, indent=1, sort_keys=True)
        f.write("\n")


def repo_of(rel):
    for r in REPOS:
        if r == "" or rel == r or rel.startswith(r + "/"):
            return r
    raise AssertionError(rel)


def git(args, cwd):
    return subprocess.run(["git"] + args, cwd=cwd, capture_output=True, text=True, check=True).stdout


def base_blob(rel):
    r = repo_of(rel)
    sub = rel[len(r) + 1:] if r else rel
    return git(["rev-parse", "HEAD:" + sub], os.path.join(CY, r)).strip(), r, sub


def base_text(rel):
    r = repo_of(rel)
    sub = rel[len(r) + 1:] if r else rel
    return git(["show", "HEAD:" + sub], os.path.join(CY, r))


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        h.update(f.read())
    return h.hexdigest()


def overlay_files():
    out = []
    for d, _, fs in os.walk(OVL):
        for f in fs:
            out.append(os.path.relpath(os.path.join(d, f), OVL))
    return sorted(out)


def cmd_add(paths, new=False):
    m = load()
    for rel in paths:
        rel = rel.strip("/")
        dst = os.path.join(OVL, rel)
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        if new:
            m["files"][rel] = {"base_blob": None, "repo": repo_of(rel) or "."}
            if not os.path.exists(dst):
                open(dst, "w").close()
        else:
            blob, r, _ = base_blob(rel)
            m["files"][rel] = {"base_blob": blob, "repo": r or "."}
            if not os.path.exists(dst):
                with open(dst, "w") as f:
                    f.write(base_text(rel))
    save(m)


def verify():
    m = load()
    errs = []
    files = overlay_files()
    for rel in files:
        if rel not in m["files"]:
            errs.append("overlay file not in manifest: " + rel)
    for rel, e in m["files"].items():
        if rel not in files:
            errs.append("manifest entry without overlay file: " + rel)
            continue
        if e["base_blob"] is None:
            try:
                base_blob(rel)
                errs.append("new overlay file shadows an upstream file: " + rel)
            except subprocess.CalledProcessError:
                pass
            continue
        try:
            blob, _, _ = base_blob(rel)
        except subprocess.CalledProcessError:
            errs.append("upstream file vanished: " + rel)
            continue
        if blob != e["base_blob"]:
            errs.append("upstream drift for %s: pinned %s, overlay base %s" % (rel, blob, e["base_blob"]))
    return errs


def overlay_hash():
    h = hashlib.sha256()
    for rel in overlay_files():
        h.update(("%s\0%s\n" % (rel, sha256(os.path.join(OVL, rel)))).encode())
    h.update(open(MANIFEST, "rb").read())
    return h.hexdigest()


def cmd_apply(dest):
    for rel in overlay_files():
        src = os.path.join(OVL, rel)
        dst = os.path.join(dest, rel)
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        if os.path.exists(dst) and sha256(dst) == sha256(src):
            continue
        shutil.copy2(src, dst)


def cmd_diff():
    m = load()
    for rel, e in m["files"].items():
        new = open(os.path.join(OVL, rel)).read().splitlines(True)
        old = base_text(rel).splitlines(True) if e["base_blob"] else []
        sys.stdout.writelines(difflib.unified_diff(old, new, "a/" + rel, "b/" + rel))


def main(argv):
    if not argv:
        print(__doc__)
        return 2
    c, rest = argv[0], argv[1:]
    if c == "add":
        cmd_add(rest)
    elif c == "new":
        cmd_add(rest, new=True)
    elif c == "verify":
        errs = verify()
        for e in errs:
            print("overlay: " + e, file=sys.stderr)
        return 1 if errs else 0
    elif c == "apply":
        errs = verify()
        if errs:
            for e in errs:
                print("overlay: " + e, file=sys.stderr)
            return 1
        cmd_apply(rest[0])
    elif c == "hash":
        print(overlay_hash())
    elif c == "diff":
        cmd_diff()
    else:
        print(__doc__)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
