#!/usr/bin/env python3
"""Archive collected r7 physical Alveo U50 on-card receipts into RESULT_SCHEMA manifests.

Generates:
  - results/phase4/2026-12-30/20261230T142900Z-u50-preflight-r6/u50-board-preflight/U50-B01..B08/manifest.json
  - results/phase4/2026-12-30/20261230T142900Z-u50-board-r16/u50-board/<TID>/manifest.json
  - results/phase4/u50-r7-oncard/SUMMARY.json

Status of a manifest: U50-B01..B08 and U50-V09b are PASS on the card, U50-LNX-05 is FAIL as the session recorded it, and every
other test is BLOCKED: it was not run in these sessions, or not on every profile it applies to.

Every manifest is validated against contracts/generated/result_receipt.schema.json, contracts/cfcontracts/receipt.py and
tests/oracle/cforacle/receipts.py, with its artifacts on disk, before anything is written.  Make
fpga/u50/evidence/readiness_matrix.json again afterwards (board_receipts.py matrix): it names the manifests by SHA-256.
"""
from __future__ import annotations

import copy
import hashlib
import json
import os
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[3]
for _p in ("contracts", "tests/oracle", "fpga/u50/board"):
    sys.path.insert(0, str(ROOT / _p))
import board_plan as plan  # noqa: E402
from cfcontracts import minischema  # noqa: E402
from cfcontracts.receipt import load_registry, validate_receipt  # noqa: E402
from cfcontracts.registry import REGISTRY_PATH, profile_by_id  # noqa: E402
from cforacle.receipts import validate_receipt as oracle_validate_receipt  # noqa: E402

SCHEMA_PATH = ROOT / "contracts/generated/result_receipt.schema.json"
INDEX_PATH = ROOT / "fpga/u50/bundle/INDEX.json"
LOCATOR_PATH = ROOT / "results/phase4/u50-r7-oncard-artifacts.json"

R1_REL = Path("results/phase4/u50-r7-oncard/20261230T082400Z-u50-r7-vlen128-256")
R2_REL = Path("results/phase4/u50-r7-oncard/20261230T142900Z-u50-r7-vlen512-and-all6")

PREFLIGHT_TMPL = (
    ROOT
    / "results/phase4/2026-12-26/20261226T090400Z-u50-preflight-r5/u50-board-preflight"
)
BOARD_TMPL = (
    ROOT
    / "results/phase4/2026-12-30/20261230T100300Z-u50-board-r15/u50-board"
)

PREFLIGHT_RUN_ID = "20261230T142900Z-u50-preflight-r6"
BOARD_RUN_ID = "20261230T142900Z-u50-board-r16"

PREFLIGHT_OUT = (
    ROOT / "results/phase4/2026-12-30" / PREFLIGHT_RUN_ID / "u50-board-preflight"
)
BOARD_OUT = ROOT / "results/phase4/2026-12-30" / BOARD_RUN_ID / "u50-board"
SUMMARY_OUT = ROOT / "results/phase4/u50-r7-oncard/SUMMARY.json"
MATRIX = ROOT / "fpga/u50/evidence/readiness_matrix.json"

# what the r7 receipts replace (SCHEMA-IMMUT-01)
PREFLIGHT_SUPERSEDES = "20261226T090400Z-u50-preflight-r5"
BOARD_SUPERSEDES = "20261230T100300Z-u50-board-r15"

# the last run that built VLEN 1024 and 2048; u50-soc-r7 did not build them again
SOC_R5_REL = Path("fpga/u50/evidence/2026-12-24/20261224T132052Z-u50-soc-r5")
SOC_R7 = "20261230T060000Z-u50-soc-r7"

LINKED_PROFILES = [
    "OcelotReference128",
    "U50CacheFlexVLEN128",
    "OcelotReference256",
    "U50CacheFlexVLEN256",
    "U50CacheBaselineVLEN512",
    "U50CacheFlexVLEN512",
]
UNLINKED_PROFILES = [
    "U50CacheBaselineVLEN1024",
    "U50CacheFlexVLEN1024",
    "U50CacheBaselineVLEN2048",
    "U50CacheFlexVLEN2048",
]

# profiles of U50-V09b: BL and CF at VLEN 128 and 256
V09B_PROFILES = LINKED_PROFILES[:4]

