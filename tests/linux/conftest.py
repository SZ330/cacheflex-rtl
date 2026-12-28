"""Fixtures for the Phase-3 guest Linux suite (scripts/check_linux.sh runs tests/linux strictly).

Everything here is host-only and fast: the guest C sources that carry policy or numerics
(driver policy core, FP16 conversion, scalar GEMM / attention engine) are compiled natively
with the host compiler and checked against the cforacle reference; the RTL boot evidence
itself is checked through the published results/phase3 receipts.
"""
import os
import pathlib
import shutil
import subprocess
import sys

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[2]
P3_SCRIPTS = ROOT / "experiments/phase3_linux/scripts"
for p in (ROOT / "tests/oracle", P3_SCRIPTS, ROOT / "linux/scripts"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))


def _host_cc():
    for cc in (os.environ.get("P3_HOSTCC"), "/opt/rh/gcc-toolset-14/root/usr/bin/gcc", shutil.which("gcc"),
               shutil.which("cc")):
        if cc and os.path.exists(cc):
            return cc
    return None


@pytest.fixture(scope="session")
def host_cc():
    cc = _host_cc()
    if cc is None:
        pytest.fail("no host C compiler (gcc) found: the guest C policy/numerics sources cannot be checked")
    return cc


@pytest.fixture(scope="session")
def host_build(host_cc, tmp_path_factory):
    """compile(name, sources, extra_flags) -> path of a native executable built from guest sources."""
    d = tmp_path_factory.mktemp("hostbuild")

    def compile_(name, sources, flags=()):
        exe = d / name
        cc = host_cc
        if flags and flags[0].startswith("CC="):
            cc, flags = flags[0][3:], flags[1:]
        argv = [cc, "-std=gnu11", "-O1", "-g", "-Wall", "-Wextra", "-Werror", "-D_GNU_SOURCE",
                "-I", str(ROOT / "sw/linux/include"), "-I", str(ROOT / "contracts/generated"),
                "-I", str(ROOT / "linux/driver"), *flags, "-o", str(exe), *[str(ROOT / s) for s in sources], "-lm"]
        r = subprocess.run(argv, capture_output=True, text=True)
        assert r.returncode == 0, "host build of %s failed:\n%s\n%s" % (name, " ".join(argv), r.stderr[-4000:])
        return exe

    return compile_


@pytest.fixture(scope="session")
def asan_flags(host_cc, tmp_path_factory):
    """AddressSanitizer flags when the host compiler can link them (gcc-toolset-14 ships no libasan)."""
    d = tmp_path_factory.mktemp("asanprobe")
    (d / "t.c").write_text("int main(void) { return 0; }\n")
    flags = ["-fsanitize=address", "-fno-omit-frame-pointer"]
    r = subprocess.run([host_cc, *flags, "-o", str(d / "t"), str(d / "t.c")], capture_output=True)
    if r.returncode == 0 and subprocess.run([str(d / "t")]).returncode == 0:
        return flags
    for cc in ("/usr/bin/gcc",):
        if cc != host_cc and os.path.exists(cc):
            r = subprocess.run([cc, *flags, "-o", str(d / "t"), str(d / "t.c")], capture_output=True)
            if r.returncode == 0 and subprocess.run([str(d / "t")]).returncode == 0:
                return ["CC=" + cc, *flags]
    return []


def run_exe(argv, timeout=120, env=None):
    r = subprocess.run([str(a) for a in argv], capture_output=True, text=True, timeout=timeout, env=env)
    return r
