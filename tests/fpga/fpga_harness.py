"""Shared helpers for the tests/fpga suite (fpga/u50: U50 platform shell RTL, Verilator suites, XDC audit,
Vivado flow receipts).  Kept out of conftest.py so the repository-level `from conftest import ...` users
are never shadowed.

The Verilator suites are built once per pytest process through fpga/u50/scripts/run_tb.py (work
directories under $TMPDIR, at most OCELOT_JOBS <= 8 compiler processes) and each build's binary runs all
of its tests once; the per-test pytest cases then read that cached result.
"""

import importlib.util
import json
import os
import pathlib
import subprocess
import sys

REPO_ROOT = pathlib.Path(__file__).resolve().parents[2]
U50 = REPO_ROOT / "fpga" / "u50"
SCRIPTS = U50 / "scripts"
# committed Vivado / board receipts; CF_U50_EVIDENCE points the suite at another run tree (flow bring-up)
EVIDENCE = pathlib.Path(os.environ.get("CF_U50_EVIDENCE") or U50 / "evidence")
# receipts of the Phase 4 kernels, their links and their on-card tests; the runs before them are in EVIDENCE
PHASE4 = REPO_ROOT / "results" / "phase4"
CONTRACTS = REPO_ROOT / "contracts"
if str(CONTRACTS) not in sys.path:
    sys.path.insert(0, str(CONTRACTS))

os.environ.setdefault("TMPDIR", "/workspace/tmp")


def load_script(name: str):
    """import fpga/u50/scripts/<name>.py as a module (they are CLI scripts, not a package)."""
    spec = importlib.util.spec_from_file_location("cf_u50_" + name, SCRIPTS / (name + ".py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


run_tb = load_script("run_tb")
flow = load_script("run_u50_flow")

_RESULTS: dict = {}
_BUILD_ERROR: list = []


def _build_all():
    if _RESULTS or _BUILD_ERROR:
        return
    try:
        run_tb.build_many(list(run_tb.BUILDS))
    except RuntimeError as e:
        _BUILD_ERROR.append(str(e))


def unit_cases():
    """[(build, test)] for every Verilator build configuration and every test it lists."""
    _build_all()
    if _BUILD_ERROR:
        return [("<build failed>", "<build failed>")]
    cases = []
    for b in run_tb.BUILDS:
        for t in run_tb.list_tests(b):
            cases.append((b, t))
    return cases


def unit_result(build: str, test: str) -> str:
    """the 'PASS <test>' / 'FAIL <test>: ...' line of one test (each build runs 'all' once)."""
    _build_all()
    if _BUILD_ERROR:
        raise AssertionError(_BUILD_ERROR[0])
    if build not in _RESULTS:
        r = run_tb.run(build, "all", timeout=1800)
        lines = {}
        for ln in r.stdout.splitlines():
            parts = ln.split(None, 2)
            if len(parts) >= 2 and parts[0] in ("PASS", "FAIL"):
                lines[parts[1].rstrip(":")] = ln
        if r.returncode not in (0, 1):
            lines["<crash>"] = "exit %d: %s" % (r.returncode, (r.stdout + r.stderr)[-3000:])
        _RESULTS[build] = lines
    res = _RESULTS[build]
    return res.get(test) or res.get("<crash>") or "missing result for %s/%s" % (build, test)


def evidence_manifests():
    roots = (EVIDENCE,) if os.environ.get("CF_U50_EVIDENCE") else (EVIDENCE, PHASE4)
    return sorted(p for d in roots if d.is_dir() for p in d.rglob("manifest.json"))


def newest_run(kind: str) -> pathlib.Path:
    """the latest committed run directory <date>/<stamp>-<kind>*, of either tree"""
    return max((p for d in (EVIDENCE, PHASE4) for p in d.glob("*/*-%s*" % kind)), key=lambda p: p.name)


def newest_soc_receipt(test_id: str) -> pathlib.Path:
    """the latest committed receipt of this build step of the BL VLEN 128 kernel"""
    return max((p for p in evidence_manifests() if p.parts[-3:-1] == ("OcelotReference128", test_id) and "-u50-soc-r" in p.parts[-4]),
               key=lambda p: p.parts[-4])


def load(p: pathlib.Path) -> dict:
    return json.loads(p.read_text())


def run_py(args, **kw):
    return subprocess.run([sys.executable] + [str(a) for a in args], capture_output=True, text=True, **kw)
