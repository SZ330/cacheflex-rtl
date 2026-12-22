#!/usr/bin/env python3
"""RESULT_SCHEMA receipts (VERIFICATION_SPEC.md section 6) and cforacle-aggregate/1 aggregates of the Phase-2
CacheFlex RTL qualification of one VLEN.

  make_receipts.py --vlen N               publish width N (receipts, width receipt, aggregate), the summary
  make_receipts.py --invalidate N         before an in-place (re)run of width N: remove every mutable receipt and
                                          aggregate it makes stale (width N and wider, the summary)
  make_receipts.py --summary-only         republish the cross-width summary from the receipts present
  make_receipts.py --vlen N --archive     also copy the published width into out/<date>/<run_id>/<profile>/
  make_receipts.py --status               print the published gate status (read-only; exit 1 if not published)

Inputs: $P2_OUT/vlen_N (CF build products, build timing and provenance, test manifest, run records, logs, dumps,
counters, oracle verdicts) and, for the BL halves of the workload pairs, the Phase-1 BL simulator and its build
receipt (results/phase1/vlen_N/build_receipt.json).  Outputs under results/phase2/:

  vlen_N/build_receipt.json         build_only receipt of the CF simulator (BUILD-03)
  vlen_N/receipts/<test>.json       one rtl_sim receipt per catalog image (p2catalog.py): directed CF suites on the
                                    CF simulator; GEMM W1-W7 / attention CF images on the CF simulator and their BL
                                    images on the Phase-1 BL simulator
  vlen_N/manifest.json              width receipt (TT-07; G3 is judged in the summary): PASS iff every image is;
                                    its cell receipts are child-receipt artifacts (SHA-bound)
  vlen_N/receipts/ordering.json     TT-08: O-01..O-12; receipts/v_016.json, receipts/isa_10.json: V-016 / ISA-10
  vlen_N/qualification.json         cforacle-aggregate/1 over the width's cells (build, width, every image, the gate
                                    cells above) and the canonical workload runs (NOT_RUN: not executed at rtl_sim)
  vlen_N/qualification.details.json binds qualification.json (path + SHA-256); per-cell detail, run order, inputs
  vlen_N/{logs,verdicts,counters,dumps,coverage}/  raw evidence the receipts reference (SHA-256 checked)
  cf_qualification_summary.json (+ .details.json)   aggregate over every width's rows (NOT_RUN where absent); G3 is
                                    PASS only when no row is anything else

A receipt is PASS only when the simulator verdict, the oracle verdict (cfcheck.py: architectural-model replay or
p2numeric.py: FP64 oracle under the SW-009 policy) and every binding check pass: the run used the current simulator
and image (SHA-256), its dump / counters / verdict files are unchanged, vlenb == VLEN/8, no RTL assertion fired, the
CacheFlex counter rule holds and, for workload pairs, the BL simulator's outputs equal the CF simulator's bitwise.
A gate that needs RTL evidence beyond its oracle-checked cases (GATE_EVIDENCE) is BLOCKED, whatever its cases say,
while the simulated RTL has no register that could show it; an image receipt lists such gates under gate_status, not
under gates.  The workload images run sampled / scaled ROIs: scoped rtl_sim credit (CD-012), classification
PROJECT_EXTENSION, never the canonical row."""
import argparse
import collections
import datetime
import glob
import hashlib
import json
import os
import platform
import shutil
import stat
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import p2catalog  # noqa: E402
import p2lib  # noqa: E402
import p2numeric  # noqa: E402
import p2workloads  # noqa: E402
from p2lib import ROOT, VLENS, sha256  # noqa: E402
from p2workloads import numerics  # noqa: E402

sys.path.insert(0, os.path.join(ROOT, "contracts"))
sys.path.insert(0, os.path.join(ROOT, "tests", "oracle"))
from cfcontracts import minischema  # noqa: E402
from cfcontracts.receipt import validate_receipt  # noqa: E402
from cfcontracts.registry import GENERATED_DIR, REGISTRY_PATH, load_registry  # noqa: E402
from cforacle import receipts as CR  # noqa: E402

REG = load_registry()
SCHEMA = json.load(open(os.path.join(GENERATED_DIR, "result_receipt.schema.json")))
PROFILES = {(p["vlen_bits"], p["mode"]): p for p in REG["hardware_profiles"]["profiles"]}
MAX_SPM_WAYS = REG["spm"]["geometry"]["max_spm_ways"]
RES_ROOT = os.path.join(ROOT, "results", "phase2")
P1_RES = os.path.join(ROOT, "results", "phase1")
FIRTOOL = "/workspace/local_tools/firtool-1.99.1/bin/firtool"
WIDTH_AGG, WIDTH_DETAILS = "qualification.json", "qualification.details.json"
SUMMARY, SUMMARY_DETAILS = "cf_qualification_summary.json", "cf_qualification_summary.details.json"
WIDTH_GATES = ["TT-06", "TT-07", "BUILD-03", "BUILD-04", "SIM-002", "IT-102", "IT-106", "IT-107", "IT-108"]
ORDERING_IDS = ["O-%02d" % i for i in range(1, 13)]
# RTL evidence a gate needs beyond its oracle-checked cases: (image, counter register, minimum, what it shows), read
# from the register report of that image's run. A register the simulated RTL does not have cannot show anything: the
# gate is BLOCKED (VERIFICATION_SPEC.md section 3; TT-08 "BLOCKED if prereq missing"), never PASS on its cases alone.
# A register below its minimum is a FAIL. The last four are the proofs ISA_ABI_SPEC.md section 7 ISA-10 demands of an
# RTL whose bridges complete by retirement; no RTL provides them yet, so their register names are proposals.
EV_REPLAY = ("cf_bridge", "cnt_bridge_ld_replays", 1, "spm_wb installs that replayed younger loads of the destination "
             "line which had already executed (LSU memory-ordering mini-exception)")
EV_OVERLAP = ("cf_bridge", "cnt_bridge_overlap_loads", 1, "cycles in which a younger load wrote back while a bridge "
              "was in flight")
EV_COMMIT = ("cf_bridge", "cnt_bridge_commit_checks", 1, "successful bridges an RTL commit-order monitor saw coherently "
             "visible by ROB retirement")
EV_FENCE = ("cf_bridge", "cnt_fence_younger_bridge", 1, "fences that retired while a younger bridge was outstanding")
EV_IRQ = ("cf_vm", "cnt_bridge_irq_overlap", 1, "interrupt requests that overlapped an in-flight bridge install")
EV_MULTI = ("cf_bridge", "cnt_bridge_max_outstanding", 2, "most bridge records outstanding at once "
            "(spm_status.PENDING_BRIDGES > 1)")
GATE_EVIDENCE = {"O-06": [EV_REPLAY], "O-09": [EV_OVERLAP], "O-10": [EV_COMMIT, EV_FENCE, EV_IRQ, EV_MULTI],
                 "O-12": [EV_MULTI], "V-016": [EV_IRQ], "ISA-10": [EV_COMMIT, EV_FENCE, EV_IRQ, EV_MULTI]}
# the oracle-checked cases of a gate, (image, case prefix); default: "<gate>/" of cf_bridge
GATE_CASES = {
    # squashed bridges and bridges whose data beats come back denied / corrupt (mid-transfer), besides the bridge that
    # faults before its first beat
    "O-11": [("cf_bridge", "O-11/"), ("cf_bridge", "V-012/"), ("cf_faults", "V-020/bus_denied_cp"),
             ("cf_faults", "V-020/bus_corrupt_cp"), ("cf_faults", "V-020/bus_denied_wb")],
    "V-016": [("cf_vm", "V-016/")],
    "ISA-10": [("cf_bridge", "O-10/"), ("cf_vm", "V-016/preempted_bridges")],
}
# the gate cells of a width: receipt file, test id, gates, the image whose run the receipt describes
GATE_CELLS = {
    "ordering": dict(file="receipts/ordering.json", test_id="TT-08", gates=ORDERING_IDS, image="cf_bridge"),
    "V-016": dict(file="receipts/v_016.json", test_id="V-016", gates=["V-016"], image="cf_vm"),
    "ISA-10": dict(file="receipts/isa_10.json", test_id="ISA-10", gates=["ISA-10"], image="cf_bridge"),
}
OVERLAY_BOOM = "hw/cacheflex/overlay/generators/boom/src/main/scala"
# where the RTL rules the missing evidence out: path, first line, last line, text found in that range, consequence
BLOCKER_CITATIONS = [
    (OVERLAY_BOOM + "/exu/decode.scala", 545, 563, "BitPat(I.SPM_WB_BITPAT)", "spm_cp / spm_wb decode as is_unique"),
    (OVERLAY_BOOM + "/exu/core.scala", 705, 707, "wait_for_empty_pipeline",
     "a unique uop dispatches only into an empty ROB with a drained STQ: no second bridge enters while one is "
     "outstanding, and no fence retires with a younger bridge outstanding"),
    (OVERLAY_BOOM + "/cacheflex/CfUnit.scala", 309, 312, "pendingBridges := bridgeInFlight.asUInt",
     "PENDING_BRIDGES is a 1-bit busy value, never > 1"),
]
BLOCKER_PREREQUISITE = ("bridges admitted without an empty ROB through paired regular-LSU / SPM-LSQ entries "
                        "(HW-009..010), a multi-entry PENDING_BRIDGES count, and RTL monitors for commit-order "
                        "visibility and interrupt / in-flight-bridge overlap")
# gates the workload images only earn in part: they run sampled / scaled ROIs of the canonical workloads
SCOPED_GATES = ("IT-113", "IT-114", "SIM-T11", "SIM-T12")
SCOPED_NOTE = ("scoped rtl_sim credit only (BENCHMARK_PERF_SPEC.md section 2 CD-012): the image runs a sampled / "
               "scaled ROI (workload.roi); the canonical run is NOT_RUN in the aggregates")
