#!/usr/bin/env python3
"""Run the Phase-1 bare-metal suite on one VLEN's Verilator simulator.

  run_suite.py --vlen N [--tests a,b,...] [--jobs 8]

For each test: launch the simulator (fesvr-free harness, harness/p1_*.cc),
collect the coherent result dump, re-launch past hung probes where the test
supports it (generated tests: +poke gen_first; traps: +poke traps_skip), then run
the oracle. Logs/verdicts go to results/phase1/vlen_N/, dumps to $P1_OUT.

Watchdogs (deterministic, cycle-based; a timeout is FAIL): +max-cycles=BUDGET
per launch, +stall=STALL cycles without a progress-word change (HANG), BOOM's
own 8192-idle-cycle "Pipeline has hung" assertion, plus a wall-clock guard
(WALL_TIMEOUT_S) per launch.

SYS-22: width N runs only after width N-1's run completed (run_results.json
finished_utc and a status for every test) and its width receipt was written
(results/phase1/vlen_<N-1>/manifest.json, recorded here as
previous_width_receipt). If that receipt is not PASS, this run is diagnostic
characterization only. --no-order-check overrides.
  run_suite.py --vlen N --order-check-only   (only that check, nothing is touched;
                                              qualify_width.sh runs it before it
                                              invalidates anything)

Run/verdict binding (VERIFICATION_SPEC section 6: no PASS on a hash mismatch or a
failed numeric check): each launch records the SHA-256 of the image (+loadmem
hex) and ELF it loaded; a previous verdict file is deleted before the oracle
runs; a non-zero oracle exit, a missing verdict, or a verdict whose input dump
hashes differ from this run's dumps is FAIL. On a partial rerun (--tests),
records kept from an earlier invocation are flagged `stale` when their image or
simulator no longer matches; make_receipts.py re-checks every binding.

Rerun hygiene (VERIFICATION_SPEC section 6, owner rulings SPE-149/150): before
anything is run, invalidate() removes what this rerun makes stale in the mutable
results/phase1 tree (the parent summary/readiness matrix/report, this width's
receipts, and every wider width's receipts and run records), retract_runs() drops
the selected tests' records from run_results.json (atomically) before their old
verdicts, logs and dumps are removed or overwritten, then publish_aggregates()
regenerates the parent aggregates with those cells NOT_RUN.
A file is removed only after every file that records its path or SHA-256 (the
aggregates first, then the widest width down, then within a width the receipts
before their artifacts and run records), so a process killed at any point leaves
no receipt naming a removed one.
  run_suite.py --vlen N --invalidate-only [--clear-runs] [--build]   (only that step;
      --clear-runs: also N's run records, as before a full rerun or a rebuild of N's
      test images (build_tests.sh); --build: a rebuild of N's simulator (build_sim.sh),
      which also makes N's firtool_determinism.json stale)
"""
import argparse
import concurrent.futures as cf
import datetime
import glob
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
P1_DIR = os.path.dirname(HERE)
ROOT = os.path.dirname(os.path.dirname(P1_DIR))
CONFIGS = {128: "SmallBobcatV128Config", 256: "SmallBobcatConfig", 512: "SmallBobcatV512Config",
           1024: "SmallBobcatV1024Config", 2048: "SmallBobcatV2048Config"}
WIDTHS = [128, 256, 512, 1024, 2048]
ALL_TESTS = ["scalar", "vcfg", "traps", "arith_int", "arith_fp", "strip", "vmem", "vstart",
             "vload_lmul8", "vlse_directed", "arith_div"]
# cycle budgets / progress-stall windows (cycles)
BUDGET = dict(scalar=10_000_000, vcfg=10_000_000, traps=10_000_000, arith_int=30_000_000,
              arith_fp=30_000_000, strip=30_000_000, vmem=40_000_000, vstart=30_000_000,
              vload_lmul8=20_000_000, vlse_directed=20_000_000, arith_div=30_000_000)
