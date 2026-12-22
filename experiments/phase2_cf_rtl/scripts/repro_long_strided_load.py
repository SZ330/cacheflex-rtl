#!/usr/bin/env python3
"""HW-SAFE-01 item 5 (MICROARCH_HW_SPEC.md section 3): receipts of one long strided load over separate 64 B lines
(repro/vlse16_long_load.c, VLEN 2048, vlse16.v e16/m4, stride 128 B) on the Phase-1 BL and the CacheFlex simulator.

  repro_long_strided_load.py [--jobs J]      build one image per vl, run the matrix, publish the receipts
  repro_long_strided_load.py --publish-only  republish from the existing run records

The matrix (RUNS) runs each image with the RTL assertions on, as every qualification run does, and with them off
(+verilator+noassert).  On: beyond ~350 elements the load outlasts BoomCore's 8192-cycle no-commit watchdog ("Pipeline
has hung") and the run is a FAIL.  Off: the same load completes with every element right, so it is slow, not hung.  The
shared kernels stay below the watchdog (sw/kernels/cf_vec.c CF_VEC_STRIDED_MAX_VL = 256; the vl = 256 runs).

Runs: $P2_OUT/repro/long_strided_load/.  Published: results/phase2/known_limitations/long_strided_load/ - one receipt per
run and repro.json (cforacle-aggregate/1).  These cells characterize upstream behavior outside the TT-06..08 / G3
scope.  Exit 1 when an outcome differs from RUNS, 2 when a receipt is invalid."""
import argparse
import concurrent.futures
import json
import os
import shutil
import struct
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import make_receipts as MR  # noqa: E402
import p2lib  # noqa: E402
from p2lib import ROOT, sha256  # noqa: E402
from run_tests import git_state  # noqa: E402

VLEN, STRIDE = 2048, 128
# (vl, assertions) -> outcome: with the assertions on, the watchdog fails every load of more than 8192 cycles
RUNS = {(256, "on"): "PASS", (384, "on"): "FAIL", (416, "on"): "FAIL", (448, "on"): "FAIL",
        (384, "off"): "PASS", (416, "off"): "PASS", (448, "off"): "PASS"}
WATCHDOG_CYCLES = 8192                               # BoomCore: assert(!idle_cycles.value(13), "Pipeline has hung.")
TEST_ID = "HW-SAFE-01-REPRO"
SRC = os.path.join(ROOT, "experiments", "phase2_cf_rtl", "repro", "vlse16_long_load.c")
RES = os.path.join(MR.RES_ROOT, "known_limitations", "long_strided_load")
BUDGET, STALL, WALL_S = 2_000_000, 400_000, 2 * 3600
MARCH = "rv64imafdv"


def workdir():
    return os.path.join(p2lib.p2_out(), "repro", "long_strided_load")


def pattern(i):                                      # = repro/vlse16_long_load.c pattern()
    return (i * 0x9E37 + 0x1234) & 0xFFFF


def build(vl):
    """scripts/build_tests.sh CFLAGS / LDFLAGS and image conversion, Phase-1 runtime only."""
    p1 = os.environ["P1_DIR"]
    c = os.path.join(p1, "tests", "common")
    base = os.path.join(workdir(), "vlse16_vl%d" % vl)
    os.makedirs(workdir(), exist_ok=True)
    subprocess.run([os.environ["RV_GCC"], "-march=" + MARCH, "-mabi=lp64d", "-mcmodel=medany", "-O2", "-g",
                    "-ffreestanding", "-fno-builtin", "-fno-tree-vectorize", "-fno-common", "-nostdlib",
                    "-nostartfiles", "-static", "-mno-relax", "-Wall", "-Wno-unused-function",
                    "-DVLEN_BITS=%d" % VLEN, "-DP1_OUT_BYTES=65536u", "-DP1_TEST_ID=%d" % vl, "-DREPRO_VL=%d" % vl,
                    "-I" + c, "-ffile-prefix-map=%s=." % ROOT, "-Wl,--no-warn-rwx-segments", "-T",
                    os.path.join(c, "link.ld"), "-o", base + ".elf", os.path.join(c, "crt.S"),
                    os.path.join(c, "p1_rt.c"), SRC], check=True)
    subprocess.run([os.environ["RV_OBJCOPY"], "-O", "binary", base + ".elf", base + ".bin"], check=True)
    subprocess.run([sys.executable, os.path.join(p1, "scripts", "elf2hex.py"), base + ".bin", base + ".hex"],
                   check=True)
    nm = subprocess.run([os.environ["RV_NM"], base + ".elf"], check=True, capture_output=True, text=True).stdout
    syms = {p[2]: int(p[0], 16) for p in (x.split() for x in nm.splitlines()) if len(p) == 3}
    return dict(name=os.path.basename(base), elf=base + ".elf", hex=base + ".hex", syms=syms)


