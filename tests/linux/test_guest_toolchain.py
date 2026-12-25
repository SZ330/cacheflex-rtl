"""Guest Linux cross-toolchain pins (BUILD_REPRO_SPEC.md section 4, LNX-023): linux/toolchain.lock.json is the one source for
the build (linux/env.sh, bundle.py) and for check-host, and says the same as contracts/decision_log.md R13.

Host independent: the checks run on a small fake package cache.  What is installed here is check-host's business.
"""
import hashlib
import json
import re
import subprocess
import types

import bundle
import guest_toolchain as G
import pytest
from conftest import ROOT

LOCK = G.load_lock()


def sha(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


@pytest.fixture
def cache(tmp_path):
    """(package cache, lock) with the lock's layout and tiny files"""
    lock = json.loads(json.dumps(LOCK))
    pkgs = tmp_path / "pkgs"

    def put(rel, data):
        p = pkgs / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)
        return sha(data)

    lock["compiler"]["sha256"] = put(lock["compiler"]["path"], b"gcc")
    for p in lock["packages"]:
        p["archive_sha256"] = put(p["archive"], p["archive"].encode())
        put(G.package_dir(p) + "/info/repodata_record.json", json.dumps(
            {"name": p["name"], "version": p["version"], "build": p["build"], "sha256": p["archive_sha256"]}).encode())
        if "library" in p:
            p["library"]["sha256"] = put(p["library"]["path"], p["name"].encode())
    return pkgs, lock


def test_identify_accepts_the_pinned_cache(cache):
    pkgs, lock = cache
    r = G.identify(pkgs, lock)
    assert r["ok"] and not r["problems"]
    assert [p["name"] for p in r["packages"]] == ["riscv-tools", "mpfr", "gmp", "mpc", "flex"]
    assert all(p["archive_verified"] for p in r["packages"])
    (pkgs / lock["packages"][0]["archive"]).unlink()    # conda may drop the archive; its hash is in the package record
    r = G.identify(pkgs, lock)
    assert r["ok"] and not r["packages"][0]["archive_verified"]


@pytest.mark.parametrize("what", ["compiler", "library", "archive", "record", "missing"])
def test_identify_reports_every_difference(cache, what):
    pkgs, lock = cache
    mpfr = lock["packages"][1]
    rec = pkgs / G.package_dir(mpfr) / "info/repodata_record.json"
    if what == "compiler":
        (pkgs / lock["compiler"]["path"]).write_bytes(b"another gcc")
    elif what == "library":
        (pkgs / mpfr["library"]["path"]).write_bytes(b"another mpfr")
    elif what == "archive":
        (pkgs / mpfr["archive"]).write_bytes(b"another archive")
    elif what == "record":
        rec.write_text(json.dumps(dict(json.loads(rec.read_text()), version="4.2.0")))
    else:
        (pkgs / mpfr["library"]["path"]).unlink()
    r = G.identify(pkgs, lock)
    assert not r["ok"] and len(r["problems"]) == 1, r["problems"]
    assert ("riscv64-unknown-linux-gnu-gcc" if what == "compiler" else "mpfr") in r["problems"][0]


def test_bundle_refuses_another_toolchain(cache, monkeypatch):
    pkgs, lock = cache
    monkeypatch.setattr(G, "load_lock", lambda *a: lock)
    cross = str(pkgs / lock["compiler"]["path"])[:-len("gcc")]
    ctx = types.SimpleNamespace(env={"P3_CONDA_PKGS": str(pkgs)}, cross=cross)
    assert set(bundle.guest_toolchain_identity(ctx)) == {"compiler", "packages"}
    with pytest.raises(SystemExit, match="P3_CROSS selects /usr/bin/riscv64-linux-gnu-gcc"):
        bundle.guest_toolchain_identity(types.SimpleNamespace(env=ctx.env, cross="/usr/bin/riscv64-linux-gnu-"))
    (pkgs / lock["compiler"]["path"]).write_bytes(b"another gcc")
    with pytest.raises(SystemExit, match="differs from its pinned sha256"):
        bundle.guest_toolchain_identity(ctx)


