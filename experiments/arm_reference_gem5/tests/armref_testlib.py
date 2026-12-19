"""Shared fixtures and helpers for the G4 harness suite (self-contained; never builds or runs gem5).

Deliberately not a conftest.py: the repository's tests/conftest.py is imported as the top-level module
"conftest", and a second one would shadow it when both suites run in one pytest session.  Test modules
import the fixtures below by name."""

import collections
import copy
import functools
import pathlib
import sys

import pytest

EXP_DIR = pathlib.Path(__file__).resolve().parent.parent
if str(EXP_DIR) not in sys.path:
    sys.path.insert(0, str(EXP_DIR))

from armref import comparator, grid, paths, receipts, runner  # noqa: E402

AE_READY = paths.ae_head() is not None
needs_ae = pytest.mark.skipif(not AE_READY, reason="3rdparty/cacheflex-ae is not initialised in this checkout")

PASSED_LOG = "".join("[CHECK] %s: %d values, worst=%.3f%%\n" % (f, 10 + i, 0.25 * i)
                     for i, f in enumerate(comparator.DATA_FILES)) + \
    "RESULT COMPARISON PASSED: limit=5% (structure and cell identities matched exactly)\n"
FAILED_LOG = "".join("[CHECK] %s: 10 values, worst=7.500%%\n" % f for f in comparator.DATA_FILES) + \
    "FAIL: fig7_data.json/W5: expected 1, got 1.075; relative error 7.500% exceeds 5%\n" \
    "RESULT COMPARISON FAILED: 1 difference(s), limit=5%\n"
CHECKSUM_BASE = {"CHECKSUM_LOGICAL": 50.0, "CHECKSUM_LOGICAL_L1": 100.0, "CHECKSUM_LOGICAL_WEIGHTED_L1": 150.0}
STATS_BLOCK = ("---------- Begin Simulation Statistics ----------\n"
               "simSeconds                                   0.001000                       # (Second)\n"
               "system.cpu.numCycles                         2500000                       # (Cycle)\n"
               "%s"
               "---------- End Simulation Statistics   ----------\n\n")


@pytest.fixture(scope="session")
def manifest():
    return grid.load_manifest()


@pytest.fixture()
def fresh_manifest(manifest):
    return copy.deepcopy(manifest)


def write_fake_cell(root: pathlib.Path, cell, spm_reads=None, checksum_scale=1.0, crash=False, sve=None,
                    blocks=2, exit_line=True, extra_log=""):
    """Synthetic gem5 output in the layout the pinned run.sh scripts produce (config.ini, stats.txt, log)."""
    d = root / cell["result_dir"]
    d.mkdir(parents=True, exist_ok=True)
    q = cell["sve_vl_quadwords"] if sve is None else sve
    (d / "config.ini").write_text("[root]\ntype=Root\n\n[system.cpu.isa]\nsve_vl_se=%d\ntype=ArmISA\n\n"
                                  "[system.cpu.workload]\ncmd=%s %s\n" % (q, cell["binary"], cell["args"]))
    reads = (1000 if cell["uses_spm"] else 0) if spm_reads is None else spm_reads
    stat = "system.l2.spmReads                            %d                       # (Count)\n" % reads \
        if (cell["uses_spm"] or reads) else ""
    (d / "stats.txt").write_text((STATS_BLOCK % stat) * blocks)
    log = "command line: gem5.opt --outdir=%s se.py -c %s\n" % (d, cell["binary"])
    for k in cell["checksum_keys"]:
        log += "  %s: %.9f\n" % (k, CHECKSUM_BASE[k] * checksum_scale)
    if crash:
        log += "panic: something went wrong\n"
    log += extra_log
    if exit_line:
        log += "Exiting @ tick 4769433200 because exiting with last active thread context\n"
    (d / ("stdout.txt" if cell["suite"] == "alternatives" else "stdout.log")).write_text(log)
    return d


def fake_stage(ae_sha, dest, log, manifest=None):
    """Staged copy containing the pinned bytes of every file the harness checks (read from git objects)."""
    dest.mkdir(parents=True)
    for f in grid.UNMODIFIED_FILES:
        p = dest / f
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(paths.ae_blob(f, ae_sha))
    log.write_text("fake stage of %s\n" % ae_sha)
    return 0


