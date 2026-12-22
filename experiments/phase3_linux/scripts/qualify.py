#!/usr/bin/env python3
"""G5L-RTL qualification of one width, in the mandatory ascending order (SPEC.md section 4, SYS-22).

    qualify.py --vlen N [--bundle DIR] [--run-dir DIR] [--wall-timeout S] [--max-cycles N] [--stall N]
               [--spec SPEC.md] [--no-summarize]
    qualify.py --vlen N --order-check-only [--spec SPEC.md]

1. order check: VLEN=128 starts the sequence; any other width runs when the previous width's
   G5L-RTL cells are PASS (results/phase3/vlen_<prev>/qualification.details.json).  The research
   widths 512/1024/2048 may also run concurrently once 128 and 256 are both PASS, under the
   G5L-RTL parallel research-widths rule (human owner approval 2026-12-22, SYS-22), but only
   when the SPEC.md given (--spec, default specs_cacheflex/SPEC.md) carries that rule in section 4.
   The check, the prerequisite receipt states and the section-4 text hash are recorded in
   <run-dir>/sequence.json before anything runs;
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
import json
import os
import pathlib
import shutil
import subprocess
import sys

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parents[2]
WIDTHS = (128, 256, 512, 1024, 2048)
RESEARCH = (512, 1024, 2048)
SPEC = ROOT / "specs_cacheflex/SPEC.md"
PARALLEL_RULE = ("SYS-22 G5L-RTL parallel research widths (human owner approval 2026-12-22, SPEC.md section 4, "
                 "Spec-SYS22-G5L-Parallel): once VLEN=128 and VLEN=256 G5L-RTL are PASS, 512/1024/2048 may run "
                 "concurrently on the unmodified Phase-1 simulators")
KERNEL_VA, KERNEL_PA = 0xffffffff80000000, 0x80200000


def p3_out() -> pathlib.Path:
    if os.environ.get("P3_OUT"):
        return pathlib.Path(os.environ["P3_OUT"])
    if os.environ.get("SOLACE_BUILD_CACHE"):
        return pathlib.Path(os.environ["SOLACE_BUILD_CACHE"]) / "phase3_linux"
    return ROOT / "out/phase3_linux"


def width_status(results: pathlib.Path, vlen: int) -> dict:
    det = results / ("vlen_%d" % vlen) / "qualification.details.json"
    st = json.loads(det.read_text()) if det.exists() else None
    return {"details": str(det) if st else None, "status": st.get("g5l_rtl_width_status") if st else "missing",
            "cells": st.get("g5l_rtl_cells") if st else None}


def parallel_rule(spec: pathlib.Path) -> dict:
    """Is the G5L-RTL parallel research-widths rule in SPEC.md section 4 (SYS-22)?"""
    text = spec.read_text() if spec.exists() else ""
    sec = text[text.find("\n## 4."):] if "\n## 4." in text else ""
    sec = sec[:sec.find("\n## ", 4)] if sec.find("\n## ", 4) > 0 else sec
    low = sec.lower()
    return {"spec": str(spec), "section4_sha256": hashlib.sha256(sec.encode()).hexdigest(),
            "in_force": "g5l" in low and ("parallel" in low or "concurren" in low)}


def order_check(vlen: int, results: pathlib.Path, spec: pathlib.Path = SPEC) -> dict:
    i = WIDTHS.index(vlen)
    rec = {"rule": "SYS-22: VLEN N runs only after VLEN N-1's G5L-RTL cells PASS (BL, rtl_sim, linux_guest)",
           "order": list(WIDTHS), "vlen": vlen,
           "checked_utc": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")}
    if i == 0:
        rec.update(allowed=True, reason="first width of the ascending sequence")
        return rec
    prev = WIDTHS[i - 1]
    ps = width_status(results, prev)
    rec["previous_width"] = prev
    rec["previous_width_details"] = ps["details"]
    rec["previous_width_status"] = ps["status"]
    rec["previous_width_cells"] = ps["cells"]
    rec["allowed"] = ps["status"] == "PASS"
    rec["reason"] = ("VLEN=%d G5L-RTL cells all PASS" % prev) if rec["allowed"] else \
        ("VLEN=%d G5L-RTL status is %s" % (prev, ps["status"]))
    if vlen in RESEARCH:
        par = parallel_rule(spec)
        pre = {str(v): width_status(results, v) for v in (128, 256)}
        rec["parallel_research_widths"] = {"rule": PARALLEL_RULE, "spec": par, "prerequisites": pre}
        if not rec["allowed"] and par["in_force"] and all(p["status"] == "PASS" for p in pre.values()):
            rec.update(allowed=True, rule=PARALLEL_RULE,
                       reason="VLEN=128 and VLEN=256 G5L-RTL cells all PASS (parallel research widths)")
        elif not rec["allowed"]:
            rec["reason"] += "; parallel research widths: %s" % (
                "128/256 are %s/%s" % (pre["128"]["status"], pre["256"]["status"]) if par["in_force"]
                else "rule not in %s section 4" % spec)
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
    seq = order_check(a.vlen, results, pathlib.Path(a.spec).resolve())
    if a.order_check_only:
        print(json.dumps(seq, indent=1))
        return 0 if seq["allowed"] else 2
    if not seq["allowed"]:
        print("qualify: VLEN=%d refused: %s" % (a.vlen, seq["reason"]), file=sys.stderr)
        return 2
    out = p3_out()
    src = pathlib.Path(a.bundle) if a.bundle else out / "bundle"
    man = src / "bundle_manifest.json"
    tag = hashlib.sha256(man.read_bytes()).hexdigest()[:12]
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
