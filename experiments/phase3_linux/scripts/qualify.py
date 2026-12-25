#!/usr/bin/env python3
"""G5L-RTL qualification of one width, in the mandatory ascending order (SPEC.md section 4, SYS-22).

    qualify.py --vlen N [--bundle DIR] [--run-dir DIR] [--wall-timeout S] [--max-cycles N] [--stall N]
               [--spec SPEC.md] [--no-summarize]
    qualify.py --vlen N --order-check-only [--bundle DIR] [--spec SPEC.md]

1. order check: VLEN=128 starts the sequence; any other width runs when the previous width's
   16 G5L-RTL cells are all PASS (results/phase3/vlen_<prev>/qualification.details.json).  The
   research widths 512/1024/2048 may also run concurrently once 128 and 256 both pass all 16,
   under the G5L-RTL parallel research-widths rule (human owner decision
   DEC-SYS22-G5L-PARALLEL-2026-12-22, SYS-22), but only when the SPEC.md given (--spec, default
   specs_cacheflex/SPEC.md) carries that rule in section 4.  A width counts only if it passed with
   the bundle of this run (same bundle_manifest.json): after a guest change the sequence starts
   again at 128.  --order-check-only without --bundle leaves that out.  The simulator must be the unmodified
   Phase-1 build (its sha256 equals results/phase1/vlen_N/build_receipt.json).  The check, the
   prerequisite cell states, the decision, the section-4 text hash and the simulator provenance
   are recorded in <run-dir>/sequence.json before anything runs;
2. the bundle (default $P3_OUT/bundle) is snapshotted to $P3_OUT/runs/bundle_<manifest sha12> so a
   run's inputs never change under it (safe against concurrent qualify runs of one bundle);
3. run_boot.py on the unmodified Phase-1 simulator of that width, with the kernel's jiffies as the
   harness progress word and the printk ring buffer dumped at exit.  +stall (--stall, default
   100 Mcycles = 1 s of guest time at the 1 MHz timebase) must cover everything before the first
   timer tick, during which jiffies cannot move: OpenSBI, the kernel's early boot and the memmap
   init of the 256 MiB DRAM.  The longest guest idle afterwards is a 2 ms nanosleep;
4. make_receipts.py (results/phase3/vlen_N) and, unless --no-summarize (concurrent widths summarize
   once after all of them finish), summarize.py (cross-width aggregates).
exit 0: every G5L-RTL cell of the width PASS; 1: receipts written with a FAIL; 2: refused / no run.
"""
import argparse
import datetime
import hashlib
import importlib.util
import json
import os
import pathlib
import re
import shutil
import subprocess
import sys

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parents[2]
_rb = importlib.util.spec_from_file_location("run_boot", HERE / "run_boot.py")
run_boot = importlib.util.module_from_spec(_rb)
_rb.loader.exec_module(run_boot)
WIDTHS = (128, 256, 512, 1024, 2048)
RESEARCH = (512, 1024, 2048)
SPEC = ROOT / "specs_cacheflex/SPEC.md"
PARALLEL_RULE = ("SYS-22 G5L-RTL parallel research widths (human owner approval 2026-12-22, SPEC.md section 4, "
                 "Spec-SYS22-G5L-Parallel): once VLEN=128 and VLEN=256 G5L-RTL are PASS, 512/1024/2048 may run "
                 "concurrently on the unmodified Phase-1 simulators")
DECISION_RE = re.compile(r"DEC-SYS22-G5L-PARALLEL-\d{4}-\d{2}-\d{2}")
# the 16 G5L-RTL cells of a width (SPEC.md section 4, DEC-SYS22-G5L-PARALLEL-2026-12-22)
G5L_RTL_CELLS = ("LNX-T01", "LNX-T02", "LNX-T03", "LNX-T04/gemm_16x16x64",
                 *("LNX-T04/gemm_W%d_s64" % w for w in range(1, 8)),
                 "LNX-T04/attention", "LNX-T04/attention_fused", "LNX-T04/l2bench", "LNX-T15", "LNX-T16")
KERNEL_VA, KERNEL_PA = 0xffffffff80000000, 0x80200000


def p3_out() -> pathlib.Path:
    if os.environ.get("P3_OUT"):
        return pathlib.Path(os.environ["P3_OUT"])
    if os.environ.get("SOLACE_BUILD_CACHE"):
        return pathlib.Path(os.environ["SOLACE_BUILD_CACHE"]) / "phase3_linux"
    return ROOT / "out/phase3_linux"


