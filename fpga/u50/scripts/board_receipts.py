#!/usr/bin/env python3
"""On-card U50 acceptance receipts that cannot be run yet, and the U50 readiness matrix.

  board_receipts.py blocked [--run-id ID] [--out-root DIR]
        one BLOCKED u50_board receipt per on-card test: U50-C00..C04, U50-V02..V06, U50-V09, FPGA-HW-01..12,
        U50-S01..S15, U50-LNX-01..05, U50-W01..W06, U50-P05..P07, HOST-T01..T12
  board_receipts.py matrix RUN_DIR... [--out FILE]
        aggregate of the receipts under RUN_DIR (VERIFICATION_SPEC.md section 6): every profile x build gate, the
        build-side checks U50-V01 / V07 / V08 / P01 / P03 / P04 of every profile (each answered by a build receipt)
        and every on-card test with its status, receipt path and SHA-256.  Exit 1 when an entry has no receipt.

A receipt here never carries a measurement: it says which test was not run, for which profiles, and why.  The
board preflight U50-B01..B08 is run_u50_flow.py preflight.
"""
from __future__ import annotations

import argparse
import datetime
import json
import shutil
import sys
import uuid
from collections import OrderedDict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import run_u50_flow as flow  # noqa: E402

BUILD_TESTS = ("BUILD-06", "U50-P02", "BUILD-07")
# build-side checks of the per-width gates: test id -> (receipt that answers it, what of that receipt does)
PER_WIDTH = OrderedDict([
    ("U50-V01", ("BUILD-06", "elaboration: synth_design finished without a black box, whatever the size of the netlist")),
    ("U50-V07", ("BUILD-06", "Vivado synthesis, out of context")),
    ("U50-V08", ("U50-P02", "place and route, out of context: WNS / TNS >= 0 at the stated clock, legal in both SLRs")),
    ("U50-P01", ("U50-P02", "Vivado reports of the implemented profile")),
    ("U50-P03", ("U50-P02", "per-SLR utilization of the routed design")),
    ("U50-P04", ("shell", "static CATTRIP / XDC audit of the shell RTL that every profile shares, and of both placed board "
                          "XDCs; the check on the card is U50-B03")),
])
# test id -> (what it checks, runtime_mode)
TESTS = OrderedDict(
    [("U50-C00", ("supplied-fork RVV bring-up at VLEN 128 then 256", "bare_metal")),
     ("U50-C01", ("scalar SoC, timing, HBM and host ABI on the card", "bare_metal")),
     ("U50-C02", ("PCIe-loaded scalar run against the oracle", "bare_metal")),
     ("U50-C03", ("warm-cache HBM host / guest handoff", "bare_metal")),
     ("U50-C04", ("trap and privilege receipts", "bare_metal")),
     ("U50-V02", ("runtime vlenb", "bare_metal")),
     ("U50-V03", ("full-register roundtrip", "bare_metal")),
     ("U50-V04", ("FP16 FMA against the oracle", "bare_metal")),
     ("U50-V05", ("mask, tail, LMUL and stripmining", "bare_metal")),
     ("U50-V06", ("vector load / store backpressure", "bare_metal")),
     ("U50-V09", ("on-card execution of V02..V06", "bare_metal"))]
    + [("FPGA-HW-%02d" % i, ("directed on-board check %d of 12" % i, "bare_metal")) for i in range(1, 13)]
    + [("U50-S%02d" % i, (w, "bare_metal")) for i, w in enumerate((
        "way allocation and release", "clean 64 B conversion", "dirty 64 B conversion", "spm_st / spm_ld",
        "coherent spm_cp", "coherent spm_wb", "concurrent normal and SPM accesses", "branch squash",
        "faulting bridge", "O-01..12 ordering hazards", "HBM backpressure", "owner reuse", "OS context switch",
        "reset in the middle of a bridge transfer", "SPM counters: BL zero, CF non-zero"), 1)]
    + [("U50-LNX-%02d" % i, (w, "linux_guest")) for i, w in enumerate((
        "normal-L2 Linux to PID 1", "VM, timers, scheduler, fork / exec, reboot", "CacheFlex driver, UAPI, privilege",
        "guest Linux BL / CF GEMM and attention", "forced preemption and exit in the middle of a bridge transfer"), 1)]
    + [("U50-W%02d" % i, (w, "bare_metal")) for i, w in enumerate((
        "scalar and FP16", "GEMM W1..W7, BL and CF", "odd-edge GEMM", "FlashAttention", "layer composition",
        "optional port sweeps"), 1)]
    + [("U50-P05", ("temperature and power <= 75 W", "none")), ("U50-P06", ("stress and recovery", "bare_metal")),
       ("U50-P07", ("golden QSPI image protection", "none"))]
    + [("HOST-T%02d" % i, (w, m)) for i, (w, m) in enumerate((
        ("board and shell enumeration", "none"), ("wrong card / image rejection", "none"),
        ("HBM buffer alignment, upload, download", "none"), ("scalar boot, run, readback", "bare_metal"),
        ("guest ABI / vlenb mismatch rejection", "bare_metal"), ("warm-cache DMA handoff", "bare_metal"),
        ("repeated launch and reset", "bare_metal"), ("trap and timeout receipts", "bare_metal"),
        ("host SIGINT gives no false PASS", "bare_metal"), ("bad PCIe / AXI address rejection", "none"),
        ("power and thermal telemetry", "none"), ("per-width BL / CF receipts", "bare_metal")), 1)])


