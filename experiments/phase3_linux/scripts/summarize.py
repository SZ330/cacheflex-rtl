#!/usr/bin/env python3
"""Phase-3 cross-width aggregates over results/phase3/vlen_*/receipts (cforacle-aggregate/1).

    summarize.py [--results results/phase3]

  linux_qualification_summary.json   kind qualification_summary: every LNX-T cell of all five widths
  readiness_matrix.json               kind readiness_matrix: the same cells, from which the Linux readiness
                                      keys in readiness_matrix.details.json are derived
Each aggregate has a <stem>.details.json companion binding it by path and SHA-256 ("aggregate") and
listing its inputs; a width without receipts is listed NOT_RUN (receipt null), never omitted.
Concurrent invocations (widths qualified in parallel) serialize on an exclusive flock of the
results directory.
"""
import argparse
import datetime
import fcntl
import json
import os
import pathlib
import sys

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parents[2]
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(ROOT / "tests/oracle"))
from cforacle import receipts as CR  # noqa: E402
from make_receipts import CELLS, RUN_TESTS, WIDTHS, identity, receipt_name, sha256, write_json  # noqa: E402

SUMMARY, MATRIX = "linux_qualification_summary.json", "readiness_matrix.json"


def details_name(agg):
    return agg.replace(".json", ".details.json")


def width_state(res: pathlib.Path, vlen: int) -> dict:
    d = res / ("vlen_%d" % vlen)
    det = d / "qualification.details.json"
    recs = {}
    for c in CELLS:
        p = d / "receipts" / receipt_name(c)
        if p.exists():
            recs[c] = json.loads(p.read_text())["status"]
    return {"details": json.loads(det.read_text()) if det.exists() else None, "cells": recs}


def readiness(states: dict) -> dict:
    def per_width(cells, ok="PASS"):
        out = {}
        for vl in WIDTHS:
            st = states[vl]["cells"]
            if not st:
                out[str(vl)] = "NOT_RUN"
            else:
                vals = [st.get(c, "NOT_RUN") for c in cells]
                out[str(vl)] = ok if all(v == ok for v in vals) else \
                    ("FAIL" if "FAIL" in vals else ("BLOCKED" if "BLOCKED" in vals else "NOT_RUN"))
        return out

    t04 = [c for c in RUN_TESTS if c.startswith("LNX-T04")]
    return {
        "linux_kernel_build": {"status": "PASS", "evidence": "linux/scripts/bundle.py (REP-LNX-01..02): pinned "
                               "sources (linux/sources.lock.json), .config, DTB, OpenSBI, initramfs, driver; SHA-256 "
                               "of every artifact in each width's run/bundle_manifest.json"},
        "linux_boot_pid1_rtl": {"per_width": per_width(["LNX-T01", "LNX-T02"]), "evidence": "LNX-T01/T02 receipts",
                                "gate": "G5L-RTL"},
        "linux_boot_pid1_u50": {"status": "NOT_RUN", "evidence": "U50 board flow (G5L-U50) is outside this RTL task"},
        "linux_rvv_userspace": {"status": "BLOCKED", "label": "LINUX_SCALAR_ONLY",
                                "per_width": per_width(["LNX-T10"], ok="BLOCKED"),
                                "evidence": "LNX-T10 receipts (Phase-1 RTL vstart != 0 restart probes fail)"},
        "linux_cacheflex_userspace": {"status": "BLOCKED", "evidence": "LNX-T05..T09/T11/T12 receipts: CacheFlex "
                                      "RTL (Phase 2) absent; driver fail-closed on BL (LNX-T16)"},
        "linux_two_task_preemption": {"normal_l2_scalar": per_width(["LNX-T03"]),
                                      "rvv_spm_context_switch_lnx_t08": "BLOCKED",
                                      "evidence": "LNX-T03 preemption check (two CPU-bound processes on one hart "
                                                  "preempted by the timer); LNX-T08 needs CacheFlex RTL + RVV"},
        "linux_bl_cf_benchmark": {"bl_scalar_workloads": per_width(t04), "paired_bl_cf": "BLOCKED",
                                  "evidence": "LNX-T04 cells (scalar BL GEMM/attention/L2 in the guest); LNX-T11/T12 "
                                              "pairs need the CacheFlex RTL"},
        "g5l_rtl": {"per_width": {str(vl): (states[vl]["details"] or {}).get("g5l_rtl_width_status", "NOT_RUN")
                                  for vl in WIDTHS},
                    "rule": "a width is G5L-RTL PASS when LNX-T01..T04 (all cells), T15 and T16 PASS; LNX-T10 is "
                            "labelled LINUX_SCALAR_ONLY"},
        "g5c_rtl": {"status": "BLOCKED", "evidence": "CacheFlex RTL (Phase 2) not available to this guest"},
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--results", default=str(ROOT / "results/phase3"))
    a = ap.parse_args()
    res = pathlib.Path(a.results).resolve()
    res.mkdir(parents=True, exist_ok=True)
    lock = os.open(res, os.O_RDONLY)
    try:
        fcntl.flock(lock, fcntl.LOCK_EX)
        return summarize(res)
    finally:
        os.close(lock)


def summarize(res: pathlib.Path) -> int:
    for f in (details_name(SUMMARY), SUMMARY, details_name(MATRIX), MATRIX):
        if (res / f).exists():
            (res / f).unlink()
    scope = [identity(vl, c) for vl in WIDTHS for c in CELLS]
    paths = [str(res / ("vlen_%d" % vl) / "receipts" / receipt_name(c)) for vl in WIDTHS for c in CELLS
             if (res / ("vlen_%d" % vl) / "receipts" / receipt_name(c)).exists()]
    gen = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    states = {vl: width_state(res, vl) for vl in WIDTHS}
    for name, kind, desc in (
            (SUMMARY, "qualification_summary", "Phase-3 G5L-RTL normal-L2 RV64 Linux on the Phase-1 Ocelot BL RTL, "
                                               "every LNX-T cell at VLEN 128 -> 2048 (SYS-22 ascending)"),
            (MATRIX, "readiness_matrix", "Phase-3 Linux readiness cells (the Linux readiness keys are derived in "
                                         "readiness_matrix.details.json)")):
        doc = CR.build_aggregate(paths, scope, str(res), kind=kind, description=desc, generated_utc=gen)
        write_json(res / name, doc)
        errs = CR.validate_aggregate_file(str(res / name), required_scope=scope)
        if errs:
            raise SystemExit("%s rejected: %s" % (name, errs))
        det = {"aggregate": {"path": name, "sha256": sha256(res / name)},
               "inputs": sorted(str(pathlib.Path(p).relative_to(res)) for p in paths),
               "widths": {str(vl): {"g5l_rtl_width_status": (states[vl]["details"] or {}).get("g5l_rtl_width_status",
                                                                                                "NOT_RUN"),
                                    "cells": states[vl]["cells"],
                                    "sequence": (states[vl]["details"] or {}).get("sequence")} for vl in WIDTHS},
               "generated_utc": gen}
        if kind == "readiness_matrix":
            det["linux_readiness"] = readiness(states)
        write_json(res / details_name(name), det)
    print(json.dumps({str(vl): (states[vl]["details"] or {}).get("g5l_rtl_width_status", "NOT_RUN") for vl in WIDTHS}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
