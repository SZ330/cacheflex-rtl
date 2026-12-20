"""Receipt runner for the oracle suites (VERIFICATION_SPEC.md section 6, RESULT_SCHEMA).

    cd tests/oracle && python3 -m cforacle.runner --out DIR [--vlens 128,256,512,1024,2048]

Runs, in ascending VLEN order, the directed V-001..V-025 suite (environment isa_model: this oracle is the
architectural model) and the SIM-006 scoreboard self-qualification over O-01..O-12 (test_id SIM-006, one cell
per O-rule; these are NOT CACHEFLEX_MECHANISM_EQUIVALENT claims, which need the RTL dual-LSQ).  Every cell
emits an immutable receipt next to its raw assertion / coverage logs:

    DIR/vlen_<N>/<cell>.json   DIR/vlen_<N>/logs/<cell>.assertion.log   DIR/vlen_<N>/logs/<cell>.coverage.json

and DIR/summary.json is a cforacle-aggregate/1 qualification summary that accounts for every required cell
(missing ones as NOT_RUN) and records the path + SHA-256 of each source receipt.  Before a rerun, stale
receipts / aggregates that depend on the rerun directories are invalidated (receipts.invalidate_for_rerun),
including aggregates in the publication root above DIR.  The receipts are checked with cforacle.receipts;
tests/test_oracle.py also checks them with contracts/cfcontracts/receipt.py.
"""

import argparse
import datetime
import hashlib
import json
import os
import platform
import subprocess
import sys
import time
from typing import Any, Dict, List, Optional, Sequence

from . import osuite, receipts, vsuite
from .registry import REPO_ROOT, VLENS, load_registry, source_lock

ENVIRONMENT = "isa_model"
TIMEOUT_S = 600
ORACLE_DIR = os.path.dirname(os.path.abspath(__file__))
ORACLE_NAME = "cforacle SIM-003 independent architectural model + SIM-006 scoreboard (tests/oracle/cforacle)"
VARIANT = {"V-018": "CF-OFF"}            # V-018 is the idle / zero-SPM comparison
SCOREBOARD_TEST = "SIM-006"
ROI = "untimed architectural model: cycles, clock, GFLOPS and bandwidth are not modeled (reported 0)"


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _utc(t: Optional[float] = None) -> str:
    dt = datetime.datetime.fromtimestamp(time.time() if t is None else t, datetime.timezone.utc)
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def oracle_binary_sha256() -> str:
    """The 'executable' of an isa_model run: every oracle source file, by name and content."""
    h = hashlib.sha256()
    for name in sorted(os.listdir(ORACLE_DIR)):
        if name.endswith(".py"):
            with open(os.path.join(ORACLE_DIR, name), "rb") as f:
                data = f.read()
            h.update(name.encode() + b"\0" + _sha(data).encode() + b"\n")
    return h.hexdigest()


def specs_sha256() -> str:
    h = hashlib.sha256()
    d = REPO_ROOT / "specs_cacheflex"
    for p in sorted(d.glob("*.md")):
        h.update(p.name.encode() + b"\0" + _sha(p.read_bytes()).encode() + b"\n")
    return h.hexdigest()


def _git(*args: str) -> Optional[bytes]:
    try:
        return subprocess.run(["git", "-C", str(REPO_ROOT)] + list(args), check=True, stdout=subprocess.PIPE,
                              stderr=subprocess.DEVNULL).stdout
    except (OSError, subprocess.CalledProcessError):
        return None


def source_revisions() -> Dict[str, Any]:
    """parent = git HEAD; chipyard / ocelot = contracts/source_lock.json pins; patch_hash = SHA-256 of the
    uncommitted working-tree delta (tracked diff + untracked files), so a dirty tree is never mistaken for HEAD."""
    head = (_git("rev-parse", "HEAD") or b"").decode().strip() or None
    pins = {p["path"]: p["sha"] for p in source_lock()["pins"]}
    h = hashlib.sha256(_git("diff", "HEAD", "--binary") or b"")
    for rel in sorted((_git("ls-files", "--others", "--exclude-standard") or b"").decode().splitlines()):
        full = REPO_ROOT / rel
        if full.is_file():
            h.update(rel.encode() + b"\0" + _sha(full.read_bytes()).encode() + b"\n")
    return {"parent": head, "chipyard": pins["3rdparty/chipyard"], "ocelot": pins["3rdparty/riscv-ocelot"],
            "patch_hash": h.hexdigest()}


