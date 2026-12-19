"""RESULT_SCHEMA receipts for the Arm reference run and the strict arm_reference_gem5 validator.

Every receipt passes the authoritative contracts validator (contracts/cfcontracts/receipt.py + the
generated JSON Schema).  validate_arm_receipt() then adds the G4-specific fail-closed rules: fixed
REFERENCE_REPRODUCTION labels, the pinned cacheflex-ae SHA and frozen manifest digest on every receipt,
manifest-consistent cell identity/width/variant, never any shipped results/reference/ artifact, and for
PASS: an on-disk comparator log that parses as RESULT COMPARISON PASSED (exit 0), config.ini/stats.txt
artifacts whose spmReads agree with the cell's SPM use, CHECKSUM_LOGICAL* receipts, and the full
run_all.sh -j 8 command with exit 0 (re-plotting via reproduce.sh never qualifies).

Artifact paths are relative to the directory holding the receipt (the contracts validator default).
"""

import collections
import datetime
import glob
import hashlib
import json
import math
import os
import pathlib
from typing import Any, Dict, List, Optional

from . import ARCHITECTURE, BACKEND_ID, CLASSIFICATION, ENVIRONMENT, RUNTIME_MODE
from . import comparator, evidence, grid, paths

GATE_CELL_ID = "ARMREF-G4-191"
GATE_TEST_ID = "G4"
CELL_TEST_ID = "IT-115"
COVERS = ["G4", "IT-115", "SIM-004", "SIM-005", "SIM-T13", "BUILD product 5", "SYS-06"]
BUILD_PROFILE = "arm_reference"
AE_COMMAND = ["bash", "run_all.sh", "-j", "8"]
CPU_CLOCK_HZ = 2.5e9
GATE_VARIANT = "ARM-REF-191"
CHECKSUM_RECEIPTS = "checksum_receipts.json"


def utc_now() -> str:
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def manifest_digest(m: Dict[str, Any]) -> str:
    return paths.sha256_bytes(grid.dumps(m).encode("utf-8"))


def run_context(run_id: str, argv: List[str], manifest: Dict[str, Any], jobs: int,
                timestamp: Optional[str] = None) -> Dict[str, Any]:
    """Provenance shared by every receipt of a run."""
    _minischema, _receipt, registry = paths.import_contracts()
    reg = registry.load_registry()
    specs = hashlib.sha256()
    for p in sorted((paths.REPO_ROOT / "specs_cacheflex").glob("*.md")):
        specs.update(p.read_bytes())
    pins = registry.source_lock_pins()
    ocelot = paths.gitlink("generators/boom", paths.REPO_ROOT / "3rdparty" / "chipyard") \
        if (paths.REPO_ROOT / "3rdparty" / "chipyard" / ".git").exists() else None
    return collections.OrderedDict([
        ("run_id", run_id), ("timestamp_utc", timestamp or utc_now()), ("argv", list(argv)),
        ("cwd", str(paths.REPO_ROOT)), ("jobs", jobs),
        ("schema_version", reg["result_schema"]["version"]),
        ("source_revisions", collections.OrderedDict([
            ("parent", paths.git(["rev-parse", "HEAD"], check=False)),
            ("chipyard", paths.gitlink("3rdparty/chipyard") or pins.get("3rdparty/chipyard")),
            ("ocelot", ocelot or pins.get("3rdparty/chipyard/generators/boom")),
            ("patch_hash", None),
            ("cacheflex_ae", manifest["cacheflex_ae"]["sha"])])),
        ("spec_revisions", collections.OrderedDict([
            ("interface_registry_version", reg["registry"]["registry_version"]),
            ("interface_registry_sha256", paths.sha256_file(registry.REGISTRY_PATH)),
            ("specs_sha256", specs.hexdigest())])),
        ("manifest_sha256", manifest_digest(manifest)),
        ("tools", collections.OrderedDict([("compiler", None), ("simulator", None), ("vivado_xrt", None),
                                           ("host_os", "%s %s" % (os.uname().sysname, os.uname().release))])),
    ])