EXIT_CODE = {"PASS": 0, "FAIL": 1, "BLOCKED": 2}
EXIT_NOTE = (
    "execution.exit_code is the result of the gate (0 PASS, 1 FAIL, 2 BLOCKED).  The exit codes of the commands are in "
    "step_exit_codes, as session.json has them: a u50-* tool exits 2 when its own receipt is NOT_RUN or BLOCKED, and "
    "the session judges the gate."
)
SESSION_TIMES_NOTE = "  start_utc and end_utc are those of the session: session.json has no times of single steps."
SESSION_ARGV_NOTE = "  argv is the session runner without its options, which session.json does not record."
BOARD_ID_KEYS = ("sku", "serial", "pcie_bdf", "shell_version", "xrt_version")

_SHA_CACHE: dict[Path, str] = {}


def sha256_file(path: Path) -> str:
    if path not in _SHA_CACHE:
        h = hashlib.sha256()
        with path.open("rb") as f:
            for chunk in iter(lambda: f.read(1 << 20), b""):
                h.update(chunk)
        _SHA_CACHE[path] = h.hexdigest()
    return _SHA_CACHE[path]


def make_artifact(rel_path: str | Path, kind: str, description: str) -> dict[str, str]:
    rel = Path(rel_path)
    full = ROOT / rel
    if not full.is_file():
        raise FileNotFoundError(f"missing artifact: {rel}")
    return {
        "path": rel.as_posix(),
        "sha256": sha256_file(full),
        "kind": kind,
        "description": description,
    }


def collect_step_artifacts(
    run_rel: Path, profile: str, tid: str
) -> list[dict[str, str]]:
    base = ROOT / run_rel / profile / tid
    if not base.is_dir():
        return []
    arts: list[dict[str, str]] = []
    att = base / "attestation.json"
    if att.is_file():
        arts.append(
            make_artifact(
                att.relative_to(ROOT),
                "cattrip_attestation",
                f"{profile} {tid} physical U50 pin J18 / HBM_CATTRIP_LS attestation",
            )
        )
    step_dirs = sorted(p for p in base.iterdir() if p.is_dir())
    for step_dir in step_dirs:
        rc = step_dir / "receipt.json"
        if rc.is_file():
            arts.append(
                make_artifact(
                    rc.relative_to(ROOT),
                    "host_tool_receipt",
                    f"{profile} {tid} step {step_dir.name} physical U50 receipt",
                )
            )
            continue
        out = step_dir / "stdout.txt"
        if out.is_file():
            arts.append(
                make_artifact(
                    out.relative_to(ROOT),
                    "board_tool_log",
                    f"{profile} {tid} step {step_dir.name} stdout log",
                )
            )
    return arts


def dedup_artifacts(arts: list[dict[str, str]]) -> list[dict[str, str]]:
    seen: set[str] = set()
    out: list[dict[str, str]] = []
    for a in arts:
        if a["path"] not in seen:
            seen.add(a["path"])
            out.append(a)
    return out


def relativize_artifacts(arts: list[dict[str, str]], manifest_dir: Path) -> list[dict[str, str]]:
    out: list[dict[str, str]] = []
    for a in arts:
        b = dict(a)
        b["path"] = os.path.relpath(ROOT / a["path"], manifest_dir).replace(os.sep, "/")
        out.append(b)
    return out


def index_session_tests(session: dict[str, Any]) -> dict[str, list[dict[str, Any]]]:
    by_tid: dict[str, list[dict[str, Any]]] = {}
    for entry in session.get("tests", []):
        tid = entry["test_id"]
        by_tid.setdefault(tid, []).append(entry)
    return by_tid


def physical_probe(session: dict[str, Any], tool_receipt: dict[str, Any]) -> dict[str, Any]:
    """the board host as the session and its u50-info receipt describe it"""
    board = tool_receipt["config"]["board"]
    return {
        "hostname": session["host"],
        "xrt_installed": True,
        "xrt_version": board["xrt_version"],
        "card_detected": True,
        "device": session["device"],
        "shell_version": board["shell_version"],
    }


def load_step(run_rel: Path, profile: str, tid: str, step: str) -> dict[str, Any]:
    """receipt of one step; of a repeated test, the receipt of its first repetition"""
    data = json.loads((ROOT / step_rel(run_rel, profile, tid, step)).read_text())
    return data[0] if isinstance(data, list) else data


def step_rel(run_rel: Path, profile: str, tid: str, step: str) -> Path:
    return run_rel / profile / tid / step / "receipt.json"


def last_receipt_step(run_rel: Path, profile: str, tid: str) -> str:
    steps = sorted(p.parent.name for p in (ROOT / run_rel / profile / tid).glob("*/receipt.json"))
    if not steps:
        raise FileNotFoundError(f"no step receipt: {run_rel}/{profile}/{tid}")
    return steps[-1]


def step_exit_codes(entry: dict[str, Any]) -> list[int]:
    return [step["exit_code"] for step in entry.get("steps", [])]


