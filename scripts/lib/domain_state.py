#!/usr/bin/env python3
"""Has a domain started?  Used by scripts/lib/domain_check.sh (cf_domain_check_bootstrap/_baseline).

  domain_state.py --root ROOT --domain NAME [--dirs DIR ...] [--baseline-required]

A domain has started when any parent-owned source directory (--dirs) exists, or when any source the
domain owns inside a pinned submodule differs from the frozen Phase-0 baseline
(contracts/domain_baseline.json, "domains"[NAME]).  For each baseline object:

  * the object id at the container checkout's HEAD (gitlink, tree or blob) must equal the frozen id;
  * a tree or blob must have no tracked or untracked changes in the container's working tree;
  * a gitlink's checkout, and recursively every checked-out submodule below it, must sit at the
    commit its container records and be clean (untracked, not .gitignore'd files count, as in TT-01).

exit 0 = not started (every check proven), 3 = started, 2 = cannot tell (missing checkout or git
failure, or no baseline entry while --baseline-required is set).  Callers treat 2 like 3.
Read-only: never modifies any repository.
"""

import argparse
import json
import pathlib
import subprocess
import sys
from typing import List, Optional

EXIT_NOT_STARTED, EXIT_UNKNOWN, EXIT_STARTED = 0, 2, 3


class Unknown(Exception):
    pass


def git(args: List[str], cwd: pathlib.Path) -> Optional[str]:
    try:
        r = subprocess.run(["git", "-c", "core.quotepath=off"] + args, cwd=str(cwd), capture_output=True,
                           text=True, timeout=300)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return r.stdout if r.returncode == 0 else None


def is_checkout(path: pathlib.Path) -> bool:
    top = git(["rev-parse", "--show-toplevel"], path) if path.is_dir() else None
    return top is not None and pathlib.Path(top.strip()).resolve() == path.resolve()


def head_object(repo: pathlib.Path, rel: str) -> str:
    out = git(["rev-parse", "--verify", "--quiet", "HEAD:%s" % rel], repo)
    if out is None:
        raise Unknown("%s has no object %s at HEAD" % (repo, rel))
    return out.strip()


def changes(repo: pathlib.Path, paths: Optional[List[str]] = None) -> List[str]:
    out = git(["status", "--porcelain", "--untracked-files=normal", "--ignore-submodules=all"]
              + (["--"] + paths if paths else []), repo)
    if out is None:
        raise Unknown("git status failed in %s" % repo)
    return [l for l in out.splitlines() if l.strip()]


def submodule_paths(repo: pathlib.Path) -> List[str]:
    text = git(["show", "HEAD:.gitmodules"], repo)
    if text is None:
        return []
    return [l.split("=", 1)[1].strip() for l in text.splitlines() if l.strip().startswith("path")]


def checkout_reasons(path: pathlib.Path, expected: str, label: str) -> List[str]:
    """Reasons why the checkout at path differs from commit expected (recursing into submodules)."""
    if not is_checkout(path):
        if path.is_dir() and not any(path.iterdir()):
            raise Unknown("%s is not checked out" % label)
        raise Unknown("%s is not a git checkout" % label)
    head = (git(["rev-parse", "HEAD"], path) or "").strip()
    if not head:
        raise Unknown("cannot read HEAD of %s" % label)
    reasons = []
    if head != expected:
        reasons.append("%s HEAD %s != recorded %s" % (label, head[:12], expected[:12]))
    dirty = changes(path)
    if dirty:
        reasons.append("%s has %d local change(s), e.g. %s" % (label, len(dirty), dirty[0].strip()))
    for sub in submodule_paths(path):
        child = path / sub
        if is_checkout(child):
            reasons += checkout_reasons(child, head_object(path, sub), "%s/%s" % (label, sub))
        elif child.is_dir() and any(child.iterdir()):
            reasons.append("%s/%s holds files but is not a checkout" % (label, sub))
    return reasons


def domain_reasons(root: pathlib.Path, name: str, dirs: List[str], required: bool) -> List[str]:
    reasons = ["%s/ exists" % d for d in dirs if (root / d).exists()]
    path = root / "contracts" / "domain_baseline.json"
    entry = None
    if path.is_file():
        entry = json.loads(path.read_text(encoding="utf-8"))["domains"].get(name)
    if entry is None:
        if required:
            raise Unknown("no frozen baseline for domain %s in contracts/domain_baseline.json" % name)
        return reasons
    reasons += ["%s/ exists" % d for d in entry["parent_dirs"] if d not in dirs and (root / d).exists()]
    for obj in entry["objects"]:
        repo = root / obj["repo"]
        label = "%s/%s" % (obj["repo"], obj["path"])
        if not is_checkout(repo):
            raise Unknown("%s is not checked out" % obj["repo"])
        sha = head_object(repo, obj["path"])
        if sha != obj["sha"]:
            reasons.append("%s %s %s != Phase-0 baseline %s" % (label, obj["type"], sha[:12], obj["sha"][:12]))
        if obj["type"] == "commit":
            reasons += checkout_reasons(repo / obj["path"], sha, label)
        else:
            dirty = changes(repo, [obj["path"]])
            if dirty:
                reasons.append("%s has %d local change(s), e.g. %s" % (label, len(dirty), dirty[0].strip()))
    return reasons


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--root", required=True)
    ap.add_argument("--domain", required=True)
    ap.add_argument("--dirs", nargs="*", default=[])
    ap.add_argument("--baseline-required", action="store_true")
    a = ap.parse_args(argv)
    try:
        reasons = domain_reasons(pathlib.Path(a.root), a.domain, a.dirs, a.baseline_required)
    except (Unknown, OSError, ValueError, KeyError) as e:
        print("domain %s: cannot prove it has not started (%s)" % (a.domain, e))
        return EXIT_UNKNOWN
    if reasons:
        print("domain %s: started (%s)" % (a.domain, "; ".join(reasons)))
        return EXIT_STARTED
    print("domain %s: not started" % a.domain)
    return EXIT_NOT_STARTED


if __name__ == "__main__":
    sys.exit(main())