def width_status(results: pathlib.Path, vlen: int, manifest_sha256: str = None) -> dict:
    """A width passed when its width status and each of the 16 G5L-RTL cells are PASS, with the given bundle if any."""
    det = results / ("vlen_%d" % vlen) / "qualification.details.json"
    st = json.loads(det.read_text()) if det.exists() else None
    cells = (st.get("g5l_rtl_cells") or {}) if st else {}       # {cell: status} (make_receipts.py)
    ok = [c for c in G5L_RTL_CELLS if cells.get(c) == "PASS"]
    man = det.parent / "run/bundle_manifest.json"
    ran = hashlib.sha256(man.read_bytes()).hexdigest() if man.exists() else None
    same = manifest_sha256 is None or ran == manifest_sha256
    return {"details": str(det) if st else None, "status": st.get("g5l_rtl_width_status") if st else "missing",
            "cells_pass": "%d/%d" % (len(ok), len(G5L_RTL_CELLS)),
            "bundle_manifest_sha256": ran, "same_bundle": same if manifest_sha256 else None,
            "passed": bool(st) and st.get("g5l_rtl_width_status") == "PASS" and len(ok) == len(G5L_RTL_CELLS) and same,
            "cells": st.get("g5l_rtl_cells") if st else None}


def parallel_rule(spec: pathlib.Path) -> dict:
    """Is the G5L-RTL parallel research-widths rule in SPEC.md section 4 (SYS-22)?"""
    text = spec.read_text() if spec.exists() else ""
    sec = text[text.find("\n## 4."):] if "\n## 4." in text else ""
    sec = sec[:sec.find("\n## ", 4)] if sec.find("\n## ", 4) > 0 else sec
    low = sec.lower()
    dec = DECISION_RE.search(sec)
    return {"spec": str(spec), "section4_sha256": hashlib.sha256(sec.encode()).hexdigest(),
            "decision": dec.group(0) if dec else None,
            "in_force": bool(dec) or ("g5l" in low and ("parallel" in low or "concurren" in low))}


def phase1_simulator(vlen: int, sim: pathlib.Path, receipt: pathlib.Path) -> dict:
    """The simulator is the unmodified Phase-1 BL build of the width (SPEC.md section 4)."""
    want = json.loads(receipt.read_text())["build"]["simulator_sha256"] if receipt.exists() else None
    got = hashlib.sha256(sim.read_bytes()).hexdigest() if sim.exists() else None
    return {"vlen": vlen, "simulator": str(sim), "simulator_sha256": got,
            "build_receipt": str(receipt), "build_receipt_simulator_sha256": want,
            "unmodified": bool(got) and got == want}


