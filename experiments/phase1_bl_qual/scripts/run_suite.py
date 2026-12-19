#!/usr/bin/env python3
"""Run the Phase-1 bare-metal suite on one VLEN's Verilator simulator.

  run_suite.py --vlen N [--tests a,b,...] [--jobs 8]

For each test: launch the simulator (fesvr-free harness, harness/p1_*.cc),
collect the coherent result dump, re-launch past hung probes where the test
supports it (vstart: +poke vstart_first; traps: +poke traps_skip), then run
the oracle. Logs/verdicts go to results/phase1/vlen_N/, dumps to $P1_OUT.
"""
import argparse
import concurrent.futures as cf
import hashlib
import json
import os
import re
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
P1_DIR = os.path.dirname(HERE)
ROOT = os.path.dirname(os.path.dirname(P1_DIR))
CONFIGS = {128: "SmallBobcatV128Config", 256: "SmallBobcatConfig", 512: "SmallBobcatV512Config",
           1024: "SmallBobcatV1024Config", 2048: "SmallBobcatV2048Config"}
ALL_TESTS = ["scalar", "vcfg", "traps", "arith_int", "arith_fp", "strip", "vmem", "vstart"]
# cycle budgets / progress-stall windows (cycles)
BUDGET = dict(scalar=20_000_000, vcfg=20_000_000, traps=20_000_000, arith_int=200_000_000,
              arith_fp=200_000_000, strip=100_000_000, vmem=200_000_000, vstart=50_000_000)
STALL = dict(vstart=400_000, traps=400_000)
STALL_DEFAULT = 4_000_000
MAX_ATTEMPTS = 256

RESULT_RE = re.compile(r"\[p1\] RESULT verdict=(\S+) exit_code=(-?\d+) cycles=(\d+) wall_s=([\d.]+) "
                       r"khz=([\d.]+)(?: rtl_errors=(\d+))?")
PROG_RE = re.compile(r"\[p1\] host polls=.*progress=(?:\(unread\))?0x([0-9a-f]+)")
ASSERT_MSG_RE = re.compile(r"\[(\d+)\] %Error: (\S+?):(\d+): Assertion failed in (\S+?)(?::|$)", re.M)
ASSERT_PROG_RE = re.compile(r"\[p1\] RTL_ASSERT_PROGRESS count=(\d+) cycle=(\d+) progress=0x([0-9a-f]+)")


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


def run_once(sim, test, t, syms, dump, log, pokes):
    args = [sim, f"+loadmem={t['hex']}", "+loadmem_addr=80000000",
            f"+tohost={syms['tohost']:x}", f"+fromhost={syms['fromhost']:x}",
            f"+progress={syms['p1_progress']:x}", f"+stall={STALL.get(test, STALL_DEFAULT)}",
            f"+max-cycles={BUDGET[test]}", f"+dump={syms['p1_outbuf']:x}:0:{dump}"]
    args += [f"+poke={a:x}:{v:x}" for a, v in pokes]
    if os.path.exists(dump):
        os.remove(dump)
    t0 = time.time()
    with open(log, "w") as lf:
        lf.write("# " + " ".join(args) + "\n")
        lf.flush()
        rc = subprocess.run(args, stdout=lf, stderr=subprocess.STDOUT).returncode
    txt = open(log, errors="replace").read()
    m = RESULT_RE.search(txt)
    pm = PROG_RE.findall(txt)
    asserts = [dict(time=int(t), file=f, line=int(ln), inst=i) for t, f, ln, i in ASSERT_MSG_RE.findall(txt)]
    assert_prog = sorted({int(p, 16) for _, _, p in ASSERT_PROG_RE.findall(txt)})
    res = dict(rc=rc, wall_s=round(time.time() - t0, 1), log=log, pokes=[[hex(a), hex(v)] for a, v in pokes],
               verdict=m.group(1) if m else "HARNESS_ERROR",
               exit_code=int(m.group(2)) if m else None,
               cycles=int(m.group(3)) if m else None,
               khz=float(m.group(5)) if m else None,
               rtl_errors=int(m.group(6)) if m and m.group(6) else len(asserts),
               rtl_asserts=sorted({f"{a['file']}:{a['line']} {a['inst']}" for a in asserts}),
               rtl_assert_progress=assert_prog,
               progress=int(pm[-1], 16) if pm else None,
               dump=dump if os.path.exists(dump) and os.path.getsize(dump) >= 64 else None)
    if res["dump"]:
        res["dump_sha256"] = sha256(dump)
    return res


