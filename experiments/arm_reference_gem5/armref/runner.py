"""arm-reference-rerun orchestration (BUILD_REPRO_SPEC.md section 4; gate G4).

  1. verify the frozen 191-cell manifest against the pinned submodule (exit 1 on drift)
  2. host preflight -> any blocker: BLOCKED receipts for the gate and all 191 cells, exit 2
  3. otherwise: stage a pristine copy of the pinned commit (git archive) under the /data2 work root,
     wire the provisioned toolchain/QEMU/venv into it, build gem5 build/ARM/gem5.opt and m5op.o at -jN
     (N <= 8), run the AE smoke tests, the unmodified run_all.sh -j 8 and the unmodified 5% comparator,
     verify the staged pinned files and the read-only submodule are untouched, collect per-cell
     config.ini / stats.txt / gem5 logs, audit CHECKSUM_LOGICAL* at 1.5%, and emit PASS/FAIL receipts
     (exit 0 only when every cell and the gate PASS, else 1).

A run lives in <out_root>/<date>/<run_id>/arm_reference/ (manifest.json = G4 gate receipt); --publish
copies it to results/arm_reference_gem5/<run_id>/.  Every run directory carries SHA256SUMS.
"""

import collections
import datetime
import json
import os
import pathlib
import shutil
import subprocess
import uuid
from typing import Any, Callable, Dict, List, Optional

from . import comparator, evidence, grid, paths, preflight, receipts

PROFILE_DIR = "arm_reference"
MANIFEST_COPY = "arm_reference_191.json"


def new_run_id() -> str:
    now = datetime.datetime.now(datetime.timezone.utc)
    return "%s-armref-%s" % (now.strftime("%Y%m%dT%H%M%SZ"), uuid.uuid4().hex[:8])


def _rel(target: pathlib.Path, base: pathlib.Path) -> str:
    return os.path.relpath(str(target), str(base)).replace(os.sep, "/")


# ------------------------------------------------------------------------------------------------ BLOCKED

def _build_blocker(pre: Dict[str, Any]) -> Dict[str, str]:
    missing = ", ".join(b["reason"].split(":", 1)[0] for b in pre["blockers"])
    return collections.OrderedDict([
        ("reason", "gem5 build/ARM/gem5.opt + m5op.o were not built and run_all.sh -j 8 was not launched "
                   "because mandatory prerequisites are missing (%s)" % missing),
        ("prerequisite", "every BENCHMARK_PERF_SPEC.md section 4 prerequisite present, then an out-of-tree gem5 "
                         "ARM build at -j8 and the unmodified run_all.sh -j 8 + 5% comparator"),
        ("evidence", "preflight.json and probe_logs/ in the run directory"),
        ("next_action", "after resolving the blockers above: bash experiments/arm_reference_gem5/run_reference.sh "
                        "--jobs 8 --publish")])


def emit_blocked(run_dir: pathlib.Path, ctx: Dict[str, Any], manifest: Dict[str, Any], pre: Dict[str, Any]) -> Dict[str, Any]:
    blockers = list(pre["blockers"]) + [_build_blocker(pre)]
    pre_path = run_dir / "preflight.json"
    receipts.write_json(pre_path, pre)
    man_path = run_dir / MANIFEST_COPY
    man_path.write_text(grid.dumps(manifest), encoding="utf-8")
    for cell in manifest["cells"]:
        cdir = run_dir / "cells" / cell["suite"]
        arts = [receipts.artifact(pre_path, cdir, "preflight", "host preflight record (all probes)"),
                receipts.artifact(man_path, cdir, "cell_manifest", "frozen 191-cell manifest")]
        receipts.write_json(cdir / ("%s.json" % cell["cell_id"]), receipts.blocked_cell(ctx, cell, blockers, arts))
    arts = [receipts.artifact(pre_path, run_dir, "preflight", "host preflight record (all probes)"),
            receipts.artifact(man_path, run_dir, "cell_manifest", "frozen 191-cell manifest")]
    for p in pre["probes"]:
        arts.append(receipts.artifact(run_dir / p["log"], run_dir, "probe_log",
                                      "%s probe (%s)" % (p["id"], "ok" if p["ok"] else "BLOCKER")))
    counters = collections.OrderedDict([("cells_total", grid.TOTAL_CELLS), ("cells_pass", 0), ("cells_fail", 0),
                                        ("cells_blocked", grid.TOTAL_CELLS), ("spm_cells", sum(c["uses_spm"] for c in manifest["cells"])),
                                        ("spm_cells_with_reads", 0)])
    g = receipts.gate(ctx, manifest, "BLOCKED", blockers=blockers, artifacts=arts, counters=counters,
                      correctness={}, execution={"exit_code": 2})
    receipts.write_json(run_dir / "manifest.json", g)
    return g


