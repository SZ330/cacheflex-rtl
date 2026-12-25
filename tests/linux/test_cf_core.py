"""/dev/cacheflex policy core (linux/driver/cf_core.c) on the host: the exact C the kernel module
links, exercised by tests/linux/cf_core_unit.c under AddressSanitizer (OSK-T01..T10 policy:
ABI version, ioctl error precedence ABI-LNX-04, geometry, quotas, cross-process way isolation,
handle generations, copy bounds)."""
import re

from conftest import run_exe


def test_cf_core_unit(host_build, asan_flags):
    exe = host_build("cf_core_unit", ["tests/linux/cf_core_unit.c", "linux/driver/cf_core.c"], flags=asan_flags)
    r = run_exe([exe], env={"ASAN_OPTIONS": "detect_leaks=1:abort_on_error=0"})
    out = r.stdout + r.stderr
    assert r.returncode == 0, out[-4000:]
    assert re.search(r"^PASS: 0 failure\(s\)$", r.stdout, re.M), out[-2000:]
    assert len(re.findall(r"^ok   ", r.stdout, re.M)) >= 60, out[-2000:]
    assert not re.search(r"^FAIL ", r.stdout, re.M), out[-2000:]