def run_test(a, test, man, sim, logdir, rundir, verdir):
    t = man["tests"][test]
    syms = t["syms"]
    attempts, hang_ids, assert_ids, pokes = [], [], [], []
    skip_mask = 0
    # Probe tests re-launch past a probe that hung or tripped an RTL assertion
    # (state after either is undefined); vstart progress = id + 1, traps = id.
    to_id = (lambda p: p - 1) if test == "vstart" else (lambda p: p)
    for n in range(MAX_ATTEMPTS):
        sfx = "" if n == 0 else f".r{n}"
        r = run_once(sim, test, t, syms, os.path.join(rundir, f"{test}{sfx}.dump"),
                     os.path.join(logdir, f"{test}{sfx}.log"), pokes)
        attempts.append(r)
        print(f"[run_suite] VLEN={a.vlen} {test}{sfx}: {r['verdict']} cycles={r['cycles']} "
              f"progress={r['progress']} rtl_errors={r['rtl_errors']} wall={r['wall_s']}s", flush=True)
        if test not in ("vstart", "traps"):
            break
        bad = None
        if r["rtl_assert_progress"]:
            bad = min(r["rtl_assert_progress"])
            assert_ids.append(to_id(bad))
        elif r["verdict"] == "HANG" and r["progress"] is not None:
            bad = r["progress"]
            hang_ids.append(to_id(bad))
        if bad is None or bad == 0:
            break
        if test == "vstart":     # restart at the probe after the bad one
            pokes = [(syms["vstart_first"], to_id(bad) + 1)]
        else:                    # skip the bad probe
            skip_mask |= 1 << bad
            pokes = [(syms["traps_skip"], skip_mask)]
    out = os.path.join(verdir, f"{test}.json")
    cmd = [sys.executable, os.path.join(HERE, "oracle.py"), "--test", test, "--gen", a.gen,
           "--vlen", str(a.vlen), "--out", out]
    for r in attempts:
        if r["dump"]:
            cmd += ["--dump", r["dump"]]
    cmd += ["--run-status", attempts[-1]["verdict"]]
    for h in hang_ids:
        cmd += ["--hang-progress", str(h)]
    for h in assert_ids:
        cmd += ["--assert-probe", str(h)]
    oc = subprocess.run(cmd, capture_output=True, text=True)
    with open(os.path.join(logdir, f"{test}.oracle.log"), "w") as f:
        f.write(" ".join(cmd) + "\n" + oc.stdout + oc.stderr)
    try:
        verdict = json.load(open(out))
    except Exception as e:  # noqa: BLE001
        verdict = dict(test=test, status="FAIL", oracle_error=f"{e}: {oc.stderr[-2000:]}")
        json.dump(verdict, open(out, "w"), indent=1)
    final = attempts[-1]
    ost = verdict.get("status")
    asserts = sorted({x for r in attempts for x in r["rtl_asserts"]})
    if test == "vstart":
        status = "DIAGNOSTIC" if ost == "DIAGNOSTIC" else "FAIL"
    elif test == "traps":
        # oracle_hand judges per probe (incl. which probe tripped an assertion)
        status = "PASS" if ost == "PASS" and final["verdict"] == "PASS" else "FAIL"
    elif ost == "PASS" and final["verdict"] == "PASS" and not final["rtl_errors"]:
        status = "PASS"
    else:
        status = "FAIL"
    return dict(test=test, status=status, oracle_status=ost, sim_verdict=final["verdict"],
                exit_code=final["exit_code"], attempts=attempts, hang_probe_ids=hang_ids,
                rtl_assert_probe_ids=assert_ids, rtl_asserts=asserts,
                verdict_file=out, elf_sha256=t["sha256"],
                cycles_total=sum(r["cycles"] or 0 for r in attempts),
                wall_s_total=round(sum(r["wall_s"] for r in attempts), 1),
                summary={k: verdict.get(k) for k in ("gate_total", "gate_fail", "ext_total", "ext_fail",
                                                     "outcome_counts", "fp_metrics") if k in verdict})


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--vlen", type=int, required=True)
    ap.add_argument("--tests", default=",".join(ALL_TESTS))
    ap.add_argument("--jobs", type=int, default=int(os.environ.get("OCELOT_JOBS", "8")))
    ap.add_argument("--out", default=os.environ.get("P1_OUT"))
    a = ap.parse_args()
    a.jobs = max(1, min(a.jobs, 8))   # server-safety cap
    w = os.path.join(a.out, f"vlen_{a.vlen}")
    sim = os.path.join(w, f"simulator-{CONFIGS[a.vlen]}")
    man = json.load(open(os.path.join(w, "tests", "tests_manifest.json")))
    a.gen = os.path.join(w, "tests", "gen")
    res_dir = os.path.join(ROOT, "results", "phase1", f"vlen_{a.vlen}")
    logdir, verdir, rundir = (os.path.join(res_dir, "logs"), os.path.join(res_dir, "verdicts"),
                              os.path.join(w, "runs"))
    for d in (logdir, verdir, rundir):
        os.makedirs(d, exist_ok=True)
    tests = [x for x in a.tests.split(",") if x]
    # longest first so the pool drains evenly
    order = sorted(tests, key=lambda x: -BUDGET[x])
    results = {}
    with cf.ThreadPoolExecutor(max_workers=min(a.jobs, len(order))) as ex:
        futs = {ex.submit(run_test, a, x, man, sim, logdir, rundir, verdir): x for x in order}
        for f in cf.as_completed(futs):
            x = futs[f]
            try:
                results[x] = f.result()
            except Exception as e:  # noqa: BLE001
                results[x] = dict(test=x, status="FAIL", error=repr(e))
            print(f"[run_suite] VLEN={a.vlen} {x}: {results[x]['status']} "
                  f"{json.dumps(results[x].get('summary', {}))}", flush=True)
    path = os.path.join(res_dir, "run_results.json")
    prev = json.load(open(path)) if os.path.exists(path) else {}
    prev.update({k: results[k] for k in tests})
    json.dump(dict(sorted(prev.items())), open(path, "w"), indent=1)
    bad = [k for k in tests if results[k]["status"] not in ("PASS", "DIAGNOSTIC")]
    print(f"[run_suite] VLEN={a.vlen} done; non-passing: {bad}")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