# ------------------------------------------------------------------------------------------------ execute

def subprocess_step(name: str, argv: List[str], cwd: pathlib.Path, env: Dict[str, str], log: pathlib.Path,
                    timeout: Optional[float]) -> Optional[int]:
    """Run one step with stdout+stderr to <log>; returns the exit code, or None on timeout (= FAIL)."""
    log.parent.mkdir(parents=True, exist_ok=True)
    with open(str(log), "w", encoding="utf-8") as f:
        f.write("$ (cd %s && %s)\n" % (cwd, " ".join(argv)))
        f.flush()
        try:
            p = subprocess.run(argv, cwd=str(cwd), env=env, stdout=f, stderr=subprocess.STDOUT, timeout=timeout)
        except subprocess.TimeoutExpired:
            f.write("\n[TIMEOUT after %ss]\n" % timeout)
            return None
        except OSError as e:
            f.write("\n[error] %s\n" % e)
            return 127
        f.write("\n[exit %d]\n" % p.returncode)
        return p.returncode


def git_archive_stage(ae_sha: str, dest: pathlib.Path, log: pathlib.Path) -> int:
    """Pristine copy of the pinned commit (git objects only; the read-only submodule is never written)."""
    dest.mkdir(parents=True, exist_ok=False)
    with open(str(log), "w", encoding="utf-8") as f:
        f.write("$ git -C %s archive --format=tar %s | tar -x -C %s\n" % (paths.AE_DIR, ae_sha, dest))
        arch = subprocess.Popen(["git", "-C", str(paths.AE_DIR), "archive", "--format=tar", ae_sha],
                                stdout=subprocess.PIPE, stderr=f)
        tar = subprocess.run(["tar", "-x", "-C", str(dest)], stdin=arch.stdout, stdout=f, stderr=subprocess.STDOUT)
        arch.stdout.close()
        rc = arch.wait()
        f.write("[git archive exit %d, tar exit %d]\n" % (rc, tar.returncode))
    return rc or tar.returncode


def _unmodified(staged: pathlib.Path, manifest: Dict[str, Any]) -> List[str]:
    probs = []
    for f in manifest["unmodified_files"]:
        p = staged / f["path"]
        if not p.is_file() or paths.sha256_file(p) != f["sha256"]:
            probs.append("staged %s differs from the pinned blob" % f["path"])
    return probs


def _submodule_untouched(manifest: Dict[str, Any]) -> List[str]:
    head = paths.ae_head()
    status = paths.git(["status", "--porcelain", "--untracked-files=all"], cwd=paths.AE_DIR, check=False)
    probs = []
    if head != manifest["cacheflex_ae"]["sha"]:
        probs.append("read-only submodule HEAD moved to %r" % head)
    if status is None or status.strip():
        probs.append("read-only submodule working tree was modified")
    return probs


