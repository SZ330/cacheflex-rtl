#!/usr/bin/env python3
"""Run Phase-2 test images on the CF (or BL) simulator of one VLEN and judge them with the oracles.

  run_tests.py --vlen N [--variant CF|BL|ALL] [--jobs J] [--fresh] [names...]

Per image: $P2_OUT/vlen_N/runs/<variant>/<name>.{log,out.bin,counters.json,run.json,check.json}.
check.json is the oracle verdict (scripts/cfcheck.py: architectural-model replay of every logged CacheFlex/CSR
instruction, or the numerical oracle for GEMM/attention images)."""
import argparse
import concurrent.futures
import json
import os
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import p2catalog  # noqa: E402
import p2lib  # noqa: E402
import cfcheck  # noqa: E402


def git_state():
    """Source state the run is made at: parent commit and whether the Phase-2 inputs (scripts, tests, overlay,
    SW stack, registry) have uncommitted changes."""
    def git(*a):
        return subprocess.run(["git", *a], cwd=p2lib.ROOT, capture_output=True, text=True).stdout.strip()
    dirty = git("status", "--porcelain", "--", "experiments/phase2_cf_rtl", "hw", "sw", "contracts")
    return dict(parent=git("rev-parse", "HEAD") or None, inputs_dirty=bool(dirty))


def run_one(vlen, variant, t, man, rundir, git=None):
    m = man["tests"][t["name"]]
    plus = list(t.get("plusargs", []))
    rec = p2lib.run_sim(p2lib.simulator(vlen, variant), dict(name=t["name"], hex=m["hex"], elf=m["elf"]),
                        m["syms"], rundir, t["budget"], t["stall"], plus, wall_timeout_s=wall_timeout_s(vlen))
    rec.update(variant=variant, vlen=vlen, catalog=t, plusargs=plus, git=git)
    try:
        chk = cfcheck.check(rec, t, vlen, variant)
    except Exception as e:  # a checker crash is a FAIL with evidence, never a silent pass
        chk = dict(verdict="FAIL", error="checker exception: %r" % (e,), cases={})
    p2lib.write_json(os.path.join(rundir, t["name"] + ".check.json"), chk)
    rec["check_verdict"] = chk["verdict"]
    p2lib.write_json(os.path.join(rundir, t["name"] + ".run.json"), rec)
    return rec, chk


def wall_timeout_s(vlen):
    """Per-image wall guard (the cycle budget is the real bound; the simulators run at ~3 kHz (128) down to ~0.7 kHz
    (2048), where an A2048 attention image's ~11-30M cycles take ~2.5-5 h)."""
    return 6 * 3600 if vlen <= 512 else 10 * 3600


def cost(t, variant):
    """Scheduling rank (longest images first, so a width's wall time is bounded by its longest image)."""
    return (t.get("kind") == "attention") * 4 + (t.get("kind") == "gemm") * (2 if variant == "CF" else 1) + \
        ("cf_fuzz" in t["name"] or t["name"] == "cf_bank") * 2


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--vlen", type=int, required=True, choices=p2lib.VLENS)
    ap.add_argument("--variant", default="CF", choices=["CF", "BL", "ALL"])
    ap.add_argument("--jobs", type=int, default=4)
    ap.add_argument("--fresh", action="store_true", help="remove the selected images' previous run files first")
    ap.add_argument("names", nargs="*")
    a = ap.parse_args(argv)
    base = os.path.join(p2lib.p2_out(), "vlen_%d" % a.vlen)
    man = json.load(open(os.path.join(base, "tests", "tests_manifest.json")))
    variants = ["CF", "BL"] if a.variant == "ALL" else [a.variant]
    work = sorted(((t, v) for v in variants for t in p2catalog.by_name(a.names) if v in t["variants"]),
                  key=lambda tv: -cost(*tv))
    rundir = {v: os.path.join(base, "runs", v) for v in variants}
    if a.fresh:
        for t, v in work:
            for ext in (".log", ".out.bin", ".counters.json", ".run.json", ".check.json"):
                p = os.path.join(rundir[v], t["name"] + ext)
                if os.path.exists(p):
                    os.remove(p)
    bad = 0
    git = git_state()
    with concurrent.futures.ThreadPoolExecutor(max_workers=a.jobs) as ex:
        futs = {ex.submit(run_one, a.vlen, v, t, man, rundir[v], git): (t, v) for t, v in work}
        for f in concurrent.futures.as_completed(futs):
            rec, chk = f.result()
            ok = rec["verdict"] == "PASS" and chk["verdict"] == "PASS"
            bad += not ok
            print("[run_tests] VLEN=%d %s %-14s sim=%s check=%s cycles=%s wall=%ss%s" % (
                a.vlen, futs[f][1], rec["test"], rec["verdict"], chk["verdict"], rec["cycles"], rec["wall_s"],
                "" if ok else "  <-- " + "; ".join(chk.get("failures", [])[:3])), flush=True)
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