COUNTER_KEYS = ("spm_reads", "spm_writes", "spm_bridge_ops", "spm_lsq_ops")
TIMEOUT_POLICY = ("deterministic cycle watchdogs; a timeout after launch is FAIL: +max-cycles (catalog budget), "
                  "+stall cycles without a progress-word change (HANG), BOOM's idle-pipeline assertion, plus a "
                  "wall-clock guard per launch (execution.timeout_s)")
IMAGE_PROVENANCE = ("source ELF (riscv64-unknown-elf-gcc 13.2.0; experiments/phase2_cf_rtl/scripts/build_tests.sh) -> "
                    "flat image of its PT_LOAD contents at 0x80000000 -> +loadmem hex preloaded into the SimDRAM "
                    "backing store; the run record's elf/image SHA-256 are re-checked against the test manifest "
                    "and the files on disk")


def now():
    return p2lib.utc_now()


def compact(ts):
    return "".join(c for c in (ts or "") if c.isdigit())[:14]


def git(*args, cwd=ROOT):
    return subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True).stdout.strip() or None


def first_line(cmd, match=""):
    try:
        out = subprocess.run(cmd, capture_output=True, text=True)
        lines = [x.strip() for x in (out.stdout or out.stderr).splitlines() if match in x]
        return (lines or ["?"])[0]
    except OSError as e:
        return "unavailable: %s" % e


def load(path):
    with open(path) as f:
        return json.load(f)


def write_json(path, doc):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as f:
        json.dump(doc, f, indent=1, sort_keys=False)
        f.write("\n")


def copy(src, dst):
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    shutil.copyfile(src, dst)
    return dst


def classification(vlen, kind):
    """The workload images (sampled query blocks / scaled ROIs of the canonical shapes) are PROJECT_EXTENSION at every
    width (BENCHMARK_PERF_SPEC.md section 2 CD-012); other VLEN 128/256 runs are diagnostic bring-up (registry
    consistency rule), at the research widths the directed CacheFlex suites are the project extension and the width
    receipt a functional subset."""
    if kind == "workload":
        return "PROJECT_EXTENSION"
    if vlen <= 256:
        return "DIAGNOSTIC_BRINGUP"
    return "PROJECT_EXTENSION" if kind == "directed" else "FUNCTIONAL_SUBSET"


def specs_sha():
    h = hashlib.sha256()
    for p in sorted(glob.glob(os.path.join(ROOT, "specs_cacheflex", "*.md"))):
        h.update(open(p, "rb").read())
    return h.hexdigest()


class Width:
    """Width N's CF build cache, test manifest and run records (opened before anything is written)."""

    def __init__(self, vlen):
        self.vlen = vlen
        self.w = os.path.join(p2lib.p2_out(), "vlen_%d" % vlen)
        self.res = os.path.join(RES_ROOT, "vlen_%d" % vlen)
        self.cf, self.bl = PROFILES[(vlen, "CF")], PROFILES[(vlen, "BL")]
        self.cfg = self.cf["id"] + "Config"
        self.long = "chipyard.TestHarness." + self.cfg
        self.gen = os.path.join(self.w, "generated-src", self.long)
        self.sim = p2lib.simulator(vlen, "CF")
        self.bl_cfg = p2lib.BL_CONFIG[vlen]
        self.bl_sim = p2lib.simulator(vlen, "BL")
        self.bl_gen = os.path.join(p2lib.p1_out(), "vlen_%d" % vlen, "generated-src",
                                   "chipyard.TestHarness." + self.bl_cfg)
        self.timing = load(os.path.join(self.w, "build_timing.json"))
        self.prov = load(os.path.join(self.w, "cacheflex_provenance.json"))
        self.man = load(os.path.join(self.w, "tests", "tests_manifest.json"))
        self.sim_sha = sha256(self.sim)
        self.bl_sim_sha = sha256(self.bl_sim) if os.path.isfile(self.bl_sim) else None
        p1b = os.path.join(P1_RES, "vlen_%d" % vlen, "build_receipt.json")
        self.bl_build = (p1b, sha256(p1b), load(p1b)) if os.path.isfile(p1b) else None
        self.tests = p2catalog.by_name([])

    def run(self, t):
        v = t["variants"][0]
        p = os.path.join(self.w, "runs", v, t["name"] + ".run.json")
        return load(p) if os.path.isfile(p) else None

    def art(self, rdir, path, kind, desc):
        return dict(path=os.path.relpath(path, rdir), sha256=sha256(path), kind=kind, description=desc)


# ---------------------------------------------------------------------------------------------------------------
def common(W, variant, cls, git0):
    cy = os.path.join(ROOT, "3rdparty", "chipyard")
    gen = W.gen if variant == "CF" else W.bl_gen
    l2 = load(glob.glob(os.path.join(gen, "*.l2.json"))[0])["banks"][0]
    sets = 1 << len(l2["setBits"])
    dts = open(glob.glob(os.path.join(gen, "*.dts"))[0]).read()
    isa = dts.split('riscv,isa = "', 1)[1].split('"', 1)[0] if 'riscv,isa = "' in dts else None
    ocelot_direct = (git("ls-tree", "HEAD", "3rdparty/riscv-ocelot") or "").split()
    boom = (git("ls-tree", "HEAD", "generators/boom", cwd=cy) or "").split()
    prof = W.cf if variant == "CF" else W.bl
    cf = variant == "CF"
    return dict(
        schema_version=REG["result_schema"]["version"], classification=cls, architecture="riscv64",
        backend_id="riscv_rvv_cacheflex" if cf else "riscv_rvv_baseline", build_profile=prof["id"], variant=variant,
        source_revisions=dict(
            parent=(git0 or {}).get("parent"), chipyard=W.prov["chipyard"],
            ocelot=W.prov["boom"] if cf else (boom[2] if len(boom) > 2 else None),
            patch_hash=W.prov["overlay_sha256"] if cf else None,
            ocelot_direct_gitlink=ocelot_direct[2] if len(ocelot_direct) > 2 else None,
            rocket_chip=W.prov.get("rocket_chip"), sifive_cache=W.prov.get("sifive_cache"),
            rtl_built_at_parent=W.prov.get("parent") if cf else None,
            phase2_inputs_dirty_at_run=(git0 or {}).get("inputs_dirty"),
            receipts_generated_at_parent=git("rev-parse", "HEAD"),
            patch_note=("CacheFlex RTL = pinned 3rdparty/chipyard + versioned overlay hw/cacheflex/overlay "
                        "(patch_hash = overlay tree SHA-256, cacheflex_provenance.json); 3rdparty untouched" if cf else
                        "supplied BL RTL (Phase-1 simulator built from the untouched pinned tree)")),
        spec_revisions=dict(interface_registry_version=REG["registry"]["registry_version"],
                            interface_registry_sha256=sha256(str(REGISTRY_PATH)), specs_sha256=specs_sha()),
        tools=dict(compiler=W.man.get("gcc"), simulator=first_line(["verilator", "--version"]), vivado_xrt=None,
                   host_os="%s %s %s" % (platform.system(), platform.release(), platform.machine()),
                   firtool=first_line([FIRTOOL, "--version"], "firtool"),
                   chisel="3.5.6 (3rdparty/chipyard/build.sbt)",
                   host_cxx=first_line([os.environ.get("CXX", "g++"), "--version"])),
        vector=dict(VLEN_bits=W.vlen, vlenb=W.vlen // 8, SEW=[8, 16, 32, 64], LMUL=["mf2", "m1", "m2", "m4", "m8"],
                    vl="per case (verdicts/<test>.json)",
                    fp16=dict(vector_fp16="SEW=16 V encodings (vfwmacc/vfwcvt/vfncvt and the FP16 kernels' ops), "
                                          "probed at start-up by every workload image", zvfh_advertised=False,
                              scalar_zfhmin=False),
                    isa_flags="-march=%s -mabi=%s" % (W.man.get("march"), W.man.get("mabi")), physical_lanes=None,
                    bus_width_bits=None, dts_isa=isa),
        config=dict(l2_ways=l2["ways"], spm_ways=0, clock_hz=None, memory_map=REG["memory_map"]["id"], tiling=None,
                    chipyard_config=W.cfg if cf else W.bl_cfg, supplied_reference_config=prof[
                        "supplied_reference_config"],
                    l2=dict(kind="InclusiveCache (sifive-cache) + CacheFlex X-state ways, SPM sideband" if cf else
                            "InclusiveCache (sifive-cache, Chipyard default)", ways=l2["ways"], sets=sets,
                            line_bytes=l2["blockBytes"], bytes=l2["ways"] * sets * l2["blockBytes"]),
                    dram="0x80000000 + 256 MiB (testchipip SimDRAM, Phase-2 AXI model harness/p2_dram.cc)" if cf else
                         "0x80000000 + 256 MiB (testchipip SimDRAM)"),
    )


def validate(path, rec):
    errs = ["schema: " + e for e in minischema.errors(SCHEMA, rec)]
    errs += validate_receipt(rec, REG, base_dir=os.path.dirname(path), expected_environment=rec["environment"])
    return errs


def write(path, rec, errors):
    write_json(path, rec)
    errors += ["%s: %s" % (os.path.relpath(path, ROOT), x) for x in validate(path, rec)]


# ---------------------------------------------------------------------------------------------------------------
def assertion_log(W, name, r):
    path = os.path.join(W.res, "logs", name + ".assertions.log")
    txt = open(r["log"], errors="replace").read() if r and os.path.isfile(r["log"]) else ""
    msgs = collections.Counter(m.group(0).split("] ", 1)[-1] for m in p2lib.ASSERT_RE.finditer(txt))
    lines = ["# RTL assertion summary: VLEN=%d image=%s simulator=%s (Verilator --assert: every Chisel/SVA "
             "assertion of the design active: BOOM, InclusiveCache with its CacheFlex state-transition checks, OVI "
             "wrapper; the CfUnit / SPM engine have no bridge commit-order assertion)" % (
                 W.vlen, name, os.path.basename(r["simulator"]) if r else None),
             "verdict=%s rtl_errors=%s cycles=%s" % (r and r["verdict"], r and r["rtl_errors"], r and r["cycles"])]
    lines += ["  %5d x %s" % (n, m) for m, n in sorted(msgs.items())]
    lines.append("total assertion failures: %d" % sum(msgs.values()))
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as f:
        f.write("\n".join(lines) + "\n")
    return path