def artifact(path: pathlib.Path, receipt_dir: pathlib.Path, kind: str, description: str) -> Dict[str, Any]:
    return collections.OrderedDict([
        ("path", os.path.relpath(str(path), str(receipt_dir)).replace(os.sep, "/")),
        ("sha256", paths.sha256_file(path)), ("kind", kind), ("description", description)])


def _base(ctx, *, test_id, cell_id, status, vlen, variant, workload, config, execution, correctness,
          measurements, artifacts, blockers) -> Dict[str, Any]:
    r = collections.OrderedDict()
    r["schema_version"] = ctx["schema_version"]
    r["run_id"] = ctx["run_id"]
    r["test_id"] = test_id
    r["cell_id"] = cell_id
    r["timestamp_utc"] = ctx["timestamp_utc"]
    r["environment"] = ENVIRONMENT
    r["runtime_mode"] = RUNTIME_MODE
    r["status"] = status
    r["classification"] = CLASSIFICATION
    r["architecture"] = ARCHITECTURE
    r["backend_id"] = BACKEND_ID
    r["build_profile"] = BUILD_PROFILE
    r["variant"] = variant
    r["source_revisions"] = collections.OrderedDict(ctx["source_revisions"])
    r["spec_revisions"] = collections.OrderedDict(ctx["spec_revisions"])
    r["tools"] = collections.OrderedDict(ctx["tools"])
    r["vector"] = collections.OrderedDict([
        ("VLEN_bits", vlen), ("vlenb", vlen // 8), ("SEW", 16), ("LMUL", None), ("vl", None), ("fp16", True),
        ("isa_flags", "armv8.2-a+sve+fp16"), ("physical_lanes", None), ("bus_width_bits", None),
        ("sve_vl_quadwords", grid.VLEN_TO_QUADWORDS.get(vlen))])
    base_config = collections.OrderedDict([
        ("l2_ways", 8), ("spm_ways", None), ("clock_hz", CPU_CLOCK_HZ),
        ("memory_map", "gem5 SE DDR4_2400_8x8, 2 channels (Arm 12 nm ASIC model)"), ("tiling", None),
        ("manifest_id", grid.MANIFEST_ID), ("manifest_sha256", ctx["manifest_sha256"]), ("jobs", ctx["jobs"]),
        ("covers", list(COVERS))])
    base_config.update(config)
    r["config"] = base_config
    r["workload"] = workload
    exe = collections.OrderedDict([("argv", ctx["argv"]), ("cwd", ctx["cwd"]), ("timeout_s", None),
                                   ("exit_code", None), ("start_utc", ctx["timestamp_utc"]),
                                   ("end_utc", ctx["timestamp_utc"]), ("ae_command", list(AE_COMMAND)),
                                   ("ae_exit_code", None)])
    exe.update(execution)
    r["execution"] = exe
    corr = collections.OrderedDict([
        ("oracle", "SIM-004: unmodified cacheflex-ae 5% comparator (scripts/compare_results.py) + "
                   "CHECKSUM_LOGICAL* 1.5% receipts"),
        ("tolerances", "comparator 5%; CHECKSUM_LOGICAL* 1.5%"), ("atol", None), ("rtol", None),
        ("norm_error", None), ("checksums", None), ("verdict", "NOT_RUN"), ("comparator", None),
        ("comparator_exit_code", None), ("problems", [])])
    corr.update(correctness)
    r["correctness"] = corr
    meas = collections.OrderedDict([("cycles", None), ("duration_s", None), ("clock_hz", CPU_CLOCK_HZ),
                                    ("gflops", None), ("bandwidth_gbps", None), ("counters", None),
                                    ("repetition_index", 0), ("roi", None)])
    meas.update(measurements)
    r["measurements"] = meas
    r["artifacts"] = artifacts
    r["blockers"] = blockers
    return r


def _cell_workload(cell: Dict[str, Any]) -> Dict[str, Any]:
    w = cell["workload"]
    shape = collections.OrderedDict([("op", w["op"]), ("dims", w["dims"])])
    extra = collections.OrderedDict((k, v) for k, v in w.items() if k not in ("op", "dims"))
    return collections.OrderedDict([
        ("shape", shape), ("layout", "pinned cacheflex-ae kernel layout"), ("precision", "fp16"),
        ("seed", None), ("input_sha256", None), ("output_sha256", None), ("binary_sha256", None),
        ("details", extra)])


def _cell_config(cell: Dict[str, Any]) -> Dict[str, Any]:
    return collections.OrderedDict([
        ("tiling", cell["args"]), ("suite", cell["suite"]), ("cell_name", cell["name"]),
        ("mechanism", cell["mechanism"]), ("uses_spm", cell["uses_spm"]), ("binary", cell["binary"]),
        ("env", cell["env"]), ("gem5_extra", cell["gem5_extra"]), ("runner", cell["runner"]),
        ("ae_result_dir", cell["result_dir"]), ("checksum_group", cell["checksum_group"])])


def blocked_cell(ctx, cell, blockers, artifacts) -> Dict[str, Any]:
    return _base(ctx, test_id=CELL_TEST_ID, cell_id=cell["cell_id"], status="BLOCKED", vlen=cell["vlen_bits"],
                 variant=cell["variant"], workload=_cell_workload(cell), config=_cell_config(cell),
                 execution={"exit_code": 2}, correctness={}, measurements={}, artifacts=artifacts,
                 blockers=blockers)


def _gate_workload(manifest) -> Dict[str, Any]:
    return collections.OrderedDict([
        ("shape", {"op": "reference_suite", "dims": {"cells": grid.TOTAL_CELLS}}),
        ("layout", "191-cell immutable Arm reference grid"), ("precision", "fp16"), ("seed", None),
        ("input_sha256", None), ("output_sha256", None), ("binary_sha256", None),
        ("details", {s["id"]: s["expected_cells"] for s in manifest["suites"]})])


def gate(ctx, manifest, status, *, blockers, artifacts, counters, correctness, execution) -> Dict[str, Any]:
    return _base(ctx, test_id=GATE_TEST_ID, cell_id=GATE_CELL_ID, status=status, vlen=0, variant=GATE_VARIANT,
                 workload=_gate_workload(manifest),
                 config={"tiling": "per-cell best.json tilings (see manifest)",
                         "vlen_bits_covered": [512, 1024, 2048]},
                 execution=execution, correctness=correctness,
                 measurements={"counters": counters, "roi": "per-cell gem5 ROI stats (see cell receipts)"},
                 artifacts=artifacts, blockers=blockers)


def measured_cell(ctx, cell, rec, *, status, correctness, execution, artifacts, binary_sha256=None) -> Dict[str, Any]:
    w = _cell_workload(cell)
    w["binary_sha256"] = binary_sha256
    roi = rec["spm_reads"][0] if rec["spm_reads"] else None
    counters = collections.OrderedDict([("spmReads", 0 if roi is None and not cell["uses_spm"] else roi),
                                        ("spmReads_by_block", rec["spm_reads"]), ("stats_blocks", rec["roi_blocks"])])
    return _base(ctx, test_id=CELL_TEST_ID, cell_id=cell["cell_id"], status=status, vlen=cell["vlen_bits"],
                 variant=cell["variant"], workload=w, config=_cell_config(cell), execution=execution,
                 correctness=correctness,
                 measurements={"cycles": rec["num_cycles"], "duration_s": rec["sim_seconds"], "counters": counters,
                               "roi": "first gem5 stats dump (m5 ROI)"},
                 artifacts=artifacts, blockers=[])


def write_json(path: pathlib.Path, obj: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj, indent=1) + "\n", encoding="utf-8")