def cmd_blocked(a, reg: dict) -> int:
    probe = flow.probe_board()
    profiles = sorted(flow.profile_by_id(reg).values(), key=lambda p: (p["vlen_bits"], p["mode"]))
    rc = 0
    for tid, (what, mode) in TESTS.items():
        now = flow.now_utc()
        r = flow.base_receipt(reg, run_id=a.run_id, test_id=tid, cell_id=f"u50-board/{tid}", environment="u50_board",
                              runtime_mode=mode, status="BLOCKED", classification="DIAGNOSTIC_BRINGUP",
                              backend_id="none", build_profile="none", variant="U50-BOARD", vlen=0, argv=sys.argv,
                              cwd=str(flow.ROOT), exit_code=2, start=now, end=now)
        r["correctness"]["verdict"] = "NOT_RUN"
        r["config"]["board"] = OrderedDict([("probe", probe), ("profiles_not_run", [p["id"] for p in profiles])])
        r["blockers"] = [
            flow.blocker(
                f"{tid} ({what}) was not run: no Alveo U50 is attached to {probe['hostname']}, and the deployment host "
                "cannot be used from this session because its project rules refuse remote shells",
                "a session on the host with the Alveo U50 and XRT, after U50-B01..B08 pass there",
                f"local read-only probes: lspci -d 10ee: -> {probe['lspci_xilinx']!r}, xbutil "
                f"{probe['xbutil'] or 'not installed'}, U50 platforms {probe['u50_platforms'] or 'none'}",
                "run the preflight and then this test on the card, ascending VLEN 128 -> 2048, BL before CF"),
            flow.blocker(
                "there is no .xclbin for any profile: the routed kernels are out of context and v++ --link needs the "
                "U50 platform",
                "the U50 Vitis platform xilinx_u50_gen3x16_xdma_5_202210_1 on the build host",
                "BUILD-07 receipts of run_u50_soc.py",
                "install the platform, link and sign off timing inside the shell")]
        if mode == "linux_guest":
            r["blockers"].append(flow.blocker(
                "the guest Linux images are produced by the Linux boot stack task (TASK-19)", "TASK-19 landed",
                "coordination plan of this task", "rerun after TASK-19 lands and the bare-metal gates pass on the card"))
        out = Path(a.out_root) / a.date / a.run_id / "u50-board" / tid
        if out.exists():
            shutil.rmtree(out)
        errs = flow.write_receipt(reg, r, out)
        for e in errs:
            print(f"  INVALID {tid}: {e}")
        rc |= bool(errs)
    print(f"{len(TESTS)} BLOCKED on-card receipts -> {Path(a.out_root) / a.date / a.run_id / 'u50-board'}")
    return rc