def coverage_log(W, name, chk, counters):
    """Functional coverage: oracle-checked cases (records, traps, self-checks) and the CacheFlex RTL event
    counters of the run (no RTL code coverage: the simulators are built without Verilator --coverage)."""
    path = os.path.join(W.res, "coverage", name + ".txt")
    lines = ["# functional coverage: VLEN=%d image=%s; oracle-checked cases of verdicts/%s.json and the RTL "
             "event counters of counters/%s.json; no RTL code coverage (simulator built without --coverage)"
             % (W.vlen, name, name, name), "verdict   compared  ops  traps  case"]
    for c, v in sorted((chk.get("cases") or {}).items()):
        lines.append("%-9s %8s %4s %6s  %s" % (v.get("verdict"), v.get("compared", ""), v.get("ops", ""),
                                               v.get("traps", ""), c))
    sc = p2lib.schema_counters(counters)
    lines.append("# RTL counters (schema roll-up)")
    lines += ["%-22s %d" % (k, v) for k, v in sorted(sc.items())]
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as f:
        f.write("\n".join(lines) + "\n")
    return path


def binding_errors(W, t, r, chk_path):
    """Why this run record cannot back a PASS receipt for the current artifacts (empty: bound)."""
    errs = []
    mt = W.man["tests"].get(t["name"])
    want_sim = W.sim_sha if t["variants"][0] == "CF" else W.bl_sim_sha
    if mt is None:
        return ["image not in the current test manifest"]
    if t["variants"][0] == "BL":
        built = ((W.bl_build or (None, None, {}))[2].get("workload") or {}).get("simulator_sha256")
        if built != W.bl_sim_sha:
            errs.append("Phase-1 BL simulator %s is not the one its build receipt records (%s)" % (W.bl_sim_sha, built))
    if r.get("simulator_sha256") != want_sim:
        errs.append("run used simulator %s, the current %s simulator is %s" % (
            r.get("simulator_sha256"), t["variants"][0], want_sim))
    for k, f in (("elf_sha256", "elf"), ("image_sha256", "hex")):
        if r.get(k) != mt.get(k):
            errs.append("%s: run used %s, the current manifest has %s (image rebuilt after the run)" % (
                k, r.get(k), mt.get(k)))
        elif not os.path.isfile(mt[f]) or sha256(mt[f]) != r[k]:
            errs.append("%s on disk does not match the run's %s" % (os.path.basename(mt[f]), k))
    for k, f in (("dump_sha256", "dump"), ("counters_sha256", "counters_file"), ("log_sha256", "log")):
        if r.get(f) and (not os.path.isfile(r[f]) or sha256(r[f]) != r.get(k)):
            errs.append("%s changed or missing since the run" % os.path.basename(r[f]))
    if not r.get("dump"):
        errs.append("no result buffer dumped")
    if not os.path.isfile(chk_path):
        errs.append("oracle verdict file missing")
    if r.get("vlen") != W.vlen:
        errs.append("run record is for VLEN %s" % r.get("vlen"))
    return errs


def evidence_of(W, gate):
    """The RTL evidence of a gate from the runs' register reports: value None where the simulated RTL has no such
    register (state "absent"), else "met" / "below_minimum"."""
    out = []
    for image, reg, minimum, what in GATE_EVIDENCE.get(gate, []):
        run = W.run(p2catalog.by_name([image])[0]) or {}
        vals = [v for k, v in (run.get("counters") or {}).items() if k.endswith("." + reg)]
        val = sum(vals) if vals else None
        out.append(dict(image=image, counter=reg, value=val, minimum=minimum, meaning=what,
                        state="absent" if val is None else "met" if val >= minimum else "below_minimum"))
    return out


def image_gates(W, t, status):
    """(gates, gate_status) of an image receipt: the catalog ids it is credited with, and those it is not - gates
    whose RTL evidence the simulated RTL cannot give or whose evidence fails, and canonical workload gates its ROI
    only covers in part."""
    credited, open_ = [], {}
    for g in t.get("ids", []):
        ev = evidence_of(W, g)
        missing = [e["counter"] for e in ev if e["state"] == "absent"]
        if not missing and (any(e["state"] == "below_minimum" for e in ev) or
                            g == "O-09" and not o09_progress(W)["met"]):
            open_[g] = dict(status="FAIL", cases=status, reason="the required RTL evidence is below its minimum")
        elif missing:
            cell = next(c["file"] for c in GATE_CELLS.values() if g in c["gates"])
            open_[g] = dict(status="BLOCKED", cases=status, reason="required RTL evidence absent (%s); see %s" % (
                ", ".join(missing), os.path.basename(cell)))
        elif g in SCOPED_GATES:
            open_[g] = dict(status="NOT_RUN", scoped_rtl_sim=status, reason=SCOPED_NOTE)
        else:
            credited.append(g)
    return credited, open_


def o09_progress(W):
    """O-09 progress of the cf_bridge run (completion cycles of a DRAM-cold spm_cp, of unrelated L1-miss loads and of
    both back to back) against its criterion: >= 8 interleaved rounds, mean hidden time >= half the shorter phase."""
    ver = os.path.join(W.res, "verdicts", "cf_bridge.json")
    t = load(ver).get("o09_timing") if os.path.isfile(ver) else None
    if not t:
        return dict(met=False, reason="no O-09 timing recorded")
    need = 0.5 * min(t["bridge_cycles"], t["loads_cycles"])
    return dict(t, criterion="rounds >= 8 and bridge_then_loads <= bridge + loads - 0.5 * min(bridge, loads) (totals "
                "over the rounds)", required_hidden_cycles=need, met=len(t["rounds"]) >= 8 and t["hidden_cycles"] >= need)


def o09_evidence(W):
    """The raw evidence behind an O-09 credit, next to it in the receipt (correctness.orderings["O-09"]): every
    round's cycles and the live count of younger loads that completed while a bridge was in flight."""
    e = evidence_of(W, "O-09")[0]
    return dict(progress=o09_progress(W), hardware_evidence=dict(counter=e["counter"], value=e["value"]))


def vlenb_of(r):
    if r and r.get("dump") and os.path.isfile(r["dump"]):
        return p2lib.parse_outbuf(r["dump"])[0]["vlenb"]
    return None


def not_run(W, t, path, cls, base, errors, why=None):
    variant = t["variants"][0]
    rv = t.get("receipt_variant", variant)
    prof = W.cf if variant == "CF" else W.bl
    st = "NOT_RUN" if why is None else "FAIL"
    gates, gate_status = image_gates(W, t, st)
    rec = dict(base, run_id="p2-%s-%d-%s-notrun" % (rv.lower(), W.vlen, t["name"]), variant=rv,
               test_id="P2-%s-%s" % (rv, t["name"]), cell_id="%s/%s/%s" % (prof["id"], rv, t["name"]),
               timestamp_utc=now(), environment="rtl_sim", runtime_mode="bare_metal", status=st,
               gates=gates, gate_status=gate_status,
               workload=dict(shape=dict(op="data_movement", dims={}), layout=None, precision=None, seed=None,
                             input_sha256=None, output_sha256=None, binary_sha256=None),
               execution=dict(argv=None, cwd=None, timeout_s=None, exit_code=None, start_utc=None, end_utc=None),
               correctness=dict(oracle=None, tolerances=None, atol=None, rtol=None, norm_error=None, checksums=None,
                                verdict="NOT_RUN" if why is None else "FAIL"),
               measurements=dict(cycles=None, duration_s=None, clock_hz=None, gflops=None, bandwidth_gbps=None,
                                 counters=None, repetition_index=0, roi=None),
               artifacts=[], blockers=[dict(reason=why or "no run record for this image at this VLEN",
                                            prerequisite="a completed run of the image on the current simulator",
                                            evidence="$P2_OUT/vlen_%d/runs/%s/" % (W.vlen, variant),
                                            next_action="run_tests.py --vlen %d --variant %s %s" % (
                                                W.vlen, variant, t["name"]))])
    write(path, rec, errors)
    return dict(status=st, receipt=path, name=t["name"], variant=rv)


