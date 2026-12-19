#!/usr/bin/env python3
"""TT-01 / PLAT-01..06 source lock (BUILD_REPRO_SPEC.md sections 1-2).

  --write-lock   regenerate contracts/source_lock.json from the pinned gitlinks (deterministic:
                 pins and PLAT evidence come from git trees at the pinned SHAs, never from moving heads)
  (default)      validate the live checkout against the lock and the parent gitlinks; writes a
                 report to out/checks/check_sources.json
  --allow-dirty  do not fail on a dirty parent working tree (development only)

exit 0 = PASS, 1 = FAIL (drift, mismatch, or modified/untracked files in the parent or a pinned checkout;
.gitignore'd paths such as out/ are excluded), 2 = BLOCKED (required pins not checked out).
Read-only: never modifies any submodule.
"""

import argparse
import json
import os
import pathlib
import re
import subprocess
import sys
from collections import OrderedDict
from typing import Dict, List, Optional

ROOT = pathlib.Path(__file__).resolve().parents[2]
LOCK = ROOT / "contracts" / "source_lock.json"
REPORT = ROOT / "out" / "checks" / "check_sources.json"
SHA40 = re.compile(r"^[0-9a-f]{40}$")

PARENT_PINS = OrderedDict([
    ("3rdparty/chipyard", ("soc", True)),
    ("3rdparty/riscv-ocelot", ("read_only_reference_mirror", False)),
    ("3rdparty/cacheflex-ae", ("arm_reference", False)),
    ("3rdparty/figures4papers", ("plotting_helper", False)),
])
# (container repo, nested path or glob, role); all are required for TT-01.
NESTED = [
    ("3rdparty/chipyard", "generators/boom", "canonical_cpu"),
    ("3rdparty/chipyard", "generators/rocket-chip", "rocket_tilelink"),
    ("3rdparty/chipyard", "generators/sifive-cache", "l2_inclusive_cache"),
    ("3rdparty/chipyard", "generators/sifive-blocks", "peripherals"),
    ("3rdparty/chipyard", "generators/testchipip", "test_chip_ip"),
    ("3rdparty/chipyard", "fpga/fpga-shells", "fpga_shells"),
    ("3rdparty/chipyard", "software/firemarshal", "linux_infra"),
    ("3rdparty/chipyard", "tools/*", "tools"),
    ("3rdparty/chipyard/generators/rocket-chip", "hardfloat", "fpu"),
    ("3rdparty/chipyard/generators/rocket-chip", "cde", "config"),
    ("3rdparty/chipyard/software/firemarshal", "boards/default/linux", "linux_kernel"),
    ("3rdparty/chipyard/software/firemarshal", "boards/default/firmware/opensbi", "opensbi"),
    ("3rdparty/chipyard/software/firemarshal", "boards/default/distros/br/buildroot", "buildroot"),
    ("3rdparty/chipyard/software/firemarshal", "wlutil/busybox", "busybox"),
]
LICENSE_REPOS = ["3rdparty/chipyard", "3rdparty/chipyard/generators/boom", "3rdparty/chipyard/generators/rocket-chip",
                 "3rdparty/chipyard/generators/sifive-cache", "3rdparty/chipyard/software/firemarshal"]
BOBCAT_CONFIGS = ["SmallBobcatV128Config", "SmallBobcatConfig", "SmallBobcatV512Config",
                  "SmallBobcatV1024Config", "SmallBobcatV2048Config"]


def git(args: List[str], cwd: pathlib.Path) -> Optional[str]:
    try:
        r = subprocess.run(["git"] + args, cwd=str(cwd), capture_output=True, text=True, timeout=120)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return r.stdout if r.returncode == 0 else None


def worktree_changes(path: pathlib.Path) -> Optional[List[str]]:
    """Porcelain lines for tracked modifications and untracked (not .gitignore'd) files; None if git fails.

    A pinned checkout is clean only when this is empty (TT-01, check-sources): an untracked source file
    can change a build even though HEAD still matches the pin.
    """
    out = git(["status", "--porcelain", "--untracked-files=normal", "--ignore-submodules=all"], path)
    return None if out is None else [l for l in out.splitlines() if l.strip()]