STALL = dict(vstart=400_000, traps=400_000)
STALL_DEFAULT = 2_000_000   # generated tests bump the progress word per case
WALL_TIMEOUT_S = 6 * 3600   # per launch; never reached by a healthy run (slowest: ~1 h)
MAX_ATTEMPTS = 256
# BOOM idle-cycle watchdog: assert(!idle_cycles(13), "Pipeline has hung.") -- no
# commit for 8192 cycles. Treated as a HANG (it fires every cycle once wedged).
PIPELINE_HANG_SITES = ("core.scala:1479",)
GEN_TESTS = ("arith_int", "arith_div", "arith_fp", "strip", "vmem", "vstart")

RESULT_RE = re.compile(r"\[p1\] RESULT verdict=(\S+) exit_code=(-?\d+) cycles=(\d+) wall_s=([\d.]+) "
                       r"khz=([\d.]+)(?: rtl_errors=(\d+))?")
PROG_RE = re.compile(r"\[p1\] host polls=.*progress=(?:\(unread\))?0x([0-9a-f]+)")
ASSERT_MSG_RE = re.compile(r"\[(\d+)\] %Error: (\S+?):(\d+): Assertion failed in (\S+?)(?::|$)", re.M)
ASSERT_PROG_RE = re.compile(r"\[p1\] RTL_ASSERT_PROGRESS count=(\d+) cycle=(\d+) progress=0x([0-9a-f]+)")


def utc_now():
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def git_state():
    """Parent commit the run used, and whether experiments/phase1_bl_qual differed from it."""
    def g(*args):
        return subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True).stdout.strip()
    return dict(parent=g("rev-parse", "HEAD"),
                chipyard=g("-C", "3rdparty/chipyard", "rev-parse", "HEAD"),
                phase1_scripts_dirty=bool(g("status", "--porcelain", "--", "experiments/phase1_bl_qual")))


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


def assert_site(gendir, f, ln, inst):
    """`File.sv:line inst @[chisel source]` from the generated SV comment."""
    src = ""
    try:
        with open(os.path.join(gendir, "gen-collateral", f), errors="replace") as fh:
            for i, line in enumerate(fh, 1):
                if i == ln:
                    m = re.search(r"//\s*(@\[.*\])", line)
                    src = " " + m.group(1) if m else ""
                    break
    except OSError:
        pass
    return f"{f}:{ln} {inst.split('.')[-1]}{src}"


def run_once(sim, test, t, syms, dump, log, pokes, gendir):
    args = [sim, f"+loadmem={t['hex']}", "+loadmem_addr=80000000",
            f"+tohost={syms['tohost']:x}", f"+fromhost={syms['fromhost']:x}",
            f"+progress={syms['p1_progress']:x}", f"+stall={STALL.get(test, STALL_DEFAULT)}",
            f"+max-cycles={BUDGET[test]}", f"+dump={syms['p1_outbuf']:x}:0:{dump}"]
    args += [f"+poke={a:x}:{v:x}" for a, v in pokes]
    if os.path.exists(dump):
        os.remove(dump)
    loaded = dict(loaded_image_sha256=sha256(t["hex"]), elf_sha256=sha256(t["elf"]))   # what this launch loads
    t0, start = time.time(), utc_now()
    wall_timeout = False
    with open(log, "w") as lf:
        lf.write("# " + " ".join(args) + "\n")
        lf.flush()
        try:
            rc = subprocess.run(args, stdout=lf, stderr=subprocess.STDOUT, timeout=WALL_TIMEOUT_S).returncode
        except subprocess.TimeoutExpired:
            rc, wall_timeout = None, True
    end = utc_now()
    txt = open(log, errors="replace").read()
    m = RESULT_RE.search(txt)
    pm = PROG_RE.findall(txt)
    asserts = [dict(time=int(t), file=f, line=int(ln), inst=i) for t, f, ln, i in ASSERT_MSG_RE.findall(txt)]
    assert_prog = sorted({int(p, 16) for _, _, p in ASSERT_PROG_RE.findall(txt)})
    res = dict(rc=rc, wall_s=round(time.time() - t0, 1), start_utc=start, end_utc=end, argv=args,
               cwd=os.getcwd(), timeout_cycles=BUDGET[test], stall_cycles=STALL.get(test, STALL_DEFAULT),
               timeout_s=WALL_TIMEOUT_S, log=log, pokes=[[hex(a), hex(v)] for a, v in pokes],
               verdict="WALL_TIMEOUT" if wall_timeout else (m.group(1) if m else "HARNESS_ERROR"),
               exit_code=int(m.group(2)) if m else None,
               cycles=int(m.group(3)) if m else None,
               khz=float(m.group(5)) if m else None,
               rtl_errors=int(m.group(6)) if m and m.group(6) else len(asserts),
               rtl_asserts=sorted({assert_site(gendir, a["file"], a["line"], a["inst"]) for a in asserts}),
               rtl_assert_insts=sorted({a["inst"] for a in asserts}),
               rtl_assert_progress=assert_prog,
               progress=int(pm[-1], 16) if pm else None,
               dump=dump if os.path.exists(dump) and os.path.getsize(dump) >= 64 else None, **loaded)
    if res["dump"]:
        res["dump_sha256"] = sha256(dump)
    return res