def workload_numbers(W, t, r):
    """Correctness / measurement blocks of a GEMM or attention receipt: the records of the receipt's mode (CF
    images: RVV_CF; BL images: RVV_BL), one combined SW-009 comparison over every computed element of every
    algorithm, the per-record detail and the BL-sim vs CF-sim pairing (BL-sim RVV_BL against every CF-sim mode of
    the image: RVV_BL == RVV_CF in-image as well where the CF image runs both)."""
    variant = t["variants"][0]
    mode = "RVV_CF" if variant == "CF" and not t.get("idle") else "RVV_BL"
    _, recs, _ = p2numeric.records(r)
    mine = [x for x in recs if x["mode"] == mode]
    c, expect, shape, ref = p2numeric.case(t)
    pol = numerics.policy_for_shape(shape, True)
    k = numerics.reduction_length(shape)
    bits, refs = [], []
    for x in mine:
        bits += x["bits"]
        refs += ref
    rep = numerics.compare(bits, refs, pol, k=k, out_is_fp16_bits=True)
    corr = numerics.to_receipt_correctness(rep)
    per = []
    for x in recs:
        j = p2numeric.judge(x, t)
        per.append(dict(mode=x["mode"], algorithm=p2numeric._key(x).split("/")[0], verdict=j["verdict"],
                        failures=j["failures"], cycles=x["cycles"], instret=x["instret"], stray_writes=x["stray"],
                        rc=x["rc"], **{kk: j["correctness"][kk] for kk in (
                            "max_abs_err", "max_rel_err", "frobenius_rel_err", "failing_elements", "nan_inf_count",
                            "output_sha256")}))
    corr["per_record"] = per
    corr["numeric_rule"] = ("SW-009 %s (FP32-widening accumulation, vfwmacc, one narrowing; reduction length %d of "
                            "workload.shape); every computed output element of every %s record compared with the "
                            "cforacle FP64 reference" % (pol, k, mode))
    if variant == "CF":
        pair = None
        blt = [b for b in W.tests if b.get("pair") == t["pair"] and b["variants"] == ["BL"]]
        blr = W.run(blt[0]) if blt else None
        if blr and blr.get("dump") and os.path.isfile(blr["dump"]):
            pair = p2numeric.pair(r, blr, ("RVV_BL",) if t.get("idle") else tuple(t.get("cf_modes",
                                                                                         ("RVV_BL", "RVV_CF"))))
            pair["bl_run"] = dict(dump_sha256=blr.get("dump_sha256"), simulator_sha256=blr.get("simulator_sha256"))
        corr["cross_simulator"] = pair or dict(verdict="NOT_RUN", failures=["no BL-simulator run of the pair"])
    info = [dict(mode=x["mode"], algorithm=p2numeric._key(x).split("/")[0], cycles=x["cycles"],
                 instret=x["instret"], **x["info"]) for x in recs]
    return mine, corr, rep, shape, c, info


def attention_kv(t, c, infos):
    """How the measured records place K/V (the kernel's own block counts, sw/kernels/attention_fp16.c)."""
    out = dict(kv_bytes_per_head=c["kv_bytes_per_head"], **{k: sum(i.get(k, 0) for i in infos) for k in (
        "kv_blocks", "pinned_blocks", "pinned_block_uses", "streamed_block_uses")})
    out["pinned_bytes"] = sum(i.get("pinned_blocks", 0) * i.get("bc", 0) * 4 * c["head_dim"] for i in infos)
    if t["algos"] == [0]:
        out["placement"] = "unfused: K^T is gathered, S = Q K^T and O = P V run as GEMMs over the full T; no K/V block " \
            "is pinned" + ("" if t["variants"] == ["BL"] else " (the SPM ways stage GEMM B panels)")
    elif t["variants"] == ["BL"]:
        out["placement"] = "BL streams all %d K/V blocks through the normal L2 for every query block" % out["kv_blocks"]
    else:
        out["placement"] = "CF pins %d of %d K/V blocks (%d KiB) in %d SPM ways and streams the rest through the " \
            "normal L2 for every query block" % (out["pinned_blocks"], out["kv_blocks"], out["pinned_bytes"] // 1024,
                                                 c["spm_ways"])
    return out