# ----------------------------------------------------------------------------------------------- validation

def _kinds(r: Dict[str, Any]) -> Dict[str, List[Dict[str, Any]]]:
    out: Dict[str, List[Dict[str, Any]]] = collections.defaultdict(list)
    for a in r.get("artifacts") or []:
        if isinstance(a, dict):
            out[a.get("kind")].append(a)
    return out


def _read_artifact(a: Dict[str, Any], base_dir: pathlib.Path) -> Optional[str]:
    p = base_dir / a.get("path", "")
    if not p.is_file():
        return None
    return p.read_text(encoding="utf-8", errors="ignore")


def validate_arm_receipt(r: Any, base_dir, manifest: Dict[str, Any]) -> List[str]:
    """Contracts validator + G4 rules; [] means accepted.  base_dir = directory holding the receipt."""
    minischema, receipt_mod, registry = paths.import_contracts()
    if not isinstance(r, dict):
        return ["receipt must be a JSON object"]
    base_dir = pathlib.Path(base_dir)
    schema = json.loads((registry.GENERATED_DIR / "result_receipt.schema.json").read_text(encoding="utf-8"))
    errs = ["schema: " + e for e in minischema.errors(schema, r)]
    errs += receipt_mod.validate_receipt(r, base_dir=str(base_dir), expected_environment=ENVIRONMENT)
    fixed = {"environment": ENVIRONMENT, "runtime_mode": RUNTIME_MODE, "classification": CLASSIFICATION,
             "backend_id": BACKEND_ID, "architecture": ARCHITECTURE, "build_profile": BUILD_PROFILE}
    for k, v in fixed.items():
        if r.get(k) != v:
            errs.append("%s must be %r (got %r)" % (k, v, r.get(k)))
    src = r.get("source_revisions") if isinstance(r.get("source_revisions"), dict) else {}
    if src.get("cacheflex_ae") != manifest["cacheflex_ae"]["sha"]:
        errs.append("source_revisions.cacheflex_ae %r != pinned %s" % (src.get("cacheflex_ae"), manifest["cacheflex_ae"]["sha"]))
    cfg = r.get("config") if isinstance(r.get("config"), dict) else {}
    if cfg.get("manifest_sha256") != manifest_digest(manifest):
        errs.append("config.manifest_sha256 does not bind the frozen 191-cell manifest")
    for a in r.get("artifacts") or []:
        if isinstance(a, dict) and evidence.is_shipped_reference("/" + str(a.get("path", ""))):
            errs.append("artifact %s is shipped reference data; re-plotting never satisfies G4" % a.get("path"))
    vec = r.get("vector") if isinstance(r.get("vector"), dict) else {}
    test_id, status = r.get("test_id"), r.get("status")
    cell = None
    if test_id == GATE_TEST_ID:
        if r.get("cell_id") != GATE_CELL_ID or vec.get("VLEN_bits") != 0 or r.get("variant") != GATE_VARIANT:
            errs.append("G4 gate receipt must be %s / VLEN 0 / %s" % (GATE_CELL_ID, GATE_VARIANT))
    elif test_id == CELL_TEST_ID:
        cell = grid.cells_by_id(manifest).get(r.get("cell_id"))
        if cell is None:
            errs.append("cell_id %r is not one of the 191 manifest cells" % r.get("cell_id"))
        else:
            if vec.get("VLEN_bits") != cell["vlen_bits"] or vec.get("vlenb") != cell["vlen_bits"] // 8:
                errs.append("%s: VLEN %r/%r != manifest %d" % (cell["cell_id"], vec.get("VLEN_bits"), vec.get("vlenb"), cell["vlen_bits"]))
            if r.get("variant") != cell["variant"]:
                errs.append("%s: variant %r != manifest %s" % (cell["cell_id"], r.get("variant"), cell["variant"]))
    else:
        errs.append("test_id %r is neither %s nor %s" % (test_id, GATE_TEST_ID, CELL_TEST_ID))
    corr = r.get("correctness") if isinstance(r.get("correctness"), dict) else {}
    meas = r.get("measurements") if isinstance(r.get("measurements"), dict) else {}
    exe = r.get("execution") if isinstance(r.get("execution"), dict) else {}
    if status in ("BLOCKED", "NOT_RUN"):
        if corr.get("verdict") != "NOT_RUN":
            errs.append("%s receipt must carry correctness.verdict NOT_RUN" % status)
        if meas.get("cycles") is not None or meas.get("duration_s") is not None:
            errs.append("%s receipt must not report measurements" % status)
    elif status == "FAIL":
        if corr.get("verdict") != "FAIL":
            errs.append("FAIL receipt must carry correctness.verdict FAIL")
    elif status == "PASS":
        errs += _pass_rules(r, base_dir, manifest, cell, corr, meas, exe)
    return errs