def run_oracle(cmd, out, attempts, logpath):
    """Run the oracle for this run's attempts and return (verdict, binding record).

    Fails closed: the previous verdict file is deleted first, and a non-zero exit,
    a missing/unreadable verdict, or a verdict whose input dump hashes are not
    this run's dumps (in launch order) yields a FAIL verdict naming the reason."""
    if os.path.exists(out):
        os.remove(out)                    # never report a verdict left by an earlier run
    oc = subprocess.run(cmd, capture_output=True, text=True)
    with open(logpath, "w") as f:
        f.write(" ".join(cmd) + "\n" + oc.stdout + oc.stderr + f"\n# oracle exit code {oc.returncode}\n")
    verdict, err = None, None
    if oc.returncode != 0:
        err = f"oracle exited with code {oc.returncode}: {oc.stderr[-2000:]}"
    else:
        try:
            verdict = json.load(open(out))
        except Exception as e:  # noqa: BLE001
            err = f"oracle verdict unreadable: {e}"
    if verdict is not None:
        bound = [d.get("sha256") for d in (verdict.get("inputs") or {}).get("dumps", [])]
        ran = [r["dump_sha256"] for r in attempts if r.get("dump")]
        if bound != ran:
            err = f"oracle verdict input dumps {bound} are not this run's dumps {ran}"
    if err:
        verdict = dict(test=(verdict or {}).get("test"), status="FAIL", core_status="FAIL", full_status="FAIL",
                       oracle_error=err, inputs=(verdict or {}).get("inputs"))
        with open(out, "w") as f:
            json.dump(verdict, f, indent=1)
    return verdict, dict(oracle_exit_code=oc.returncode, oracle_error=err, verdict_sha256=sha256(out))


def vstart_status(oracle_status, outcome_counts, image_errors, final_verdict, asserts):
    """-> (status, core, full) of the vstart != 0 diagnostic. Full RVV passes only if at least one probe
    ran, every probe is OK, the final launch completed without RTL assertions and every launch loaded the
    manifest's image: an empty probe list is FAIL, never a vacuous PASS."""
    status = "DIAGNOSTIC" if oracle_status == "DIAGNOSTIC" and not image_errors else "FAIL"
    oc = outcome_counts or {}
    ok = status == "DIAGNOSTIC" and bool(oc) and set(oc) <= {"OK"} and final_verdict == "PASS" and not asserts
    return status, status, "PASS" if ok else "FAIL"