def reasons_of(entry: dict[str, Any]) -> str:
    return "; ".join(entry.get("reasons", []))


def gate_execution(src: dict[str, Any], status: str) -> dict[str, Any]:
    """execution block of a gate: the command, directory and times of the session, the exit code of the gate"""
    out = {k: copy.deepcopy(src.get(k)) for k in ("argv", "cwd", "timeout_s", "exit_code", "start_utc", "end_utc")}
    out["exit_code"] = EXIT_CODE[status]
    return out


def session_execution(session: dict[str, Any], argv: list[str], cwd: str, status: str) -> dict[str, Any]:
    """the same for a command without a receipt: session.json has no times of single steps, so these are the times of the session"""
    return gate_execution(
        {"argv": argv, "cwd": cwd, "start_utc": session["started_utc"], "end_utc": session["finished_utc"]}, status
    )


def live_spec_revisions(reg: dict[str, Any]) -> dict[str, str]:
    """registry and specs the manifests are validated against (the recipe of run_u50_flow.base_receipt)"""
    specs = hashlib.sha256()
    for p in sorted((ROOT / "specs_cacheflex").glob("*.md")):
        specs.update(p.read_bytes())
    return {
        "interface_registry_version": reg["registry"]["registry_version"],
        "interface_registry_sha256": sha256_file(REGISTRY_PATH),
        "specs_sha256": specs.hexdigest(),
    }


def capacity_blocker(profiles: list[str]) -> dict[str, str]:
    """why these profiles have no .xclbin, in the words of the receipts of the run that built them"""
    why, evidence = [], []
    for prof in profiles:
        rel = SOC_R5_REL / prof / "BUILD-07a/manifest.json"
        r = json.loads((ROOT / rel).read_text())
        if r["status"] != "UNSUPPORTED":
            raise RuntimeError(f"{rel}: expected UNSUPPORTED, got {r['status']}")
        why.append(f"{prof} {'; '.join(r['measurements']['fpga']['status_reasons'])}")
        evidence.append(rel.as_posix())
    return {
        "reason": (
            f"no .xclbin for {', '.join(profiles)}: too many LUTs.  BUILD-07a of {SOC_R5_REL.name} is UNSUPPORTED "
            f"({'; '.join(why)}), and {SOC_R7} did not build these profiles again"
        ),
        "prerequisite": "a kernel of these profiles that fits the base_5 dynamic region (704000 LUTs) of the U50 platform",
        "evidence": "; ".join(evidence),
        "next_action": (
            "reduce the LUTs of these profiles at the same VLEN, build and link them (BUILD-06, 07a, 07b); until then their "
            "rows stay BLOCKED, and the linked widths do not wait for them"
        ),
    }


def receipt_errors(schema: dict[str, Any], reg: dict[str, Any], m: dict[str, Any], manifest_dir: Path) -> list[str]:
    manifest_dir.mkdir(parents=True, exist_ok=True)      # its artifacts are ../ paths, which need the directory
    base = str(manifest_dir)
    return (
        [f"schema: {e}" for e in minischema.errors(schema, m)]
        + [f"cfcontracts: {e}" for e in validate_receipt(m, reg=reg, base_dir=base)]
        + [f"cforacle: {e}" for e in oracle_validate_receipt(m, base_dir=base)]
    )


def write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2, sort_keys=False) + "\n")


def console_corruption(run_rel: Path, prof: str, tid: str) -> tuple[Path, str]:
    """what console.txt of the failed U50-LNX-05 run shows; an error if the archive does not show it"""
    rel = run_rel / prof / tid / "01/console.txt"
    lines = (ROOT / rel).read_text(errors="replace").splitlines()
    check = "@@CF CHECK U50-LNX-04/bl gemm_16x80x64/RVV_BL/cold"
    damaged = [n for n, x in enumerate(lines, 1) if x.startswith(check + "65 pack_cycles=")]
    whole = [n for n, x in enumerate(lines, 1) if x.startswith(check + " PASS ")]
    oracle = [n for n, x in enumerate(lines, 1) if "gemm_16x80x64/RVV_BL/oracle PASS" in x and "failing=0" in x]
    result = [n for n, x in enumerate(lines, 1) if x == "@@CF RESULT U50-LNX-04/bl PASS checks=10 failed=0"]
    if not all(len(x) == 1 for x in (damaged, whole, oracle, result)):
        raise RuntimeError(f"{rel}: not the console this script describes: {damaged} {whole} {oracle} {result}")
    dropped = load_step(run_rel, prof, tid, "01")["host"]["run"]["console"]["dropped"]
    return rel, (
        f"The check that failed is a damaged console line, not a wrong result.  Line {damaged[0]} of {rel.as_posix()} is "
        f"\"{lines[damaged[0] - 1]}\": the end of another line behind the start of a check, so the session read a check named "
        f"cold65 without a verdict.  Line {whole[0]} has the check itself, \"{check} PASS\"; line {oracle[0]} has the "
        f"numeric check of that product, PASS with failing=0; line {result[0]} is \"{lines[result[0] - 1]}\".  This is corruption of "
        f"the console ring buffer text (the tool counted {dropped} dropped bytes), not a divergence of the RVV baseline.  "
        "The host tools of this bundle are older than the console fix of TASK-82 (a51cbfec); no run has shown yet that "
        "this fix prevents the damage"
    )