def test_check_host_reports_a_missing_or_broken_toolchain_as_blocked(cache, tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT / "scripts/lib"))
    import host_probe
    t = host_probe.probe_linux_gcc(tmp_path, str(tmp_path / "no-cache"))
    assert not t["present"] and not t["ok"] and "is missing" in t["blocked_reason"]
    pkgs, lock = cache
    monkeypatch.setattr(G, "load_lock", lambda *a: lock)
    t = host_probe.probe_linux_gcc(tmp_path, str(pkgs))     # every hash matches, but this "gcc" does not run
    assert t["present"] and not t["ok"] and "does not compile" in t["blocked_reason"]
    assert t["kind"] in host_probe.BLOCKED_KINDS and "core" not in host_probe.BLOCKED_KINDS


def test_env_sh_selects_the_pinned_packages(tmp_path):
    out = subprocess.run(["bash", "-c", 'source "$1" && printf "%s\\n" "$P3_CROSS" "$P3_TC_LIBS"', "_", str(ROOT / "linux/env.sh")],
                         env={"PATH": "/usr/bin:/bin", "P3_CONDA_PKGS": "/pkgs", "P3_OUT": str(tmp_path),
                              "TMPDIR": "/workspace/tmp"}, capture_output=True, text=True, check=True).stdout.split()
    assert out[0] + "gcc" == "/pkgs/" + LOCK["compiler"]["path"]
    assert out[1].split(":") == G.library_dirs(LOCK, "/pkgs")


def test_lock_says_the_same_as_the_decision_log():
    r13 = (ROOT / "contracts/decision_log.md").read_text().split("\n## R13", 1)[1]
    pins = [LOCK["compiler"]["sha256"]] + [p["archive_sha256"] for p in LOCK["packages"]]
    pins += [p["library"]["sha256"] for p in LOCK["packages"] if "library" in p]
    assert len(set(pins)) == 10 and all(re.fullmatch(r"[0-9a-f]{64}", p) for p in pins)
    assert not [p for p in pins if p not in r13]
    for p in LOCK["packages"]:
        assert p["version"] in r13 and p["build"] in r13, p["name"]


def test_kernel_build_number_is_pinned(tmp_path):
    """a clean output directory gives the "#7" of the qualified Image, and one linked with another number links again"""
    b = tmp_path / "linux"
    seen = []

    def kmake(step, *targets, append=False):
        if "Image" in targets:
            seen.append(((b / ".version").read_text(), (b / "vmlinux").exists()))
            (b / "include/generated").mkdir(parents=True, exist_ok=True)
            (b / "include/generated/utsversion.h").write_text('#define UTS_VERSION "#%d @1"\n' % (int(seen[-1][0]) + 1))
            (b / "arch/riscv/boot").mkdir(parents=True, exist_ok=True)
            (b / "arch/riscv/boot/Image").write_bytes(b"image")
            (b / "vmlinux").write_bytes(b"elf")

    ctx = types.SimpleNamespace(build=tmp_path, kmake=kmake)
    bundle.step_kernel(ctx)
    bundle.step_kernel(ctx)
    (b / "include/generated/utsversion.h").write_text('#define UTS_VERSION "#1 @1"\n')
    bundle.step_kernel(ctx)
    assert seen == [("6\n", False), ("6\n", True), ("6\n", False)]


def test_provenance_record_matches_the_published_manifests_and_the_pins():
    """results/phase3/toolchain_provenance.json: the packages behind receipts written before the pins"""
    rec = json.loads((ROOT / "results/phase3/toolchain_provenance.json").read_text())
    for p in rec["published_manifests"].values():
        assert sha((ROOT / p).read_bytes()) == rec["bundle_manifest_sha256"], p
    q = json.loads((ROOT / rec["published_manifests"]["128"]).read_text())
    new = (ROOT / rec["rebuild"]["manifest"]).read_bytes()
    assert sha(new) == rec["rebuild"]["manifest_sha256"]
    new = json.loads(new)
    assert q["toolchains"]["linux_gnu_gcc"]["components"]["gcc"]["sha256"] == LOCK["compiler"]["sha256"]
    assert rec["packages"] == new["toolchains"]["conda"]
    assert [p["archive_sha256"] for p in rec["packages"]["packages"]] == [p["archive_sha256"] for p in LOCK["packages"]]
    same = {k: v["sha256"] == new["artifacts"][k]["sha256"] for k, v in q["artifacts"].items()}
    assert same == rec["rebuild"]["artifacts_identical"]
    assert [k for k, ok in same.items() if not ok] == ["opensbi_fw_payload"]
    assert q["user_elves_sha256"] == new["user_elves_sha256"] and rec["rebuild"]["user_elves_identical"]