def _pass_rules(r, base_dir, manifest, cell, corr, meas, exe) -> List[str]:
    errs: List[str] = []
    kinds = _kinds(r)
    if exe.get("ae_command") != AE_COMMAND or exe.get("ae_exit_code") != 0:
        errs.append("PASS requires the unmodified %s with exit 0 (re-plotting via reproduce.sh never qualifies)"
                    % " ".join(AE_COMMAND))
    if corr.get("comparator") != comparator.PASSED:
        errs.append("PASS requires correctness.comparator PASSED")
    logs = kinds.get("comparator_log", [])
    if len(logs) != 1:
        errs.append("PASS requires exactly one comparator_log artifact")
    else:
        text = _read_artifact(logs[0], base_dir)
        res = comparator.parse(text, corr.get("comparator_exit_code"))
        if res["verdict"] != comparator.PASSED:
            errs.append("comparator_log is not RESULT COMPARISON PASSED: %s" % "; ".join(res["problems"]))
    receipts = [a for a in kinds.get("checksum_logical", []) if a.get("path", "").endswith(CHECKSUM_RECEIPTS)]
    if len(receipts) != 1:
        errs.append("PASS requires the run-level %s checksum_logical artifact" % CHECKSUM_RECEIPTS)
    else:
        try:
            ck = json.loads(_read_artifact(receipts[0], base_dir) or "null")
        except ValueError:
            ck = None
        errs += _checksum_receipt_problems(ck, manifest)
        if cell is not None and cell["checksum_keys"] and isinstance(ck, dict) and isinstance(ck.get("cells"), dict) \
                and ck["cells"].get(cell["cell_id"]) != corr.get("checksums"):
            errs.append("%s: %s entry disagrees with correctness.checksums" % (cell["cell_id"], CHECKSUM_RECEIPTS))
    counters = meas.get("counters") if isinstance(meas.get("counters"), dict) else {}
    if cell is not None:
        errs += _pass_cell(r, base_dir, cell, kinds, corr, counters)
    else:
        spm = sum(1 for c in manifest["cells"] if c["uses_spm"])
        if counters.get("cells_pass") != grid.TOTAL_CELLS:
            errs.append("G4 PASS requires all %d cells PASS (got %r)" % (grid.TOTAL_CELLS, counters.get("cells_pass")))
        if counters.get("spm_cells") != spm or counters.get("spm_cells_with_reads") != spm:
            errs.append("G4 PASS requires spmReads > 0 in all %d CacheFlex cells" % spm)
        for kind in ("config_ini", "stats_txt"):
            if len(kinds.get(kind, [])) != grid.TOTAL_CELLS:
                errs.append("G4 PASS requires %d %s artifacts (got %d)" % (grid.TOTAL_CELLS, kind, len(kinds.get(kind, []))))
    return errs