def _wire_tools(staged: pathlib.Path, pre: Dict[str, Any]) -> pathlib.Path:
    """Expose the provisioned toolchain / QEMU / Python env at the paths setup_env.sh expects."""
    sel = pre["selected"]
    tools = staged / "tools"
    (tools / "usr" / "bin").mkdir(parents=True, exist_ok=True)
    os.symlink(sel["cross_tc"]["root"], str(tools / preflight.ARM_TC_NAME))
    os.symlink(sel["qemu"]["path"], str(tools / "usr" / "bin" / "qemu-aarch64-static"))
    venv_py = pathlib.Path(sel["venv_python"])
    venv = staged / ".venv"
    if venv_py.parent.name == "bin" and (venv_py.parent.parent / "pyvenv.cfg").is_file():
        os.symlink(str(venv_py.parent.parent), str(venv))
    else:
        subprocess.run([str(venv_py), "-m", "venv", "--system-site-packages", str(venv)], check=True)
    return venv / "bin" / "python3"


def _step_env(staged: pathlib.Path, pre: Dict[str, Any], jobs: int) -> Dict[str, str]:
    sel = pre["selected"]
    env = dict(os.environ)
    for k in ("PYTHONPATH", "PYTHONHOME", "CACHEFLEX_ROOT", "GEM5", "BEST_JSON", "RESULTS_DIR", "OUTPUT_DIR"):
        env.pop(k, None)
    path = [sel["host_gcc"]["dir"], str(staged / ".venv" / "bin"), os.path.join(sel["cross_tc"]["root"], "bin"),
            env.get("PATH", "")]
    env.update(PATH=os.pathsep.join(path), CC=sel["host_gcc"]["gcc"], CXX=sel["host_gcc"]["gxx"],
               MAKEFLAGS="-j%d" % jobs, TMPDIR=env.get("TMPDIR") or "/data2/%s/tmp" % env.get("USER", "user"))
    if sel.get("python_config"):
        env["PYTHON_CONFIG"] = sel["python_config"]
    return env


def build_steps(staged: pathlib.Path, venv_python: pathlib.Path, jobs: int) -> List[Dict[str, Any]]:
    scons = [str(venv_python), "-m", "SCons"]
    return [
        {"name": "build_gem5", "cwd": staged / "gem5", "argv": scons + ["build/ARM/gem5.opt", "-j%d" % jobs]},
        {"name": "build_m5op", "cwd": staged / "gem5" / "util" / "m5",
         "argv": scons + ["build/arm64/abi/arm64/m5op.o", "arm64.CROSS_COMPILE=" + preflight.CROSS_PREFIX, "-j%d" % jobs]},
        {"name": "install_m5op", "cwd": staged / "gem5" / "util" / "m5",
         "argv": ["bash", "-c", "mkdir -p build/arm64/out && cp build/arm64/abi/arm64/m5op.o build/arm64/out/"]},
        {"name": "smoke_qemu", "cwd": staged, "argv": ["bash", "tests/smoke_qemu.sh"]},
        {"name": "build_gemm_kernels", "cwd": staged, "argv": ["bash", "kernels/gemm/cacheflex/build.sh"]},
        {"name": "smoke_gem5", "cwd": staged, "argv": ["bash", "tests/smoke_gem5.sh"]},
        {"name": "run_all", "cwd": staged, "argv": list(receipts.AE_COMMAND), "run_all": True},
        {"name": "comparator", "cwd": staged,
         "argv": [str(staged / ".venv" / "bin" / "python3"), comparator.COMPARATOR_PATH,
                  "--reference", "results", "--candidate", "results/rerun"]},
    ]