class FakeSteps:
    """Stands in for gem5 builds and run_all.sh: writes synthetic per-cell outputs and a comparator log."""

    def __init__(self, manifest, comparator_text=PASSED_LOG, comparator_rc=0, run_all_rc=0, mutate=None,
                 fail_step=None):
        self.manifest = manifest
        self.comparator_text = comparator_text
        self.comparator_rc = comparator_rc
        self.run_all_rc = run_all_rc
        self.mutate = mutate or {}
        self.fail_step = fail_step
        self.calls = []

    def __call__(self, name, argv, cwd, env, log, timeout):
        self.calls.append((name, list(argv)))
        log.parent.mkdir(parents=True, exist_ok=True)
        if name == self.fail_step:
            log.write_text("$ %s\nerror: simulated failure\n" % " ".join(argv))
            return 1
        if name == "build_gem5":
            gem5 = cwd / "build" / "ARM" / "gem5.opt"
            gem5.parent.mkdir(parents=True, exist_ok=True)
            gem5.write_bytes(b"fake gem5")
        if name == "run_all":
            staged = cwd
            for c in self.manifest["cells"]:
                write_fake_cell(staged, c, **self.mutate.get(c["cell_id"], {}))
            log.write_text("$ bash run_all.sh -j 8\n...\n" + (self.comparator_text if self.run_all_rc == 0 else "") +
                           "DONE\n")
            return self.run_all_rc
        if name == "comparator":
            log.write_text(self.comparator_text)
            return self.comparator_rc
        log.write_text("$ %s\n[ok]\n" % " ".join(argv))
        return 0


def ok_preflight(work_root):
    return collections.OrderedDict([
        ("schema", "armref-preflight/1"), ("timestamp_utc", "2026-12-19T00:00:00Z"), ("host", "test"), ("jobs", 8),
        ("locations", {"home": str(work_root), "tools_dir": str(work_root / "tools"), "venv": str(work_root / "venv"),
                       "work_root": str(work_root)}),
        ("ae_sha", paths.source_lock_pin()), ("ok", True), ("probes", []), ("blockers", []),
        ("selected", {"python": "/usr/bin/python3.11", "python_config": None, "venv_python": "/x/venv/bin/python3",
                      "host_gcc": {"dir": "/opt/rh/gcc-toolset-14/root/usr/bin", "gcc": "gcc", "gxx": "g++",
                                   "version": "14.2.1"},
                      "cross_tc": {"root": "/x/tc", "gxx": "/x/tc/bin/aarch64-none-linux-gnu-g++", "version": "15.2.1"},
                      "qemu": {"path": "/x/qemu-aarch64-static", "version": "qemu-aarch64 version 7.2.0"}})])


def run_fake(tmp_path, manifest, steps, run_id="test-run"):
    """runner.run() with an all-present preflight and fake build/run steps; returns (rc, run_dir, log lines)."""
    lines = []
    work = tmp_path / "work"
    execute = functools.partial(runner.execute, step=steps, stage=fake_stage,
                                wire=lambda staged, pre: pathlib.Path("/x/venv/bin/python3"),
                                step_env=lambda staged, pre, jobs: {})
    rc = runner.run(["armref", "run"], tmp_path / "out", 8, run_id=run_id,
                    env={"ARMREF_WORK_ROOT": str(work)},
                    preflight_fn=lambda probe_dir, jobs, env: ok_preflight(work),
                    execute_fn=execute, log=lines.append)
    run_dirs = sorted((tmp_path / "out").glob("*/%s/arm_reference" % run_id))
    return rc, (run_dirs[0] if run_dirs else None), lines


def closed_url():
    """http URL on a loopback port nothing listens on (connection refused at once; never leaves the host)."""
    import socket
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return "http://127.0.0.1:%d/" % s.getsockname()[1]


def blocked_env(tmp_path):
    """Environment that guarantees a BLOCKED preflight on any host (no Python 3.11/3.12 selectable) and keeps
    the network probe off the internet."""
    import os
    env = dict(os.environ)
    env.update(ARMREF_PYTHON=str(tmp_path / "missing" / "python3.11"), ARMREF_TOOLS_DIR=str(tmp_path / "no-tools"),
               ARMREF_VENV=str(tmp_path / "no-venv"), ARMREF_WORK_ROOT=str(tmp_path / "work"),
               ARMREF_NET_URLS=closed_url(), no_proxy="*")
    env.setdefault("TMPDIR", "/data2/%s/tmp" % env.get("USER", "user"))
    return env


@pytest.fixture()
def receipt_ctx(manifest):
    return receipts.run_context("unit-run", ["armref", "test"], manifest, 8, timestamp="2026-12-19T00:00:00Z")