def runner_error_record(test, man, err):
    """Run record of a test whose runner raised before it finished: FAIL, with no launch credited, so
    make_receipts.py writes a FAIL receipt for it instead of dropping the cell."""
    t = man.get("tests", {}).get(test, {})
    return dict(test=test, test_id=t.get("test_id"), status="FAIL", core_status="FAIL", full_status="FAIL",
                oracle_status=None, sim_verdict="RUNNER_ERROR", exit_code=None, attempts=[], hang_probe_ids=[],
                rtl_assert_probe_ids=[], rtl_asserts=[], verdict_file=None, elf_sha256=None, image_sha256=None,
                bin_sha256=None, image_errors=[], oracle_exit_code=None, oracle_error=f"runner error: {err!r}",
                verdict_sha256=None, start_utc=None, end_utc=utc_now(), cycles_total=0, wall_s_total=0.0,
                summary={}, error=repr(err))


def run_test(a, test, man, sim, logdir, rundir, verdir, gendir):
    t = man["tests"][test]
    syms = t["syms"]
    attempts, hang_ids, assert_ids, pokes = [], [], [], []
    skip_mask = 0
    # Re-launch past a case/probe that hung or tripped an RTL assertion (state
    # after either is undefined). Generated tests: progress = id + 1 and resume
    # via gen_first; traps: progress = id and skip via traps_skip.
    gen = test in GEN_TESTS
    to_id = (lambda p: p - 1) if gen else (lambda p: p)
    for n in range(MAX_ATTEMPTS):
        sfx = "" if n == 0 else f".r{n}"
        r = run_once(sim, test, t, syms, os.path.join(rundir, f"{test}{sfx}.dump"),
                     os.path.join(logdir, f"{test}{sfx}.log"), pokes, gendir)
        attempts.append(r)
        print(f"[run_suite] VLEN={a.vlen} {test}{sfx}: {r['verdict']} cycles={r['cycles']} "
              f"progress={r['progress']} rtl_errors={r['rtl_errors']} wall={r['wall_s']}s", flush=True)
        if not gen and test != "traps":
            break
        bad = None
        if r["rtl_assert_progress"]:
            bad = min(r["rtl_assert_progress"])
            watchdog_only = r["rtl_asserts"] and all(any(h in x for h in PIPELINE_HANG_SITES)
                                                     for x in r["rtl_asserts"])
            (hang_ids if watchdog_only else assert_ids).append(to_id(bad))
        elif r["verdict"] == "HANG" and r["progress"] is not None:
            bad = r["progress"]
            hang_ids.append(to_id(bad))
        if bad is None or bad == 0 or (gen and bad >= 0x10000):   # 0x10000+: vmem stress kernels
            break
        if gen:                  # restart at the case after the bad one
            pokes = [(syms["gen_first"], to_id(bad) + 1)]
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
    verdict, orc = run_oracle(cmd, out, attempts, os.path.join(logdir, f"{test}.oracle.log"))
    final = attempts[-1]
    ost = verdict.get("status")
    asserts = sorted({x for r in attempts for x in r["rtl_asserts"]})
    # The final launch must complete (no timeout/hang/harness error); outside
    # traps (whose oracle attributes assertions per probe) it must also be free
    # of RTL assertion errors. Ext-tier hangs/assertions were re-launched past
    # and are FAIL rows of their own cases.
    run_ok = final["verdict"] == "PASS" and (test == "traps" or not final["rtl_errors"])
    # every launch must have loaded the image/ELF the manifest names
    image_errors = [f"launch {i}: loaded image {r['loaded_image_sha256']} / ELF {r['elf_sha256']} != manifest "
                    f"{t['image_sha256']} / {t['elf_sha256']}" for i, r in enumerate(attempts)
                    if (r["loaded_image_sha256"], r["elf_sha256"]) != (t["image_sha256"], t["elf_sha256"])]
    run_ok = run_ok and not image_errors
    if test == "vstart":
        status, core, full = vstart_status(ost, verdict.get("outcome_counts"), image_errors, final["verdict"],
                                           asserts)
    else:
        core = verdict.get("core_status", "FAIL")
        if core == "PASS" and not run_ok:
            core = "FAIL"
        full = "PASS" if verdict.get("full_status") == "PASS" and run_ok and not asserts else "FAIL"
        status = core if core != "N/A" else full
    return dict(test=test, test_id=t["test_id"], status=status, core_status=core, full_status=full,
                oracle_status=ost, sim_verdict=final["verdict"],
                exit_code=final["exit_code"], attempts=attempts, hang_probe_ids=hang_ids,
                rtl_assert_probe_ids=assert_ids, rtl_asserts=asserts,
                verdict_file=out, elf_sha256=t["elf_sha256"], image_sha256=t["image_sha256"],
                bin_sha256=t["bin_sha256"], image_errors=image_errors, **orc, start_utc=attempts[0]["start_utc"], end_utc=final["end_utc"],
                cycles_total=sum(r["cycles"] or 0 for r in attempts),
                wall_s_total=round(sum(r["wall_s"] for r in attempts), 1),
                summary={k: verdict.get(k) for k in ("core_total", "core_fail", "ext_total", "ext_fail",
                                                     "outcome_counts", "fp_metrics") if k in verdict})