def judge(rec, vl):
    """Host check of the gathered elements (the image's own self-check is not trusted alone)."""
    out = dict(oracle="host recomputation of src[i * stride] for every element (pattern())", vl=vl,
               stride_bytes=STRIDE, simulator_verdict=rec["verdict"])
    if rec["verdict"] != "PASS" or not rec.get("dump"):
        return dict(out, completed=False, verdict="FAIL", failing_elements=vl, load_cycles=None, vlenb=None)
    hdr, recs = p2lib.parse_outbuf(rec["dump"])
    _, meta, data = recs[0]
    got = struct.unpack("<%dH" % vl, data)
    bad = sum(g != pattern(i) for i, g in enumerate(got))
    ok = not bad and len(recs) == 1 and meta[0] == vl and meta[1] == STRIDE and hdr["vlenb"] == VLEN // 8
    return dict(out, completed=True, verdict="PASS" if ok else "FAIL", failing_elements=bad, load_cycles=meta[2],
                vlenb=hdr["vlenb"])


def run_one(variant, img, vl, asserts, git):
    rundir = os.path.join(workdir(), "runs", "%s_assert_%s" % (variant, asserts))
    rec = p2lib.run_sim(p2lib.simulator(VLEN, variant), img, img["syms"], rundir, BUDGET, STALL,
                        ["+verilator+noassert"] if asserts == "off" else [], WALL_S)
    rec.update(variant=variant, vlen=VLEN, vl=vl, asserts=asserts, git=git)
    p2lib.write_json(os.path.join(rundir, img["name"] + ".run.json"), rec)
    return rec


