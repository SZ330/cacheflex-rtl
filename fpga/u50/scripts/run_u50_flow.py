#!/usr/bin/env python3
"""AMD Alveo U50 Vivado 2025.1 flow and RESULT_SCHEMA receipts (BUILD_REPRO_SPEC.md u50-synth-{128..2048},
u50-route-{128..2048}; U50_FPGA_HOST_SPEC.md sections 1-2; VERIFICATION_SPEC.md U50-B01..B08, U50-P01..P07).

  run_u50_flow.py synth   [--vlen W ... | --all]   OOC synthesis of cf_u50_shell_top, ascending VLEN
  run_u50_flow.py route   [--vlen W ... | --all]   opt / place / phys_opt / route of the synth checkpoint
  run_u50_flow.py board-xdc                        place the Flow B CATTRIP-safe top with both board XDCs
  run_u50_flow.py preflight                        U50-B01..B08 board preflight (read-only local probes)
  run_u50_flow.py soc-blocked [--mode bl|cf]       BLOCKED BUILD-06 / 07a / 07b receipts for BL/CF SoC profiles
                                                   that were not built (run_u50_soc.py writes the built ones)
  run_u50_flow.py all     [--vlen ... | --all]     board-xdc, synth, route, preflight, soc-blocked
  run_u50_flow.py validate MANIFEST...             RESULT_SCHEMA validation of written receipts
  common: --run-id ID  --out-root DIR (default out/)  --part u50|u50lv  --threads N (<= 8)
  synth / route --build-gate --vlen W: the per-width BUILD-06 / BUILD-07a, 07b gate behind make u50-synth-<w> /
          u50-route-<w> (scripts/flows/u50_<step>.sh): shell flow, then the width's BL and CF SoC through
          run_u50_soc.py when CF_U50_SOC_ROOT names the Chipyard export tree (phase1_bl_qual/, phase2_cf_rtl/);
          without it the SoC receipts are BLOCKED.  Exit 0 gate PASS, 2 gate BLOCKED, 1 anything FAILED

What the receipts claim (and do not), U50_FPGA_HOST_SPEC.md sections 1-2 shell-only (pre-SoC) receipts:
  * synth / route receipts describe the U50 platform shell (HREG-MAP-1 control block, HBM guard, CATTRIP,
    SLR crossing) with the CFMG guest stub in the guest slot - NOT the Ocelot BL/CF SoC.  They use
    runtime_mode none, build_profile "none", variant U50-SHELL-GUEST-STUB, backend_id none, classification
    DIAGNOSTIC_BRINGUP, architecture riscv64.  U50-P01 (fpga_synthesis) reports utilization and a
    post-synthesis timing ESTIMATE only (measurements.fpga.timing_estimate, no wns_ns / tns_ns; shell
    FPGA_SYNTHESIS_PASS); U50-P02 (fpga_placed_routed) is the timing sign-off: routed WNS / TNS >= 0 at
    ap_clk = 300 MHz (shell FPGA_TIMING_PASS).  Either is PASS only when Vivado ran clean: zero black
    boxes, every clock constrained, no unconstrained internal endpoint, report_cdc clean, no DRC error, and
    after routing WNS / TNS / WHS / THS / WPWS / TPWS >= 0 with every net routed.  Anything else is FAIL
    with the reasons recorded.  They never claim U50_SCALAR_READY, U50_RVV_*_READY or BUILD-06 / BUILD-07.
  * BUILD-06 / BUILD-07a / BUILD-07b receipts for the real BL / CF profiles come from run_u50_soc.py (GUEST_KIND=1).  For a
    profile that was not built they are BLOCKED: the SoC export is a multi-hour Chipyard build kept outside git,
    and an .xclbin / bitstream needs the installed U50 platform + XRT.
  * U50-B01..B08 stay BLOCKED on any host where they were not verified on the card; the probes are local and
    read-only (lspci, xbutil if installed); nothing is run on other hosts.
Receipts go to <out-root>/<date>/<run_id>/<cell>/<stage>/manifest.json with their reports next to them
and are validated (generated JSON Schema + contracts/cfcontracts/receipt.py with artifact hashes) before
the command returns.  Vivado runs with HOME and TMPDIR under $TMPDIR (default /workspace/tmp) and
general.maxThreads <= 8.
"""
from __future__ import annotations

import argparse
import datetime
import hashlib
import json
import os
import re
import shutil
import signal
import socket
import subprocess
import sys
import uuid
from collections import OrderedDict
from pathlib import Path

U50 = Path(__file__).resolve().parents[1]
ROOT = U50.parents[1]
sys.path[:0] = [str(ROOT / "contracts"), str(U50 / "scripts")]        # the scripts import each other

from cfcontracts import minischema  # noqa: E402
from cfcontracts.receipt import validate_receipt  # noqa: E402
from cfcontracts.registry import (GENERATED_DIR, REGISTRY_PATH, load_registry, profile_by_id,  # noqa: E402
                                  source_lock_pins)

VLENS = (128, 256, 512, 1024, 2048)
PARTS = {"u50": ("xcu50-fsvh2104-2-e", "A-U50-P00G-PQ-G"), "u50lv": ("xcu50-fsvh2104-2lv-e", "A-U50-P00G-LV-G")}
BOARD_XDC = {"u50": U50 / "xdc/board/u50_A-U50-P00G-PQ-G.xdc", "u50lv": U50 / "xdc/board/u50lv_A-U50-P00G-LV-G.xdc"}
KERNEL_XDCS = [U50 / "xdc/u50_kernel_timing.xdc", U50 / "xdc/u50_cdc.xdc", U50 / "xdc/u50_slr_pblocks.xdc"]
VARIANT = "U50-SHELL-GUEST-STUB"
SHELL_FLOW = "flow_a_rtl_kernel_out_of_context(ap_ctrl_none, HOST_REG_BASE=0x0000, platform=not_installed)"
NETLIST_RULE = ("sha256 of the Vivado funcsim Verilog netlist with its volatile '// Date', '// Host' and "
                "'// Command' header lines removed")
TEST_IDS = {"synth": "U50-P01", "route": "U50-P02"}
ENVIRONMENTS = {"synth": "fpga_synthesis", "route": "fpga_placed_routed"}
SLRS = ("SLR0", "SLR1")
RESOURCES = OrderedDict([("LUT", "CLB LUTs"), ("FF", "CLB Registers"), ("DSP", "DSPs"),
                         ("BRAM", "Block RAM Tile"), ("URAM", "URAM")])
BOARD_CHECKS = OrderedDict([
    ("U50-B01", "SKU / serial / PCIe ID"),
    ("U50-B02", "Vivado part / XDC / shell"),
    ("U50-B03", "HBM_CATTRIP_LS wiring"),
    ("U50-B04", "airflow / 75 W / telemetry"),
    ("U50-B05", "PCIe / XRT link"),
    ("U50-B06", "volatile golden-safe load"),
    ("U50-B07", "HBM calibration + 4 KiB AXI stress"),
    ("U50-B08", "host reset / recovery"),
])


# ---------------------------------------------------------------------------------------------- helpers
def now_utc() -> str:
    return datetime.datetime.now(datetime.timezone.utc).replace(microsecond=0).strftime("%Y-%m-%dT%H:%M:%SZ")