def merge_run_records(prev_tests, results, man, sim_sha):
    """Partial rerun: the records of the tests just run replace their old ones; a record kept
    from an earlier invocation is flagged `stale` when the test image (tests_manifest) or the
    simulator changed since it ran, and make_receipts.binding_errors fails such a record."""
    allt = {k: dict(v) for k, v in prev_tests.items()}
    for k, rec in allt.items():
        why = []
        if rec.get("image_sha256") != man["tests"].get(k, {}).get("image_sha256"):
            why.append("test image rebuilt after this record was run")
        if rec.get("simulator_sha256") != sim_sha:
            why.append("simulator rebuilt after this record was run")
        if why:
            rec["stale"] = why
    allt.update(results)
    return allt


RES_ROOT = os.path.join(ROOT, "results", "phase1")
# in removal order (p1agg.py): the report lists every source; each *.details.json binds its cforacle-aggregate/1
# document, which binds the receipts
AGGREGATES = ("bl_qualification_report.md", "bl_qualification_summary.details.json", "readiness_matrix.details.json",
              "bl_qualification_summary.json", "readiness_matrix.json")
# in removal order: each entry is named (path / SHA-256) only by entries before it -- qualification.details.json
# binds qualification.json and the receipts; qualification.json binds every cell receipt; manifest.json /
# core_subset.json bind the test and build receipts and run_results.json; the test and build receipts bind
# coverage/, logs/ and verdicts/ files
WIDTH_RECEIPTS = ("qualification.details.json", "qualification.json", "manifest*.json", "core_subset.json", "receipts",
                  "build_receipt.json", "coverage")
RUN_RECORDS = ("run_results.json", "verdicts", "logs")
# files under logs/ that make_receipts.py derives from the run records (receipt artifacts, incl. the
# width-wide assertion summary): stale with the receipts even when the run logs are kept (--tests rerun)
RECEIPT_LOGS = ("assertions.log", "*.assertions.log", "build_*.log.gz", "firtool_argv.log.gz",
                "firtool_donttouch_remap_report.txt", "dts.txt")


def _rm(p, removed):
    if os.path.isdir(p):
        shutil.rmtree(p)
    elif os.path.lexists(p):
        os.remove(p)
    else:
        return
    removed.append(os.path.relpath(p, ROOT))


def remove_aggregates(res=RES_ROOT):
    removed = []
    for n in AGGREGATES:
        _rm(os.path.join(res, n), removed)
    return removed


DETAILS_SUFFIX = ".details.json"
ARCHIVE_DIRS = ("out",)