def main() -> int:
    schema = json.loads(SCHEMA_PATH.read_text())
    reg = load_registry()
    spec_revisions = live_spec_revisions(reg)

    bundle_index = json.loads(INDEX_PATH.read_text())
    index_sha = sha256_file(INDEX_PATH)
    locator = json.loads(LOCATOR_PATH.read_text())
    locator_sha = sha256_file(LOCATOR_PATH)

    r1_session = json.loads((ROOT / R1_REL / "session.json").read_text())
    r2_session = json.loads((ROOT / R2_REL / "session.json").read_text())

    if r2_session.get("index_sha256") != index_sha:
        raise ValueError(
            f"R2 session index_sha256 {r2_session.get('index_sha256')} != {index_sha}"
        )

    r1_by_tid = index_session_tests(r1_session)
    r2_by_tid = index_session_tests(r2_session)

    # of the bundle that ran on the card, built from a clean tree
    src_rev = {k: bundle_index["source_revisions"][k] for k in ("parent", "chipyard", "ocelot")}
    src_rev["patch_hash"] = None

    # u50-info of the preflight: identity of the card, tools of the board host
    b01 = load_step(R2_REL, "OcelotReference128", "U50-B01", "02")
    if b01["source_revisions"] != src_rev:
        raise ValueError(f"U50-B01 ran from {b01['source_revisions']}, the bundle is of {src_rev}")
    tools = b01["tools"]
    board_id = {k: b01["config"]["board"][k] for k in BOARD_ID_KEYS}
    probe = physical_probe(r2_session, b01)
    board_cwd = b01["execution"]["cwd"]

    r2_session_art = make_artifact(
        R2_REL / "session.json",
        "board_session",
        "r7 physical Alveo U50 all-6 session summary",
    )
    r1_session_art = make_artifact(
        R1_REL / "session.json",
        "board_session",
        "r7 physical Alveo U50 VLEN 128/256 session summary",
    )
    locator_art = make_artifact(
        LOCATOR_PATH.relative_to(ROOT),
        "json",
        "SHA-256 artifact locator for archived r7 on-card receipts",
    )
    index_art = make_artifact(
        INDEX_PATH.relative_to(ROOT),
        "deployment_bundle_index",
        "r14 bundle INDEX.json referencing r7 linked xclbins",
    )

    manifests: list[tuple[Path, dict[str, Any]]] = []
    errors: list[str] = []

    def stamp(m: dict, run_id: str, supersedes: str, status: str, execution: dict) -> None:
        m["run_id"] = run_id
        m["timestamp_utc"] = r2_session["finished_utc"]
        m["status"] = status
        m["source_revisions"] = dict(src_rev)
        m["spec_revisions"] = dict(spec_revisions)
        m["tools"] = copy.deepcopy(tools)
        m["execution"] = execution
        m["config"]["supersedes_run_id"] = supersedes
        m["config"].setdefault("board", {}).update(probe=copy.deepcopy(probe), errata=[])

    def finish(m: dict, arts: list[dict[str, str]], out_path: Path) -> None:
        m["artifacts"] = relativize_artifacts(dedup_artifacts(arts), out_path.parent)
        errors.extend(f"{m['run_id']}/{m['test_id']}: {e}" for e in receipt_errors(schema, reg, m, out_path.parent))
        manifests.append((out_path, m))

    def adopt_oncard_pass_fields(m: dict, src: dict) -> None:
        """the results of a guest run; build_profile and artifacts stay those of the gate"""
        for k in ("environment", "runtime_mode", "vector", "workload", "measurements", "correctness"):
            m[k] = copy.deepcopy(src[k])
        src_board = src["config"]["board"]
        m["config"].setdefault("board", {}).update(
            {k: src_board[k] for k in (*BOARD_ID_KEYS, "bitstream_sha256", "guest_image_sha256")}
        )

    # 1. Generate u50-preflight-r6 (U50-B01..U50-B08)
    for tmpl_manifest in sorted(PREFLIGHT_TMPL.glob("U50-B*/manifest.json")):
        tid = tmpl_manifest.parent.name
        m = json.loads(tmpl_manifest.read_text())
        entries = r2_by_tid.get(tid, [])
        if len(entries) != 1 or entries[0]["status"] != "PASS":
            raise RuntimeError(f"Expected 1 PASS entry for {tid} in R2, got {entries}")
        entry = entries[0]
        prof = entry["profile"]
        out_path = PREFLIGHT_OUT / tid / "manifest.json"
        extra_arts: list[dict[str, str]] = []
        note = EXIT_NOTE
        board_cfg = m["config"].setdefault("board", {})

        if tid in ("U50-B07", "U50-B08"):
            step = last_receipt_step(R2_REL, prof, tid)
            src_receipt = load_step(R2_REL, prof, tid, step)
            if src_receipt["status"] != "PASS":
                raise RuntimeError(f"{tid} step {step}: {src_receipt['status']}")
            adopt_oncard_pass_fields(m, src_receipt)
            execution = gate_execution(src_receipt["execution"], "PASS")
            source = step_rel(R2_REL, prof, tid, step).as_posix()
        else:
            # no guest runs in these (VERIFICATION_SPEC section 6, runtime_mode none)
            m["environment"] = "u50_board"
            m["runtime_mode"] = "none"
            board_cfg.update(board_id, bitstream_sha256=b01["config"]["board"]["bitstream_sha256"])
            source = (R2_REL / "session.json").as_posix()
            if tid in ("U50-B01", "U50-B04", "U50-B06"):
                tool = load_step(R2_REL, prof, tid, "02")
                execution = gate_execution(tool["execution"], "PASS")
                source = step_rel(R2_REL, prof, tid, "02").as_posix()
                for k in ("bitstream_sha256", "serial"):
                    if tool["config"]["board"][k] != board_cfg[k]:
                        raise RuntimeError(f"{tid}: {k} is not that of U50-B01")
                telemetry = tool
                if tid == "U50-B06":
                    # u50-load of this bundle did not read the telemetry: it is that of U50-B04 of the same session
                    m["workload"]["binary_sha256"] = tool["workload"]["binary_sha256"]
                    board_cfg["guest_image_sha256"] = tool["config"]["board"]["guest_image_sha256"]
                    m["measurements"]["host_transfer_s"] = tool["measurements"]["host_transfer_s"]
                    telemetry = load_step(R2_REL, prof, "U50-B04", "02")
                    b04_rel = step_rel(R2_REL, prof, "U50-B04", "02")
                    extra_arts.append(make_artifact(
                        b04_rel, "host_tool_receipt", f"{prof} U50-B04 step 02 physical U50 receipt: power and temperature"))
                    board_cfg["telemetry_source"] = {
                        "test_id": "U50-B04",
                        "path": os.path.relpath(ROOT / b04_rel, out_path.parent).replace(os.sep, "/"),
                        "sha256": sha256_file(ROOT / b04_rel),
                    }
                for k in ("power_w", "thermal_status"):
                    m["measurements"][k] = telemetry["measurements"][k]
            elif tid == "U50-B03":
                # a person's attestation, given to the session; session.json has no full command line of itself
                execution = session_execution(r2_session, ["python3", "board_session.py", "run"], board_cwd, "PASS")
                note += SESSION_TIMES_NOTE + SESSION_ARGV_NOTE
            else:
                execution = session_execution(r2_session, entry["steps"][-1]["command"], board_cwd, "PASS")
                note += SESSION_TIMES_NOTE

        stamp(m, PREFLIGHT_RUN_ID, PREFLIGHT_SUPERSEDES, "PASS", execution)
        m["correctness"]["verdict"] = "PASS"
        m["blockers"] = []
        board_cfg["r7_oncard"] = {
            "session": (R2_REL / "session.json").as_posix(),
            "host": r2_session["host"],
            "device": r2_session["device"],
            "profile": prof,
            "status": entry["status"],
            "reasons": list(entry["reasons"]),
            "detail": reasons_of(entry),
            "step_count": len(entry["steps"]),
            "step_exit_codes": step_exit_codes(entry),
            "execution_source": source,
            "execution_note": note,
        }
        finish(m, [r2_session_art, *collect_step_artifacts(R2_REL, prof, tid), *extra_arts, locator_art], out_path)

    # 2. Generate u50-board-r16
    profiles = sorted(profile_by_id(reg).values(), key=lambda p: (p["vlen_bits"], p["mode"]))
    for tmpl_manifest in sorted(BOARD_TMPL.glob("*/manifest.json")):
        tid = tmpl_manifest.parent.name
        m = json.loads(tmpl_manifest.read_text())
        what = plan.T[tid]["what"]
        in_scope = [p["id"] for p in profiles if plan.applies(tid, p["vlen_bits"], p["mode"].lower())]

        # Combine profile evidence: prefer R2 over R1 for any profile present in both.
        prof_results: dict[str, tuple[Path, dict[str, Any]]] = {}
        for run_rel, by_tid in ((R1_REL, r1_by_tid), (R2_REL, r2_by_tid)):
            for e in by_tid.get(tid, []):
                prof_results[e["profile"]] = (run_rel, e)
        if not set(prof_results) <= set(in_scope):
            raise RuntimeError(f"{tid}: run on a profile it does not apply to: {sorted(prof_results)}")

        step_arts: list[dict[str, str]] = []
        evaluated: dict[str, dict[str, Any]] = {}
        for prof in LINKED_PROFILES:
            if prof in prof_results:
                run_rel, e = prof_results[prof]
                step_arts.extend(collect_step_artifacts(run_rel, prof, tid))
                evaluated[prof] = {
                    "session": (run_rel / "session.json").as_posix(),
                    "status": e["status"],
                    "reasons": list(e["reasons"]),
                    "detail": reasons_of(e),
                    "step_exit_codes": step_exit_codes(e),
                }
        passed = [p for p, info in evaluated.items() if info["status"] == "PASS"]
        failed = [p for p, info in evaluated.items() if info["status"] == "FAIL"]
        not_run = [p for p in in_scope if p not in evaluated]
        unlinked = [p for p in not_run if p in UNLINKED_PROFILES]

        # board_plan.py has the runtime_mode of SPE-704; the r15 receipts are older
        m["runtime_mode"] = plan.T[tid]["mode"]
        board_cfg = m["config"]["board"]
        board_cfg["profiles_not_run"] = not_run
        board_cfg["bundle"].update(
            index=INDEX_PATH.relative_to(ROOT).as_posix(), index_sha256=index_sha, bundle_id=bundle_index["bundle_id"]
        )
        arts = [r2_session_art, *step_arts, locator_art]
        src_prof = failed[0] if failed else passed[0] if passed else None

        if tid == "U50-V09b":
            # the scope of U50-V09b is VLEN 128 and 256
            if passed != V09B_PROFILES or in_scope != V09B_PROFILES:
                raise RuntimeError(f"U50-V09b expected 4/4 PASS in R2: {evaluated}")
            status, verdict = "PASS", "PASS"
            for prof in V09B_PROFILES:
                run_rel = prof_results[prof][0]
                r = load_step(run_rel, prof, tid, "01")
                if (r["status"], r["correctness"]["verdict"], r["build_profile"]) != ("PASS", "PASS", prof):
                    raise RuntimeError(f"U50-V09b {prof}: the step receipt is not a PASS")
                evaluated[prof].update(
                    receipt=step_rel(run_rel, prof, tid, "01").as_posix(),
                    bitstream_sha256=r["config"]["board"]["bitstream_sha256"],
                    guest_image_sha256=r["config"]["board"]["guest_image_sha256"],
                    cycles=r["measurements"]["cycles"],
                    clock_hz_measured=r["measurements"]["clock_hz_measured"],
                    output_sha256=r["workload"]["output_sha256"],
                    power_w=r["measurements"]["power_w"],
                    thermal_status=r["measurements"]["thermal_status"],
                )
            # the top-level results are those of the first profile; profiles_evaluated has all four
            adopt_oncard_pass_fields(m, load_step(R2_REL, src_prof, tid, "01"))
            m["blockers"] = []

        elif tid == "U50-LNX-05":
            if failed != ["U50CacheFlexVLEN512"] or len(passed) != 5:
                raise RuntimeError(f"U50-LNX-05 expected 5 PASS and U50CacheFlexVLEN512 FAIL: {evaluated}")
            status, verdict = "FAIL", "FAIL"
            run_rel = prof_results[failed[0]][0]
            console_rel, note = console_corruption(run_rel, failed[0], tid)
            evaluated[failed[0]]["note"] = note
            arts.insert(-1, make_artifact(console_rel, "console_log", f"{failed[0]} {tid} step 01 guest console, with the damaged line"))
            m["blockers"] = [
                {
                    "reason": (
                        f"{tid} ({what}) is FAIL on {failed[0]}, as the session recorded it: {evaluated[failed[0]]['detail']}.  "
                        f"It passed on the other {len(passed)} linked profiles ({', '.join(passed)}).  {note}"
                    ),
                    "prerequisite": f"a run of {tid} on {failed[0]} whose console text is whole",
                    "evidence": "; ".join(
                        x.as_posix() for x in (run_rel / "session.json", step_rel(run_rel, failed[0], tid, "01"), console_rel)),
                    "next_action": (
                        f"build the host tools from a commit with the console fix (a51cbfec, TASK-82), run {tid} on {failed[0]} again and "
                        "look for damaged @@CF lines in console.txt; if there are any, find what overwrites the console ring"
                    ),
                },
                capacity_blocker(unlinked),
            ]

        elif passed:
            if failed:
                raise RuntimeError(f"{tid}: unexpected FAIL on {failed}")
            status, verdict = "BLOCKED", "NOT_RUN"
            runs = sorted({prof_results[p][0] for p in passed})
            linked_not_run = [p for p in not_run if p not in unlinked]
            if linked_not_run:
                arts[0] = r1_session_art
                m["blockers"] = [
                    {
                        "reason": (
                            f"{tid} ({what}) passed on {', '.join(passed)} in {', '.join(r.name for r in runs)}, and was not run on "
                            f"{', '.join(linked_not_run)}: {R2_REL.name} ran without {tid}"
                        ),
                        "prerequisite": f"a session on the board host that runs {tid} on {', '.join(linked_not_run)}",
                        "evidence": "; ".join((r / "session.json").as_posix() for r in (*runs, R2_REL)),
                        "next_action": f"{board_cfg['runner']}, with the VLEN of these profiles, after the tests it needs",
                    },
                    capacity_blocker(unlinked),
                ]
                arts.insert(1, r2_session_art)
            else:
                b = capacity_blocker(unlinked)
                b["reason"] = (
                    f"{tid} ({what}) passed on all {len(passed)} linked profiles it applies to ({', '.join(passed)}) in "
                    f"{', '.join(r.name for r in runs)}.  Its scope has more profiles: {b['reason']}"
                )
                b["evidence"] = "; ".join([*((r / "session.json").as_posix() for r in runs), b["evidence"]])
                m["blockers"] = [b]

        else:
            status, verdict = "BLOCKED", "NOT_RUN"
            missing = plan.T[tid]["missing"]
            kept = [b for b in m["blockers"] if b["reason"].startswith("no command is packaged for this test")]
            if bool(missing) != bool(kept):
                raise RuntimeError(f"{tid}: the r15 receipt and board_plan.py disagree about the packaged command")
            m["blockers"] = [
                {
                    "reason": (
                        f"{tid} ({what}) was not run on the card with the r7 .xclbin files: {R1_REL.name} and {R2_REL.name} ran "
                        "U50-B01..B08, U50-V09b, U50-S01, U50-LNX-01..05, LNX-T13 and LNX-T14 only"
                    ),
                    "prerequisite": f"a session on the board host that runs {tid}",
                    "evidence": "; ".join((r / "session.json").as_posix() for r in (R1_REL, R2_REL)),
                    "next_action": (
                        f"add a board program for {tid} to the bundle first" if missing
                        else f"{board_cfg['runner']}, after the preflight U50-B01..B08"
                    ),
                },
                *([capacity_blocker(unlinked)] if unlinked else []),
                *kept,
            ]
            arts = [r2_session_art, r1_session_art, index_art, locator_art]

        if src_prof:
            run_rel = prof_results[src_prof][0]
            step = last_receipt_step(run_rel, src_prof, tid)
            src_receipt = load_step(run_rel, src_prof, tid, step)
            execution = gate_execution(src_receipt["execution"], status)
            source = step_rel(run_rel, src_prof, tid, step).as_posix()
            execution_note = EXIT_NOTE
            board_cfg.update({k: src_receipt["config"]["board"][k] for k in BOARD_ID_KEYS})
        else:
            # the session that ran without this test; session.json has no full command line of itself
            execution = session_execution(r2_session, ["python3", "board_session.py", "run"], board_cwd, status)
            source = (R2_REL / "session.json").as_posix()
            execution_note = EXIT_NOTE + SESSION_TIMES_NOTE + SESSION_ARGV_NOTE

        stamp(m, BOARD_RUN_ID, BOARD_SUPERSEDES, status, execution)
        m["correctness"]["verdict"] = verdict
        board_cfg["r7_oncard"] = {
            "host": r2_session["host"],
            "device": r2_session["device"],
            "sessions": {
                "vlen128_256": (R1_REL / "session.json").as_posix(),
                "all6": (R2_REL / "session.json").as_posix(),
            },
            "profiles_evaluated": evaluated,
            "unlinked_profiles": UNLINKED_PROFILES,
            "execution_source": source,
            "execution_note": execution_note,
        }
        finish(m, arts, BOARD_OUT / tid / "manifest.json")

    if errors:
        print("\n".join(errors[:40]), file=sys.stderr)
        raise SystemExit(f"{len(errors)} receipt errors; nothing was written")

    # aggregates of an earlier run of this script must not outlive its receipts (VERIFICATION_SPEC section 6)
    SUMMARY_OUT.unlink(missing_ok=True)
    if MATRIX.is_file() and {PREFLIGHT_RUN_ID, BOARD_RUN_ID} & set(json.loads(MATRIX.read_text())["runs"]):
        MATRIX.unlink()
        print(f"removed {MATRIX.relative_to(ROOT)}: make it again with board_receipts.py matrix")
    runs: dict[str, dict[str, Any]] = {}
    for out_path, m in manifests:
        write_json(out_path, m)
        run = runs.setdefault(m["run_id"], {"counts": {}, "receipts": {}})
        run["counts"][m["status"]] = run["counts"].get(m["status"], 0) + 1
        run["receipts"][m["test_id"]] = {
            "status": m["status"],
            "path": out_path.relative_to(ROOT).as_posix(),
            "sha256": hashlib.sha256(out_path.read_bytes()).hexdigest(),
        }
    by_kind: dict[str, int] = {}
    for f in locator["files"].values():
        by_kind[f["kind"]] = by_kind.get(f["kind"], 0) + 1

    # 3. Write results/phase4/u50-r7-oncard/SUMMARY.json
    summary = {
        "schema_version": "1.0.0",
        "generated_by": "fpga/u50/scripts/archive_r7_oncard.py",
        "bundle_id": bundle_index.get("bundle_id"),
        "bundle_index": "fpga/u50/bundle/INDEX.json",
        "bundle_index_sha256": index_sha,
        "artifact_locator": "results/phase4/u50-r7-oncard-artifacts.json",
        "artifact_locator_sha256": locator_sha,
        "artifact_locator_summary": {
            "total_files": len(locator["files"]),
            "root": locator["root"],
            "by_kind": dict(sorted(by_kind.items())),
        },
        "host": r2_session["host"],
        "device": r2_session["device"],
        "linked_profiles": LINKED_PROFILES,
        "unlinked_profiles": UNLINKED_PROFILES,
        "sessions": {
            "vlen128_256": {
                "path": R1_REL.as_posix(),
                "session_json": (R1_REL / "session.json").as_posix(),
                "session_sha256": sha256_file(ROOT / R1_REL / "session.json"),
                "started_utc": r1_session.get("started_utc"),
                "finished_utc": r1_session.get("finished_utc"),
                "counts": {
                    "PASS": sum(1 for t in r1_session["tests"] if t["status"] == "PASS"),
                    "FAIL": sum(1 for t in r1_session["tests"] if t["status"] == "FAIL"),
                    "total": len(r1_session["tests"]),
                },
            },
            "all6": {
                "path": R2_REL.as_posix(),
                "session_json": (R2_REL / "session.json").as_posix(),
                "session_sha256": sha256_file(ROOT / R2_REL / "session.json"),
                "started_utc": r2_session.get("started_utc"),
                "finished_utc": r2_session.get("finished_utc"),
                "counts": {
                    "PASS": sum(1 for t in r2_session["tests"] if t["status"] == "PASS"),
                    "FAIL": sum(1 for t in r2_session["tests"] if t["status"] == "FAIL"),
                    "total": len(r2_session["tests"]),
                },
            },
        },
        "linux_completion_by_vlen": r2_session.get("linux", {}),
        "linux_completion_vlen128_256_session": r1_session.get("linux", {}),
        "archived_runs": {
            "preflight": {
                "run_id": PREFLIGHT_RUN_ID,
                "path": PREFLIGHT_OUT.parent.relative_to(ROOT).as_posix(),
                **runs[PREFLIGHT_RUN_ID],
            },
            "board": {
                "run_id": BOARD_RUN_ID,
                "path": BOARD_OUT.parent.relative_to(ROOT).as_posix(),
                **runs[BOARD_RUN_ID],
            },
        },
    }
    write_json(SUMMARY_OUT, summary)

    print(f"preflight-r6: {runs[PREFLIGHT_RUN_ID]['counts']}")
    print(f"board-r16:    {runs[BOARD_RUN_ID]['counts']}")
    print(f"summary:      {SUMMARY_OUT.relative_to(ROOT)} sha256={sha256_file(SUMMARY_OUT)[:16]}...")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
