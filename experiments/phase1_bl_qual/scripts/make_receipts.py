#!/usr/bin/env python3
"""Emit VERIFICATION_SPEC §6 (RESULT_SCHEMA) receipts for one qualified VLEN.

  make_receipts.py --vlen N

Inputs: $P1_OUT/vlen_N (build products, timing, test manifest, dumps) and
results/phase1/vlen_N/{run_results.json,verdicts/,logs/}. Outputs under
results/phase1/vlen_N/: build_receipt.json, receipts/<test>.json,
qualification.json, logs/build_*.log.gz.
"""
import argparse
import datetime
import glob
import gzip
import hashlib
import json
import os
import platform
import shutil
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
P1_DIR = os.path.dirname(HERE)
ROOT = os.path.dirname(os.path.dirname(P1_DIR))
sys.path.insert(0, HERE)
from run_suite import CONFIGS, ALL_TESTS  # noqa: E402

SCHEMA_VERSION = "RESULT_SCHEMA/VERIFICATION_SPEC-6 (phase1-bl-qual 1)"
GATING = ["scalar", "vcfg", "traps", "arith_int", "arith_fp", "strip", "vmem", "vload_lmul8", "vlse_directed"]
DIAGNOSTIC = ["vstart"]
TEST_DESC = {
    "scalar": "TT-02 scalar smoke: RV64IM ALU, RV64D FPU, loads/stores/AMO, CSRs, scalar traps, Zfhmin probe",
    "vcfg": "SIM-T02 vlenb == VLEN/8, vsetvl/vsetivli rules, vill",
    "traps": "SIM-T03/TT-08 precise vector illegal-instruction and memory-fault traps",
    "arith_int": "SIM-T01/TT-05 full-register RVV integer arithmetic, masks, tails, LMUL",
    "arith_fp": "TT-03/TT-05 RVV FP16/FP32/FP64 arithmetic + FMA vs exact oracle",
    "strip": "SIM-T03 stripmining over odd lengths, vl == 0",
    "vmem": "V-014 style vector memory: unit/strided/indexed/segment/whole-reg, backpressure stress",
    "vstart": "HW-SAFE-01.3 diagnostic: vstart != 0 restart probes (Phase-2 evidence)",
    "vload_lmul8": "directed unit-stride vle8/16/32/64 into full m8/m4 groups at source line offsets 0/2/8/64, "
                   "vl = VLMAX and VLMAX-1, readback via vs8r/vs4r and per-register vse8 (scripts/diag_lmul8.py)",
    "vlse_directed": "directed strided loads vlse8..64: strides +-1/2/4/64, -32/-63/-65/-128, VLMAX and vl sweep, "
                     "each target after a stride-64 prime to attribute stale data (scripts/diag_vlse.py)",
}


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


def tree_sha(files, base):
    h = hashlib.sha256()
    for f in sorted(files):
        h.update(os.path.relpath(f, base).encode() + b"\0" + sha256(f).encode() + b"\n")
    return h.hexdigest()


def git(*args, cwd=ROOT):
    try:
        return subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True).stdout.strip()
    except Exception:  # noqa: BLE001
        return None


def first_line(cmd):
    try:
        out = subprocess.run(cmd, capture_output=True, text=True)
        return (out.stdout or out.stderr).splitlines()[0].strip()
    except Exception as e:  # noqa: BLE001
        return f"unavailable: {e}"


def now():
    return datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds")


def iso(epoch):
    return datetime.datetime.fromtimestamp(epoch, datetime.timezone.utc).isoformat(timespec="seconds") \
        if epoch else None