class Cell(object):
    def __init__(self, kind: str, tid: str, vlen: int):
        self.kind, self.tid, self.vlen = kind, tid, vlen
        if kind == "V":
            self.test_id, self.cell_id, self.stem = tid, "vlen%d" % vlen, tid
            self.variant = VARIANT.get(tid, "CF-ON")
        else:
            self.test_id, self.cell_id = SCOREBOARD_TEST, "%s/tlm/vlen%d" % (tid, vlen)
            self.stem, self.variant = "%s_%s" % (SCOREBOARD_TEST, tid), "CF-ON"

    def scope(self) -> Dict[str, Any]:
        return {"test_id": self.test_id, "cell_id": self.cell_id, "environment": ENVIRONMENT,
                "vlen_bits": self.vlen, "variant": self.variant}

    def run(self) -> Dict[str, Any]:
        try:
            if self.kind == "V":
                return vsuite.run(self.tid, self.vlen)
            r = osuite.check(self.tid, self.vlen)
            r.update(spm_ways=1, variant="CF-ON")      # the scoreboard reference allocates one way
            return r
        except Exception as e:  # never a missing row
            return {"id": self.tid, "vlen": self.vlen, "passed": False, "checks": 0, "failed": 1,
                    "failures": ["exception: %s: %s" % (type(e).__name__, e)], "counters": {},
                    "variant": self.variant, "spm_ways": 0}


def cells(vlens: Sequence[int] = VLENS) -> List[Cell]:
    out = []
    for vlen in sorted(vlens):                   # ascending 128 -> 2048
        out += [Cell("V", vid, vlen) for vid in vsuite.SUITE]
        out += [Cell("O", oid, vlen) for oid in osuite.OIDS]
    return out


def required_scope() -> List[Dict[str, Any]]:
    return [c.scope() for c in cells(VLENS)]


class Context(object):
    def __init__(self, out_dir: str):
        reg = load_registry()
        self.reg = reg
        self.out_dir = os.path.abspath(out_dir)
        self.run_id = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%d-%H%M%S") + "-cforacle"
        self.binary = oracle_binary_sha256()
        self.revs = source_revisions()
        reg_bytes = (REPO_ROOT / "contracts" / "interface_registry.json").read_bytes()
        self.spec_revs = {"interface_registry_version": reg["registry"]["registry_version"],
                          "interface_registry_sha256": _sha(reg_bytes), "specs_sha256": specs_sha256()}
        self.schema_version = reg["result_schema"]["version"]
        self.tools = {"compiler": "n/a (interpreted oracle)",
                      "simulator": "cforacle %s / %s %s" % (self.binary[:12], platform.python_implementation(),
                                                            platform.python_version()),
                      "vivado_xrt": "n/a", "host_os": "%s %s" % (platform.system(), platform.release())}


def _write(path: str, data: bytes) -> str:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as f:
        f.write(data)
    return _sha(data)


