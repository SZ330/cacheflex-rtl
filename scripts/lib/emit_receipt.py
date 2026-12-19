#!/usr/bin/env python3
"""Emit a schema-valid non-PASS RESULT_SCHEMA receipt (BLOCKED / NOT_RUN / UNSUPPORTED).

Used by Makefile entry points whose flow or prerequisites do not exist yet, so they return an
actionable BLOCKED receipt instead of a fake PASS (BUILD_REPRO_SPEC.md section 4).  The receipt is
written to out/<date>/<run_id>/<profile>/manifest.json and validated before exit.

exit 2 = receipt written (BLOCKED / NOT_RUN / UNSUPPORTED); 1 = receipt failed validation.
"""

import argparse
import datetime
import hashlib
import json
import os
import pathlib
import subprocess
import sys
import uuid
from collections import OrderedDict

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "contracts"))

from cfcontracts import minischema  # noqa: E402
from cfcontracts.receipt import validate_receipt  # noqa: E402
from cfcontracts.registry import GENERATED_DIR, REGISTRY_PATH, load_registry, profile_by_id  # noqa: E402


def _git(args, cwd=ROOT):
    try:
        return subprocess.run(["git"] + args, cwd=str(cwd), capture_output=True, text=True,
                              timeout=60).stdout.strip() or None
    except (OSError, subprocess.TimeoutExpired):
        return None


def _gitlink(repo, path):
    out = _git(["ls-tree", "HEAD", "--", path], ROOT / repo) if (ROOT / repo).exists() else None
    return out.split()[2] if out else None


def _tool_versions():
    p = ROOT / "contracts" / "host_tools.json"
    if not p.is_file():
        return {}
    return {t["name"]: t.get("version") for t in json.loads(p.read_text())["tools"]}