def _finite(v) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)


def _checksum_receipt_problems(ck, manifest) -> List[str]:
    """The run-level receipt set (BENCHMARK_PERF_SPEC.md section 4, SPE-133): verdict PASS over exactly the cells
    whose pinned kernel prints CHECKSUM_LOGICAL* (79: Capacity, GEMM, Alternatives, BERT LayerNorm), each with a
    finite value for exactly its own keys."""
    want = collections.OrderedDict((c["cell_id"], c["checksum_keys"]) for c in manifest["cells"] if c["checksum_keys"])
    if not isinstance(ck, dict) or ck.get("verdict") != "PASS" or not isinstance(ck.get("cells"), dict):
        return ["%s must report verdict PASS over all %d CHECKSUM_LOGICAL cells" % (CHECKSUM_RECEIPTS, len(want))]
    errs = []
    missing, extra = sorted(set(want) - set(ck["cells"])), sorted(set(ck["cells"]) - set(want))
    if missing or extra:
        errs.append("%s must cover exactly the %d CHECKSUM_LOGICAL cells (missing %s; unexpected %s)"
                    % (CHECKSUM_RECEIPTS, len(want), missing[:3] or "none", extra[:3] or "none"))
    for cid, keys in want.items():
        vals = ck["cells"].get(cid)
        if cid in ck["cells"] and not (isinstance(vals, dict) and sorted(vals) == sorted(keys)
                                       and all(_finite(v) for v in vals.values())):
            errs.append("%s: %s entry must hold finite %s" % (cid, CHECKSUM_RECEIPTS, "/".join(keys)))
    return errs


