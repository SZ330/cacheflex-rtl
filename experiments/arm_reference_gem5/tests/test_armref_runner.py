"""arm-reference-rerun entry point: honest BLOCKED end-to-end, immutability, CLI, published evidence."""

import json
import os
import subprocess
import sys

import pytest

from armref_testlib import EXP_DIR, blocked_env, manifest, needs_ae  # noqa: F401 (pytest fixtures)
from armref import grid, paths, receipts, runner

pytestmark = needs_ae
CLI = EXP_DIR / "armref_cli.py"
SCRIPT = EXP_DIR / "run_reference.sh"


@pytest.fixture(scope="module")
def blocked_run(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("blocked")
    env = blocked_env(tmp)
    env.pop("PYTHONPATH", None)
    p = subprocess.run(["bash", str(SCRIPT), "--jobs", "16", "--out-root", str(tmp / "out"),
                        "--publish", str(tmp / "published"), "--run-id", "blocked-run"],
                       cwd=str(paths.REPO_ROOT), env=env, capture_output=True, text=True, timeout=900)
    run_dirs = sorted((tmp / "out").glob("*/blocked-run/arm_reference"))
    return p, (run_dirs[0] if run_dirs else None), tmp


def test_missing_prerequisites_yield_blocked_exit_2(blocked_run, manifest):
    p, run_dir, _tmp = blocked_run
    assert p.returncode == 2, p.stdout + p.stderr
    assert "exceeds the -j8 server-safety cap" in p.stderr
    assert run_dir is not None and receipts.validate_run_dir(run_dir, manifest) == []
    g = json.loads((run_dir / "manifest.json").read_text())
    assert g["status"] == "BLOCKED" and g["test_id"] == "G4" and g["config"]["jobs"] == 8
    assert g["correctness"]["verdict"] == "NOT_RUN" and g["measurements"]["counters"]["cells_blocked"] == 191
    reasons = " ".join(b["reason"] for b in g["blockers"])
    assert "python" in reasons and "aarch64_gcc" in reasons and "qemu" in reasons
    assert any("run_all.sh -j 8 was not launched" in b["reason"] for b in g["blockers"])
    for b in g["blockers"]:
        assert all(b[k] for k in ("reason", "prerequisite", "evidence", "next_action"))
    kinds = {a["kind"] for a in g["artifacts"]}
    assert {"preflight", "probe_log", "cell_manifest"} <= kinds
    cells = list(run_dir.glob("cells/*/*.json"))
    assert len(cells) == 191
    assert {json.loads(c.read_text())["status"] for c in cells} == {"BLOCKED"}


def test_blocked_run_never_builds_or_replots(blocked_run):
    _p, run_dir, tmp = blocked_run
    assert not (run_dir / "logs").exists() and not (run_dir / "evidence").exists()
    assert not (tmp / "work").exists()
    summary = (run_dir / "SUMMARY.md").read_text()
    assert "**BLOCKED**" in summary and "reproduce.sh` re-plotting" in summary
    assert paths.git(["status", "--porcelain", "--untracked-files=all"], cwd=paths.AE_DIR) == ""


def test_blocked_run_is_published_and_validates_via_cli(blocked_run):
    p, _run_dir, tmp = blocked_run
    pub = tmp / "published" / "blocked-run"
    assert pub.is_dir() and "published ->" in p.stdout
    out = subprocess.run([sys.executable, "-I", str(CLI), "validate", str(pub)], capture_output=True, text=True)
    assert out.returncode == 0 and "ACCEPTED (G4 BLOCKED, 191 cell receipts)" in out.stdout, out.stdout
    for receipt in [pub / "manifest.json", next(pub.glob("cells/layer/*.json"))]:
        r = subprocess.run([sys.executable, "-I", str(paths.REPO_ROOT / "contracts" / "validate_receipt.py"),
                            "--expected-environment", "arm_reference_gem5", str(receipt)], capture_output=True, text=True)
        assert r.returncode == 0, r.stdout
        r = subprocess.run([sys.executable, "-I", str(paths.REPO_ROOT / "contracts" / "validate_receipt.py"),
                            "--expected-environment", "rtl_sim", str(receipt)], capture_output=True, text=True)
        assert r.returncode == 1


def test_runs_are_immutable(blocked_run, manifest):
    _p, _run_dir, tmp = blocked_run
    lines = []
    rc = runner.run(["armref"], tmp / "out", 8, run_id="blocked-run", env=blocked_env(tmp), log=lines.append,
                    preflight_fn=lambda *a, **k: pytest.fail("preflight must not run over an existing run"))
    assert rc == 1 and any("immutable" in line for line in lines)
    rc = runner.run(["armref"], tmp / "out2", 8, run_id="blocked-run", publish=tmp / "published",
                    env=blocked_env(tmp), log=lines.append,
                    preflight_fn=lambda *a, **k: pytest.fail("preflight must not run over a published run"))
    assert rc == 1


def test_drifted_manifest_refuses_to_run(tmp_path, monkeypatch, manifest):
    bad = json.loads(grid.dumps(manifest))
    bad["cells"].pop()
    path = tmp_path / "manifest.json"
    path.write_text(json.dumps(bad))
    monkeypatch.setattr(paths, "MANIFEST_PATH", path)
    lines = []
    rc = runner.run(["armref"], tmp_path / "out", 8, log=lines.append,
                    preflight_fn=lambda *a, **k: pytest.fail("must not reach preflight"))
    assert rc == 1 and any("MANIFEST" in line for line in lines)
    assert not (tmp_path / "out").exists()


def test_cli_manifest_check_and_parse_comparator(tmp_path):
    out = subprocess.run([sys.executable, "-I", str(CLI), "manifest", "--check"], capture_output=True, text=True)
    assert out.returncode == 0 and "manifest OK: 191 cells" in out.stdout, out.stderr
    log = tmp_path / "cmp.log"
    log.write_text("RESULT COMPARISON PASSED: limit=5% (structure and cell identities matched exactly)\n")
    out = subprocess.run([sys.executable, "-I", str(CLI), "parse-comparator", str(log), "--exit-code", "0"],
                         capture_output=True, text=True)
    assert out.returncode == 1 and '"INVALID"' in out.stdout     # no [CHECK] lines: not a PASS


def test_published_results_validate(manifest):
    runs = [d for d in sorted(paths.RESULTS_DIR.glob("*")) if (d / "manifest.json").is_file()]
    for d in runs:
        assert receipts.validate_run_dir(d, manifest) == [], d
        g = json.loads((d / "manifest.json").read_text())
        assert g["environment"] == "arm_reference_gem5" and g["classification"] == "REFERENCE_REPRODUCTION"
        assert g["status"] in ("PASS", "FAIL", "BLOCKED")
        if g["status"] == "PASS":      # a published PASS must be a fresh rerun with comparator evidence on disk
            assert (d / "logs" / "comparator.log").is_file() and (d / "evidence").is_dir()