def execute(run_dir: pathlib.Path, ctx: Dict[str, Any], manifest: Dict[str, Any], pre: Dict[str, Any],
            work_root: pathlib.Path, jobs: int, timeout_s: Optional[float] = None,
            step: Callable = subprocess_step, stage: Callable = git_archive_stage,
            wire: Callable = _wire_tools, step_env: Callable = _step_env) -> Dict[str, Any]:
    ae_sha = manifest["cacheflex_ae"]["sha"]
    logs = run_dir / "logs"
    logs.mkdir(parents=True, exist_ok=True)
    staged = pathlib.Path(work_root) / ctx["run_id"] / "cacheflex-ae"
    run_problems: List[str] = []
    exits: Dict[str, Optional[int]] = collections.OrderedDict()
    start = receipts.utc_now()
    rc = stage(ae_sha, staged, logs / "stage.log")
    exits["stage"] = rc
    if rc != 0:
        run_problems.append("staging the pinned commit failed (exit %r)" % rc)
    else:
        run_problems += _unmodified(staged, manifest)
        run_problems += comparator.unmodified_problems(staged, ae_sha)
    if not run_problems:
        venv_python = wire(staged, pre)
        env = step_env(staged, pre, jobs)
        for s in build_steps(staged, venv_python, jobs):
            rc = step(s["name"], s["argv"], s["cwd"], env, logs / ("%s.log" % s["name"]),
                      timeout_s if s.get("run_all") else None)
            exits[s["name"]] = rc
            if s["name"] == "comparator":
                continue        # its verdict is parsed below, whatever the exit code
            if rc != 0:
                run_problems.append("%s %s" % (s["name"], "timed out after launch" if rc is None else "exited %r" % rc))
                if s["name"] != "run_all":
                    break
        gem5 = staged / "gem5" / "build" / "ARM" / "gem5.opt"
        if gem5.is_file():
            ctx["tools"]["simulator"] = "gem5 build/ARM/gem5.opt sha256:%s (cacheflex-ae %s)" % (paths.sha256_file(gem5), ae_sha[:12])
        if pre["selected"].get("cross_tc"):
            ctx["tools"]["compiler"] = "%s %s %s" % (preflight.CROSS_PREFIX + "g++", pre["selected"]["cross_tc"]["version"],
                                                     " ".join(preflight.CROSS_FLAGS))
    end = receipts.utc_now()
    comp_log = logs / "comparator.log"
    comp = comparator.parse(comp_log.read_text(encoding="utf-8", errors="ignore") if comp_log.is_file() else None,
                            exits.get("comparator"))
    run_all_log = logs / "run_all.log"
    run_all_text = run_all_log.read_text(encoding="utf-8", errors="ignore") if run_all_log.is_file() else ""
    if comp["verdict"] != comparator.PASSED:
        run_problems.append("comparator %s: %s" % (comp["verdict"], "; ".join(comp["problems"])))
    if "RESULT COMPARISON PASSED" not in run_all_text and exits.get("run_all") is not None:
        run_problems.append("run_all.sh log lacks RESULT COMPARISON PASSED")
    if exits.get("stage") == 0:
        run_problems += ["post-run: " + p for p in _unmodified(staged, manifest)]
    run_problems += ["post-run: " + p for p in _submodule_untouched(manifest)]
    return _collect_and_emit(run_dir, ctx, manifest, staged, exits, comp, run_problems, start, end)


def _copy_evidence(rec: Dict[str, Any], dest: pathlib.Path) -> Dict[str, Optional[pathlib.Path]]:
    out: Dict[str, Optional[pathlib.Path]] = {}
    for key, name in (("config_ini", "config.ini"), ("stats_txt", "stats.txt"), ("log", "gem5.log")):
        src = rec.get(key)
        if src and os.path.isfile(src):
            dest.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(src, str(dest / name))
            out[key] = dest / name
        else:
            out[key] = None
    return out