def _pass_cell(r, base_dir, cell, kinds, corr, counters) -> List[str]:
    errs: List[str] = []
    stats = kinds.get("stats_txt", [])
    configs = kinds.get("config_ini", [])
    if len(stats) != 1 or len(configs) != 1:
        return ["cell PASS requires exactly one stats_txt and one config_ini artifact"]
    stext = _read_artifact(stats[0], base_dir) or ""
    spm = evidence.stat_values(stext, "system.l2.spmReads")
    roi = spm[0] if spm else None
    if cell["uses_spm"]:
        if not (roi is not None and roi > 0):
            errs.append("%s: CacheFlex PASS requires stats.txt spmReads > 0 (got %r)" % (cell["cell_id"], roi))
    elif any(v not in (None, 0) for v in spm):
        errs.append("%s: cache-only PASS requires zero spmReads (got %r)" % (cell["cell_id"], spm))
    if counters.get("spmReads") != (int(roi) if roi is not None else 0):
        errs.append("%s: measurements.counters.spmReads %r disagrees with stats.txt %r" % (cell["cell_id"], counters.get("spmReads"), roi))
    if len(evidence.stats_blocks(stext)) < 2:
        errs.append("%s: stats.txt lacks the ROI statistics block" % cell["cell_id"])
    ctext = _read_artifact(configs[0], base_dir) or ""
    if evidence.config_value(ctext, "system.cpu.isa", "sve_vl_se") != str(cell["sve_vl_quadwords"]):
        errs.append("%s: config.ini SVE VL does not match %d-bit" % (cell["cell_id"], cell["vlen_bits"]))
    own = [a for a in kinds.get("checksum_logical", []) if not a.get("path", "").endswith(CHECKSUM_RECEIPTS)]
    if not cell["checksum_keys"]:
        if own:
            errs.append("%s: pinned kernel prints no CHECKSUM_LOGICAL*; its own log must not be a checksum_logical "
                        "artifact" % cell["cell_id"])
        if corr.get("checksums"):
            errs.append("%s: pinned kernel prints no CHECKSUM_LOGICAL*; correctness.checksums must be empty" % cell["cell_id"])
    else:
        if len(own) != 1:
            errs.append("%s: PASS requires its own CHECKSUM_LOGICAL* log artifact" % cell["cell_id"])
        else:
            vals, probs = evidence.checksum_values(_read_artifact(own[0], base_dir) or "", cell["checksum_keys"])
            if probs or dict(vals) != dict(corr.get("checksums") or {}):
                errs.append("%s: CHECKSUM_LOGICAL* log disagrees with correctness.checksums (%s)" % (cell["cell_id"], "; ".join(probs)))
    return errs


