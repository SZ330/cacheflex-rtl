"""Identity of the RV64 Linux guest cross-toolchain against its pins (linux/toolchain.lock.json).

The toolchain is five unpacked packages of a conda package cache (BUILD_REPRO_SPEC.md section 4).
identify() hashes what is on this host and compares it with the pins.  bundle.py refuses to build
with anything else and records the result in the bundle manifest; scripts/lib/host_probe.py reports
it in check-host.  Only the standard library is used and nothing is installed.
"""
import hashlib
import json
import pathlib

LOCK = pathlib.Path(__file__).resolve().parents[1] / "toolchain.lock.json"


def sha256(p: pathlib.Path) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def load_lock(path=LOCK) -> dict:
    return json.loads(pathlib.Path(path).read_text())


def package_dir(pkg: dict) -> str:
    return "%s-%s-%s" % (pkg["name"], pkg["version"], pkg["build"])


def library_dirs(lock: dict, pkgs) -> list:
    """the directories LD_LIBRARY_PATH needs, in the order of the lock"""
    return [str((pathlib.Path(pkgs) / p["library"]["path"]).parent) for p in lock["packages"] if "library" in p]


def identify(pkgs, lock=None) -> dict:
    """{ok, problems, compiler, packages}: the pins with their paths on this host, and every difference.

    The unpacked package must carry the pinned identity in conda's own record.  The archive is hashed
    too while the cache still has it ("archive_verified").
    """
    lock = lock or load_lock()
    pkgs = pathlib.Path(pkgs)
    problems = []

    def check(rel, want) -> str:
        p = pkgs / rel
        if not p.is_file():
            problems.append("%s is missing" % p)
        elif sha256(p) != want:
            problems.append("%s differs from its pinned sha256" % p)
        return str(p)

    cc = lock["compiler"]
    compiler = dict(cc, path=check(cc["path"], cc["sha256"]))
    packages = []
    for pkg in lock["packages"]:
        d = pkgs / package_dir(pkg)
        want = {"name": pkg["name"], "version": pkg["version"], "build": pkg["build"], "sha256": pkg["archive_sha256"]}
        try:
            rec = json.loads((d / "info/repodata_record.json").read_text())
            problems += ["%s: %s is %s, pinned %s" % (d, k, rec.get(k), v) for k, v in want.items() if rec.get(k) != v]
        except (OSError, ValueError):
            problems.append("%s: no conda package record" % d)
        ent = {k: v for k, v in pkg.items() if k != "library"}
        ent["archive_verified"] = (pkgs / pkg["archive"]).is_file()
        if ent["archive_verified"]:
            check(pkg["archive"], pkg["archive_sha256"])
        if "library" in pkg:
            lib = pkg["library"]
            ent["library"] = dict(lib, path=check(lib["path"], lib["sha256"]))
        packages.append(ent)
    return {"ok": not problems, "problems": problems, "compiler": compiler, "packages": packages}