def orphan_details(res=RES_ROOT):
    """Every <name>.details.json under `res` whose cforacle-aggregate/1 parent <name>.json is gone, e.g.
    after the landed cforacle.invalidate_for_rerun removed the parent (it does not know the companions).
    Immutable out/<date>/<run_id>/ archives and symlinks are not looked at. -> sorted paths."""
    found = []
    for dirpath, dirnames, filenames in os.walk(res):
        dirnames[:] = [d for d in dirnames if d not in ARCHIVE_DIRS and not os.path.islink(os.path.join(dirpath, d))]
        for fn in filenames:
            p = os.path.join(dirpath, fn)
            if (fn.endswith(DETAILS_SUFFIX) and not os.path.islink(p)
                    and not os.path.lexists(p[:-len(DETAILS_SUFFIX)] + ".json")):
                found.append(p)
    return sorted(found)


def invalidate(vlen, receipts=True, runs=False, wider=True, res=RES_ROOT, build=False):
    """Remove the outputs a rerun or receipt rewrite of width `vlen` makes stale, in the
    mutable results tree, before anything new is written: always the parent aggregates
    (summary, readiness matrix, report); with receipts, width `vlen`'s receipts and the
    receipt-derived files under logs/ (RECEIPT_LOGS: assertion summaries, build-log copies,
    DTS), and its run records with runs (kept for a partial --tests rerun); with wider, the receipts and
    run records of every wider width (their SYS-22 record names this width's receipt);
    with build (a rebuild of width `vlen`'s simulator), also width `vlen`'s
    firtool_determinism.json, which was computed on the previous build's input.
    Kill-safe order: a file goes only after every file that names it -- the aggregates,
    then the widest width first (a width's receipts and run record name the previous
    width's manifest.json, SYS-22), and within a width WIDTH_RECEIPTS in order, the
    receipt-derived logs, then the run records. Last, any *.details.json companion left
    without its parent aggregate (orphan_details: SPE-150, owner ruling on companion
    details) goes too. Build products, the other widths'
    firtool_determinism.json and immutable out/<date>/<run_id>/ archives
    (archive_run.py) are never touched. -> removed paths."""
    removed = remove_aggregates(res)
    for v in reversed(WIDTHS):
        if v < vlen or (v == vlen and not receipts) or (v > vlen and not wider):
            continue
        d = os.path.join(res, f"vlen_{v}")
        e = glob.escape(d)
        for p in [p for n in WIDTH_RECEIPTS for p in sorted(glob.glob(os.path.join(e, n)))] + \
                sorted(p for g in RECEIPT_LOGS for p in glob.glob(os.path.join(e, "logs", g))):
            _rm(p, removed)
        if runs or build or v > vlen:
            for p in [os.path.join(d, n) for n in RUN_RECORDS] + sorted(glob.glob(os.path.join(e, "diag_*.json"))):
                _rm(p, removed)
        if build and v == vlen:
            _rm(os.path.join(d, "firtool_determinism.json"), removed)
    for p in orphan_details(res):
        _rm(p, removed)
    return removed


def write_json(path, doc):
    """Replace `path` atomically: a reader (or a kill) sees the old document or the new one, never a
    truncated one."""
    tmp = path + ".partial"
    with open(tmp, "w") as f:
        json.dump(doc, f, indent=1)
    os.replace(tmp, path)


def retract_runs(res_dir, tests, rundir=None):
    """Before `tests` are rerun (a --tests rerun keeps the other run records): drop their records from
    run_results.json first (atomically; the file goes when no record is left), and only then their
    verdicts, run/oracle logs and (in rundir) result dumps, which the runner overwrites. A process killed
    at any point leaves no record naming a removed or rewritten file (SPE-150). After invalidate(), which
    has already removed every receipt naming these records. -> removed paths."""
    removed, path = [], os.path.join(res_dir, "run_results.json")
    doc = json.load(open(path)) if os.path.isfile(path) else {}
    if set(tests) & set(doc.get("tests") or {}):
        doc["tests"] = {k: v for k, v in doc["tests"].items() if k not in tests}
        if doc["tests"]:
            write_json(path, doc)
        else:
            os.remove(path)
        removed.append(os.path.relpath(path, ROOT))
    for t in tests:
        own = re.compile(rf"{re.escape(t)}(\.r\d+)?\.(log|dump)$|{re.escape(t)}\.oracle\.log$")
        _rm(os.path.join(res_dir, "verdicts", f"{t}.json"), removed)
        for d in (os.path.join(res_dir, "logs"), rundir):
            if d and os.path.isdir(d):
                for n in sorted(os.listdir(d)):
                    if own.fullmatch(n):
                        _rm(os.path.join(d, n), removed)
    return removed