def receipt(W, variant, vl, asserts, errors):
    """One RESULT_SCHEMA receipt; the CacheFlex simulator runs with no SPM way in use (variant CF-OFF)."""
    rv = "CF-OFF" if variant == "CF" else "BL"
    name = "vlse16_vl%d" % vl
    rec = MR.load(os.path.join(workdir(), "runs", "%s_assert_%s" % (variant, asserts), name + ".run.json"))
    for k, f in (("log_sha256", "log"), ("elf_sha256", None), ("dump_sha256", "dump")):
        path = rec.get(f) if f else os.path.join(workdir(), name + ".elf")
        if path and sha256(path) != rec.get(k):
            errors.append("%s %s: %s changed since the run" % (rv, name, os.path.basename(path)))
    if rec["simulator_sha256"] != (W.sim_sha if variant == "CF" else W.bl_sim_sha):
        errors.append("%s %s: the run used another simulator" % (rv, name))
    j = judge(rec, vl)
    stem = "%s_%s_assert_%s" % (rv.lower().replace("-", "_"), name, asserts)
    log = MR.copy(rec["log"], os.path.join(RES, stem + ".log"))
    txt = open(log, errors="replace").read()
    fired = bool(rec["rtl_asserts"])
    alog, cov, ver = (os.path.join(RES, stem + e) for e in (".assertions.log", ".coverage.txt", ".verdict.json"))
    with open(alog, "w") as f:
        f.write("# RTL assertion summary: %s simulator, %s, assertions %s\n%s\ntotal assertion failures: %s\n" % (
            variant, name, "ON" if asserts == "on" else "OFF (+verilator+noassert): none can be reported",
            "\n".join(rec["rtl_asserts"]), rec["rtl_errors"] or 0))
    with open(cov, "w") as f:
        f.write("# one directed case: vlse16.v e16 m4 vl=%d stride=%d B (each element on its own 64 B line)\n%s %s "
                "load_cycles=%s\n" % (vl, STRIDE, j["verdict"], name, j["load_cycles"]))
    MR.write_json(ver, dict(j, assertions=asserts, watchdog_fired=fired))
    arts = [W.art(RES, alog, "assertion_log", "RTL assertion summary of the run"),
            W.art(RES, cov, "coverage_log", "the directed case and its outcome"),
            W.art(RES, log, "sim_log", "simulator stdout/stderr"),
            W.art(RES, ver, "oracle_verdict", "host check of the gathered elements")]
    if rec.get("dump"):
        arts.append(W.art(RES, MR.copy(rec["dump"], os.path.join(RES, stem + ".out.bin")), "result_dump",
                          "gathered elements"))
    base = MR.common(W, variant, "DIAGNOSTIC_BRINGUP", rec["git"])
    base["vector"].update(SEW=[16], LMUL=["m4"], vl=vl)
    status = j["verdict"]
    sc = p2lib.schema_counters(rec.get("counters"))
    doc = dict(
        base, run_id="p2-repro-%s-%s-assert-%s-%s" % (rv.lower(), name, asserts, MR.compact(rec["start_utc"])), variant=rv,
        test_id=TEST_ID, cell_id="%s/%s/vlse16-e16m4-stride%d/vl%d/assert-%s" % (
            base["build_profile"], rv, STRIDE, vl, asserts),
        timestamp_utc=rec["end_utc"], environment="rtl_sim", runtime_mode="bare_metal", status=status,
        gates=[], limitation="MICROARCH_HW_SPEC.md section 3 HW-SAFE-01 item 5; commit cd09d59 reported the watchdog as a hang",
        rtl_assertions_enabled=asserts == "on",
        workload=dict(shape=dict(op="data_movement", dims={"elements": vl}), layout="one strided load, %d B stride, "
                      "every element on its own 64 B line" % STRIDE, precision="uint16 (bit-exact)", seed=None,
                      input_sha256=rec["image_sha256"], output_sha256=rec.get("dump_sha256"),
                      binary_sha256=rec["elf_sha256"], simulator_sha256=rec["simulator_sha256"],
                      sources=[os.path.relpath(SRC, ROOT)]),
        execution=dict(argv=rec["argv"], cwd=rec["cwd"], timeout_s=rec["timeout_s"], exit_code=rec["exit_code"],
                       start_utc=rec["start_utc"], end_utc=rec["end_utc"], timeout_cycles=rec["timeout_cycles"],
                       stall_cycles=rec["stall_cycles"], sim_verdict=rec["verdict"], git=rec["git"]),
        correctness=dict(oracle=j["oracle"], tolerances=MR.numerics.exact_policy(), atol=0.0, rtol=0.0, norm_error=0.0,
                         nan_inf_count=0, failing_elements=j["failing_elements"], verdict=j["verdict"],
                         checksums=dict(dump_sha256=rec.get("dump_sha256"), log_sha256=rec["log_sha256"]),
                         vlenb_check=dict(expected=VLEN // 8, observed=j["vlenb"]), watchdog_fired=fired,
                         rtl_assertions=rec["rtl_asserts"]),
        measurements=dict(cycles=rec["cycles"], duration_s=rec["wall_s"], clock_hz=None, gflops=None,
                          bandwidth_gbps=None, counters={k: sc[k] for k in MR.COUNTER_KEYS}, repetition_index=0,
                          load_cycles=j["load_cycles"], roi="whole program; load_cycles = the strided load + fence"),
        artifacts=arts,
        blockers=[] if status == "PASS" else [dict(
            reason="BoomCore's %d-cycle no-commit watchdog assertion (%s) fired while the load was in flight (simulator "
                   "verdict %s); with the assertions off the same load completes" % (
                       WATCHDOG_CYCLES, ", ".join(rec["rtl_asserts"]) or "none recorded", rec["verdict"]),
            prerequisite="a strided load of fewer than %d cycles, or a watchdog that knows about long vector memory ops" %
                         WATCHDOG_CYCLES,
            evidence=os.path.basename(log),
            next_action="shared kernels strip-mine strided / indexed accesses to <= 256 lines per instruction "
                        "(sw/kernels/cf_vec.c CF_VEC_STRIDED_MAX_VL)")])
    MR.write(os.path.join(RES, stem + ".json"), doc, errors)
    print("[repro] %-6s vl=%d assertions %-3s: %s (sim %s, load_cycles=%s)" % (rv, vl, asserts, status, rec["verdict"],
                                                                             j["load_cycles"]), flush=True)
    ident = dict(test_id=TEST_ID, cell_id=doc["cell_id"], environment="rtl_sim", vlen_bits=VLEN, variant=rv)
    return status, os.path.join(RES, stem + ".json"), ident


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--jobs", type=int, default=8)
    ap.add_argument("--publish-only", action="store_true")
    a = ap.parse_args(argv)
    if not a.publish_only:
        git = git_state()
        if git["inputs_dirty"]:
            sys.exit("[repro] commit the Phase-2 inputs first (the run records name their source revision)")
        imgs = {vl: build(vl) for vl in sorted({k[0] for k in RUNS})}
        with concurrent.futures.ThreadPoolExecutor(max_workers=min(a.jobs, 8)) as ex:
            for f in [ex.submit(run_one, v, imgs[vl], vl, x, git) for v in ("BL", "CF") for vl, x in RUNS]:
                f.result()
    if os.path.isdir(RES):
        shutil.rmtree(RES)
    os.makedirs(RES)
    W, errors = MR.Width(VLEN), []
    rows = [((vl, x),) + receipt(W, v, vl, x, errors) for v in ("BL", "CF") for vl, x in RUNS]
    if not errors:
        agg = os.path.join(RES, "repro.json")
        scope = [r[3] for r in rows]
        MR.write_json(agg, MR.CR.build_aggregate(
            [r[2] for r in rows], scope, RES, kind="multi_test_report",
            description="HW-SAFE-01 item 5 at VLEN 2048: one vlse16.v (e16, m4, stride 128 B) on the unmodified BL and the "
                        "CacheFlex simulator, RTL assertions on and off. FAIL = BoomCore's 8192-cycle no-commit watchdog "
                        "fired; with the assertions off the same loads complete correctly. Outside the TT-06..08 / G3 "
                        "scope."))
        errors += MR.CR.validate_aggregate_file(agg, required_scope=scope)
    for e in errors:
        print("[repro] ERROR " + e, file=sys.stderr)
    if errors:
        return 2
    odd = [(k, r[0]) for k, *r in rows if r[0] != RUNS[k]]
    print("[repro] published %s; %s" % (os.path.relpath(RES, ROOT), "outcomes as expected" if not odd else
                                        "OUTCOMES DIFFER from RUNS: %s" % odd))
    return 1 if odd else 0


if __name__ == "__main__":
    sys.exit(main())