def emit(ctx: Context, cell: Cell, res: Dict[str, Any], t0: float, t1: float) -> str:
    """Write the cell's logs and receipt; return the receipt path."""
    vdir = os.path.join(ctx.out_dir, "vlen_%d" % cell.vlen)
    passed = bool(res.get("passed")) and (t1 - t0) <= TIMEOUT_S
    failures = list(res.get("failures") or [])
    failed = int(res.get("failed", len(failures)))
    if (t1 - t0) > TIMEOUT_S:
        failures.append("timeout: %.1f s > %d s" % (t1 - t0, TIMEOUT_S))
        failed += 1
    verdict = "PASS" if passed else "FAIL"
    alog = ["cforacle assertion log", "test_id: %s" % cell.test_id, "cell_id: %s" % cell.cell_id,
            "VLEN_bits: %d" % cell.vlen, "oracle_binary_sha256: %s" % ctx.binary,
            "checks: %d" % int(res.get("checks", 0)), "failed: %d" % failed, "verdict: %s" % verdict]
    alog += list(res.get("log") or [])
    alog += ["FAIL %s" % f for f in failures if f.startswith(("exception", "timeout"))]
    alog_bytes = ("\n".join(alog) + "\n").encode()
    cov = {"test_id": cell.test_id, "cell_id": cell.cell_id, "vlen_bits": cell.vlen,
           "counters": {k: int(v) for k, v in sorted((res.get("counters") or {}).items())},
           "fuzz_stats": res.get("fuzz_stats"), "tlm_events": res.get("events"), "spm_ways": res.get("spm_ways")}
    cov_bytes = (json.dumps(cov, sort_keys=True, indent=1) + "\n").encode()
    a_rel, c_rel = "logs/%s.assertion.log" % cell.stem, "logs/%s.coverage.json" % cell.stem
    a_sha = _write(os.path.join(vdir, a_rel), alog_bytes)
    c_sha = _write(os.path.join(vdir, c_rel), cov_bytes)
    counters = {k: int(v) for k, v in (res.get("counters") or {}).items()}
    for k in ("spm_reads", "spm_writes", "spm_bridge_ops", "spm_lsq_ops"):
        counters.setdefault(k, 0)
    vlenb = cell.vlen // 8
    stimulus = json.dumps({"test_id": cell.test_id, "cell_id": cell.cell_id, "vlen_bits": cell.vlen,
                           "oracle_binary_sha256": ctx.binary}, sort_keys=True).encode()
    receipt = {
        "schema_version": ctx.schema_version, "run_id": ctx.run_id, "test_id": cell.test_id,
        "cell_id": cell.cell_id, "timestamp_utc": _utc(t1), "environment": ENVIRONMENT,
        "runtime_mode": "bare_metal", "status": verdict,
        "classification": "DIAGNOSTIC_BRINGUP" if cell.vlen in (128, 256) else "FUNCTIONAL_SUBSET",
        "architecture": "riscv64", "backend_id": "riscv_rvv_cacheflex",
        "build_profile": "U50CacheFlexVLEN%d" % cell.vlen, "variant": res.get("variant", cell.variant),
        "source_revisions": dict(ctx.revs), "spec_revisions": dict(ctx.spec_revs), "tools": dict(ctx.tools),
        "vector": {"VLEN_bits": cell.vlen, "vlenb": vlenb, "SEW": 8, "LMUL": 1, "vl": vlenb, "fp16": False,
                   "isa_flags": "rv64imafdcv_xcacheflex", "physical_lanes": 0, "bus_width_bits": 0},
        "config": {"l2_ways": 8, "spm_ways": int(res.get("spm_ways", 0)), "clock_hz": 0,
                   "memory_map": "interface_registry memory_map (rtl_sim DRAM size)", "tiling": "n/a"},
        "workload": {"shape": {"op": "data_movement", "dims": {}}, "layout": "64 B SPM slots / 64 B lines",
                     "precision": "bitwise", "seed": 0, "input_sha256": _sha(stimulus),
                     "output_sha256": a_sha, "binary_sha256": ctx.binary},
        "execution": {"argv": [os.path.basename(sys.executable), "-m", "cforacle.runner", "--out", ctx.out_dir,
                               "--vlens", str(cell.vlen)],
                      "cwd": os.path.dirname(ORACLE_DIR), "timeout_s": TIMEOUT_S, "exit_code": 0 if passed else 1,
                      "start_utc": _utc(t0), "end_utc": _utc(t1)},
        "correctness": {"oracle": ORACLE_NAME, "tolerances": "exact_bitwise", "atol": 0.0, "rtol": 0.0,
                        "norm_error": 0.0 if passed else None, "k": 1, "nan_inf_count": 0,
                        "failing_elements": failed, "checksums": {"assertion_log_sha256": a_sha,
                                                                  "coverage_log_sha256": c_sha},
                        "verdict": verdict},
        "measurements": {"cycles": 0, "duration_s": round(t1 - t0, 6), "clock_hz": 0, "gflops": 0.0,
                         "bandwidth_gbps": 0.0, "counters": counters, "repetition_index": 0, "roi": ROI},
        "artifacts": [{"path": a_rel, "sha256": a_sha, "kind": "assertion_log",
                       "description": "per-check verdicts of %s at VLEN %d" % (cell.test_id, cell.vlen)},
                      {"path": c_rel, "sha256": c_sha, "kind": "coverage_log",
                       "description": "SPM / LSQ / conversion / fault counters and stimulus coverage"}],
        "blockers": [],
    }
    path = os.path.join(vdir, "%s.json" % cell.stem)
    _write(path, (json.dumps(receipt, indent=1, sort_keys=True) + "\n").encode())
    return path