def _collect_and_emit(run_dir, ctx, manifest, staged, exits, comp, run_problems, start, end) -> Dict[str, Any]:
    cells = manifest["cells"]
    recs, copies = collections.OrderedDict(), {}
    for c in cells:
        rec = evidence.check_cell(c, staged / c["result_dir"])
        recs[c["cell_id"]] = rec
        copies[c["cell_id"]] = _copy_evidence(rec, run_dir / "evidence" / c["suite"] / str(c["vlen_bits"]) / c["name"])
    audit = evidence.audit_checksum_groups(cells, recs)
    ck_cells = collections.OrderedDict((c["cell_id"], recs[c["cell_id"]]["checksums"]) for c in cells if c["checksum_keys"])
    ck_ok = not audit and all(recs[cid]["ok"] for cid in ck_cells)
    ck_path = run_dir / receipts.CHECKSUM_RECEIPTS
    receipts.write_json(ck_path, collections.OrderedDict([
        ("verdict", "PASS" if ck_ok else "FAIL"), ("tolerance_percent", 1.5), ("groups_audit", audit),
        ("cells", ck_cells)]))
    if audit:
        run_problems.append("CHECKSUM_LOGICAL* 1.5%% audit failed (%d issue(s))" % len(audit))
    run_ok = not run_problems and exits.get("run_all") == 0
    man_path = run_dir / MANIFEST_COPY
    man_path.write_text(grid.dumps(manifest), encoding="utf-8")
    comp_log = run_dir / "logs" / "comparator.log"
    execution = {"exit_code": 0 if run_ok else 1, "start_utc": start, "end_utc": end,
                 "ae_exit_code": exits.get("run_all"), "step_exit_codes": dict(exits)}
    gate_arts = [receipts.artifact(man_path, run_dir, "cell_manifest", "frozen 191-cell manifest"),
                 receipts.artifact(ck_path, run_dir, "checksum_logical", "run-level CHECKSUM_LOGICAL* receipts + 1.5% audit")]
    if comp_log.is_file():
        gate_arts.append(receipts.artifact(comp_log, run_dir, "comparator_log", "unmodified 5% comparator output"))
    for lg in sorted((run_dir / "logs").glob("*.log")):
        if lg.name != "comparator.log":
            gate_arts.append(receipts.artifact(lg, run_dir, "run_log", "step log %s" % lg.name))
    n_pass = n_spm_reads = 0
    for c in cells:
        rec, cp = recs[c["cell_id"]], copies[c["cell_id"]]
        cdir = run_dir / "cells" / c["suite"]
        ok = run_ok and rec["ok"]
        arts = []
        for key, kind in (("config_ini", "config_ini"), ("stats_txt", "stats_txt"), ("log", "gem5_log")):
            if cp[key] is not None:
                arts.append(receipts.artifact(cp[key], cdir, kind, "%s of %s" % (cp[key].name, c["name"])))
                if key != "log":
                    gate_arts.append(receipts.artifact(cp[key], run_dir, kind, "%s of %s" % (cp[key].name, c["cell_id"])))
        if c["checksum_keys"] and cp["log"] is not None:
            arts.append(receipts.artifact(cp["log"], cdir, "checksum_logical", "CHECKSUM_LOGICAL* lines of %s" % c["name"]))
        arts.append(receipts.artifact(ck_path, cdir, "checksum_logical", "run-level CHECKSUM_LOGICAL* receipts"))
        if comp_log.is_file():
            arts.append(receipts.artifact(comp_log, cdir, "comparator_log", "unmodified 5% comparator output"))
        arts.append(receipts.artifact(man_path, cdir, "cell_manifest", "frozen 191-cell manifest"))
        binary = staged / c["binary"] if c["binary"] else None
        corr = {"verdict": "PASS" if ok else "FAIL", "comparator": comp["verdict"],
                "comparator_exit_code": exits.get("comparator"),
                "checksums": dict(rec["checksums"]) or None,
                "problems": list(rec["problems"]) + ([] if run_ok else ["run: " + p for p in run_problems])}
        r = receipts.measured_cell(ctx, c, rec, status="PASS" if ok else "FAIL", correctness=corr,
                                   execution=dict(execution, exit_code=0 if ok else 1), artifacts=arts,
                                   binary_sha256=paths.sha256_file(binary) if binary and binary.is_file() else None)
        receipts.write_json(cdir / ("%s.json" % c["cell_id"]), r)
        n_pass += ok
        n_spm_reads += bool(c["uses_spm"] and rec["spm_reads"] and (rec["spm_reads"][0] or 0) > 0)
    counters = collections.OrderedDict([
        ("cells_total", len(cells)), ("cells_pass", n_pass), ("cells_fail", len(cells) - n_pass), ("cells_blocked", 0),
        ("spm_cells", sum(c["uses_spm"] for c in cells)), ("spm_cells_with_reads", n_spm_reads)])
    gate_ok = run_ok and n_pass == len(cells)
    g = receipts.gate(ctx, manifest, "PASS" if gate_ok else "FAIL", blockers=[], artifacts=gate_arts, counters=counters,
                      correctness={"verdict": "PASS" if gate_ok else "FAIL", "comparator": comp["verdict"],
                                   "comparator_exit_code": exits.get("comparator"), "problems": run_problems},
                      execution=dict(execution, exit_code=0 if gate_ok else 1))
    receipts.write_json(run_dir / "manifest.json", g)
    return g


