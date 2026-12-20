#!/usr/bin/env python3
"""Run Phase-2 test images on the CF (or BL) simulator of one VLEN and judge them with the oracles.

  run_tests.py --vlen N [--variant CF|BL] [--jobs J] [names...]

Per image: $P2_OUT/vlen_N/runs/<variant>/<name>.{log,out.bin,counters.json,run.json,check.json}.
check.json is the oracle verdict (scripts/cfcheck.py: architectural-model replay of every logged CacheFlex/CSR
instruction, or the numerical oracle for GEMM/attention images)."""
import argparse
import concurrent.futures
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import p2catalog  # noqa: E402
import p2lib  # noqa: E402
import cfcheck  # noqa: E402


def run_one(vlen, variant, t, man, rundir):
    m = man["tests"][t["name"]]
    plus = list(t.get("plusargs", []))
    rec = p2lib.run_sim(p2lib.simulator(vlen, variant), dict(name=t["name"], hex=m["hex"], elf=m["elf"]),
                        m["syms"], rundir, t["budget"], t["stall"], plus)
    rec.update(variant=variant, vlen=vlen, catalog=t, plusargs=plus)
    try:
        chk = cfcheck.check(rec, t, vlen, variant)
    except Exception as e:  # a checker crash is a FAIL with evidence, never a silent pass
        chk = dict(verdict="FAIL", error="checker exception: %r" % (e,), cases={})
    p2lib.write_json(os.path.join(rundir, t["name"] + ".check.json"), chk)
    rec["check_verdict"] = chk["verdict"]
    p2lib.write_json(os.path.join(rundir, t["name"] + ".run.json"), rec)
    return rec, chk


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--vlen", type=int, required=True, choices=p2lib.VLENS)
    ap.add_argument("--variant", default="CF", choices=["CF", "BL"])
    ap.add_argument("--jobs", type=int, default=4)
    ap.add_argument("names", nargs="*")
    a = ap.parse_args(argv)
    base = os.path.join(p2lib.p2_out(), "vlen_%d" % a.vlen)
    man = json.load(open(os.path.join(base, "tests", "tests_manifest.json")))
    rundir = os.path.join(base, "runs", a.variant)
    tests = [t for t in p2catalog.by_name(a.names) if a.variant in t["variants"]]
    bad = 0
    with concurrent.futures.ThreadPoolExecutor(max_workers=a.jobs) as ex:
        futs = {ex.submit(run_one, a.vlen, a.variant, t, man, rundir): t for t in tests}
        for f in concurrent.futures.as_completed(futs):
            rec, chk = f.result()
            ok = rec["verdict"] == "PASS" and chk["verdict"] == "PASS"
            bad += not ok
            print("[run_tests] VLEN=%d %s %-14s sim=%s check=%s cycles=%s wall=%ss%s" % (
                a.vlen, a.variant, rec["test"], rec["verdict"], chk["verdict"], rec["cycles"], rec["wall_s"],
                "" if ok else "  <-- " + "; ".join(chk.get("failures", [])[:3])), flush=True)
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