def run(out_dir: str, vlens: Sequence[int] = VLENS, publication_root: Optional[str] = None,
        progress: Any = None) -> Dict[str, Any]:
    """Invalidate, run every cell of the requested widths, then (re)build DIR/summary.json."""
    out_dir = os.path.abspath(out_dir)
    os.makedirs(out_dir, exist_ok=True)
    root = os.path.abspath(publication_root or out_dir)
    vlens = sorted(set(vlens))
    removed: List[str] = []
    rerun_dirs = [out_dir] if vlens == sorted(VLENS) else [os.path.join(out_dir, "vlen_%d" % v) for v in vlens]
    for d in rerun_dirs:
        if os.path.isdir(d):
            removed += receipts.invalidate_for_rerun(root, d)
    summary = os.path.join(out_dir, "summary.json")
    if os.path.exists(summary):                      # an aggregate always depends on the rerun cells
        os.remove(summary)
        removed.append(summary)
    ctx = Context(out_dir)
    written, results = [], []
    for cell in cells(vlens):
        t0 = time.time()
        res = cell.run()
        t1 = time.time()
        path = emit(ctx, cell, res, t0, t1)
        written.append(path)
        results.append((cell, res))
        if progress:
            progress("%-8s %-22s %s" % (cell.test_id, cell.cell_id, "PASS" if res.get("passed") else "FAIL"))
    present = sorted(os.path.join(dp, f) for dp, _, fs in os.walk(out_dir) for f in fs
                     if f.endswith(".json") and os.path.basename(dp).startswith("vlen_"))
    agg = receipts.build_aggregate(present, required_scope(), out_dir, kind="qualification_summary",
                                   description="cforacle isa_model: V-001..V-025 and SIM-006 (O-01..O-12 "
                                               "scoreboard self-qualification) at VLEN 128..2048")
    _write(summary, (json.dumps(agg, indent=1, sort_keys=True) + "\n").encode())
    return {"summary": summary, "receipts": written, "removed": sorted(set(removed)), "aggregate": agg,
            "failed": [(c.test_id, c.cell_id) for c, r in results if not r.get("passed")]}


def main(argv: Optional[Sequence[str]] = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--out", required=True, help="publication directory for receipts and summary.json")
    ap.add_argument("--vlens", default=",".join(str(v) for v in VLENS), help="comma-separated widths")
    ap.add_argument("--publication-root", default=None,
                    help="root to scan for dependent stale aggregates (default: --out)")
    ap.add_argument("-q", "--quiet", action="store_true")
    a = ap.parse_args(argv)
    vlens = [int(v) for v in a.vlens.split(",") if v.strip()]
    bad = [v for v in vlens if v not in VLENS]
    if bad:
        ap.error("unsupported VLEN(s) %s; choose from %s" % (bad, list(VLENS)))
    r = run(a.out, vlens, a.publication_root, progress=None if a.quiet else print)
    errs = receipts.validate_aggregate_file(r["summary"], required_scope())
    totals = r["aggregate"]["totals"]
    print("summary: %s  %s" % (r["summary"], " ".join("%s=%d" % kv for kv in sorted(totals.items()) if kv[1])))
    for e in errs:
        print("AGGREGATE INVALID: %s" % e)
    for t, c in r["failed"]:
        print("FAIL: %s %s" % (t, c))
    return 0 if not errs and not r["failed"] else 1


if __name__ == "__main__":
    sys.exit(main())