def order_check(vlen: int, results: pathlib.Path, spec: pathlib.Path = SPEC, manifest_sha256: str = None) -> dict:
    i = WIDTHS.index(vlen)
    rec = {"rule": "SYS-22: VLEN N runs only after VLEN N-1's G5L-RTL cells PASS (BL, rtl_sim, linux_guest)",
           "order": list(WIDTHS), "vlen": vlen, "bundle_manifest_sha256": manifest_sha256,
           "checked_utc": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")}
    if i == 0:
        rec.update(allowed=True, reason="first width of the ascending sequence")
        return rec
    prev = WIDTHS[i - 1]
    ps = width_status(results, prev, manifest_sha256)
    rec["previous_width"] = prev
    rec["previous_width_details"] = ps["details"]
    rec["previous_width_status"] = ps["status"]
    rec["previous_width_cells_pass"] = ps["cells_pass"]
    rec["previous_width_cells"] = ps["cells"]
    rec["previous_width_same_bundle"] = ps["same_bundle"]
    rec["allowed"] = ps["passed"]
    rec["reason"] = ("VLEN=%d G5L-RTL cells all PASS (%s)" % (prev, ps["cells_pass"])) if rec["allowed"] else \
        ("VLEN=%d G5L-RTL status is %s, %s cells PASS%s" % (
            prev, ps["status"], ps["cells_pass"], ", with another bundle" if ps["bundle_manifest_sha256"] and ps["same_bundle"] is False else ""))
    if vlen in RESEARCH:
        par = parallel_rule(spec)
        pre = {str(v): width_status(results, v, manifest_sha256) for v in (128, 256)}
        rec["parallel_research_widths"] = {"rule": PARALLEL_RULE, "spec": par, "prerequisites": pre}
        both = all(p["passed"] for p in pre.values())
        rec["allowed"] = rec["allowed"] and both        # also when the ascending rule alone would let 512 follow 256
        if not rec["allowed"] and par["in_force"] and both:
            rec.update(allowed=True, rule=PARALLEL_RULE,
                       reason="VLEN=128 and VLEN=256 G5L-RTL cells all PASS (16/16 each; parallel research "
                              "widths, %s)" % (par["decision"] or "SPEC.md section 4"))
        elif not rec["allowed"]:
            rec["reason"] += "; parallel research widths: %s" % (
                "128/256 are %s/%s with %s/%s cells PASS (this bundle: %s/%s)" % (
                    *(pre[v][k] for k in ("status", "cells_pass", "same_bundle") for v in ("128", "256")),)
                if par["in_force"] else "rule not in %s section 4" % spec)
    return rec


def kernel_pa(system_map: pathlib.Path, sym: str) -> int:
    for ln in system_map.read_text().splitlines():
        p = ln.split()
        if len(p) == 3 and p[2] == sym:
            return int(p[0], 16) - KERNEL_VA + KERNEL_PA
    raise SystemExit("qualify: %s not in %s" % (sym, system_map))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--vlen", type=int, required=True, choices=WIDTHS)
    ap.add_argument("--bundle")
    ap.add_argument("--run-dir")
    ap.add_argument("--results", default=str(ROOT / "results/phase3"))
    ap.add_argument("--wall-timeout", type=int, default=7 * 24 * 3600)
    ap.add_argument("--max-cycles", type=int, default=4_000_000_000)
    ap.add_argument("--stall", type=int, default=100_000_000)
    ap.add_argument("--order-check-only", action="store_true")
    ap.add_argument("--spec", default=str(SPEC), help="SPEC.md whose section 4 governs the order (SYS-22)")
    ap.add_argument("--no-summarize", action="store_true", help="skip summarize.py (concurrent widths)")
    a = ap.parse_args()
    results = pathlib.Path(a.results).resolve()
    out = p3_out()
    src = pathlib.Path(a.bundle) if a.bundle else out / "bundle"
    man = src / "bundle_manifest.json"
    man_sha = hashlib.sha256(man.read_bytes()).hexdigest() if a.bundle or not a.order_check_only else None
    seq = order_check(a.vlen, results, pathlib.Path(a.spec).resolve(), man_sha)
    seq["phase1_simulator"] = phase1_simulator(a.vlen, run_boot.simulator(a.vlen),
                                               ROOT / ("results/phase1/vlen_%d/build_receipt.json" % a.vlen))
    if not seq["phase1_simulator"]["unmodified"]:
        seq.update(allowed=False, reason="%s; the simulator is not the Phase-1 build in %s" % (
            seq.get("reason"), seq["phase1_simulator"]["build_receipt"]))
    if a.order_check_only:
        print(json.dumps(seq, indent=1))
        return 0 if seq["allowed"] else 2
    if not seq["allowed"]:
        print("qualify: VLEN=%d refused: %s" % (a.vlen, seq["reason"]), file=sys.stderr)
        return 2
    tag = man_sha[:12]
    bundle = out / "runs" / ("bundle_" + tag)
    if not bundle.exists():
        tmp = bundle.with_name("%s.tmp.%d" % (bundle.name, os.getpid()))
        if tmp.exists():
            shutil.rmtree(tmp)
        shutil.copytree(src, tmp)
        try:
            tmp.rename(bundle)
        except OSError:             # a concurrent qualify run snapshotted the same manifest first
            if not bundle.exists():
                raise
            shutil.rmtree(tmp)
    if hashlib.sha256((bundle / "bundle_manifest.json").read_bytes()).hexdigest()[:12] != tag:
        raise SystemExit("qualify: %s does not hold manifest %s" % (bundle, tag))
    smap = bundle / "System.map"
    stamp = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    run = pathlib.Path(a.run_dir) if a.run_dir else out / "runs" / ("g5l_vlen%d_%s" % (a.vlen, stamp))
    run.mkdir(parents=True, exist_ok=True)
    seq["bundle"] = str(bundle)
    (run / "sequence.json").write_text(json.dumps(seq, indent=1, sort_keys=True) + "\n")
    jiffies, logbuf, infos = (kernel_pa(smap, s) for s in ("jiffies", "__log_buf", "_printk_rb_static_infos"))
    descs = kernel_pa(smap, "_printk_rb_static_descs")
    argv = [sys.executable, str(HERE / "run_boot.py"), "--vlen", str(a.vlen), "--bundle", str(bundle),
            "--run-dir", str(run), "--max-cycles", str(a.max_cycles), "--wall-timeout", str(a.wall_timeout),
            "--tag", "g5l", "--plusarg", "+progress=%x" % jiffies, "--plusarg", "+stall=%d" % a.stall,
            "--plusarg", "+dump=%x:131072:log_buf.bin" % logbuf,
            "--plusarg", "+dump=%x:%d:printk_infos.bin" % (infos, descs - infos)]
    r = subprocess.run(argv)
    if r.returncode != 0:
        print("qualify: run_boot.py failed (%d)" % r.returncode, file=sys.stderr)
        return 2
    rc = subprocess.run([sys.executable, str(HERE / "make_receipts.py"), "--vlen", str(a.vlen), "--run-dir", str(run),
                         "--results", str(results)]).returncode
    if not a.no_summarize:
        subprocess.run([sys.executable, str(HERE / "summarize.py"), "--results", str(results)], check=False)
    return 0 if rc == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