def gitlinks(repo: pathlib.Path, treeish: str, paths: List[str]) -> Dict[str, str]:
    out = git(["ls-tree", "-r", treeish, "--"] + paths, repo) if paths else git(["ls-tree", "-r", treeish], repo)
    links = OrderedDict()
    for line in (out or "").splitlines():
        meta, _, path = line.partition("\t")
        mode, typ, sha = meta.split()
        if mode == "160000" and typ == "commit":
            links[path] = sha
    return links


def is_checkout(path: pathlib.Path) -> bool:
    top = git(["rev-parse", "--show-toplevel"], path) if path.is_dir() else None
    return top is not None and pathlib.Path(top.strip()).resolve() == path.resolve()


def has_commit(repo: pathlib.Path, sha: str) -> bool:
    return is_checkout(repo) and git(["cat-file", "-e", sha + "^{commit}"], repo) is not None


def collect_pins() -> List[Dict]:
    pins = []
    parent = gitlinks(ROOT, "HEAD", list(PARENT_PINS))
    urls = parse_gitmodules((ROOT / ".gitmodules").read_text(encoding="utf-8"))
    for path, (role, req) in PARENT_PINS.items():
        pins.append(OrderedDict([("path", path), ("container", "."), ("sha", parent.get(path)),
                                 ("url", urls.get(path)), ("role", role), ("required_for_tt01", req)]))
    by_path = {p["path"]: p for p in pins}
    for container, sub, role in NESTED:
        cont = by_path.get(container)
        repo = ROOT / container
        if cont is None or not cont["sha"] or not has_commit(repo, cont["sha"]):
            pins.append(OrderedDict([("path", "%s/%s" % (container, sub)), ("container", container), ("sha", None),
                                     ("url", None), ("role", role), ("required_for_tt01", True),
                                     ("unresolved", "container %s not available at its pinned SHA" % container)]))
            continue
        if sub.endswith("/*"):
            links = gitlinks(repo, cont["sha"], [])
            prefix = sub[:-1]
            found = OrderedDict((k, v) for k, v in links.items() if k.startswith(prefix))
        else:
            found = gitlinks(repo, cont["sha"], [sub])
        if not found:
            pins.append(OrderedDict([("path", "%s/%s" % (container, sub)), ("container", container), ("sha", None),
                                     ("url", None), ("role", role), ("required_for_tt01", True),
                                     ("unresolved", "no gitlink in %s@%s" % (container, cont["sha"][:12]))]))
        for path, sha in found.items():
            full = "%s/%s" % (container, path)
            p = OrderedDict([("path", full), ("container", container), ("sha", sha), ("url", None), ("role", role),
                             ("required_for_tt01", True)])
            pins.append(p)
            by_path[full] = p
    return pins


def parse_gitmodules(text: str) -> Dict[str, str]:
    urls, path = {}, None
    for line in text.splitlines():
        m = re.match(r"\s*path\s*=\s*(\S+)", line)
        if m:
            path = m.group(1)
        m = re.match(r"\s*url\s*=\s*(\S+)", line)
        if m and path:
            urls[path] = m.group(1)
    return urls


def _show(repo: str, sha: str, path: str) -> Optional[str]:
    if not sha or not has_commit(ROOT / repo, sha):
        return None
    return git(["show", "%s:%s" % (sha, path)], ROOT / repo)