def test_receipt(W, t, errors):
    name, variant = t["name"], t["variants"][0]
    rv = t.get("receipt_variant", variant)      # CF-OFF: CacheFlex RTL present, no SPM way in use (V-018)
    kind = t.get("kind")
    rdir = os.path.join(W.res, "receipts")
    path = os.path.join(rdir, name + ".json")
    cls = classification(W.vlen, "workload" if kind else "directed")
    r = W.run(t)
    g = (r or {}).get("git") or dict(parent=W.prov.get("parent"), recorded=False)
    base = common(W, variant, cls, g)
    if r is None:
        return not_run(W, t, path, cls, base, errors)
    chk_src = os.path.join(os.path.dirname(r["log"]), name + ".check.json")
    bind = binding_errors(W, t, r, chk_src)
    if not r.get("git") or not r["git"].get("parent"):
        bind.append("run record does not record its source revision (run_tests.py git state)")
    elif r["git"].get("inputs_dirty"):
        bind.append("run made with uncommitted Phase-2 inputs (experiments/phase2_cf_rtl, hw, sw, contracts)")
    chk = load(chk_src) if os.path.isfile(chk_src) else {}
    # raw evidence next to the receipts
    log = copy(r["log"], os.path.join(W.res, "logs", name + ".log"))
    ver = copy(chk_src, os.path.join(W.res, "verdicts", name + ".json")) if chk else None
    dump = copy(r["dump"], os.path.join(W.res, "dumps", name + ".out.bin")) if r.get("dump") else None
    cnt = copy(r["counters_file"], os.path.join(W.res, "counters", name + ".json")) if r.get("counters_file") else None
    alog = assertion_log(W, name, r)
    cov = coverage_log(W, name, chk, r.get("counters"))
    arts = [W.art(rdir, alog, "assertion_log", "RTL assertion summary of the run"),
            W.art(rdir, cov, "coverage_log", "functional coverage: oracle-checked cases + RTL event counters "
                                             "(no RTL code coverage)"),
            W.art(rdir, log, "sim_log", "simulator stdout/stderr")]
    if ver:
        arts.append(W.art(rdir, ver, "oracle_verdict", "oracle verdict (scripts/cfcheck.py / p2numeric.py)"))
    if dump:
        arts.append(W.art(rdir, dump, "result_dump", "result buffer (records the oracle judged)"))
    if cnt:
        arts.append(W.art(rdir, cnt, "counters", "CacheFlex RTL event counters (cnt_* registers at exit)"))
    vlenb = vlenb_of(r)
    sc = p2lib.schema_counters(r.get("counters"))
    counters = {k: sc[k] for k in COUNTER_KEYS}
    blockers = []
    if bind:
        blockers.append(dict(reason="run record not bound to the reported artifacts: " + "; ".join(bind[:6]),
                             prerequisite="matching simulator, image, dump, counters and verdict hashes",
                             evidence="$P2_OUT/vlen_%d/runs/%s/%s.run.json" % (W.vlen, variant, name),
                             next_action="rerun the image on the current simulator"))
    if r["verdict"] != "PASS":
        blockers.append(dict(reason="simulator verdict %s (%s)" % (r["verdict"], "; ".join(
            r.get("check_fail_lines", [])[:3]) or "see sim log"), prerequisite="RTL / image fix",
            evidence=os.path.relpath(log, rdir), next_action="root-cause from the sim log; rerun the image"))
    if chk.get("verdict") != "PASS":
        blockers.append(dict(reason="oracle verdict %s: %s" % (chk.get("verdict"), "; ".join(
            (chk.get("failures") or [chk.get("error") or "no verdict"])[:4])), prerequisite="RTL / image fix",
            evidence=os.path.relpath(ver, rdir) if ver else "none",
            next_action="root-cause the failing cases; rerun the image"))
    if r.get("rtl_asserts"):
        blockers.append(dict(reason="RTL assertion(s): %s" % r["rtl_asserts"][:4], prerequisite="RTL fix",
                             evidence=os.path.relpath(alog, rdir), next_action="fix the RTL; rerun the image"))
    if vlenb != W.vlen // 8:
        blockers.append(dict(reason="vlenb read by the program = %s, expected %d" % (vlenb, W.vlen // 8),
                             prerequisite="vlenb == VLEN_bits / 8", evidence=os.path.relpath(log, rdir),
                             next_action="check the build configuration"))
    mt = W.man["tests"].get(name, {})
    workload = dict(layout=None, precision=None, seed=None, input_sha256=r.get("image_sha256"),
                    output_sha256=r.get("dump_sha256"), binary_sha256=r.get("elf_sha256"),
                    loaded_image_sha256=r.get("image_sha256"), flat_bin_sha256=mt.get("bin_sha256"),
                    image_provenance=IMAGE_PROVENANCE, binding_errors=bind,
                    simulator_sha256=r.get("simulator_sha256"), sources=t.get("srcs"))
    meas = dict(cycles=r.get("cycles"), duration_s=r.get("wall_s"), clock_hz=None, gflops=None, bandwidth_gbps=None,
                counters=counters, counters_detail=sc, repetition_index=0, roi="whole program",
                sim_khz=r.get("khz"), instret=r.get("instret"))
    if kind:
        mine, corr, rep, shape, c, info = workload_numbers(W, t, r)
        for name_, ok, why in (("numeric", rep["verdict"] == "PASS", "SW-009 comparison failed"),
                               ("cross_simulator", (corr.get("cross_simulator") or {}).get("verdict") == "PASS"
                                or variant == "BL", "BL-simulator vs CF-simulator outputs differ or are missing")):
            if not ok:
                blockers.append(dict(reason="%s: %s" % (name_, why), prerequisite="bitwise BL/CF equality and the "
                                     "SW-009 policy", evidence=os.path.relpath(ver, rdir) if ver else "none",
                                     next_action="root-cause; rerun the pair"))
        corr.update(verdict="PASS" if rep["verdict"] == "PASS" and not blockers else "FAIL",
                    checksums=dict(corr["checksums"], dump_sha256=r.get("dump_sha256"),
                                   verdict_sha256=sha256(ver) if ver else None),
                    vlenb_check=dict(expected=W.vlen // 8, observed=vlenb), rtl_assertions=r.get("rtl_asserts", []))
        if kind == "gemm":
            full = numerics.gemm_shape(c["M"], c["N"], c["K"])
            workload.update(shape=shape, full_shape=full, layout="BLIS row-major A[M,K] B[K,N] C[M,N] on the full "
                            "workload strides lda=%d ldb=%d ldc=%d (sampled ROI of gemm_bench gemm_roi)" % (
                                c["lda"], c["ldb"], c["ldc"]),
                            roi=dict(c["roi"], sampling="scaled_roi", roi_macs_budget=c["roi_macs"],
                                     operator=c["operator"], full=dict(M=c["M"], N=c["N"], K=c["K"]),
                                     credit=SCOPED_NOTE),
                            description="%s %s: rtl_sim sampled ROI %dx%dx%d of the full %dx%dx%d GEMM (divisor %d)"
                                        % (c["id"], c["operator"], c["roi"]["M"], c["roi"]["N"], c["roi"]["K"],
                                           c["M"], c["N"], c["K"], c["roi"]["divisor"]))
        else:
            algos = " and ".join(p2numeric.ATTN_NAME[a] for a in t.get("algos", [0, 1]))
            kv = attention_kv(t, c, [x["info"] for x in mine])
            workload.update(shape=shape, layout="Q/K/V/O [heads][tokens][head_dim] row-major",
                            roi=dict(sampling="query_block_sampling", br=c["br"], query_blocks=c["qblocks"],
                                     query_rows=len(c["rows"]), kv_tokens=c["tokens"],
                                     full=dict(tokens=c["tokens"], heads=c["heads"], head_dim=c["head_dim"],
                                               query_rows=c["tokens"]), kv=kv, credit=SCOPED_NOTE),
                            rows_computed=c["rows"], query_block=dict(br=c["br"], qblocks=c["qblocks"]),
                            kv_reuse=dict(kv_bytes_per_head=c["kv_bytes_per_head"],
                                          normal_l2_bytes=c["normal_l2_bytes"], spm_ways=c["spm_ways"],
                                          kv_passes=c["qblocks"],
                                          exceeds_normal_l2=c["kv_bytes_per_head"] > c["normal_l2_bytes"],
                                          rule="BENCHMARK_PERF_SPEC.md section 2 CD-012"),
                            description="attention %s T=%d H=%d d=%d, %s, query-block sampling: %d of %d rows "
                                        "computed in %d blocks, each over the full T (%d KiB of K/V per head > %d "
                                        "KiB normal L2 beside %d SPM ways); %s" % (
                                            c["id"], c["tokens"], c["heads"], c["head_dim"], algos, len(c["rows"]),
                                            c["tokens"], c["qblocks"], c["kv_bytes_per_head"] // 1024,
                                            c["normal_l2_bytes"] // 1024, c["spm_ways"], kv["placement"]))
        workload.update(precision="fp16 inputs/outputs, fp32 accumulation", seed="0x%08X" % c["seed"],
                        output_sha256=rep["output_sha256"], dump_sha256=r.get("dump_sha256"))
        ways = max([x["info"].get("spm_ways_used", 0) for x in mine] or [0]) if rv == "CF" else 0
        tiling = [dict((kk, i.get(kk)) for kk in ("mode", "algorithm", "mc", "nc", "kc", "mr", "nr", "br", "bc")
                       if kk in i) for i in info]
        base["config"].update(spm_ways=ways, tiling=tiling)
        meas.update(cycles=sum(x["cycles"] for x in mine), sim_cycles=r.get("cycles"), kernels=info,
                    roi="mcycle around cf_%s_run of the %s records (sum over algorithms); sim_cycles = whole program"
                        % ("gemm" if kind == "gemm" else "attn", "RVV_CF" if rv == "CF" else "RVV_BL"))
    else:
        cases = chk.get("cases") or {}
        mism = sum(len(v.get("mismatches") or []) for v in cases.values())
        corr = dict(oracle=chk.get("oracle"), tolerances=numerics.exact_policy(), atol=0.0, rtol=0.0, norm_error=0.0,
                    nan_inf_count=0, failing_elements=mism + len(chk.get("failures") or []),
                    checksums=dict(dump_sha256=r.get("dump_sha256"), verdict_sha256=sha256(ver) if ver else None,
                                   counters_sha256=r.get("counters_sha256")),
                    verdict="PASS" if chk.get("verdict") == "PASS" and not blockers else "FAIL",
                    tolerance_detail="bit-exact: every logged CacheFlex/CSR operation, trap and memory observation "
                                     "replayed on the sequential architectural model (tests/oracle/cforacle/"
                                     "archmodel.py)", ops=chk.get("ops"), records=chk.get("records"),
                    cases={k: v.get("verdict") for k, v in cases.items()}, model_counters=chk.get("model_counters"),
                    vlenb_check=dict(expected=W.vlen // 8, observed=vlenb), rtl_assertions=r.get("rtl_asserts", []))
        workload.update(shape=dict(op="data_movement", dims={"cases": max(1, len(cases))}),
                        layout="bare-metal directed image", precision="int64 / raw bits",
                        description="directed CacheFlex suite %s (%s)" % (name, ", ".join(t.get("ids", []))))
        base["config"].update(spm_ways=MAX_SPM_WAYS, spm_ways_note=(
            "directed suites configure 1..%d SPM ways per case (spm_status.MAX_WAYS geometry); config.spm_ways is the "
            "hardware maximum exercised" % MAX_SPM_WAYS))
    status = "PASS" if not blockers and corr["verdict"] == "PASS" else "FAIL"
    if rv == "CF-OFF":
        meas["counters_note"] = ("V-018: BL build (no CacheFlex instruction) on the CacheFlex simulator; every CacheFlex "
                                 "RTL counter is reported and zero (counters_detail)")
    if variant == "BL":
        meas["counters_note"] = ("the supplied BL RTL has no CacheFlex SPM/LSQ hardware or counters: spm_reads, "
                                 "spm_writes, spm_bridge_ops and spm_lsq_ops are recorded as integer 0")
    gates, gate_status = image_gates(W, t, status)
    if "O-09" in gates:
        corr["orderings"] = {"O-09": dict(o09_evidence(W), status="PASS")}
    rec = dict(
        base, run_id="p2-%s-%d-%s-%s" % (rv.lower(), W.vlen, name, compact(r["start_utc"])), variant=rv,
        test_id="P2-%s-%s" % (rv, name), cell_id="%s/%s/%s" % (base["build_profile"], rv, name),
        timestamp_utc=r["end_utc"], environment="rtl_sim", runtime_mode="bare_metal", status=status,
        gates=gates, gate_status=gate_status, workload=workload,
        execution=dict(argv=r["argv"], cwd=r["cwd"], timeout_s=r["timeout_s"], exit_code=r["exit_code"],
                       start_utc=r["start_utc"], end_utc=r["end_utc"], timeout_cycles=r["timeout_cycles"],
                       stall_cycles=r["stall_cycles"], timeout_policy=TIMEOUT_POLICY, sim_verdict=r["verdict"],
                       plusargs=r.get("plusargs"), git=r.get("git")),
        correctness=corr, measurements=meas, artifacts=arts, blockers=blockers if status != "PASS" else [])
    write(path, rec, errors)
    return dict(status=status, receipt=path, name=name, variant=rv, start_utc=r["start_utc"],
                end_utc=r["end_utc"], cycles=meas["cycles"], sim_cycles=r.get("cycles"), wall_s=r.get("wall_s"),
                counters=counters, blockers=[b["reason"] for b in blockers], gates=gates, gate_status=gate_status,
                kind=kind, workload=t.get("workload"))


def build_receipt(W, errors):
    path = os.path.join(W.res, "build_receipt.json")
    st = {k: v for k, v in W.timing.items() if k != "history"}
    logs = []
    for log in sorted(glob.glob(os.path.join(W.w, "logs", "build_*.log"))):
        dst = os.path.join(W.res, "logs", os.path.basename(log))
        copy(log, dst)
        logs.append(W.art(W.res, dst, "build_log", "build stage log %s" % os.path.basename(log)))
    dts = copy(glob.glob(os.path.join(W.gen, "*.dts"))[0], os.path.join(W.res, "logs", W.cfg + ".dts"))
    prov = copy(os.path.join(W.w, "cacheflex_provenance.json"), os.path.join(W.res, "cacheflex_provenance.json"))
    starts = [v.get("start_epoch") for v in st.values() if isinstance(v, dict) and v.get("start_epoch")]
    ends = [v.get("end_epoch") for v in st.values() if isinstance(v, dict) and v.get("end_epoch")]
    ok = all(v.get("rc", 0) == 0 for v in st.values() if isinstance(v, dict))
    base = common(W, "CF", classification(W.vlen, "directed"), dict(parent=W.prov.get("parent")))

    def iso(e):
        return datetime.datetime.fromtimestamp(e, datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    rec = dict(
        base, run_id="p2-cf-%d-build-%s" % (W.vlen, compact(iso(max(ends)) if ends else now())),
        test_id="BUILD-03", cell_id="%s/CF/build" % W.cf["id"], timestamp_utc=iso(max(ends)) if ends else now(),
        environment="build_only", runtime_mode="none", status="PASS" if ok and ends else "FAIL",
        gates=["BUILD-03", "BUILD-04"],
        workload=dict(shape=None, layout=None, precision=None, seed=None, input_sha256=None, output_sha256=None,
                      binary_sha256=None, simulator_sha256=W.sim_sha),
        execution=dict(argv=["bash", "experiments/phase2_cf_rtl/scripts/build_sim.sh", str(W.vlen)], cwd=ROOT,
                       timeout_s=None, exit_code=0 if ok else 1, start_utc=iso(min(starts)) if starts else None,
                       end_utc=iso(max(ends)) if ends else None,
                       stages={k: dict(seconds=v.get("seconds"), rc=v.get("rc"), noop=v.get("noop"))
                               for k, v in st.items() if isinstance(v, dict)}),
        correctness=dict(oracle=None, tolerances=None, atol=None, rtol=None, norm_error=None,
                         checksums=dict(simulator_sha256=W.sim_sha, overlay_sha256=W.prov["overlay_sha256"]),
                         verdict="NOT_APPLICABLE"),
        measurements=dict(cycles=None, duration_s=round(sum(v.get("seconds") or 0 for v in st.values()
                                                            if isinstance(v, dict)), 1),
                          clock_hz=None, gflops=None, bandwidth_gbps=None, counters=None, repetition_index=0,
                          roi="build"),
        artifacts=logs + [W.art(W.res, dts, "dts", "device tree of the elaborated SoC"),
                          W.art(W.res, prov, "provenance", "pinned gitlinks + overlay SHA-256 of the built tree")],
        blockers=[] if ok and ends else [dict(reason="a build stage failed", prerequisite="clean build",
                                              evidence="logs/", next_action="rerun build_sim.sh %d" % W.vlen)])
    rec["config"]["spm_ways"] = MAX_SPM_WAYS
    write(path, rec, errors)
    return dict(status=rec["status"], receipt=path)


# ---------------------------------------------------------------------------------------------------------------
def identity(vlen, cell):
    cf, bl = PROFILES[(vlen, "CF")]["id"], PROFILES[(vlen, "BL")]["id"]
    if cell == "build":
        return dict(test_id="BUILD-03", cell_id="%s/CF/build" % cf, environment="build_only", vlen_bits=vlen,
                    variant="CF")
    if cell == "width":
        return dict(test_id="TT-07", cell_id="%s/CF" % cf, environment="rtl_sim", vlen_bits=vlen, variant="CF")
    if cell in GATE_CELLS:
        return dict(test_id=GATE_CELLS[cell]["test_id"], cell_id="%s/CF/%s" % (cf, cell), environment="rtl_sim",
                    vlen_bits=vlen, variant="CF")
    t = p2catalog.by_name([cell])[0]
    v = t["variants"][0]
    rv = t.get("receipt_variant", v)
    return dict(test_id="P2-%s-%s" % (rv, cell), cell_id="%s/%s/%s" % (cf if v == "CF" else bl, rv, cell),
                environment="rtl_sim", vlen_bits=vlen, variant=rv)


def cell_files():
    return dict(build="build_receipt.json", width="manifest.json", **{k: c["file"] for k, c in GATE_CELLS.items()},
                **{t["name"]: "receipts/%s.json" % t["name"] for t in p2catalog.by_name([])})


def canonical_rows(vlen):
    """The canonical G3 workload runs of a width (SPEC.md section 7 G3; BENCHMARK_PERF_SPEC.md section 2): unscaled
    W1-W7 and full-T fused / unfused attention, BL and CF. No catalog image executes one (the images run sampled /
    scaled ROIs), so no receipt exists and every row is NOT_RUN until an image does."""
    names = [("IT-113", w[0]) for w in p2workloads.gemm_workloads()] + [
        ("IT-114", w[0] + s) for w in p2workloads.attn_workloads() for s in ("", "-unfused")]
    return [dict(test_id=tid, cell_id="%s/%s/vlen%d" % (name, var, vlen), environment="rtl_sim", vlen_bits=vlen,
                 variant=var) for var in ("BL", "CF") for tid, name in names]


def scope(vlens):
    """Every row a qualification aggregate over `vlens` accounts for."""
    return [i for v in vlens for i in [identity(v, c) for c in cell_files()] + canonical_rows(v)]


def aggregate(base_dir, vlens, kind, description):
    paths = [os.path.join(RES_ROOT, "vlen_%d" % v, f) for v in vlens for f in cell_files().values()]
    return CR.build_aggregate([p for p in paths if os.path.isfile(p)], scope(vlens), base_dir, kind=kind,
                              description=description)


def binding(agg_path, details_dir):
    return dict(path=os.path.relpath(agg_path, details_dir), sha256=sha256(agg_path))


def previous_width(vlen):
    i = VLENS.index(vlen)
    return VLENS[i - 1] if i else None


def run_order(W, cells):
    """SYS-22 / SIM-001..002 ascending order: every run of this width started after the previous width's last
    run ended and after its width receipt was published."""
    starts = [c["start_utc"] for c in cells if c.get("start_utc")]
    prev = previous_width(W.vlen)
    out = dict(first_run_start_utc=min(starts) if starts else None,
               last_run_end_utc=max(c["end_utc"] for c in cells if c.get("end_utc")) if starts else None,
               previous_width=prev, problems=[])
    if prev is None:
        return out
    pm = os.path.join(RES_ROOT, "vlen_%d" % prev, "manifest.json")
    if not os.path.isfile(pm):
        out["problems"].append("VLEN %d has no published width receipt" % prev)
        return out
    pr = load(pm)
    out["previous_manifest"] = dict(path=os.path.relpath(pm, W.res), sha256=sha256(pm), status=pr["status"],
                                    last_run_end_utc=pr["execution"]["end_utc"])
    if starts and pr["execution"]["end_utc"] and min(starts) < pr["execution"]["end_utc"]:
        out["problems"].append("a VLEN %d run started at %s, before the VLEN %d runs ended (%s)" % (
            W.vlen, min(starts), prev, pr["execution"]["end_utc"]))
    if pr["status"] != "PASS":
        out["problems"].append("VLEN %d width receipt is %s: this width is diagnostic characterization only" % (
            prev, pr["status"]))
    return out


def width_receipt(W, build, cells, order, errors):
    path = os.path.join(W.res, "manifest.json")
    gits = [load(c["receipt"])["execution"].get("git") for c in cells if c.get("start_utc")]
    base = common(W, "CF", classification(W.vlen, "width"), gits[0] if gits else None)
    base["source_revisions"]["runs_at_one_parent"] = len({json.dumps(g, sort_keys=True) for g in gits}) <= 1
    fails = [c for c in cells if c["status"] != "PASS"]
    blockers = [dict(reason="%s %s: %s" % (c["name"], c["status"], "; ".join(c.get("blockers") or [])[:300]),
                     prerequisite="the cell's receipt PASS", evidence=os.path.relpath(c["receipt"], W.res),
                     next_action="see the cell receipt's blockers; rerun after the fix") for c in fails]
    if build["status"] != "PASS":
        blockers.append(dict(reason="build_only receipt %s" % build["status"], prerequisite="clean build",
                             evidence="build_receipt.json", next_action="rebuild"))
    blockers += [dict(reason="run order: " + p, prerequisite="ascending VLEN order 128 -> 2048 (SIM-001..002)",
                      evidence=WIDTH_DETAILS, next_action="rerun this width after the previous one")
                 for p in order["problems"] if "diagnostic" not in p]
    status = "PASS" if not blockers else "FAIL"
    arts = [W.art(W.res, build["receipt"], "receipt", "build_only receipt")]
    arts += [W.art(W.res, c["receipt"], "receipt", "cell receipt %s (%s)" % (c["name"], c["variant"])) for c in cells]
    alog = os.path.join(W.res, "logs", "assertions.log")
    with open(alog, "w") as f:
        f.write("# RTL assertion summary of every image at VLEN=%d\n" % W.vlen)
        for c in cells:
            p = os.path.join(W.res, "logs", c["name"] + ".assertions.log")
            if os.path.isfile(p):
                f.write("== %s\n%s" % (c["name"], open(p).read()))
    cov = os.path.join(W.res, "coverage", "width.txt")
    os.makedirs(os.path.dirname(cov), exist_ok=True)
    tot = collections.Counter()
    with open(cov, "w") as f:
        f.write("# functional coverage of VLEN=%d: per-image status, gates and RTL counter totals\n" % W.vlen)
        for c in cells:
            f.write("%-8s %-20s %-6s %s%s\n" % (
                c["status"], c["name"], c["variant"], ",".join(c.get("gates") or []) or "-",
                "".join(" %s=%s" % (g, "scoped" if "scoped_rtl_sim" in v else v["status"])
                        for g, v in sorted((c.get("gate_status") or {}).items()))))
            for k, v in (c.get("counters") or {}).items():
                tot[k] += v
        f.write("# counter totals: %s\n" % dict(tot))
    arts += [W.art(W.res, alog, "assertion_log", "RTL assertion summary, all images"),
             W.art(W.res, cov, "coverage_log", "functional coverage summary, all images")]
    rec = dict(
        base, run_id="p2-cf-%d-width-%s" % (W.vlen, compact(order["last_run_end_utc"] or now())), test_id="TT-07",
        cell_id="%s/CF" % W.cf["id"], timestamp_utc=order["last_run_end_utc"] or now(), environment="rtl_sim",
        runtime_mode="bare_metal", status=status, gates=WIDTH_GATES,
        gate_status={g: dict(status="NOT_RUN", scoped_rtl_sim=status, reason=SCOPED_NOTE) for g in SCOPED_GATES
                     if g.startswith("IT-")},
        workload=dict(shape=dict(op="data_movement", dims={"images": len(cells)}), layout="bare-metal image suite",
                      precision="int64 / raw bits; fp16 workloads judged in their own receipts", seed=None,
                      input_sha256=None, output_sha256=None, binary_sha256=W.sim_sha,
                      binary_note="the executable of a width receipt is the CF simulator (build_receipt.json)",
                      images={c["name"]: os.path.relpath(c["receipt"], W.res) for c in cells}),
        execution=dict(argv=["bash", "scripts/flows/rtl_cf.sh", str(W.vlen)], cwd=ROOT, timeout_s=None,
                       timeout_scope="per_launch", exit_code=0 if status == "PASS" else 1,
                       start_utc=order["first_run_start_utc"], end_utc=order["last_run_end_utc"], run_order=order),
        correctness=dict(oracle="conjunction of the cell receipts' oracles (archmodel replay, FP64 numerics, bitwise "
                                "BL/CF pairing)", tolerances=numerics.exact_policy(), atol=0.0, rtol=0.0,
                         norm_error=0.0, nan_inf_count=0, failing_elements=len(fails),
                         tolerance_detail="width verdict = every cell receipt PASS; the workload receipts carry their "
                                          "own SW-009 policy and metrics",
                         checksums={c["name"]: sha256(c["receipt"]) for c in cells},
                         verdict="PASS" if status == "PASS" else "FAIL",
                         vlenb_check=dict(expected=W.vlen // 8, observed=W.vlen // 8 if status == "PASS" else None)),
        measurements=dict(cycles=sum(c.get("sim_cycles") or 0 for c in cells), duration_s=round(sum(
            c.get("wall_s") or 0 for c in cells), 1), clock_hz=None, gflops=None, bandwidth_gbps=None,
            counters={k: tot.get(k, 0) for k in COUNTER_KEYS}, repetition_index=0, roi="all images"),
        artifacts=arts, blockers=blockers if status != "PASS" else [])
    rec["config"]["spm_ways"] = MAX_SPM_WAYS
    write(path, rec, errors)
    return dict(status=status, receipt=path)


def judge_gate(W, cells, gate):
    """One gate: its oracle-checked cases (verdicts/<image>.json) and its RTL evidence (evidence_of).
    FAIL = a case or a present counter fails; NOT_RUN = no case ran; BLOCKED = the cases pass but the simulated RTL has
    no register that could give the required evidence."""
    cases, images, compared = {}, [], 0
    for image, prefix in GATE_CASES.get(gate, [("cf_bridge", gate + "/")]):
        cell = next(x for x in cells if x["name"] == image)
        ver = os.path.join(W.res, "verdicts", image + ".json")
        for k, v in ((load(ver).get("cases") if os.path.isfile(ver) else None) or {}).items():
            if k.startswith(prefix):
                cases[k] = v.get("verdict") if cell["status"] == "PASS" else "FAIL"
                compared += v.get("compared") or 0
                if image not in images:
                    images.append(image)
    ev = evidence_of(W, gate)
    functional = "NOT_RUN" if not cases else "PASS" if all(v == "PASS" for v in cases.values()) else "FAIL"
    status = functional
    if functional == "PASS" and any(e["state"] == "below_minimum" for e in ev):
        status = "FAIL"
    elif functional == "PASS" and any(e["state"] == "absent" for e in ev):
        status = "BLOCKED"
    return dict(status=status, cases=cases, functional=functional, rtl_evidence=ev,
                oracle_evidence=dict(verdicts=["verdicts/%s.json" % i for i in images], compared=compared))


def evidence_text(v):
    out = "oracle: %d comparisons in %s" % (v["oracle_evidence"]["compared"],
                                            "+".join(v["oracle_evidence"]["verdicts"]) or "-")
    for e in v["rtl_evidence"]:
        out += "; %s %s (>= %d needed)" % (e["counter"], "ABSENT from the RTL" if e["value"] is None else
                                          "= %d" % e["value"], e["minimum"])
    return out


def gate_blockers(per, status):
    """Blockers of a gate cell: one for failing gates, one per BLOCKED gate (what is missing, where the RTL rules it
    out)."""
    if status == "PASS":
        return []
    out = []
    bad = ["%s %s" % (g, v["status"]) for g, v in per.items() if v["status"] in ("FAIL", "NOT_RUN")]
    if bad:
        out.append(dict(reason="gates not passing: %s" % ", ".join(bad),
                        prerequisite="every case PASS and every RTL counter at its minimum",
                        evidence="correctness.orderings; the image receipts", next_action="see the image receipts"))
    where = "; ".join("%s:%d-%d (%s)" % (p, lo, hi, why) for p, lo, hi, _, why in BLOCKER_CITATIONS)
    for g, v in per.items():
        if v["status"] == "BLOCKED":
            absent = ["%s (%s)" % (e["counter"], e["meaning"]) for e in v["rtl_evidence"] if e["state"] == "absent"]
            out.append(dict(reason="%s: the cases pass functionally, but the RTL cannot give the required evidence: %s"
                                   % (g, "; ".join(absent)), prerequisite=BLOCKER_PREREQUISITE, evidence=where,
                            next_action="implement the paired-LSQ bridge coordinator and the monitors, rebuild the five "
                                        "CF simulators, requalify 128 -> 2048"))
    return out


def gate_receipt(W, cells, cell, errors):
    """Receipt of a gate cell (GATE_CELLS): TT-08 over O-01..O-12, V-016, ISA-10. FAIL > NOT_RUN > BLOCKED > PASS."""
    spec = GATE_CELLS[cell]
    path = os.path.join(W.res, spec["file"])
    rdir = os.path.dirname(path)
    rb = load(next(x for x in cells if x["name"] == spec["image"])["receipt"])
    per = {g: judge_gate(W, cells, g) for g in spec["gates"]}
    if "O-09" in per:
        per["O-09"].update(o09_evidence(W))
        if per["O-09"]["status"] == "PASS" and not per["O-09"]["progress"]["met"]:
            per["O-09"]["status"] = "FAIL"
    have = {v["status"] for v in per.values()}
    status = next(x for x in ("FAIL", "NOT_RUN", "BLOCKED", "PASS") if x in have)
    used = {i for g in spec["gates"] for i, _ in GATE_CASES.get(g, [])} | {
        e[0] for g in spec["gates"] for e in GATE_EVIDENCE.get(g, [])}
    images = [spec["image"]] + sorted(used - {spec["image"]})
    arts = []
    for i in images:
        x = next(y for y in cells if y["name"] == i)
        arts.append(W.art(rdir, x["receipt"], "receipt", "%s receipt" % i))
        for f, kind, desc in (("verdicts/%s.json" % i, "oracle_verdict", "oracle verdict per case"),
                              ("counters/%s.json" % i, "counters", "register report of the run (cnt_*)"),
                              ("logs/%s.assertions.log" % i, "assertion_log", "RTL assertion summary of the run")):
            if os.path.isfile(os.path.join(W.res, f)):
                arts.append(W.art(rdir, os.path.join(W.res, f), kind, "%s: %s" % (i, desc)))
    cov = os.path.join(W.res, "coverage", os.path.splitext(os.path.basename(path))[0] + ".txt")
    with open(cov, "w") as f:
        f.write("# %s coverage of VLEN=%d: status, oracle-checked cases, evidence\n# BLOCKED = the cases pass, but the "
                "simulated RTL has no register that could show the required behavior\n" % (spec["test_id"], W.vlen))
        for g, v in per.items():
            f.write("%-8s %s cases=%s evidence=[%s]\n" % (v["status"], g, ",".join(sorted(v["cases"])) or "-",
                                                         evidence_text(v)))
        if "BLOCKED" in have:
            f.write("# blocked by: %s\n" % "; ".join("%s:%d-%d" % x[:3] for x in BLOCKER_CITATIONS))
        if "O-09" in per:
            f.write("# O-09 progress (cycles): %s\n" % per["O-09"]["progress"])
    arts.append(W.art(rdir, cov, "coverage_log", "gate coverage: cases + RTL evidence"))
    exe = rb.get("execution") or {}
    rec = dict(
        common(W, "CF", classification(W.vlen, "directed"), exe.get("git") or dict(parent=W.prov.get("parent"))),
        run_id="p2-cf-%d-%s-%s" % (W.vlen, cell.lower(), compact(rb.get("timestamp_utc") or now())),
        test_id=spec["test_id"], cell_id=identity(W.vlen, cell)["cell_id"],
        timestamp_utc=rb.get("timestamp_utc") or now(), environment="rtl_sim", runtime_mode="bare_metal", status=status,
        gates=[g for g, v in per.items() if v["status"] == "PASS"] + (
            ["TT-08"] if cell == "ordering" and status == "PASS" else []),
        gate_status={g: dict(status=v["status"]) for g, v in per.items() if v["status"] != "PASS"},
        workload=dict(shape=dict(op="data_movement", dims={"gates": len(per)}), layout="directed cases of %s" % (
            ", ".join(images)), precision="raw bits", seed=None, input_sha256=rb["workload"].get("input_sha256"),
            output_sha256=rb["workload"].get("output_sha256"), binary_sha256=rb["workload"].get("binary_sha256")),
        execution={k: exe.get(k) for k in ("argv", "cwd", "timeout_s", "exit_code", "start_utc", "end_utc")},
        correctness=dict(oracle=(rb.get("correctness") or {}).get("oracle"), tolerances=numerics.exact_policy(),
                         atol=0.0, rtol=0.0, norm_error=0.0, nan_inf_count=0,
                         failing_elements=sum(v["status"] == "FAIL" for v in per.values()),
                         checksums=(rb.get("correctness") or {}).get("checksums"),
                         # RESULT_SCHEMA has no BLOCKED verdict: the cell's required evidence was not obtained
                         verdict=status if status in ("PASS", "FAIL") else "NOT_RUN", orderings=per,
                         verdict_note="a gate is PASS only on its oracle-checked cases AND its RTL evidence; "
                                      "`functional` is the cases alone (bridges run one at a time in this RTL)"),
        measurements=dict(cycles=None, duration_s=None, clock_hz=None, gflops=None, bandwidth_gbps=None,
                          counters=(rb.get("measurements") or {}).get("counters"), repetition_index=0,
                          roi="%s directed cases" % ", ".join(images)),
        artifacts=arts, blockers=gate_blockers(per, status))
    rec["config"]["spm_ways"] = MAX_SPM_WAYS
    write(path, rec, errors)
    return dict(status=status, receipt=path, gates={g: v["status"] for g, v in per.items()})


def publish_width(vlen, errors):
    W = Width(vlen)
    for d in ("receipts", "logs", "verdicts", "dumps", "counters", "coverage"):
        os.makedirs(os.path.join(W.res, d), exist_ok=True)
    build = build_receipt(W, errors)
    cells = [test_receipt(W, t, errors) for t in W.tests]
    order = run_order(W, cells)
    width = width_receipt(W, build, cells, order, errors)
    gate_cells = {k: gate_receipt(W, cells, k, errors) for k in GATE_CELLS}
    if errors:
        return W, None
    agg_path = os.path.join(W.res, WIDTH_AGG)
    doc = aggregate(W.res, [vlen], "qualification_summary",
                    "Phase-2 CacheFlex RTL qualification at VLEN=%d (%s): build_only, width receipt, gate cells "
                    "(TT-08, V-016, ISA-10), every image cell (directed CF suites; sampled / scaled GEMM W1-W7 and "
                    "A2048 attention, CF and BL) and the canonical workload runs; detail in %s" % (
                        vlen, W.cf["id"], WIDTH_DETAILS))
    write_json(agg_path, doc)
    errors += ["%s: %s" % (WIDTH_AGG, e) for e in CR.validate_aggregate_file(
        agg_path, required_scope=scope([vlen]))]
    details = dict(details_schema="phase2-cf-details/2", aggregate=binding(agg_path, W.res), vlen=vlen,
                   width_receipt=dict(path="manifest.json", sha256=sha256(width["receipt"]), status=width["status"]),
                   build=dict(path="build_receipt.json", sha256=sha256(build["receipt"]), status=build["status"]),
                   gate_cells={k: dict(path=GATE_CELLS[k]["file"], sha256=sha256(g["receipt"]), status=g["status"],
                                       gates=g["gates"]) for k, g in gate_cells.items()},
                   totals=doc["totals"],
                   run_order=order,
                   cells={c["name"]: {k: v for k, v in c.items() if k != "receipt"} for c in cells},
                   inputs=dict(simulator_sha256=W.sim_sha, bl_simulator_sha256=W.bl_sim_sha,
                               bl_build_receipt=dict(path=os.path.relpath(W.bl_build[0], W.res),
                                                     sha256=W.bl_build[1]) if W.bl_build else None,
                               provenance=W.prov, test_manifest_sha256=sha256(
                                   os.path.join(W.w, "tests", "tests_manifest.json"))),
                   generated_utc=now())
    write_json(os.path.join(W.res, WIDTH_DETAILS), details)
    return W, width


def publish_summary(errors):
    path = os.path.join(RES_ROOT, SUMMARY)
    doc = aggregate(RES_ROOT, VLENS, "qualification_summary",
                    "Phase-2 CacheFlex RTL qualification, every width 128 -> 2048 (G3): per width the build_only and "
                    "width receipts, the gate cells (TT-08 O-01..O-12, V-016, ISA-10), the image cells and the "
                    "canonical workload runs (unscaled W1-W7, full-T A2048 / A4096 / A256H2). A row without a receipt "
                    "is NOT_RUN")
    write_json(path, doc)
    errors += ["%s: %s" % (SUMMARY, e) for e in CR.validate_aggregate_file(path, required_scope=scope(VLENS))]
    widths = {}
    for v in VLENS:
        d = os.path.join(RES_ROOT, "vlen_%d" % v)
        m = os.path.join(d, "manifest.json")
        if not os.path.isfile(m):
            widths[v] = dict(status="NOT_RUN", manifest=None, ordering_status="NOT_RUN", gates={})
            continue
        gates = {}
        for c in GATE_CELLS.values():
            gates.update({g: o["status"] for g, o in load(os.path.join(d, c["file"]))["correctness"][
                "orderings"].items()})
        widths[v] = dict(status=load(m)["status"], manifest=dict(path=os.path.relpath(m, RES_ROOT), sha256=sha256(m)),
                         ordering_status=load(os.path.join(d, GATE_CELLS["ordering"]["file"]))["status"], gates=gates)
    # G3 is PASS only when every row is; otherwise the rows that keep it open, by status and cell
    open_ = {}
    for e in doc["entries"]:
        if e["status"] != "PASS":
            parts = e["cell_id"].split("/")     # <workload>/<variant>/vlen<N> or <profile>/<variant>/<cell>
            what = "%s %s" % (e["test_id"], parts[0] if e["test_id"] in ("IT-113", "IT-114") else
                              "/".join(parts[2:]) or "width")
            open_.setdefault(e["status"], {}).setdefault(what, []).append("%s/%d" % (e["variant"], e["vlen_bits"]))
    ordering = [w["gates"].get(o) for w in widths.values() for o in ORDERING_IDS]
    mech = "PASS" if all(x == "PASS" for x in ordering) else "FAIL" if "FAIL" in ordering else "BLOCKED"
    write_json(os.path.join(RES_ROOT, SUMMARY_DETAILS),
               dict(details_schema="phase2-cf-details/2", aggregate=binding(path, RES_ROOT), widths=widths,
                    g3_status="OPEN" if open_ else "PASS",
                    g3_note="G3 is PASS only when every row of the aggregate is PASS (SPEC.md section 7; "
                            "VERIFICATION_SPEC.md section 6 aggregates); g3_open lists the rows that are not",
                    g3_open=open_,
                    cacheflex_mechanism_equivalent=dict(
                        status=mech, rule="VERIFICATION_SPEC.md section 3: O-01..O-12 all PASS on the OoO dual-LSQ",
                        open_requirement=None if mech == "PASS" else dict(
                            id="HW-009..010", missing=BLOCKER_PREREQUISITE,
                            evidence=["%s:%d-%d: %s" % (p, lo, hi, why) for p, lo, hi, _, why in BLOCKER_CITATIONS])),
                    scoped_workloads=SCOPED_NOTE, totals=doc["totals"], generated_utc=now()))


def invalidate(vlen):
    """Remove every mutable receipt / aggregate an in-place rerun of `vlen` makes stale: the summary first, then
    the widths >= vlen (a wider width's run-order record names this width's width receipt), widest first, each
    width's aggregate and details before its receipts."""
    for f in (SUMMARY, SUMMARY_DETAILS):
        p = os.path.join(RES_ROOT, f)
        if os.path.exists(p):
            os.remove(p)
    for v in sorted((x for x in VLENS if x >= vlen), reverse=True):
        d = os.path.join(RES_ROOT, "vlen_%d" % v)
        if not os.path.isdir(d):
            continue
        for f in (WIDTH_AGG, WIDTH_DETAILS, "manifest.json"):
            if os.path.exists(os.path.join(d, f)):
                os.remove(os.path.join(d, f))
        shutil.rmtree(d)


def archive(W, out_root):
    """Immutable copy of the published width under <out_root>/<date>/<run_id>/<profile>/ (BUILD_REPRO section 4). An
    existing archive is never modified: identical contents are kept, a republication of the same runs with other
    receipts goes to <run_id>-r2, -r3, ..."""
    man = load(os.path.join(W.res, "manifest.json"))
    files = {}
    for dp, _, fn in os.walk(W.res):
        for f in fn:
            files[os.path.relpath(os.path.join(dp, f), W.res)] = os.path.join(dp, f)
    sums = {k: sha256(v) for k, v in sorted(files.items())}
    rev = 1
    while True:
        dst = os.path.join(out_root, man["timestamp_utc"][:10], man["run_id"] + ("" if rev == 1 else "-r%d" % rev),
                           man["build_profile"])
        if not os.path.isdir(dst):
            break
        meta = os.path.join(dst, "archive.json")
        if os.path.isfile(meta) and load(meta).get("files") == sums:
            return dst
        rev += 1
    for k, v in files.items():
        copy(v, os.path.join(dst, k))
    with open(os.path.join(dst, "SHA256SUMS"), "w") as f:
        f.writelines("%s  %s\n" % (h, k) for k, h in sums.items())
    write_json(os.path.join(dst, "archive.json"), dict(source="results/phase2/vlen_%d" % W.vlen, files=sums,
                                                         archived_utc=now(), git=git("rev-parse", "HEAD")))
    for dp, _, fn in os.walk(dst):
        for f in fn:
            os.chmod(os.path.join(dp, f), stat.S_IRUSR | stat.S_IRGRP | stat.S_IROTH)
    return dst


def print_status():
    """Read-only gate report of the published results/phase2 tree (scripts/check_rtl.sh); exit 1 when the summary is
    not published (an empty / invalidated results/phase2 never reads as a clean status)."""
    det = os.path.join(RES_ROOT, SUMMARY_DETAILS)
    if not os.path.isfile(det):
        print("[phase2] results/phase2 not published (no %s): G3 / TT-06..08 / BUILD-03..04 (CF) NOT_RUN" %
              SUMMARY_DETAILS)
        return 1
    d = load(det)
    for v in VLENS:
        w = d["widths"].get(str(v)) or {}
        bad = ["%s %s" % (g, x) for g, x in (w.get("gates") or {}).items() if x != "PASS"]
        print("[phase2] VLEN=%-4d %s width receipt (TT-07) %s, ordering (TT-08) %s%s" % (
            v, PROFILES[(v, "CF")]["id"], w.get("status", "NOT_RUN"), w.get("ordering_status", "NOT_RUN"),
            " [%s]" % ", ".join(bad) if bad else ""))
    for st, rows in sorted(d["g3_open"].items()):
        print("[phase2] %s at rtl_sim: %s" % (st, "; ".join(sorted(rows))))
    print("[phase2] totals %s; CACHEFLEX_MECHANISM_EQUIVALENT %s; G3 (RTL functional, 128 -> 2048) %s" % (
        d["totals"], d["cacheflex_mechanism_equivalent"]["status"], d["g3_status"]))
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--vlen", type=int, choices=VLENS)
    ap.add_argument("--invalidate", type=int, choices=VLENS)
    ap.add_argument("--summary-only", action="store_true")
    ap.add_argument("--archive", action="store_true")
    ap.add_argument("--out-root", default=os.environ.get("CF_OUT_ROOT") or os.path.join(ROOT, "out"))
    ap.add_argument("--status", action="store_true", help="print the published gate status (read-only)")
    a = ap.parse_args(argv)
    if a.status:
        return print_status()
    errors = []
    if a.invalidate:
        invalidate(a.invalidate)
        print("[make_receipts] invalidated results/phase2 for VLEN >= %d and the summary" % a.invalidate)
        return 0
    status = None
    if a.vlen:
        invalidate(a.vlen)
        W, width = publish_width(a.vlen, errors)
        status = width and width["status"]
        if errors:
            for e in errors:
                print("[make_receipts] ERROR " + e, file=sys.stderr)
            return 2
        if a.archive:
            print("[make_receipts] archived to %s" % archive(W, a.out_root))
    publish_summary(errors)
    for e in errors:
        print("[make_receipts] ERROR " + e, file=sys.stderr)
    if errors:
        return 2
    if a.vlen:
        print("[make_receipts] VLEN=%d width receipt %s (results/phase2/vlen_%d/manifest.json)" % (
            a.vlen, status, a.vlen))
        return 0 if status == "PASS" else 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