def build(args, reg):
    now = datetime.datetime.now(datetime.timezone.utc).replace(microsecond=0)
    ts = now.strftime("%Y-%m-%dT%H:%M:%SZ")
    run_id = args.run_id or "%s-%s" % (now.strftime("%Y%m%dT%H%M%SZ"), uuid.uuid4().hex[:8])
    prof = profile_by_id(reg).get(args.profile)
    vlen = prof["vlen_bits"] if prof else args.vlen
    arm = args.environment == "arm_reference_gem5"
    tools = _tool_versions()
    specs = hashlib.sha256()
    for p in sorted((ROOT / "specs_cacheflex").glob("*.md")):
        specs.update(p.read_bytes())
    variant = args.variant or ("ARM-REF" if arm else ("CF-ON" if prof and prof["mode"] == "CF" else "BL"))
    cls = args.classification or ("REFERENCE_REPRODUCTION" if arm else
                                   ("DIAGNOSTIC_BRINGUP" if vlen in (128, 256) else "PROJECT_EXTENSION"))
    backend = "arm_sve_reference" if arm else (
        "riscv_rvv_cacheflex" if variant.startswith("CF") else "riscv_rvv_baseline")
    if args.environment in ("build_only", "fpga_synthesis", "fpga_placed_routed"):
        mode = "none"
    else:
        mode = "arm_reference" if arm else args.runtime_mode
    r = OrderedDict([
        ("schema_version", reg["result_schema"]["version"]), ("run_id", run_id), ("test_id", args.test_id),
        ("cell_id", args.cell_id or "%s/%s" % (args.profile, variant)), ("timestamp_utc", ts),
        ("environment", args.environment), ("runtime_mode", mode), ("status", args.status),
        ("classification", cls), ("architecture", "aarch64" if arm else "riscv64"), ("backend_id", backend),
        ("build_profile", args.profile), ("variant", variant),
        ("source_revisions", OrderedDict([("parent", _git(["rev-parse", "HEAD"])),
                                          ("chipyard", _gitlink(".", "3rdparty/chipyard")),
                                          ("ocelot", _gitlink("3rdparty/chipyard", "generators/boom")),
                                          ("patch_hash", None)])),
        ("spec_revisions", OrderedDict([("interface_registry_version", reg["registry"]["registry_version"]),
                                        ("interface_registry_sha256",
                                         hashlib.sha256(REGISTRY_PATH.read_bytes()).hexdigest()),
                                        ("specs_sha256", specs.hexdigest())])),
        ("tools", OrderedDict([("compiler", tools.get("riscv64-unknown-elf-gcc")),
                               ("simulator", tools.get("verilator")), ("vivado_xrt", tools.get("vivado")),
                               ("host_os", os.uname().sysname + " " + os.uname().release)])),
        ("vector", OrderedDict([("VLEN_bits", vlen), ("vlenb", vlen // 8), ("SEW", None), ("LMUL", None),
                                ("vl", None), ("fp16", None), ("isa_flags", reg["guest_abi"]["march"]),
                                ("physical_lanes", None), ("bus_width_bits", None)])),
        ("config", OrderedDict([("l2_ways", reg["spm"]["geometry"]["l2_ways"]), ("spm_ways", None),
                                ("clock_hz", None), ("memory_map", reg["memory_map"]["id"]), ("tiling", None)])),
        ("workload", OrderedDict((k, None) for k in reg["result_schema"]["object_keys"]["workload"])),
        ("execution", OrderedDict([("argv", sys.argv), ("cwd", str(ROOT)), ("timeout_s", None),
                                   ("exit_code", 2), ("start_utc", ts), ("end_utc", ts)])),
        ("correctness", OrderedDict([("oracle", None), ("tolerances", None), ("atol", None), ("rtol", None),
                                     ("norm_error", None), ("checksums", None), ("verdict", "NOT_RUN")])),
        ("measurements", OrderedDict((k, None) for k in reg["result_schema"]["object_keys"]["measurements"])),
        ("artifacts", []),
        ("blockers", [OrderedDict([("reason", args.reason), ("prerequisite", args.prerequisite),
                                   ("evidence", args.evidence), ("next_action", args.next_action)])]
         if args.status in ("BLOCKED", "UNSUPPORTED") else []),
    ])
    return r


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--status", default="BLOCKED", choices=["BLOCKED", "NOT_RUN", "UNSUPPORTED"])
    ap.add_argument("--environment", required=True)
    ap.add_argument("--runtime-mode", default="bare_metal")
    ap.add_argument("--profile", required=True, help="hardware profile id, 'none' or 'arm_reference'")
    ap.add_argument("--vlen", type=int, default=0, help="VLEN when --profile is not a hardware profile")
    ap.add_argument("--variant")
    ap.add_argument("--classification")
    ap.add_argument("--test-id", required=True)
    ap.add_argument("--cell-id")
    ap.add_argument("--run-id")
    ap.add_argument("--reason", required=True)
    ap.add_argument("--prerequisite", required=True)
    ap.add_argument("--evidence", required=True)
    ap.add_argument("--next-action", required=True)
    ap.add_argument("--out-root", default=str(ROOT / "out"))
    args = ap.parse_args(argv)
    reg = load_registry()
    r = build(args, reg)
    schema = json.loads((GENERATED_DIR / "result_receipt.schema.json").read_text())
    errs = validate_receipt(r, reg) + ["schema: " + e for e in minischema.errors(schema, r)]
    out = pathlib.Path(args.out_root) / r["timestamp_utc"][:10] / r["run_id"] / args.profile / "manifest.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(r, indent=2) + "\n", encoding="utf-8")
    if errs:
        for e in errs:
            print("emit_receipt: INVALID %s" % e, file=sys.stderr)
        return 1
    print("%s: %s %s/%s -> %s" % (args.status, args.test_id, args.environment, args.profile, out))
    for b in r["blockers"]:
        print("  reason: %s\n  prerequisite: %s\n  next_action: %s" % (b["reason"], b["prerequisite"],
                                                                   b["next_action"]))
    return 2


if __name__ == "__main__":
    sys.exit(main())