def artifact(path, kind, desc):
    return dict(path=os.path.relpath(path, ROOT) if path.startswith(ROOT) else path,
                sha256=sha256(path) if os.path.exists(path) else None, kind=kind, description=desc)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--vlen", type=int, required=True)
    ap.add_argument("--out", default=os.environ.get("P1_OUT"))
    a = ap.parse_args()
    vlen, cfg = a.vlen, CONFIGS[a.vlen]
    w = os.path.join(a.out, f"vlen_{vlen}")
    res = os.path.join(ROOT, "results", "phase1", f"vlen_{vlen}")
    os.makedirs(os.path.join(res, "receipts"), exist_ok=True)
    os.makedirs(os.path.join(res, "logs"), exist_ok=True)
    long = f"chipyard.TestHarness.{cfg}"
    gen = os.path.join(w, "generated-src", long)
    sim = os.path.join(w, f"simulator-{cfg}")
    timing = json.load(open(os.path.join(w, "build_timing.json")))
    man = json.load(open(os.path.join(w, "tests", "tests_manifest.json")))
    runs = json.load(open(os.path.join(res, "run_results.json")))
    cy = os.path.join(ROOT, "3rdparty", "chipyard")

    # ---- build provenance -------------------------------------------------
    vfiles = [f for f in glob.glob(os.path.join(gen, "gen-collateral", "*"))
              if f.endswith((".v", ".sv", ".vh", ".svh"))]
    build = dict(
        config=cfg, vlen_bits=vlen,
        stages={k: v for k, v in timing.items() if k != "history"},
        stage_history=timing.get("history", []),
        chirrtl_fir_sha256=sha256(os.path.join(gen, f"{long}.fir")),
        sfc_lowfirrtl_sha256=sha256(os.path.join(gen, f"{long}.sfc.fir"))
        if os.path.exists(os.path.join(gen, f"{long}.sfc.fir")) else None,
        generated_verilog_tree_sha256=tree_sha(vfiles, os.path.join(gen, "gen-collateral")),
        generated_verilog_files=len(vfiles),
        dts_sha256=sha256(os.path.join(gen, f"{long}.dts")),
        simulator_path=sim, simulator_sha256=sha256(sim),
        firtool_shim_log=open(os.path.join(w, "logs", "firtool_argv.log")).read().splitlines()
        if os.path.exists(os.path.join(w, "logs", "firtool_argv.log")) else [],
    )
    for log in glob.glob(os.path.join(w, "logs", "build_*.log")) + \
            glob.glob(os.path.join(w, "logs", "firtool_argv.log")):
        gz = os.path.join(res, "logs", os.path.basename(log) + ".gz")
        with open(log, "rb") as fi, open(gz, "wb") as raw, \
                gzip.GzipFile(filename="", fileobj=raw, mode="wb", mtime=0) as fo:   # reproducible bytes
            shutil.copyfileobj(fi, fo)
    rep = glob.glob(os.path.join(gen, "*.fir2.report.txt"))
    if rep:
        shutil.copy(rep[0], os.path.join(res, "logs", "firtool_dontouch_remap_report.txt"))
    with open(os.path.join(res, "logs", "dts.txt"), "w") as f:
        f.write(open(os.path.join(gen, f"{long}.dts")).read())

    src = dict(parent=git("rev-parse", "HEAD"), parent_dirty=bool(git("status", "--porcelain", "--", "experiments")),
               chipyard=git("rev-parse", "HEAD", cwd=cy),
               chipyard_tracked_diff=bool(git("diff", "--stat", cwd=cy)),
               ocelot_nested_generators_boom=git("rev-parse", "HEAD", cwd=os.path.join(cy, "generators", "boom")),
               ocelot_direct_gitlink=(git("ls-tree", "HEAD", "3rdparty/riscv-ocelot") or "").split()[2:3],
               patch_hash=None, patch_note="no Chipyard/Ocelot source modified; build-flow adaptations live in "
                                           "experiments/phase1_bl_qual/scripts (firtool shim, Verilator flags)")
    specs = {os.path.basename(p): sha256(p) for p in sorted(glob.glob(os.path.join(ROOT, "specs_cacheflex", "*.md")))}
    tools = dict(
        riscv_gcc=man.get("gcc"), march=man.get("march"), mabi=man.get("mabi"),
        verilator=first_line(["verilator", "--version"]),
        host_cxx=first_line([os.environ.get("CXX", "g++"), "--version"]),
        firtool=first_line(["/workspace/local_tools/firtool-1.99.1/bin/firtool", "--version"]),
        java=first_line(["java", "-version"]), vivado_xrt=None,
        host_os=f"{platform.system()} {platform.release()} {platform.machine()}",
    )
    build_status = "PASS" if all(timing.get(s, {}).get("rc") == 0 for s in ("elab", "verilog", "verilate", "compile")) \
        and os.path.exists(sim) else "FAIL"
    classification = "DIAGNOSTIC_BRINGUP" if vlen in (128, 256) else "FUNCTIONAL_SUBSET"
    base = dict(schema_version=SCHEMA_VERSION, timestamp_utc=now(), classification=classification,
                architecture="riscv64 BOOM (SmallBoom) + Ocelot RVV VPU (OVI)", backend_id=f"chipyard:{cfg}",
                build_profile=f"BL-VLEN{vlen}-rtl_sim-verilator", variant="BL",
                source_revisions=src, spec_revisions=specs, tools=tools,
                config=dict(chipyard_config=cfg, l2="InclusiveCache (Chipyard default, BL)", spm_ways=None,
                            clock="sim cycle (mbus 100 MHz nominal in DTS)", hbm_map=None, tiling=None,
                            dram="0x80000000 + 256 MiB (DTS memory@80000000)"))
    vec = dict(VLEN_bits=vlen, vlenb=vlen // 8, SEW=[8, 16, 32, 64], LMUL=["mf8", "mf4", "mf2", "m1", "m2", "m4", "m8"],
               vl="per case (see verdicts)", fp16="vector FP16 arithmetic exercised; Zvfh/Zfh/Zfhmin not advertised",
               isa_string_dts="rv64imafdcvZicsr_Zifencei_Zihpm", lanes=vlen // 64,
               ovi_data_width_bits=max(512, vlen))
    bre = dict(base, run_id=f"p1-bl-build-{vlen}-{build['simulator_sha256'][:12]}", test_id="TT-01/TT-04 build",
               cell_id=f"P1-BL-{vlen}-build", environment="build_only", runtime_mode="none", status=build_status,
               vector=vec, workload=None, execution=dict(argv=["experiments/phase1_bl_qual/scripts/build_sim.sh",
                                                               str(vlen)], cwd=ROOT),
               correctness=None, measurements=dict(stage_seconds=_stage_seconds(build)),
               build=build,
               artifacts=[artifact(sim, "simulator", "Verilator 5.026 simulator binary (fesvr-free P1 harness)"),
                          artifact(os.path.join(gen, f"{long}.dts"), "dts", "generated device tree")],
               blockers=[])
    json.dump(bre, open(os.path.join(res, "build_receipt.json"), "w"), indent=1)

    # ---- per-test receipts -------------------------------------------------
    tests = {}
    for t in ALL_TESTS:
        r = runs.get(t)
        if r is None:
            tests[t] = dict(status="NOT_RUN")
            continue
        ver = json.load(open(r["verdict_file"])) if os.path.exists(r.get("verdict_file", "")) else {}
        att = r.get("attempts", [])
        logs = [x["log"] for x in att]
        arts = [artifact(man["tests"][t]["elf"], "elf", "bare-metal test image"),
                artifact(man["tests"][t]["hex"], "loadmem", "+loadmem image")]
        arts += [artifact(x["dump"], "dump", "coherent result-buffer dump") for x in att if x.get("dump")]
        arts += [artifact(lg, "log", "simulation log (incl. RTL assertion output)") for lg in logs]
        arts.append(artifact(r["verdict_file"], "oracle_verdict", "oracle verdict JSON"))
        st = r["status"]
        status = "PASS" if st in ("PASS",) or (st == "DIAGNOSTIC" and not _vstart_bad(ver)) else "FAIL"
        blockers = []
        if r.get("simulator_sha256") != build["simulator_sha256"]:
            status = "FAIL"
            blockers.append(dict(reason="run used a different simulator binary than the build receipt",
                                 prerequisite="executable hash", evidence=r.get("simulator_sha256"),
                                 next_action="rerun the suite on the current simulator"))
        vlenb_obs = _vlenb_of(ver, att)
        ok_pass = all(x.get("sha256") for x in arts) and vlenb_obs == vlen // 8
        if status == "PASS" and not ok_pass:
            status = "FAIL"
            blockers.append(dict(reason="conditional PASS rule: missing artifact hash or vlenb mismatch",
                                 prerequisite="RESULT_SCHEMA rtl_sim", evidence=r["verdict_file"], next_action="rerun"))
        rec = dict(base, run_id=f"p1-bl-{vlen}-{t}-{man['tests'][t]['sha256'][:12]}",
                   test_id=t, cell_id=f"P1-BL-{vlen}-{t}", environment="rtl_sim", runtime_mode="bare_metal",
                   status=status, gating=t in GATING, vector=vec,
                   workload=dict(description=TEST_DESC[t], seed=man.get("seed"),
                                 cases=man.get("gen_summary", {}).get("cases", {}).get(t),
                                 binary_sha256=man["tests"][t]["sha256"],
                                 input_sha256=sha256(man["tests"][t]["hex"]),
                                 output_sha256=[x.get("dump_sha256") for x in att]),
                   execution=dict(argv=[open(lg).readline().lstrip("# ").strip() for lg in logs], cwd=ROOT,
                                  timeout_cycles=None, exit_code=r.get("exit_code"), sim_verdict=r.get("sim_verdict"),
                                  attempts=len(att), hang_probe_ids=r.get("hang_probe_ids", []),
                                  rtl_assert_probe_ids=r.get("rtl_assert_probe_ids", [])),
                   correctness=dict(oracle=ver.get("oracle", "oracle_hand: RISC-V/RVV 1.0 architectural rules"),
                                    tolerances=ver.get("tolerance", "exact"), atol=0.0, rtol=0.0,
                                    fp_metrics=ver.get("fp_metrics"), verdict=ver.get("status"),
                                    gate_total=ver.get("gate_total"), gate_fail=ver.get("gate_fail"),
                                    ext_total=ver.get("ext_total"), ext_fail=ver.get("ext_fail"),
                                    outcome_counts=ver.get("outcome_counts"),
                                    rtl_assertions=r.get("rtl_asserts", []),
                                    vlenb_check=dict(expected=vlen // 8, observed=vlenb_obs)),
                   measurements=dict(cycles=r.get("cycles_total"), duration_s=r.get("wall_s_total"),
                                     sim_khz=[x.get("khz") for x in att], clock_hz=None, gflops=None, bw=None,
                                     counters=dict(spm_lsq=dict(applicable=False,
                                                                reason="BL variant has no SPM/LSQ hardware")),
                                     repetition_index=0, roi="whole program"),
                   artifacts=arts, blockers=blockers)
        json.dump(rec, open(os.path.join(res, "receipts", f"{t}.json"), "w"), indent=1)
        tests[t] = dict(status=status, gating=t in GATING, sim_verdict=r.get("sim_verdict"),
                        gate=f"{(ver.get('gate_total') or 0) - (ver.get('gate_fail') or 0)}/{ver.get('gate_total')}",
                        ext=f"{(ver.get('ext_total') or 0) - (ver.get('ext_fail') or 0)}/{ver.get('ext_total')}",
                        cycles=r.get("cycles_total"), wall_s=r.get("wall_s_total"),
                        rtl_asserts=r.get("rtl_asserts", []), outcome_counts=ver.get("outcome_counts"),
                        gate_failures=[dict(id=c["id"], desc=c.get("desc"), errors=c.get("errors", [])[:3])
                                       for c in ver.get("cases", []) or []
                                       if c.get("tier") == "gate" and c.get("status") != "PASS"])
    for t in DIRECTED:
        tests[t] = _directed(t, res, w, base, vec, build, vlen)
    gating_ok = all(tests.get(t, {}).get("status") == "PASS" for t in GATING)
    q = dict(vlen_bits=vlen, vlenb=vlen // 8, config=cfg, classification=classification,
             build_status=build_status, qualification="PASS" if build_status == "PASS" and gating_ok else "FAIL",
             gating_tests=GATING, diagnostic_tests=DIAGNOSTIC, tests=tests,
             build=dict(stage_seconds=_stage_seconds(build),
                        simulator=sim, simulator_sha256=build["simulator_sha256"],
                        generated_verilog_tree_sha256=build["generated_verilog_tree_sha256"],
                        chirrtl_fir_sha256=build["chirrtl_fir_sha256"]),
             source_revisions=src, generated_utc=now())
    json.dump(q, open(os.path.join(res, "qualification.json"), "w"), indent=1)
    print(json.dumps(dict(vlen=vlen, qualification=q["qualification"],
                          tests={k: v["status"] for k, v in tests.items()})))


# Directed checks: test id -> (diag program, blocker reason, per-record description, per-record errors)
DIRECTED = {
    "vload_lmul8": dict(
        diag="diag_lmul8",
        reason="unit-stride load into an LMUL=8 group with vl > 256 and a base that is not 8-byte aligned "
               "leaves the first (8 - base%8) bytes of the upper destination registers (first element index "
               ">= 320) unwritten (previous contents kept; identical with vs8r and per-register vse8 readback)",
        desc=lambda r: f"vle{r['eew']} m{r['lmul']} {r['group']} off={r['src_line_off']} vl={r['vl']} "
                       f"rb={r['readback']}",
        errors=lambda r: [f"{k}: {v['bytes']} B wrong from byte {v['first']} (got {v['got']} exp {v['exp']})"
                          for k, v in r["bad_regs"].items()][:3]),
    "vlse_directed": dict(
        diag="diag_vlse",
        reason="strided loads with a negative stride return wrong data: at stride -64 every element reads "
               "zero; at small negative strides the elements more than ~256 B below the base receive the "
               "previous load's data (stale load buffer); positive strides are clean",
        desc=lambda r: f"vlse{r['eew']} stride={r['stride']} off={r['base_line_off']} vl={r['vl']}",
        errors=lambda r: [f"{r['bad_elems']} element(s) wrong [{r['first_bad']}..{r['last_bad']}]: "
                          f"{r.get('bad_zero')} read zero, "
                          f"{sum(r['stale_from_record'].values())} = preceding prime load's data, "
                          f"{r.get('bad_other')} other"]),
}


def _directed(t, res, w, base, vec, build, vlen):
    """Receipt for a directed gating check run by scripts/<diag>.py."""
    spec = DIRECTED[t]
    name = spec["diag"]
    dp = os.path.join(res, f"{name}.json")
    if not os.path.exists(dp):
        return dict(status="NOT_RUN", gating=True)
    dg = json.load(open(dp))
    recs = dg["records"]
    bad = [r for r in recs if r["status"] != "OK"]
    dump = os.path.join(w, "diag", f"{name}.dump")
    vlenb_obs = None
    if os.path.exists(dump):
        with open(dump, "rb") as f:
            vlenb_obs = int.from_bytes(f.read(32)[24:32], "little")
    status = "PASS" if recs and not bad and "verdict=PASS" in dg["sim_result"] else "FAIL"
    blockers = []
    if dg["simulator_sha256"] != build["simulator_sha256"]:
        status = "FAIL"
        blockers.append(dict(reason="run used a different simulator binary than the build receipt",
                             prerequisite="executable hash", evidence=dg["simulator_sha256"], next_action="rerun"))
    if vlenb_obs != vlen // 8:
        status = "FAIL"
    if bad:
        blockers.append(dict(reason=spec["reason"] + "; see corrupt_detail",
                             prerequisite="RVV vector load correctness", evidence=os.path.relpath(dp, ROOT),
                             next_action=f"Phase-2: root-cause in the Ocelot OVI/VGen load path; regression = "
                                         f"scripts/{name}.py"))
    hexf = os.path.join(w, "diag", f"{name}.hex")
    arts = [artifact(hexf, "loadmem", "+loadmem image (as run)"),
            artifact(os.path.join(w, "diag", f"{name}.elf"), "elf", "diagnostic ELF (debug info not reproducible)"),
            artifact(os.path.join(ROOT, dg["log"]), "log", "simulation log"),
            artifact(dump, "dump", "coherent result-buffer dump"),
            artifact(dp, "oracle_verdict", "byte-exact check per record")]
    cyc = next((int(x.split("=")[1]) for x in dg["sim_result"].split() if x.startswith("cycles=")), None)
    rec = dict(base, run_id=f"p1-bl-{vlen}-{t}-{sha256(hexf)[:12]}", test_id=t, cell_id=f"P1-BL-{vlen}-{t}",
               environment="rtl_sim", runtime_mode="bare_metal", status=status, gating=True, vector=vec,
               workload=dict(description=TEST_DESC[t], cases=len(recs), binary_sha256=sha256(hexf),
                             binary_note="loaded +loadmem image; the ELF embeds GCC temp-object names in its "
                                         "debug info, so a rebuild changes only those bytes",
                             elf_sha256_at_run=dg["elf_sha256"]),
               execution=dict(argv=[open(os.path.join(ROOT, dg["log"])).readline().lstrip("# ").strip()], cwd=ROOT,
                              sim_verdict=dg["sim_result"], attempts=1),
               correctness=dict(oracle="byte-exact: source pattern for elements < vl, prior contents (tu) above",
                                tolerances="exact", atol=0.0, rtol=0.0, verdict=status,
                                corrupt_records=[r["id"] for r in bad], corrupt_detail=bad[:12],
                                rtl_assertions=[], vlenb_check=dict(expected=vlen // 8, observed=vlenb_obs)),
               measurements=dict(cycles=cyc, clock_hz=None, gflops=None, bw=None,
                                 counters=dict(spm_lsq=dict(applicable=False,
                                                            reason="BL variant has no SPM/LSQ hardware")),
                                 repetition_index=0, roi="whole program"),
               artifacts=arts, blockers=blockers)
    json.dump(rec, open(os.path.join(res, "receipts", f"{t}.json"), "w"), indent=1)
    return dict(status=status, gating=True,
                sim_verdict=next((x.split("=")[1] for x in dg["sim_result"].split() if x.startswith("verdict=")), None),
                gate=f"{len(recs) - len(bad)}/{len(recs)}", ext="0/0", cycles=cyc, rtl_asserts=[],
                gate_failures=[dict(id=r["id"], desc=spec["desc"](r), errors=spec["errors"](r)) for r in bad])


def _stage_seconds(build):
    # a stage re-run that make found up to date keeps the original run's time
    return {k: v.get("first_successful_seconds", v.get("seconds")) for k, v in build["stages"].items()}


def _vlenb_of(ver, attempts):
    """vlenb as read by the program (csrr vlenb): vcfg's dedicated check, else
    the result-dump header word written by p1_out_init()."""
    for c in ver.get("cases", []) or []:
        if c.get("id") == "vlenb":
            return (c.get("observed") or {}).get("vlenb")
    for x in attempts:
        if x.get("dump") and os.path.exists(x["dump"]):
            with open(x["dump"], "rb") as f:
                hdr = f.read(32)
            if len(hdr) == 32:
                return int.from_bytes(hdr[24:32], "little")
    return None


def _vstart_bad(ver):
    oc = ver.get("outcome_counts") or {}
    return any(k != "OK" and v for k, v in oc.items())


if __name__ == "__main__":
    main()