def validate_run_dir(run_dir, manifest: Dict[str, Any]) -> List[str]:
    """Validate a complete run directory: gate receipt, exactly the 191 manifest cells, status coherence, SHA256SUMS."""
    run_dir = pathlib.Path(run_dir)
    errs: List[str] = []
    gate_path = run_dir / "manifest.json"
    if not gate_path.is_file():
        return ["%s: missing G4 gate receipt manifest.json" % run_dir]
    gate_r = json.loads(gate_path.read_text(encoding="utf-8"))
    errs += ["manifest.json: " + e for e in validate_arm_receipt(gate_r, run_dir, manifest)]
    seen: Dict[str, str] = {}
    for p in sorted(glob.glob(str(run_dir / "cells" / "*" / "*.json"))):
        r = json.loads(pathlib.Path(p).read_text(encoding="utf-8"))
        rel = os.path.relpath(p, str(run_dir))
        errs += ["%s: %s" % (rel, e) for e in validate_arm_receipt(r, pathlib.Path(p).parent, manifest)]
        cid = r.get("cell_id")
        if cid in seen:
            errs.append("%s: duplicate cell_id %s" % (rel, cid))
        seen[cid] = r.get("status")
        if r.get("run_id") != gate_r.get("run_id"):
            errs.append("%s: run_id differs from the gate receipt" % rel)
    want = set(grid.cells_by_id(manifest))
    if set(seen) != want:
        errs.append("cell receipts must cover exactly the 191 manifest cells (missing %d, extra %d)"
                    % (len(want - set(seen)), len(set(seen) - want)))
    gstat = gate_r.get("status")
    statuses = set(seen.values())
    if gstat == "PASS" and statuses != {"PASS"}:
        errs.append("G4 PASS with non-PASS cells %s" % sorted(statuses - {"PASS"}))
    if gstat == "BLOCKED" and statuses != {"BLOCKED"}:
        errs.append("G4 BLOCKED but cells are %s" % sorted(statuses))
    if gstat == "FAIL" and statuses == {"PASS"}:
        errs.append("G4 FAIL while every cell is PASS")
    sums = run_dir / "SHA256SUMS"
    if not sums.is_file():
        errs.append("SHA256SUMS missing")
    else:
        listed = set()
        for line in sums.read_text(encoding="utf-8").splitlines():
            digest, _, rel = line.partition("  ")
            listed.add(rel)
            f = run_dir / rel
            if not f.is_file() or paths.sha256_file(f) != digest:
                errs.append("SHA256SUMS mismatch: %s" % rel)
        on_disk = {os.path.relpath(os.path.join(d, f), str(run_dir)).replace(os.sep, "/")
                   for d, _, fs in os.walk(str(run_dir)) for f in fs} - {"SHA256SUMS"}
        if on_disk != listed:
            errs.append("SHA256SUMS does not list exactly the run files (unlisted %d, missing %d)"
                        % (len(on_disk - listed), len(listed - on_disk)))
    return errs


def write_sha256sums(run_dir: pathlib.Path) -> None:
    lines = []
    for d, _, fs in os.walk(str(run_dir)):
        for f in fs:
            rel = os.path.relpath(os.path.join(d, f), str(run_dir)).replace(os.sep, "/")
            if rel != "SHA256SUMS":
                lines.append("%s  %s" % (paths.sha256_file(os.path.join(d, f)), rel))
    (run_dir / "SHA256SUMS").write_text("\n".join(sorted(lines, key=lambda s: s[66:])) + "\n", encoding="utf-8")