def sha256_file(p: Path) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def git(*args: str, cwd: Path = ROOT) -> str | None:
    try:
        r = subprocess.run(["git", *args], cwd=str(cwd), capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return r.stdout.strip() or None if r.returncode == 0 else None


def tmpdir() -> Path:
    t = Path(os.environ.get("TMPDIR") or "/workspace/tmp")
    t.mkdir(parents=True, exist_ok=True)
    return t


def threads(n: int) -> int:
    return max(1, min(8, n))


def host_tools() -> dict:
    return {t["name"]: t for t in json.loads((ROOT / "contracts/host_tools.json").read_text())["tools"]}


def vivado_bin() -> str:
    return host_tools()["vivado"]["path"]


def vivado_env() -> dict:
    env = dict(os.environ)
    t = tmpdir()
    home = t / "cf_u50_vivado_home"   # private HOME: never read / write the user's ~/.Xilinx
    home.mkdir(parents=True, exist_ok=True)
    env.update(HOME=str(home), TMPDIR=str(t), XILINX_LOCAL_USER_DATA="no")
    return env


SHELL = "xilinx_u50_gen3x16_xdma_5_202210_1"


def u50_platforms() -> list[Path]:
    """the .xpfm of every U50 platform in a directory of $PLATFORM_REPO_PATHS (Vitis' own search path) or /opt/xilinx/platforms"""
    dirs = [Path(d) for d in [*os.environ.get("PLATFORM_REPO_PATHS", "").split(":"), "/opt/xilinx/platforms"] if d]
    return [x for d in dirs if d.is_dir() for x in sorted(d.glob("*u50*/*u50*.xpfm"))]


def u50_platform() -> Path | None:
    """the installed .xpfm of the shell of this project"""
    return next((x for x in u50_platforms() if x.stem == SHELL), None)


def xdc_clocks() -> dict:
    """{clock name: period ns} declared by u50_kernel_timing.xdc (ap_clk + the async sideband virtual clock)."""
    text = "\n".join(ln.split("#", 1)[0] for ln in (U50 / "xdc/u50_kernel_timing.xdc").read_text().splitlines())
    return {n: float(p) for n, p in re.findall(r"create_clock\s+-name\s+(\w+)\s+-period\s+([\d.]+)", text)}


def clock_period_ns() -> float:
    return xdc_clocks()["ap_clk"]


def run_vivado(tcl: str, tclargs: dict, workdir: Path, log_name: str, timeout_s: int) -> tuple[int, list[str], str, str]:
    workdir.mkdir(parents=True, exist_ok=True)
    argv = [vivado_bin(), "-mode", "batch", "-nojournal", "-log", str(workdir / log_name),
            "-source", str(U50 / "tcl" / tcl), "-tclargs"] + [f"{k}={v}" for k, v in tclargs.items()]
    start = now_utc()
    p = subprocess.Popen(argv, cwd=str(workdir), env=vivado_env(), stdout=subprocess.DEVNULL, stderr=subprocess.STDOUT)
    try:
        rc = p.wait(timeout_s)
    except subprocess.TimeoutExpired:
        kill_tree(p.pid)   # vivado is a shell wrapper: killing only that would leave the tool running
        p.wait()
        rc = 124
    return rc, argv, start, now_utc()


def kill_tree(pid: int) -> None:
    """SIGKILL a process and all its descendants, parents first so that nothing is respawned"""
    kids = subprocess.run(["ps", "-o", "pid=", "--ppid", str(pid)], capture_output=True, text=True).stdout.split()
    try:
        os.kill(pid, signal.SIGKILL)
    except ProcessLookupError:
        pass
    for k in kids:
        kill_tree(int(k))


# ---------------------------------------------------------------------------------------------- report parsing
def _table_rows(text: str, header_key: str):
    """yield (header cells, row cells) for every '|'-table whose header row contains header_key."""
    lines = text.splitlines()
    i = 0
    while i < len(lines):
        ln = lines[i]
        if ln.startswith("|") and header_key in ln:
            head = [c.strip() for c in ln.strip().strip("|").split("|")]
            j = i + 1
            while j < len(lines) and (lines[j].startswith("|") or lines[j].startswith("+")):
                if lines[j].startswith("|"):
                    yield head, [c.strip() for c in lines[j].strip().strip("|").split("|")]
                j += 1
            i = j
        else:
            i += 1


def _num(s: str):
    s = s.strip().replace(",", "")
    if s.startswith("<"):
        s = s[1:]
    try:
        return int(s)
    except ValueError:
        return float(s)


def parse_used(text: str) -> dict:
    """{resource: used} from report_utilization site tables (column 'Used')."""
    out = {}
    for head, row in _table_rows(text, "Site Type"):
        if "Used" not in head:
            continue
        name = row[0].rstrip("*").strip()
        for res, label in RESOURCES.items():
            if name == label and res not in out:
                out[res] = _num(row[head.index("Used")])
    for res in RESOURCES:
        out.setdefault(res, 0)
    return out


def over_capacity(text: str) -> list[str]:
    """resources of which report_utilization says the design needs more than the device has"""
    out = []
    for head, row in _table_rows(text, "Site Type"):
        if "Used" in head and "Available" in head and row[0].rstrip("*").strip() in RESOURCES.values():
            used, have = (_num(row[head.index(c)]) for c in ("Used", "Available"))
            if used > have:
                out.append(f"does not fit the device: {used} of {have} {row[0].rstrip('*').strip()}")
    return list(dict.fromkeys(out))


def parse_slr(text: str) -> dict:
    """{SLR: {resource: used}} from report_utilization -slr."""
    per = {s: {} for s in SLRS}
    for head, row in _table_rows(text, "SLR0"):
        if head[0] != "Site Type" or "SLR1" not in head:
            continue
        name = row[0].rstrip("*").strip()
        for res, label in RESOURCES.items():
            if name == label:
                for s in SLRS:
                    per[s].setdefault(res, _num(row[head.index(s)]))
    for s in SLRS:
        for res in RESOURCES:
            per[s].setdefault(res, 0)
    return per


def parse_timing_summary(text: str) -> dict:
    lines = text.splitlines()
    for i, ln in enumerate(lines):
        if ln.strip().startswith("WNS(ns)") and "TNS(ns)" in ln:
            vals = lines[i + 2].split()
            keys = ["wns_ns", "tns_ns", "tns_failing", "tns_total", "whs_ns", "ths_ns", "ths_failing",
                    "ths_total", "wpws_ns", "tpws_ns", "tpws_failing", "tpws_total"]
            return {k: (_num(v) if v not in ("NA", "inf") else None) for k, v in zip(keys, vals)}
    return {}


def parse_check_timing(text: str) -> dict:
    out = {}
    for m in re.finditer(r"checking\s+(\w+)\s+\((\d+)\)", text):
        out[m.group(1)] = int(m.group(2))
    m = re.search(r"There are (\d+) pins that are not constrained for maximum delay due to constant clock", text)
    if m and int(m.group(1)):
        out["constant_clock_endpoints"] = int(m.group(1))
    return out


def parse_cdc(text: str) -> dict:
    """report_cdc summary: {id: (severity, count, description)} and severity totals."""
    rows = re.findall(r"^(CDC-\d+)\s+(Critical|Warning|Info)\s+(\d+)\s+(.+?)\s*$", text, re.M)
    sev = {"Critical": 0, "Warning": 0, "Info": 0}
    for _, s, c, _ in rows:
        sev[s] += int(c)
    return {"critical": sev["Critical"], "warning": sev["Warning"], "info": sev["Info"],
            "rules": {i: {"severity": s, "count": int(c), "description": d} for i, s, c, d in rows}}


def parse_drc(text: str) -> dict:
    sev: dict = {}
    size = 0       # of the errors, those of rule UTLZ: more cells than the device has sites
    for head, row in _table_rows(text, "Severity"):
        if "Rule" in head and ("Checks" in head or "Violations" in head):
            col = head.index("Checks") if "Checks" in head else head.index("Violations")
            s = row[head.index("Severity")]
            sev[s] = sev.get(s, 0) + _num(row[col])
            size += _num(row[col]) if s == "Error" and row[head.index("Rule")].startswith("UTLZ-") else 0
    return {"errors": sev.get("Error", 0), "critical_warnings": sev.get("Critical Warning", 0),
            "warnings": sev.get("Warning", 0), "advisories": sev.get("Advisory", 0),
            **({"over_utilization_errors": size} if size else {})}


def netlist_sha256(p: Path) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for ln in f:
            if ln.startswith((b"// Date", b"// Host", b"// Command")):
                continue
            h.update(ln)
    return h.hexdigest()


def xdc_sha256() -> tuple[str, list]:
    h = hashlib.sha256()
    files = []
    for p in KERNEL_XDCS:
        b = p.read_bytes()
        h.update(p.name.encode() + b"\0" + b)
        files.append({"path": str(p.relative_to(ROOT)), "sha256": hashlib.sha256(b).hexdigest()})
    return h.hexdigest(), files


# ---------------------------------------------------------------------------------------------- receipts
def base_receipt(reg: dict, *, run_id: str, test_id: str, cell_id: str, environment: str, runtime_mode: str,
                 status: str, classification: str, backend_id: str, build_profile: str, variant: str,
                 vlen: int, argv: list, cwd: str, exit_code, start: str, end: str, timeout_s=None) -> OrderedDict:
    specs = hashlib.sha256()
    for p in sorted((ROOT / "specs_cacheflex").glob("*.md")):
        specs.update(p.read_bytes())
    pins = source_lock_pins()
    chipyard = (git("ls-tree", "HEAD", "--", "3rdparty/chipyard") or "").split()
    patch = git("diff", "HEAD", "--", "fpga")
    tools = host_tools()
    return OrderedDict([
        ("schema_version", reg["result_schema"]["version"]), ("run_id", run_id), ("test_id", test_id),
        ("cell_id", cell_id), ("timestamp_utc", end), ("environment", environment),
        ("runtime_mode", runtime_mode), ("status", status), ("classification", classification),
        ("architecture", "riscv64"), ("backend_id", backend_id), ("build_profile", build_profile),
        ("variant", variant),
        ("source_revisions", OrderedDict([
            ("parent", git("rev-parse", "HEAD")),
            # gitlink recorded in the parent tree; generators/boom is not checked out here, so its pin
            # comes from contracts/source_lock.json
            ("chipyard", chipyard[2] if len(chipyard) > 2 else pins.get("3rdparty/chipyard")),
            ("ocelot", pins.get("3rdparty/chipyard/generators/boom")),
            ("patch_hash", hashlib.sha256(patch.encode()).hexdigest() if patch else None)])),
        ("spec_revisions", OrderedDict([
            ("interface_registry_version", reg["registry"]["registry_version"]),
            ("interface_registry_sha256", hashlib.sha256(REGISTRY_PATH.read_bytes()).hexdigest()),
            ("specs_sha256", specs.hexdigest())])),
        ("tools", OrderedDict([("compiler", None), ("simulator", None),
                               ("vivado_xrt", "Vivado " + tools["vivado"]["version"]),
                               ("host_os", os.uname().sysname + " " + os.uname().release)])),
        ("vector", OrderedDict([("VLEN_bits", vlen), ("vlenb", vlen // 8), ("SEW", None), ("LMUL", None),
                                ("vl", None), ("fp16", None), ("isa_flags", None), ("physical_lanes", None),
                                ("bus_width_bits", None)])),
        ("config", OrderedDict([("l2_ways", reg["spm"]["geometry"]["l2_ways"]), ("spm_ways", None),
                                ("clock_hz", None), ("memory_map", reg["memory_map"]["id"]), ("tiling", None)])),
        ("workload", OrderedDict((k, None) for k in reg["result_schema"]["object_keys"]["workload"])),
        ("execution", OrderedDict([("argv", argv), ("cwd", cwd), ("timeout_s", timeout_s),
                                   ("exit_code", exit_code), ("start_utc", start), ("end_utc", end)])),
        ("correctness", OrderedDict([("oracle", None), ("tolerances", None), ("atol", None), ("rtol", None),
                                     ("norm_error", None), ("checksums", None), ("verdict", "NOT_APPLICABLE")])),
        ("measurements", OrderedDict((k, None) for k in reg["result_schema"]["object_keys"]["measurements"])),
        ("artifacts", []),
        ("blockers", []),
    ])


def blocker(reason: str, prerequisite: str, evidence: str, next_action: str) -> OrderedDict:
    return OrderedDict([("reason", reason), ("prerequisite", prerequisite), ("evidence", evidence),
                        ("next_action", next_action)])


def run_date(run_id: str, now: datetime.datetime) -> str:
    """receipts of one run that are written on different days still go to one directory"""
    return f"{run_id[:4]}-{run_id[4:6]}-{run_id[6:8]}" if re.match(r"\d{8}T", run_id) else now.strftime("%Y-%m-%d")


def write_receipt(reg: dict, r: dict, out_dir: Path) -> list[str]:
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / "manifest.json"
    path.write_text(json.dumps(r, indent=2) + "\n", encoding="utf-8")
    must = ("ooc_clock_xdc", "platform_blocker") if r["environment"] in ENVIRONMENTS.values() else ()   # VERIFICATION_SPEC section 5
    return validate_file(reg, path) + [f"config.{k} is missing: every new build receipt has it" for k in must if k not in r["config"]]


def config_errors(cfg: dict, test_id: str) -> list[str]:
    """The two config fields that only U50 receipts have (VERIFICATION_SPEC section 5); the shared schema leaves `config` open.
    Archived and board-test receipts may omit either, see write_receipt() for new build receipts.  Only a build out of context
    has a clock constraint of its own: not BUILD-07b, and not a profile that was never built, which has no build_scope."""
    errs, x, b = [], cfg.get("ooc_clock_xdc"), cfg.get("platform_blocker")
    if x is not None and not (
            isinstance(x, dict) and set(x) == {"path", "sha256", "clock", "period_ns"}
            and all(isinstance(x[k], str) and x[k] for k in ("path", "clock"))
            and isinstance(x["sha256"], str) and re.fullmatch(r"[0-9a-f]{64}", x["sha256"])
            and type(x["period_ns"]) in (int, float) and x["period_ns"] > 0):
        errs.append(f"config.ooc_clock_xdc is neither null nor {{path, sha256, clock, period_ns}}: {x!r}")
    elif "ooc_clock_xdc" in cfg and (x is not None) != (cfg.get("build_scope") == "out_of_context_no_shell" and test_id != "BUILD-07b"):
        errs.append(f"config.ooc_clock_xdc is {'null' if x is None else 'given'} for {test_id} with build_scope {cfg.get('build_scope')}")
    if b is not None and not (isinstance(b, str) and b):
        errs.append(f"config.platform_blocker is neither null nor a text: {b!r}")
    return errs


def validate_file(reg: dict, path: Path) -> list[str]:
    schema = json.loads((GENERATED_DIR / "result_receipt.schema.json").read_text())
    r = json.loads(path.read_text())
    return (["schema: " + e for e in minischema.errors(schema, r)]
            + validate_receipt(r, reg, base_dir=str(path.parent), expected_environment=r.get("environment"))
            + (config_errors(r["config"], r.get("test_id")) if isinstance(r.get("config"), dict) else []))


def add_artifact(r: dict, out_dir: Path, src: Path, kind: str, description: str) -> None:
    dst = out_dir / "reports" / src.name
    dst.parent.mkdir(parents=True, exist_ok=True)
    if src.resolve() != dst.resolve():
        shutil.copyfile(src, dst)
    r["artifacts"].append(OrderedDict([("path", str(dst.relative_to(out_dir))), ("sha256", sha256_file(dst)),
                                       ("kind", kind), ("description", description)]))


def run_dir(args, cell: str, stage: str) -> Path:
    return Path(args.out_root) / args.date / args.run_id / cell / stage


def new_dir(args, cell: str, stage: str) -> Path:
    """run_dir() for a receipt this run does not have yet.  A receipt is never replaced in place: a published matrix names it by
    SHA-256 (VERIFICATION_SPEC section 6), so a rerun gets a run id of its own.  Files left without a receipt are removed."""
    if old := sorted(Path(args.out_root).glob(f"*/{args.run_id}/{cell}/{stage}/manifest.json")):
        raise SystemExit(f"{old[0]} exists and is never replaced: rerun with a new --run-id (--supersedes {args.run_id})")
    d = run_dir(args, cell, stage)
    if d.exists():
        shutil.rmtree(d)
    return d


def work_dir(args, vlen: int) -> Path:
    return tmpdir() / "cf_u50_vivado" / args.run_id / f"vlen{vlen}"


# ---------------------------------------------------------------------------------------------- shell flow
REPORT_KINDS = [
    ("utilization_{s}.rpt", "synthesis_report", "report_utilization (whole design)"),
    ("utilization_pblock_slr0_{s}.rpt", "synthesis_report", "report_utilization -pblocks pblock_slr0 (SLR0)"),
    ("utilization_pblock_slr1_{s}.rpt", "synthesis_report", "report_utilization -pblocks pblock_slr1 (SLR1)"),
    ("utilization_hier_{s}.rpt", "synthesis_report", "report_utilization -hierarchical"),
    ("utilization_slr_{s}.rpt", "utilization_report", "report_utilization -slr (placed SLR usage)"),
    ("timing_summary_{s}.rpt", "timing_report", "report_timing_summary -report_unconstrained"),
    ("slr_crossing_{s}.rpt", "timing_report", "worst SLR1 <-> SLR0 register-slice paths"),
    ("check_timing_{s}.rpt", "check_timing_report", "check_timing -verbose"),
    ("clocks_{s}.rpt", "clock_report", "report_clocks"),
    ("clock_interaction_{s}.rpt", "clock_report", "report_clock_interaction"),
    ("cdc_{s}.rpt", "cdc_report", "report_cdc -details"),
    ("drc_{s}.rpt", "drc_report", "report_drc"),
    ("route_status_{s}.rpt", "route_status_report", "report_route_status"),
    ("congestion_{s}.rpt", "congestion_report", "report_design_analysis -congestion"),
    ("facts_{s}.json", "vivado_facts", "black boxes, clocks, pblock membership, worst slacks (Tcl)"),
]


def judge(wd: Path, stage: str, rc: int, facts: dict, want_clocks: dict, have_netlist: bool, capacity: bool = True) -> dict:
    """parse the Vivado reports of one stage and list every reason why it is not a PASS (fails closed).
    capacity=False: the caller judges the size (the SoC builds do so after opt_design)."""
    s = "synth" if stage == "synth" else "routed"
    text = lambda name: (wd / name).read_text(errors="replace") if (wd / name).is_file() else ""  # noqa: E731
    ts = parse_timing_summary(text(f"timing_summary_{s}.rpt"))
    ct = parse_check_timing(text(f"check_timing_{s}.rpt"))
    cdc = parse_cdc(text(f"cdc_{s}.rpt"))
    drc = parse_drc(text(f"drc_{s}.rpt"))
    reasons = []
    if rc != 0:
        reasons.append(f"vivado exit code {rc}")
    if not facts:
        reasons.append(f"facts_{s}.json missing (Vivado did not finish)")
    if facts.get("black_boxes", 1) != 0:
        reasons.append(f"{facts.get('black_boxes')} black boxes {facts.get('black_box_cells')}")
    got = {}
    for c in facts.get("clocks") or []:
        n, _, p = c.partition("=")
        got[n] = float(p) if p else None
    if got != want_clocks:
        reasons.append(f"clocks {facts.get('clocks')} differ from the XDC-declared clocks {want_clocks}")
    if facts and not str(facts.get("interrupt_driver") or "").startswith("FD"):
        reasons.append(f"interrupt is driven by {facts.get('interrupt_driver') or 'an unknown cell'}, not by a flip-flop: a CDC-10 in the shell")
    for k in ("no_clock", "unconstrained_internal_endpoints", "multiple_clock", "loops", "latch_loops",
              "no_input_delay", "no_output_delay", "partial_input_delay", "partial_output_delay"):
        # before opt_design a register whose clock pin is tied off (the unused JTAG clock) may still be there: it never
        # toggles and has no path to constrain.  A routed design must have none.
        n = ct.get(k, 0) - (ct.get("constant_clock_endpoints", 0) if k.startswith("unconstrained") and stage == "synth" else 0)
        if n != 0:
            reasons.append(f"check_timing {k} = {n}")
    if not ct:
        reasons.append("check_timing report missing or unparsable")
    cdc_clean = bool(text(f"cdc_{s}.rpt")) and cdc["critical"] == 0 and cdc["warning"] == 0
    if not cdc_clean:
        reasons.append(f"report_cdc not clean {cdc}")
    # before opt_design the over-utilization rule only repeats the size of the raw netlist
    if drc["errors"] - (0 if capacity or stage != "synth" else drc.get("over_utilization_errors", 0)) or drc["critical_warnings"]:
        reasons.append(f"DRC {drc}")
    if capacity:
        reasons += over_capacity(text(f"utilization_{s}.rpt"))
    if not have_netlist:
        reasons.append("netlist missing")
    if stage == "route":
        for k in ("wns_ns", "tns_ns", "whs_ns", "ths_ns", "wpws_ns", "tpws_ns"):
            v = ts.get(k)
            if not isinstance(v, (int, float)) or v < 0:
                reasons.append(f"{k} = {v}")
        if facts.get("unrouted_nets", 1) != 0:
            reasons.append(f"unrouted / conflicting nets: {facts.get('unrouted_nets')}")
    return {"ts": ts, "ct": ct, "cdc": cdc, "drc": drc, "cdc_clean": cdc_clean, "reasons": reasons}


def shell_receipt(args, reg: dict, stage: str, vlen: int, cf: int, part: str, wd: Path, run: tuple,
                  audit: Path | None) -> tuple[dict, Path, list[str]]:
    import run_u50_soc
    s = "synth" if stage == "synth" else "routed"
    rc, argv, start, end = run
    out_dir = new_dir(args, f"u50-shell-stub-vlen{vlen}", stage)
    facts_p = wd / f"facts_{s}.json"
    facts = json.loads(facts_p.read_text()) if facts_p.is_file() else {}
    text = lambda name: (wd / name).read_text(errors="replace") if (wd / name).is_file() else ""  # noqa: E731
    if stage == "synth":
        per_slr = {"SLR0": parse_used(text("utilization_pblock_slr0_synth.rpt")),
                   "SLR1": parse_used(text("utilization_pblock_slr1_synth.rpt"))}
        per_slr_source = "pblock assignment (u50_slr_pblocks.xdc) of the synthesized netlist"
    else:
        per_slr = parse_slr(text("utilization_slr_routed.rpt"))
        per_slr_source = "report_utilization -slr of the routed design"
    total = parse_used(text(f"utilization_{s}.rpt"))
    period = clock_period_ns()
    net_p = wd / f"cf_u50_shell_top_{s}_funcsim.v"
    xsha, xfiles = xdc_sha256()
    j = judge(wd, stage, rc, facts, xdc_clocks(), net_p.is_file())
    ts, ct, cdc, drc, cdc_clean, reasons = (j[k] for k in ("ts", "ct", "cdc", "drc", "cdc_clean", "reasons"))
    status = "PASS" if not reasons else "FAIL"

    r = base_receipt(reg, run_id=args.run_id, test_id=TEST_IDS[stage], cell_id=f"u50-shell-stub/vlen{vlen}",
                     environment=ENVIRONMENTS[stage], runtime_mode="none", status=status,
                     classification="DIAGNOSTIC_BRINGUP", backend_id="none", build_profile="none",
                     variant=VARIANT, vlen=vlen, argv=argv, cwd=str(wd), exit_code=rc, start=start, end=end,
                     timeout_s=args.timeout)
    r["vector"]["bus_width_bits"] = 256
    timing_xdc = U50 / "xdc/u50_kernel_timing.xdc"
    r["config"]["clock_hz"] = round(1e9 / period)
    # the shell alone is synthesized and routed out of context too: no platform shell around it, no bitstream
    r["config"]["build_scope"] = "out_of_context_no_shell"
    r["config"]["shell"] = "none_ooc"
    r["config"]["ooc_clock_xdc"] = OrderedDict([("path", str(timing_xdc.relative_to(ROOT))),
                                                ("sha256", sha256_file(timing_xdc)), ("clock", "ap_clk"),
                                                ("period_ns", period)])
    r["config"]["platform_blocker"] = lacking = run_u50_soc.link_prerequisite()
    if getattr(args, "supersedes", None):
        r["config"]["supersedes_run_id"] = args.supersedes
    r["config"]["fpga"] = OrderedDict([
        ("part", part.upper()), ("sku", [sku for p, sku in PARTS.values() if p == part][0]),
        ("shell", SHELL_FLOW), ("top", "cf_u50_shell_top"),
        ("generics", OrderedDict([("VLEN_BITS", vlen), ("CF_ENABLE", cf), ("GUEST_KIND", 0), ("HAS_HBM_IP", 0),
                                  ("C_M_AXI_HBM_DATA_WIDTH", 256), ("HOST_REG_BASE", 0)])),
        ("guest_core", "cf_u50_guest_stub (CFMG scripted guest; no RISC-V core, no RVV / CacheFlex SPM): "
                       "the Ocelot BL/CF SoC is built by run_u50_soc.py (BUILD-06/07 receipts)"),
        ("capabilities", "0x0000001C (HBM, COUNTERS, GUEST_RESET)"),
        ("xdc_sha256", xsha), ("xdc_files", xfiles),
        ("netlist_sha256", netlist_sha256(net_p) if net_p.is_file() else None),
        ("netlist_sha256_rule", NETLIST_RULE),
        ("netlist_raw_sha256", sha256_file(net_p) if net_p.is_file() else None),
        ("rtl_files", [OrderedDict([("path", str((U50 / 'rtl' / f).relative_to(ROOT))),
                                    ("sha256", sha256_file(U50 / 'rtl' / f))])
                       for f in (U50 / "rtl/cf_u50_files.f").read_text().split()]),
        ("vivado", facts.get("vivado_version")), ("max_threads", threads(args.threads)),
    ])
    timing = OrderedDict([
        ("wns_ns", ts.get("wns_ns")), ("tns_ns", ts.get("tns_ns")), ("whs_ns", ts.get("whs_ns")),
        ("ths_ns", ts.get("ths_ns")), ("wpws_ns", ts.get("wpws_ns")), ("tpws_ns", ts.get("tpws_ns")),
        ("failing_endpoints", ts.get("tns_failing")), ("total_endpoints", ts.get("tns_total")),
    ])
    fp = OrderedDict([
        ("stage", stage),
        # U50_FPGA_HOST_SPEC section 2 categories; shell-only receipts never reach FPGA_FUNCTIONAL_PASS or
        # any U50_* readiness tag
        ("fpga_category", None if reasons else ("FPGA_SYNTHESIS_PASS" if stage == "synth" else "FPGA_TIMING_PASS")),
        ("per_slr", per_slr), ("per_slr_source", per_slr_source), ("total", total),
        ("cdc_clean", cdc_clean), ("cdc", cdc), ("check_timing", ct), ("drc", drc),
        ("black_boxes", facts.get("black_boxes")), ("clocks", facts.get("clocks")),
        ("pblock_cells", facts.get("pblock_cells")), ("leaf_cells", facts.get("leaf_cells")),
        ("clock_period_ns", period),
    ])
    if stage == "synth":
        # U50-P01: utilization + a post-synthesis timing ESTIMATE only (no routing delays); it carries no
        # wns_ns / tns_ns so nothing can read it as the 300 MHz sign-off, which is the routed U50-P02 receipt
        fp["timing_estimate"] = timing
        fp["timing_signoff"] = OrderedDict([
            ("applicable", False),
            ("basis", "post-synthesis estimate, not sign-off; the ap_clk 300 MHz WNS/TNS >= 0 sign-off is the "
                      "routed U50-P02 (fpga_placed_routed) receipt of the same width")])
    else:
        fp.update(timing)
        wns = ts.get("wns_ns")
        fp["timing_signoff"] = OrderedDict([
            ("applicable", True), ("basis", "post-route report_timing_summary"), ("clock", "ap_clk"),
            ("period_ns", period), ("target_mhz", round(1000.0 / period, 1)),
            ("met", not any(r.split(" ")[0] in timing for r in reasons) and isinstance(wns, (int, float))),
            ("note", "platform shell sign-off at the stated shell clock (spec section 1: not an Ocelot timing "
                     "guarantee; per-width Ocelot SoC clocks come with BUILD-07)")])
        fp["achieved_fmax_mhz"] = round(1000.0 / (period - wns), 1) if isinstance(wns, (int, float)) else None
        fp["unrouted_nets"] = facts.get("unrouted_nets")
    fp["bitstream"] = f"BLOCKED: {lacking}" if lacking else "none: the shell with the stub guest is not linked into the platform"
    fp["status_reasons"] = reasons
    r["measurements"]["fpga"] = fp
    r["measurements"]["clock_hz"] = r["config"]["clock_hz"]
    for pat, kind, desc in REPORT_KINDS:
        p = wd / pat.format(s=s)
        if p.is_file():
            add_artifact(r, out_dir, p, kind, desc)
    log = wd / f"vivado_{stage}.log"
    if log.is_file():
        add_artifact(r, out_dir, log, "tool_log", "Vivado batch log")
    if audit is not None and audit.is_file():
        add_artifact(r, out_dir, audit, "xdc_audit", "audit_xdc_cattrip.py result (static + placed board XDC facts)")
    errs = write_receipt(reg, r, out_dir)
    return r, out_dir, errs


def static_audit(args) -> Path:
    """run audit_xdc_cattrip.py (with placed facts of this run if present); returns the JSON path."""
    bdir = tmpdir() / "cf_u50_vivado" / args.run_id / "board_xdc"
    bdir.mkdir(parents=True, exist_ok=True)
    out = bdir / "xdc_audit.json"
    facts = sorted(bdir.glob("*/board_xdc_facts.json"))
    cmd = [sys.executable, str(U50 / "scripts/audit_xdc_cattrip.py"), "--json", str(out)]
    for f in facts:
        cmd += ["--facts", str(f)]
    subprocess.run(cmd, capture_output=True, text=True)
    return out


def cmd_synth(args, reg: dict) -> int:
    rc_all = 0
    for vlen in args.vlens:     # before hours of Vivado
        new_dir(args, f"u50-shell-stub-vlen{vlen}", "synth")
    part = PARTS[args.part][0]
    audit = static_audit(args)
    for vlen in args.vlens:
        wd = work_dir(args, vlen)
        if wd.exists() and not args.keep:
            shutil.rmtree(wd)
        print(f"[u50-synth-{vlen}] vivado OOC synthesis on {part} -> {wd}", flush=True)
        run = run_vivado("synth_u50.tcl", OrderedDict([("root", ROOT), ("out", wd), ("vlen", vlen), ("cf", 1),
                                                       ("part", part), ("threads", threads(args.threads))]),
                         wd, "vivado_synth.log", args.timeout)
        r, out_dir, errs = shell_receipt(args, reg, "synth", vlen, 1, part, wd, run, audit)
        rc_all |= report(r, out_dir, errs)
    return rc_all


def cmd_route(args, reg: dict) -> int:
    rc_all = 0
    for vlen in args.vlens:     # before hours of Vivado
        new_dir(args, f"u50-shell-stub-vlen{vlen}", "route")
    part = PARTS[args.part][0]
    audit = static_audit(args)
    for vlen in args.vlens:
        wd = work_dir(args, vlen)
        if not (wd / "synth.dcp").is_file():
            print(f"[u50-route-{vlen}] no synthesis checkpoint for run {args.run_id}: synthesizing first", flush=True)
            a2 = argparse.Namespace(**vars(args))
            a2.vlens = [vlen]
            rc_all |= cmd_synth(a2, reg)
        print(f"[u50-route-{vlen}] vivado opt/place/route -> {wd}", flush=True)
        run = run_vivado("route_u50.tcl", OrderedDict([("out", wd), ("threads", threads(args.threads))]),
                         wd, "vivado_route.log", args.timeout)
        r, out_dir, errs = shell_receipt(args, reg, "route", vlen, 1, part, wd, run, audit)
        rc_all |= report(r, out_dir, errs)
    return rc_all


def report(r: dict, out_dir: Path, errs: list[str]) -> int:
    fp = r["measurements"].get("fpga") or {}
    t, tag = (fp["timing_estimate"], "estimated ") if "timing_estimate" in fp else (fp, "")
    print(f"  {r['status']} {r['test_id']} {r['cell_id']} ({r['environment']}): {tag}WNS {t.get('wns_ns')} "
          f"TNS {t.get('tns_ns')} WHS {t.get('whs_ns')} cdc_clean {fp.get('cdc_clean')} "
          f"black_boxes {fp.get('black_boxes')} per_slr {json.dumps(fp.get('per_slr'))}", flush=True)
    for reason in fp.get("status_reasons", []):
        print(f"    reason: {reason}")
    print(f"  receipt: {out_dir / 'manifest.json'}")
    if errs:
        for e in errs:
            print(f"  INVALID receipt: {e}")
        return 1
    return 0 if r["status"] in ("PASS", "BLOCKED", "UNSUPPORTED") else 1


# ---------------------------------------------------------------------------------------------- board XDC audit
def cmd_board_xdc(args, reg: dict) -> int:
    rc = 0
    bdir = tmpdir() / "cf_u50_vivado" / args.run_id / "board_xdc"
    for key, (part, sku) in PARTS.items():
        wd = bdir / key
        print(f"[board-xdc] {sku} {part}: place cf_u50_flowb_safe_top with {BOARD_XDC[key].name}", flush=True)
        r = run_vivado("audit_board_xdc.tcl", OrderedDict([("root", ROOT), ("out", wd), ("part", part),
                                                           ("xdc", BOARD_XDC[key]), ("threads", threads(args.threads))]),
                       wd, "vivado_board_xdc.log", args.timeout)
        if r[0] != 0 or not (wd / "board_xdc_facts.json").is_file():
            print(f"  vivado failed (exit {r[0]}), log {wd / 'vivado_board_xdc.log'}")
            rc = 1
    audit = static_audit(args)
    res = json.loads(audit.read_text())
    for c in res["checks"]:
        if not c["ok"]:
            print(f"  FAIL {c['check']}: {c['detail']}")
    print(f"[board-xdc] audit {'PASS' if res['ok'] else 'FAIL'} ({len(res['checks'])} checks) -> {audit}")
    dest = Path(args.out_root) / args.date / args.run_id / "board-xdc"
    dest.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(audit, dest / "xdc_audit.json")
    for key in PARTS:
        for f in ("board_xdc_facts.json", "io_placed.rpt", "drc_placed.rpt", "vivado_board_xdc.log"):
            if (bdir / key / f).is_file():
                (dest / key).mkdir(exist_ok=True)
                shutil.copyfile(bdir / key / f, dest / key / f)
    return rc | (0 if res["ok"] else 1)


# ---------------------------------------------------------------------------------------------- BLOCKED receipts
def probe_board() -> dict:
    """read-only local probes; never touches other hosts."""
    p = OrderedDict([("hostname", socket.getfqdn())])
    lspci = shutil.which("lspci") or ("/usr/sbin/lspci" if Path("/usr/sbin/lspci").exists() else None)
    if lspci:
        r = subprocess.run([lspci, "-d", "10ee:"], capture_output=True, text=True, timeout=60)
        p["lspci_xilinx"] = r.stdout.strip()
    else:
        p["lspci_xilinx"] = None
    xb = shutil.which("xbutil") or ("/opt/xilinx/xrt/bin/xbutil" if Path("/opt/xilinx/xrt/bin/xbutil").exists() else None)
    p["xbutil"] = xb
    p["xrt_installed"] = Path("/opt/xilinx/xrt").is_dir()
    p["u50_platforms"] = [str(x) for x in u50_platforms()]
    p["card_detected"] = bool(p["lspci_xilinx"])
    return p


def cmd_preflight(args, reg: dict) -> int:
    probe = probe_board()
    evidence = (f"read-only probes on {probe['hostname']}: lspci -d 10ee: -> {probe['lspci_xilinx']!r}; "
                f"xbutil {probe['xbutil'] or 'not installed'}; /opt/xilinx/xrt {'present' if probe['xrt_installed'] else 'absent'}; "
                f"U50 platforms {probe['u50_platforms'] or 'none'}")
    static_half = {
        "U50-B02": "static half done in this run: part XCU50-FSVH2104-2-E / -2LV-E checked against the Vivado part "
                   "database and both board XDCs placed (run_u50_flow.py board-xdc); the installed shell / platforminfo "
                   "needs the card",
        "U50-B03": "static half done in this run: cf_u50_cattrip_safe drives HBM_CATTRIP_LS (J18) Low without HBM IP / "
                   "ORs DRAM_0/1_STAT_CATTRIP with it (RTL suites + audit_xdc_cattrip.py), and both board XDCs give J18 "
                   "LVCMOS18 with a pulldown.  Before any physical load, under Flow A and under Flow B, a person compares the pin "
                   "with the UG1371 master XDC of the installed card.  Flow A: per .xclbin digest, against the record of "
                   "audit_link_cattrip.py (board_session.py attest, run --attest U50-B03=FILE; it loads no other .xclbin).  Flow B: "
                   "the board XDCs against the same file; this repository has no Flow B bitstream and no program that loads one",
        "U50-B07": "RTL half done: 4 KiB / range guard and AXI isolation verified in Verilator (tb_guard, tb_shell); "
                   "HBM calibration and stress need the card",
    }
    rc = 0
    for tid, what in BOARD_CHECKS.items():
        end = now_utc()
        r = base_receipt(reg, run_id=args.run_id, test_id=tid, cell_id=f"u50-board-preflight/{tid[-3:]}",
                         environment="u50_board", runtime_mode=("none" if tid in ("U50-B01", "U50-B02", "U50-B03", "U50-B04", "U50-B05", "U50-B06") else "bare_metal"), status="BLOCKED",
                         classification="DIAGNOSTIC_BRINGUP", backend_id="none", build_profile="none",
                         variant="U50-BOARD", vlen=0, argv=sys.argv, cwd=str(ROOT), exit_code=2, start=end, end=end)
        r["correctness"]["verdict"] = "NOT_RUN"
        reason = (f"{tid} ({what}) cannot be verified: no Alveo U50 is attached to {probe['hostname']}"
                  if not probe["card_detected"] else
                  f"{tid} ({what}): a Xilinx PCIe device is present, but this command runs nothing on a card; "
                  "board_session.py of the deployment bundle does")
        if tid in static_half:
            reason += "; " + static_half[tid]
        r["blockers"] = [blocker(
            reason,
            "physical Alveo U50 (A-U50-P00G-PQ-G or verified LV SKU) with XRT and its installed shell, i.e. the "
            "authoritative Phase 4 host user@u50-board-host.local, in a session that may open a shell there",
            evidence,
            f"copy the deployment bundle to the U50 host (board_remote.py push) and run board_session.py run --tests {tid}: "
            "the preflight U50-B01..B08 passes before any other test")]
        r["config"]["board"] = OrderedDict([("probe", probe)])
        if getattr(args, "supersedes", None):
            r["config"]["supersedes_run_id"] = args.supersedes
        out_dir = new_dir(args, "u50-board-preflight", tid)
        errs = write_receipt(reg, r, out_dir)
        rc |= report(r, out_dir, errs)
    return rc


def cmd_soc_blocked(args, reg: dict, steps=("synth", "route")) -> int:
    import run_u50_soc
    rc, lacking = 0, run_u50_soc.link_prerequisite()     # what v++ --link lacks on this host, e.g. scripts/xsd/k2f.xsl
    profiles = [p for p in profile_by_id(reg).values() if p["vlen_bits"] in args.vlens
                and p["mode"].lower() in (getattr(args, "mode", None) or ("bl", "cf"))]
    profiles.sort(key=lambda p: (p["vlen_bits"], p["mode"]))
    earlier = {}
    if getattr(args, "earlier", None):
        for p in Path(args.earlier).resolve().rglob("manifest.json"):
            r = json.loads(p.read_text())
            earlier[(r["build_profile"], r["test_id"])] = (str(p.relative_to(ROOT)), sha256_file(p), r)
        lost = [p["id"] for p in profiles if (p["id"], "BUILD-06") not in earlier]
        if lost:
            raise SystemExit(f"run_u50_flow: no receipt of {', '.join(lost)} in {args.earlier}")
    for step, test_id in (("synth", "BUILD-06"), ("route", "BUILD-07a"), ("route", "BUILD-07b")):
        if step not in steps:
            continue
        for prof in profiles:
            vlen, cf = prof["vlen_bits"], prof["mode"] == "CF"
            end = now_utc()
            r = base_receipt(reg, run_id=args.run_id, test_id=test_id, cell_id=f"{prof['id']}/{'CF-ON' if cf else 'BL'}",
                             environment=ENVIRONMENTS[step], runtime_mode="none", status="BLOCKED",
                             classification=prof.get("default_classification") or
                             ("DIAGNOSTIC_BRINGUP" if vlen in (128, 256) else "PROJECT_EXTENSION"),
                             backend_id="riscv_rvv_cacheflex" if cf else "riscv_rvv_baseline",
                             build_profile=prof["id"], variant="CF-ON" if cf else "BL", vlen=vlen, argv=sys.argv,
                             cwd=str(ROOT), exit_code=2, start=end, end=end)
            r["correctness"]["verdict"] = "NOT_RUN"
            r["vector"]["isa_flags"] = reg["guest_abi"]["march"]
            shell_ev = Path(args.out_root) / args.date / args.run_id / f"u50-shell-stub-vlen{vlen}" / step / "manifest.json"
            r["blockers"] = [blocker(
                f"u50-{step}-{vlen} for {prof['id']} was not built in this run: it needs the {prof['mode']} SoC export "
                f"(Chipyard {prof.get('supplied_reference_config')}), a multi-hour build kept outside git, at the "
                "cf_u50_shell_top guest port (GUEST_KIND=1), and the shell-only result is never substituted for it"
                + (f"; {lacking or 'a bitstream additionally needs v++ --link against the U50 Vitis platform (link_u50.py)'}"
                   if test_id == "BUILD-07b" else ""),
                "the Phase 1-2 SoC export tree named by CF_U50_SOC_ROOT"
                + (f"; U50 platform {SHELL} and a complete Vitis 2025.1 (scripts/xsd/k2f.xsl) for v++ --link"
                   if test_id == "BUILD-07b" else ""),
                f"shell-only Vivado {step} of the same platform at VLEN {vlen} with the CFMG guest stub: "
                f"{shell_ev} (DIAGNOSTIC_BRINGUP, not this profile)",
                f"`CF_U50_SOC_ROOT=<export tree> make u50-{step}-{vlen}`, or stage the export with soc_filelist.py and "
                f"run `python3 fpga/u50/scripts/run_u50_soc.py build --mode {prof['mode'].lower()} --vlen {vlen}`")]
            r["config"].update(ooc_clock_xdc=None, platform_blocker=lacking)     # nothing was built, so no constraint was used
            if (prof["id"], test_id) in earlier:       # evidence about another netlist: cited, never this run's verdict
                path, sha, old = earlier[(prof["id"], test_id)]
                rev = old["source_revisions"]
                b = r["blockers"][0]
                b["reason"] = (f"{prof['id']} was not rebuilt from the pinned Ocelot {r['source_revisions']['ocelot'][:8]}.  Run "
                               f"{old['run_id']} found {old['status']} for the kernel of Ocelot {rev['ocelot'][:8]}"
                               + (f": {old['blockers'][0]['reason']}" if old["status"] == "UNSUPPORTED" else ""))
                b["evidence"] = f"{path} (SHA-256 {sha}), which is about that kernel"
                r["config"]["earlier_receipt"] = OrderedDict([("path", path), ("sha256", sha), ("run_id", old["run_id"]),
                                                              ("status", old["status"]), ("source_revisions", rev)])
            if getattr(args, "supersedes", None):
                r["config"]["supersedes_run_id"] = args.supersedes
            out_dir = new_dir(args, prof["id"], test_id)
            errs = write_receipt(reg, r, out_dir)
            rc |= report(r, out_dir, errs)
    return rc


def cmd_soc_gate(args, reg: dict, step: str, root: Path) -> int:
    """BUILD-06 (synth) or BUILD-07a / 07b (route) of this width's BL and CF SoC from the export tree; BL first."""
    import run_u50_soc
    import soc_filelist
    worst = 0
    for vlen in args.vlens:
        for mode in ("bl", "cf"):
            soc = tmpdir() / "cf_u50_soc_stage" / f"{mode}{vlen}"
            try:
                soc_filelist.stage(root, mode, vlen, soc)
            except soc_filelist.ExportError as e:
                print(f"run_u50_flow: {mode.upper()} VLEN {vlen}: {e}", file=sys.stderr)
                return 2
            status = run_u50_soc.gate(args, reg, step, mode, vlen, soc)
            print(f"[{'BUILD-06' if step == 'synth' else 'BUILD-07'}] {mode.upper()} VLEN {vlen}: {status}", flush=True)
            worst = max(worst, {"PASS": 0, "BLOCKED": 1, "UNSUPPORTED": 1}.get(status, 2))
    return (0, 2, 1)[worst]


def cmd_validate(args, reg: dict) -> int:
    rc = 0
    for p in args.manifests:
        errs = validate_file(reg, Path(p))
        print(f"{'OK' if not errs else 'INVALID'} {p}")
        for e in errs:
            print(f"  {e}")
        rc |= bool(errs)
    return rc


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("cmd", choices=["synth", "route", "board-xdc", "preflight", "soc-blocked", "all", "validate"])
    ap.add_argument("manifests", nargs="*", help="receipts for 'validate'")
    ap.add_argument("--vlen", type=int, action="append", choices=VLENS)
    ap.add_argument("--all", action="store_true", help="every VLEN, ascending 128 -> 2048")
    ap.add_argument("--mode", action="append", choices=("bl", "cf"), help="soc-blocked: only these profiles")
    ap.add_argument("--part", choices=sorted(PARTS), default="u50")
    ap.add_argument("--run-id")
    ap.add_argument("--supersedes", help="run id of the earlier run these receipts replace (SCHEMA-IMMUT-01)")
    ap.add_argument("--earlier", help="soc-blocked: run directory with receipts of these profiles from other sources, to cite")
    ap.add_argument("--out-root", default=str(ROOT / "out"))
    ap.add_argument("--threads", type=int, default=int(os.environ.get("OCELOT_JOBS", "8") or 8))
    ap.add_argument("--timeout", type=int, default=7200, help="seconds per Vivado invocation")
    ap.add_argument("--keep", action="store_true", help="reuse an existing work directory")
    ap.add_argument("--build-gate", action="store_true",
                    help="synth / route as the per-width BUILD-06 / BUILD-07 gate (make u50-synth-<w> / u50-route-<w> "
                         "via scripts/flows/u50_<step>.sh): run the shell flow, then build the width's BL / CF SoC "
                         "from CF_U50_SOC_ROOT or write its BLOCKED receipts; exit 0 PASS, 2 BLOCKED, 1 FAIL")
    args = ap.parse_args()
    if args.build_gate and args.cmd not in ("synth", "route"):
        ap.error("--build-gate applies to synth and route only")
    args.vlens = sorted(set(VLENS if args.all or not args.vlen else args.vlen))
    stamp = datetime.datetime.now(datetime.timezone.utc)
    args.run_id = args.run_id or f"{stamp.strftime('%Y%m%dT%H%M%SZ')}-u50-{uuid.uuid4().hex[:6]}"
    args.date = run_date(args.run_id, stamp)
    reg = load_registry()
    if args.cmd == "validate":
        return cmd_validate(args, reg)
    print(f"run_id {args.run_id}  out {Path(args.out_root) / args.date / args.run_id}", flush=True)
    if args.cmd in ("synth", "route"):
        rc = cmd_synth(args, reg) if args.cmd == "synth" else cmd_route(args, reg)
        if not args.build_gate:
            return rc
        # the shell receipts are cited as evidence, never substituted for BUILD-06 / BUILD-07
        if os.environ.get("CF_U50_SOC_ROOT"):
            return cmd_soc_gate(args, reg, args.cmd, Path(os.environ["CF_U50_SOC_ROOT"])) if rc == 0 else 1
        rc |= cmd_soc_blocked(args, reg, steps=(args.cmd,))
        print(f"[{'BUILD-06' if args.cmd == 'synth' else 'BUILD-07'}] BLOCKED for the BL / CF SoC profiles at VLEN "
              f"{', '.join(map(str, args.vlens))}" + ("; the shell flow or a receipt FAILED" if rc else ""))
        return 1 if rc else 2
    if args.cmd == "board-xdc":
        return cmd_board_xdc(args, reg)
    if args.cmd == "preflight":
        return cmd_preflight(args, reg)
    if args.cmd == "soc-blocked":
        return cmd_soc_blocked(args, reg)
    rc = cmd_board_xdc(args, reg)
    rc |= cmd_synth(args, reg)
    rc |= cmd_route(args, reg)
    rc |= cmd_preflight(args, reg)
    rc |= cmd_soc_blocked(args, reg)
    return rc


if __name__ == "__main__":
    sys.exit(main())