def order_check(vlen, res=RES_ROOT):
    """SYS-22 precondition for running width `vlen`: width N-1's run completed (run_results.json
    finished_utc and a status for every test) and its width receipt (manifest.json) exists.
    Read-only. -> (record of N-1's receipt as found now or None, refusal reason or None)."""
    if vlen == WIDTHS[0]:
        return None, None
    prev_w = WIDTHS[WIDTHS.index(vlen) - 1]
    d = os.path.join(res, f"vlen_{prev_w}")
    pm, pp = os.path.join(d, "manifest.json"), os.path.join(d, "run_results.json")
    prev_receipt = None
    if os.path.isfile(pm):
        pmj = json.load(open(pm))
        prev_receipt = dict(path=os.path.relpath(pm, ROOT), sha256=sha256(pm), status=pmj.get("status"),
                            timestamp_utc=pmj.get("timestamp_utc"), checked_utc=utc_now())
    pr = json.load(open(pp)) if os.path.isfile(pp) else {}
    missing = [x for x in ALL_TESTS if (pr.get("tests") or {}).get(x, {}).get("status") is None]
    if not pr.get("finished_utc") or missing:
        return prev_receipt, (f"SYS-22: VLEN={prev_w} run incomplete ({pp}: finished_utc={pr.get('finished_utc')}, "
                              f"tests without a status: {missing}); run it first")
    if prev_receipt is None:
        return None, (f"SYS-22: VLEN={prev_w} has no width receipt (manifest.json); write it with "
                      f"make_receipts.py --vlen {prev_w} before running VLEN={vlen}")
    return prev_receipt, None