def plat_checks(pins: List[Dict]) -> Dict:
    sha = {p["path"]: p["sha"] for p in pins}
    cy, boom = sha.get("3rdparty/chipyard"), sha.get("3rdparty/chipyard/generators/boom")
    checks = OrderedDict()

    bob = _show("3rdparty/chipyard", cy, "generators/chipyard/src/main/scala/config/BobcatConfigs.scala") or ""
    ok = bool(boom) and "boom.common.WithNSmallBooms" in bob
    checks["PLAT-01"] = OrderedDict([
        ("title", "Single canonical CPU build source is 3rdparty/chipyard/generators/boom"),
        ("verdict", "PASS" if ok else "FAIL"),
        ("evidence", "chipyard@%s gitlink generators/boom=%s; BobcatConfigs.scala composes boom.common.WithNSmallBooms"
         % ((cy or "?")[:12], boom))])

    oce = sha.get("3rdparty/riscv-ocelot")
    checks["PLAT-02"] = OrderedDict([
        ("title", "3rdparty/riscv-ocelot is a read-only mirror fast-forward synced to generators/boom at releases"),
        ("verdict", "PASS" if oce and oce == boom else "DIVERGED"),
        ("evidence", "parent gitlink riscv-ocelot=%s, chipyard generators/boom=%s" % (oce, boom)),
        ("note", "DIVERGED is allowed between releases but every build must be attributed to generators/boom")])

    bad = [p["path"] for p in pins if p["sha"] is not None and not SHA40.match(p["sha"])]
    branches = re.findall(r"^\s*branch\s*=\s*(\S+)", (ROOT / ".gitmodules").read_text(encoding="utf-8"), re.M)
    checks["PLAT-03"] = OrderedDict([
        ("title", "Exact commit SHAs are pinned (gitlinks), never moving branch heads"),
        ("verdict", "PASS" if not bad and not branches else "FAIL"),
        ("evidence", "%d pins are 40-hex gitlink SHAs; parent .gitmodules branch keys: %s"
         % (sum(1 for p in pins if p["sha"]), branches or "none"))])

    missing = [p["path"] for p in pins if p["required_for_tt01"] and not p["sha"]]
    checks["PLAT-04"] = OrderedDict([
        ("title", "All required nested Chipyard dependency SHAs are recorded"),
        ("verdict", "PASS" if not missing else "FAIL"),
        ("evidence", "required nested pins resolved: %d; unresolved: %s"
         % (sum(1 for p in pins if p["required_for_tt01"] and p["sha"]), missing or "none"))])

    lic = OrderedDict()
    for repo in LICENSE_REPOS:
        s = sha.get(repo)
        names = git(["ls-tree", "--name-only", s], ROOT / repo) if s and has_commit(ROOT / repo, s) else None
        lic[repo] = sorted(n for n in (names or "").splitlines() if re.match(r"(?i)^(license|copying)", n))
    checks["PLAT-05"] = OrderedDict([
        ("title", "Upstream licenses preserved in the pinned trees"),
        ("verdict", "PASS" if all(lic.values()) else "FAIL"),
        ("evidence", lic)])

    mix = _show("3rdparty/chipyard/generators/boom", boom, "src/main/scala/common/config-mixins.scala") or ""
    have = [c for c in BOBCAT_CONFIGS if re.search(r"class %s extends Config" % c, bob)]
    ok = len(have) == len(BOBCAT_CONFIGS) and re.search(r"class WithVector\([^)]*vLen: Int", mix) is not None
    checks["PLAT-06"] = OrderedDict([
        ("title", "SZ330 corrective work preserved (VLEN=128..2048 Bobcat configs, parameterised WithVector)"),
        ("verdict", "PASS" if ok else "FAIL"),
        ("evidence", "BobcatConfigs.scala defines %s; boom config-mixins.scala WithVector(vLen) %s"
         % (have, "present" if "vLen: Int" in mix else "missing"))])
    checks["mapping_note"] = ("BUILD_REPRO_SPEC.md section 1 groups PLAT-01..06 under 'Single Canonical CPU Source'; "
                              "this per-ID split is the Phase-0 interpretation (reported as a spec issue).")
    return checks


def pin_state(p: Dict) -> Dict:
    path = ROOT / p["path"]
    st = OrderedDict([("checked_out", False), ("head", None), ("matches_pin", False), ("clean", None)])
    if p["sha"] and is_checkout(path):
        head = (git(["rev-parse", "HEAD"], path) or "").strip()
        changes = worktree_changes(path)
        st.update(checked_out=True, head=head, matches_pin=head == p["sha"], clean=changes == [])
    return st