def cmd_matrix(a, reg: dict) -> int:
    best: dict = {}
    shell: dict = {}   # newest shell-only U50-P01 receipt that carries the XDC audit
    for d in a.runs:
        for p in sorted(Path(d).rglob("manifest.json")):
            r = json.loads(p.read_text())
            errs = flow.validate_file(reg, p)
            if errs:
                print(f"INVALID {p}: {errs}")
                return 1
            if r["test_id"] == "U50-P01" and r["build_profile"] == "none":
                if any(x["path"].endswith("xdc_audit.json") for x in r["artifacts"]) and (
                        not shell or r["timestamp_utc"] > shell["r"]["timestamp_utc"]):
                    shell.update(r=r, p=p)
                continue
            key = (r["test_id"], r["build_profile"])
            if key not in best or r["timestamp_utc"] > best[key][0]["timestamp_utc"]:
                best[key] = (r, p)
    root = a.out.resolve().parent if a.out else Path.cwd()

    def entry(tid: str, prof: str) -> OrderedDict | None:
        if (tid, prof) not in best:
            if tid == "U50-P02" and best.get(("BUILD-07", prof), ({"status": "PASS"},))[0]["status"] != "PASS":
                return OrderedDict([("status", "NOT_RUN"), ("reasons", ["nothing was placed; see BUILD-07"])])
            missing.append(f"{tid} {prof}")
            return None
        r, p = best[(tid, prof)]
        e = OrderedDict([("status", r["status"]), ("receipt", str(flow.os.path.relpath(p.resolve(), root))),
                         ("sha256", flow.sha256_file(p))])
        fp = r["measurements"].get("fpga") or {}
        for k in ("stated_clock_mhz", "wns_ns", "tns_ns", "achieved_fmax_mhz"):
            if fp.get(k) is not None:
                e[k] = fp[k]
        if fp.get("status_reasons"):
            e["reasons"] = fp["status_reasons"]
        elif r["blockers"]:
            e["reasons"] = [b["reason"] for b in r["blockers"]]
        return e

    def per_width(tid: str, prof: str) -> OrderedDict | None:
        source, note = PER_WIDTH[tid]
        if source == "shell":
            r, p = (shell["r"], shell["p"]) if shell else (None, None)
        else:
            r, p = best.get((source, prof)) or (best.get(("BUILD-07", prof)) if source == "U50-P02" else None) or (None, None)
        if r is None:
            missing.append(f"{tid} {prof}")
            return None
        status, fp = r["status"], r["measurements"].get("fpga") or {}
        if tid == "U50-V01" and fp.get("black_boxes") == 0:
            status = "PASS"
        elif source == "U50-P02" and r["test_id"] == "BUILD-07" and status == "PASS":
            status = "NOT_RUN"
        return OrderedDict([("status", status), ("answered_by", r["test_id"]), ("note", note),
                            ("receipt", str(flow.os.path.relpath(p.resolve(), root))), ("sha256", flow.sha256_file(p))])

    missing: list[str] = []
    profiles = sorted(flow.profile_by_id(reg).values(), key=lambda p: (p["vlen_bits"], p["mode"]))
    m = OrderedDict([
        ("title", "U50 readiness matrix"), ("generated_utc", flow.now_utc()),
        ("scope", "VERIFICATION_SPEC.md section 5 U50 / FPGA-HW / HOST gates: every BL / CF profile x build gate and "
                   "build-side check, and every on-card test; builds are out of context"),
        ("builds", OrderedDict((p["id"], OrderedDict((t, entry(t, p["id"])) for t in BUILD_TESTS)) for p in profiles)),
        ("per_width_gates", OrderedDict((p["id"], OrderedDict((t, per_width(t, p["id"])) for t in PER_WIDTH)) for p in profiles)),
        ("board", OrderedDict((t, entry(t, "none")) for t in [*flow.BOARD_CHECKS, *TESTS])),
    ])
    m["complete"], m["missing"] = not missing, missing
    text = json.dumps(m, indent=1) + "\n"
    if a.out:
        a.out.write_text(text)
    for pid, row in m["builds"].items():
        print(f"{pid:26s} " + "  ".join(f"{t} {(e or {}).get('status', 'MISSING')}" for t, e in row.items()))
    for pid, row in m["per_width_gates"].items():
        print(f"{pid:26s} " + "  ".join(f"{t} {(e or {}).get('status', 'MISSING')}" for t, e in row.items()))
    states: dict = {}
    for e in m["board"].values():
        states[(e or {}).get("status", "MISSING")] = states.get((e or {}).get("status", "MISSING"), 0) + 1
    print(f"board tests: {states}")
    return 1 if missing else 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("cmd", choices=("blocked", "matrix"))
    ap.add_argument("runs", nargs="*", type=Path)
    ap.add_argument("--run-id")
    ap.add_argument("--out-root", default=str(flow.ROOT / "out"))
    ap.add_argument("--out", type=Path)
    a = ap.parse_args()
    reg = flow.load_registry()
    if a.cmd == "matrix":
        if not a.runs:
            ap.error("matrix needs at least one run directory")
        return cmd_matrix(a, reg)
    stamp = datetime.datetime.now(datetime.timezone.utc)
    a.run_id = a.run_id or f"{stamp.strftime('%Y%m%dT%H%M%SZ')}-u50board-{uuid.uuid4().hex[:6]}"
    a.date = stamp.strftime("%Y-%m-%d")
    return cmd_blocked(a, reg)


if __name__ == "__main__":
    sys.exit(main())
