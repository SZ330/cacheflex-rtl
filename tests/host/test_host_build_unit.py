"""HOST-001..004: the C/C++ host library builds warning-free with gcc-toolset-14, its registry-derived
header matches contracts/interface_registry.json, and the mock-device C unit tests (HREG-01..13 register
model, DMA rules, run protocol, manifests, receipt policy) and the C++ API check pass."""

import hashlib
import os
import subprocess

import pytest

import u50_harness as h


def _unit_names():
    try:
        b = h.build()
    except RuntimeError:
        return ["<build failed>"]
    r = subprocess.run([str(b["bin"] / "test_u50_unit"), "--list"], capture_output=True, text=True)
    return r.stdout.split() or ["<no unit tests listed>"]


def test_build_tools_and_generated_header():
    b = h.build()
    for t in h.TOOLS:
        p = b["bin"] / ("u50-%s" % t)
        assert p.exists() and os.access(str(p), os.X_OK), p
    gen = (b["dir"] / "gen" / "u50_registry_gen.h").read_text()
    reg_sha = hashlib.sha256((h.CONTRACTS / "interface_registry.json").read_bytes()).hexdigest()
    assert '#define U50_GEN_REGISTRY_FILE_SHA256 "%s"' % reg_sha in gen
    for reg in h.REG["host_registers"]["registers"]:  # every HREG-MAP-1 register comes from the registry
        assert 'X("%s", %su, "%s")' % (reg["name"], reg["offset"], reg["access"]) in gen


@pytest.mark.parametrize("name", _unit_names())
def test_c_unit(name, tmp_path):
    b = h.build()
    r = subprocess.run([str(b["bin"] / "test_u50_unit"), name], capture_output=True, text=True, timeout=300,
                       env=h.tool_env(tmp_path, {"TMPDIR": str(tmp_path)}))
    assert r.returncode == 0 and ("PASS %s" % name) in r.stdout, r.stdout + r.stderr


def test_cxx_api(tmp_path):
    b = h.build()
    r = subprocess.run([str(b["bin"] / "test_u50_cxx")], capture_output=True, text=True, timeout=60,
                       env=h.tool_env(tmp_path))
    assert r.returncode == 0 and "cxx ok" in r.stdout, r.stdout + r.stderr