# ------------------------------------------------------------------------------------------------ reporting

def summarize(run_dir: pathlib.Path, manifest: Dict[str, Any], pre: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    g = json.loads((run_dir / "manifest.json").read_text(encoding="utf-8"))
    by_suite: Dict[str, Dict[str, int]] = collections.OrderedDict((s["id"], collections.Counter()) for s in manifest["suites"])
    for p in sorted((run_dir / "cells").glob("*/*.json")):
        r = json.loads(p.read_text(encoding="utf-8"))
        by_suite[r["config"]["suite"]][r["status"]] += 1
    s = collections.OrderedDict([
        ("run_id", g["run_id"]), ("timestamp_utc", g["timestamp_utc"]), ("gate", g["test_id"]), ("status", g["status"]),
        ("environment", g["environment"]), ("classification", g["classification"]),
        ("cacheflex_ae", g["source_revisions"]["cacheflex_ae"]), ("manifest_sha256", g["config"]["manifest_sha256"]),
        ("cells_by_suite", {k: dict(v) for k, v in by_suite.items()}),
        ("counters", g["measurements"]["counters"]), ("comparator", g["correctness"].get("comparator")),
        ("blockers", g["blockers"]), ("problems", g["correctness"].get("problems") or [])])
    receipts.write_json(run_dir / "summary.json", s)
    (run_dir / "SUMMARY.md").write_text(_markdown(s, manifest, pre), encoding="utf-8")
    return s


def _markdown(s: Dict[str, Any], manifest: Dict[str, Any], pre: Optional[Dict[str, Any]]) -> str:
    L = ["# Gate G4 — Arm SVE / gem5 reference reproduction: **%s**" % s["status"], "",
         "- run_id: `%s` (%s)" % (s["run_id"], s["timestamp_utc"]),
         "- environment `%s`, runtime_mode `arm_reference`, classification `%s`" % (s["environment"], s["classification"]),
         "- pinned `3rdparty/cacheflex-ae` %s (read-only; never modified)" % s["cacheflex_ae"],
         "- frozen manifest `%s` sha256 %s" % (MANIFEST_COPY, s["manifest_sha256"]),
         "- comparator (unmodified 5%%, `scripts/compare_results.py`): %s" % (s["comparator"] or "not run"), "",
         "## Cells (191 = 21 Capacity + 42 GEMM + 12 Alternatives + 108 Layer + 8 Attention)", "",
         "| Suite | Expected | " + " | ".join(("PASS", "FAIL", "BLOCKED")) + " |", "|---|---:|---:|---:|---:|"]
    for suite in manifest["suites"]:
        c = s["cells_by_suite"].get(suite["id"], {})
        L.append("| %s | %d | %d | %d | %d |" % (suite["label"], suite["expected_cells"], c.get("PASS", 0),
                                                 c.get("FAIL", 0), c.get("BLOCKED", 0)))
    if s["status"] == "BLOCKED":
        L += ["", "No gem5 cell was built or simulated and no PASS is claimed (SYS-08). `reproduce.sh` re-plotting of "
              "the shipped measurements was **not** used as a substitute for G4.", "", "## Blockers", ""]
        for b in s["blockers"]:
            L += ["- **%s**" % b["reason"], "  - prerequisite: %s" % b["prerequisite"],
                  "  - evidence: %s" % b["evidence"], "  - next action: `%s`" % b["next_action"]]
    if s["problems"]:
        L += ["", "## Problems", ""] + ["- %s" % p for p in s["problems"]]
    if pre:
        L += ["", "## Host preflight", "", "| Probe | OK | Detail |", "|---|---|---|"]
        for p in pre["probes"]:
            L.append("| %s | %s | %s |" % (p["id"], "yes" if p["ok"] else "**no**", str(p["detail"]).replace("|", "/")))
    L += ["", "## Reproduce / validate", "",
          "```", "bash experiments/arm_reference_gem5/run_reference.sh --jobs 8 --publish",
          "python3 experiments/arm_reference_gem5/armref_cli.py validate <run_dir>", "```", ""]
    return "\n".join(L)


# ------------------------------------------------------------------------------------------------ entry

def run(argv: List[str], out_root: pathlib.Path, jobs: int, publish: Optional[pathlib.Path] = None,
        run_id: Optional[str] = None, timeout_s: Optional[float] = None, env=None,
        preflight_fn: Callable = preflight.run_preflight, execute_fn: Callable = execute, log=print) -> int:
    """0 = G4 PASS, 1 = FAIL / harness error, 2 = BLOCKED."""
    try:
        manifest = grid.load_manifest()
    except (OSError, ValueError) as e:
        log("armref: cannot load the frozen manifest: %s" % e)
        return 1
    errs = grid.check_manifest(manifest)
    if errs:
        for e in errs:
            log("armref: MANIFEST %s" % e)
        log("armref: refusing to run with a drifted or invalid 191-cell manifest")
        return 1
    run_id = run_id or new_run_id()
    taken = sorted(pathlib.Path(out_root).glob("*/%s" % run_id))
    if publish is not None and (pathlib.Path(publish) / run_id).exists():
        taken.append(pathlib.Path(publish) / run_id)
    if taken:
        log("armref: run %s already exists (%s); runs are immutable" % (run_id, taken[0]))
        return 1
    ctx = receipts.run_context(run_id, argv, manifest, jobs)
    run_dir = pathlib.Path(out_root) / ctx["timestamp_utc"][:10] / run_id / PROFILE_DIR
    run_dir.mkdir(parents=True)
    env = dict(os.environ if env is None else env)
    pre = preflight_fn(run_dir / "probe_logs", jobs=jobs, env=env)
    if pre["blockers"]:
        g = emit_blocked(run_dir, ctx, manifest, pre)
    else:
        receipts.write_json(run_dir / "preflight.json", pre)
        work_root = pathlib.Path(env.get("ARMREF_WORK_ROOT") or pre["locations"]["work_root"])
        g = execute_fn(run_dir, ctx, manifest, pre, work_root, jobs, timeout_s=timeout_s)
    summarize(run_dir, manifest, pre)
    receipts.write_sha256sums(run_dir)
    errs = receipts.validate_run_dir(run_dir, manifest)
    for e in errs:
        log("armref: INVALID %s" % e)
    log("armref: G4 %s -> %s" % (g["status"], run_dir))
    for b in g["blockers"]:
        log("  blocker: %s\n    next_action: %s" % (b["reason"], b["next_action"]))
    if errs:
        return 1
    if publish is not None:
        dest = pathlib.Path(publish) / run_id
        shutil.copytree(str(run_dir), str(dest), symlinks=False)
        perrs = receipts.validate_run_dir(dest, manifest)
        for e in perrs:
            log("armref: INVALID (published) %s" % e)
        if perrs:
            return 1
        log("armref: published -> %s" % dest)
    return {"PASS": 0, "BLOCKED": 2}.get(g["status"], 1)