def tt01(pins: List[Dict]) -> Dict:
    states = OrderedDict((p["path"], pin_state(p)) for p in pins)
    req = [p for p in pins if p["required_for_tt01"]]
    fail = [p["path"] for p in pins if states[p["path"]]["checked_out"]
            and not (states[p["path"]]["matches_pin"] and states[p["path"]]["clean"])]
    absent = [p["path"] for p in req if not states[p["path"]]["checked_out"]]
    verdict = "FAIL" if fail else ("BLOCKED" if absent else "PASS")
    return OrderedDict([("verdict", verdict), ("failing", fail), ("required_not_checked_out", absent),
                        ("pins", states)])


def build_lock() -> Dict:
    pins = collect_pins()
    snap = tt01(pins)
    return OrderedDict([
        ("lock_version", 1),
        ("generator", "scripts/check_sources.sh --write-lock"),
        ("spec", "BUILD_REPRO_SPEC.md sections 1-2 (PLAT-01..06, TT-01)"),
        ("pins", pins),
        ("plat_checks", plat_checks(pins)),
        ("tt01_snapshot", OrderedDict([("verdict", snap["verdict"]), ("failing", snap["failing"]),
                                       ("required_not_checked_out", snap["required_not_checked_out"])])),
    ])


def render(obj) -> str:
    return json.dumps(obj, indent=2) + "\n"


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--write-lock", action="store_true")
    ap.add_argument("--allow-dirty", action="store_true")
    args = ap.parse_args(argv)
    lock = build_lock()
    if args.write_lock:
        LOCK.write_text(render(lock), encoding="utf-8")
        print("check_sources: wrote %s (TT-01 snapshot %s)" % (LOCK.relative_to(ROOT), lock["tt01_snapshot"]["verdict"]))
        return 0

    errors = []
    if not LOCK.is_file():
        errors.append("contracts/source_lock.json missing (run scripts/check_sources.sh --write-lock)")
        frozen = None
    else:
        frozen = json.loads(LOCK.read_text(encoding="utf-8"))
        if [(p["path"], p["sha"]) for p in frozen["pins"]] != [(p["path"], p["sha"]) for p in lock["pins"]]:
            errors.append("source_lock.json pins differ from the current gitlinks (stale lock)")
        for pid, chk in lock["plat_checks"].items():
            if isinstance(chk, dict) and chk["verdict"] == "FAIL":
                errors.append("%s FAIL: %s" % (pid, chk["evidence"]))
    live = tt01(lock["pins"])
    errors += ["pin %s checked out but not at its pinned SHA, or has modified or untracked files" % p
               for p in live["failing"]]
    parent_changes = worktree_changes(ROOT)
    parent_clean = parent_changes == []
    if not parent_clean and not args.allow_dirty:
        errors.append("parent working tree is not clean (modified or untracked files): %s"
                      % ("git status failed" if parent_changes is None else "; ".join(parent_changes[:10])))
    verdict = "FAIL" if errors else live["verdict"]
    report = OrderedDict([("verdict", verdict), ("errors", errors), ("parent_clean", parent_clean),
                          ("allow_dirty", args.allow_dirty), ("tt01", live),
                          ("plat_checks", lock["plat_checks"])])
    REPORT.parent.mkdir(parents=True, exist_ok=True)
    REPORT.write_text(render(report), encoding="utf-8")
    for e in errors:
        print("check_sources: ERROR %s" % e, file=sys.stderr)
    if verdict == "BLOCKED":
        print("check_sources: BLOCKED, required pins not checked out: %s" % ", ".join(live["required_not_checked_out"]))
    print("check_sources: %s (%d pins, report %s)" % (verdict, len(lock["pins"]), REPORT.relative_to(ROOT)))
    return {"PASS": 0, "FAIL": 1, "BLOCKED": 2}[verdict]


if __name__ == "__main__":
    os.environ.setdefault("GIT_OPTIONAL_LOCKS", "0")
    sys.exit(main())