def publish_aggregates(tag="run_suite", res=RES_ROOT):
    """Regenerate the parent aggregates from the receipts present; unrun cells are NOT_RUN."""
    p = subprocess.run([sys.executable, os.path.join(HERE, "make_report.py"), "--allow-partial", "--res", res],
                       capture_output=True, text=True)
    last = (p.stdout.strip().splitlines() or [p.stderr.strip()[-300:]])[-1]
    print(f"[{tag}] aggregates regenerated (make_report rc={p.returncode}): {last}", flush=True)
    return p.returncode


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--vlen", type=int, required=True, choices=WIDTHS)
    ap.add_argument("--tests", default=",".join(ALL_TESTS))
    ap.add_argument("--jobs", type=int, default=int(os.environ.get("OCELOT_JOBS", "8")))
    ap.add_argument("--out", default=os.environ.get("P1_OUT"))
    ap.add_argument("--res", default=RES_ROOT, help="results tree (default results/phase1)")
    ap.add_argument("--no-order-check", action="store_true", help="skip the SYS-22 previous-width check")
    ap.add_argument("--order-check-only", action="store_true",
                    help="only the SYS-22 previous-width check (exit 0: may run, 2: refused); nothing is touched")
    ap.add_argument("--invalidate-only", action="store_true",
                    help="only invalidate this width's dependents and republish the aggregates")
    ap.add_argument("--clear-runs", action="store_true", help="with --invalidate-only: also this width's run records")
    ap.add_argument("--build", action="store_true",
                    help="with --invalidate-only: a simulator rebuild (also run records and firtool_determinism.json)")
    a = ap.parse_args(argv)
    a.jobs = max(1, min(a.jobs, 8))   # server-safety cap
    unknown = [x for x in a.tests.split(",") if x and x not in ALL_TESTS]
    if unknown or not any(a.tests.split(",")):
        ap.error(f"--tests must name at least one of {ALL_TESTS} (unknown: {unknown})")
    if a.invalidate_only:
        gone = invalidate(a.vlen, runs=a.clear_runs, build=a.build, res=a.res)
        print(f"[run_suite] VLEN={a.vlen} invalidated {len(gone)} stale outputs", flush=True)
        return publish_aggregates(res=a.res)
    prev_receipt, refused = order_check(a.vlen, a.res)
    if a.order_check_only:
        print(f"[run_suite] VLEN={a.vlen} SYS-22 order check: {refused or 'ok'}", flush=True)
        return 2 if refused else 0
    if refused and not a.no_order_check:
        print(f"[run_suite] {refused}", file=sys.stderr, flush=True)
        return 2
    w = os.path.join(a.out, f"vlen_{a.vlen}")
    sim = os.path.join(w, f"simulator-{CONFIGS[a.vlen]}")
    man = json.load(open(os.path.join(w, "tests", "tests_manifest.json")))
    a.gen = os.path.join(w, "tests", "gen")
    res_dir = os.path.join(a.res, f"vlen_{a.vlen}")
    logdir, verdir, rundir = (os.path.join(res_dir, "logs"), os.path.join(res_dir, "verdicts"),
                              os.path.join(w, "runs"))
    sim_sha = sha256(sim)
    tests = [x for x in a.tests.split(",") if x]
    gone = invalidate(a.vlen, res=a.res)
    # the selected tests' old records go before the runner deletes or rewrites their dumps, verdicts and logs
    gone += retract_runs(res_dir, tests, rundir)
    print(f"[run_suite] VLEN={a.vlen} invalidated {len(gone)} stale outputs before running", flush=True)
    publish_aggregates(res=a.res)
    for d in (logdir, verdir, rundir):
        os.makedirs(d, exist_ok=True)
    started, gs = utc_now(), git_state()
    # longest first so the pool drains evenly
    order = sorted(tests, key=lambda x: -BUDGET[x])
    results = {}
    with cf.ThreadPoolExecutor(max_workers=min(a.jobs, len(order))) as ex:
        gendir = os.path.join(w, "generated-src", f"chipyard.TestHarness.{CONFIGS[a.vlen]}")
        futs = {ex.submit(run_test, a, x, man, sim, logdir, rundir, verdir, gendir): x for x in order}
        for f in cf.as_completed(futs):
            x = futs[f]
            try:
                results[x] = f.result()
            except Exception as e:  # noqa: BLE001
                results[x] = runner_error_record(x, man, e)
            results[x]["simulator_sha256"] = sim_sha
            print(f"[run_suite] VLEN={a.vlen} {x}: {results[x]['status']} "
                  f"{json.dumps(results[x].get('summary', {}))}", flush=True)
    path = os.path.join(res_dir, "run_results.json")
    prev = json.load(open(path)) if os.path.exists(path) else {}
    if "tests" not in prev:          # pre-timestamp layout: start over
        prev = {}
    allt = merge_run_records(prev.get("tests", {}), results, man, sim_sha)
    invocations = prev.get("invocations", []) + [dict(tests=tests, started_utc=started, finished_utc=utc_now(),
                                                      argv=sys.argv, jobs=a.jobs, git=gs,
                                                      previous_width_receipt=prev_receipt)]
    doc = dict(vlen=a.vlen, config=CONFIGS[a.vlen], simulator=sim, simulator_sha256=sim_sha,
               tests_manifest=os.path.join(w, "tests", "tests_manifest.json"),
               started_utc=min(i["started_utc"] for i in invocations),
               finished_utc=max(i["finished_utc"] for i in invocations),
               invocations=invocations, tests=dict(sorted(allt.items())))
    write_json(path, doc)
    bad = [k for k in tests if results[k]["status"] not in ("PASS", "DIAGNOSTIC")]
    print(f"[run_suite] VLEN={a.vlen} done; non-passing: {bad}")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
