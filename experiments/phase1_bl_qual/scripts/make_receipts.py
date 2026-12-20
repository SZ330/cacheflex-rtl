#!/usr/bin/env python3
"""Emit RESULT_SCHEMA (VERIFICATION_SPEC.md section 6) receipts for one qualified VLEN.

  make_receipts.py --vlen N [--out $P1_OUT] [--res results/phase1]

Inputs: $P1_OUT/vlen_N (build products, timing, test manifest, dumps) and
results/phase1/vlen_N/{run_results.json,verdicts/,logs/}. Outputs under
results/phase1/vlen_N/ (every receipt validated with contracts/cfcontracts,
artifact paths relative to the receipt's directory, fail closed):

  manifest.json         width receipt, full-RVV verdict (CPU-02/TT-03|TT-04)
  core_subset.json      width receipt, kernel-required core subset only
  build_receipt.json    build_only receipt (elaboration -> simulator)
  receipts/<test>.json  one rtl_sim receipt per test (status = full-RVV verdict
                        of that test; the core verdict is in `qualification`)
  qualification.json    cforacle-aggregate/1 qualification summary of the width's
                        14 cells (p1agg.py; built and checked by the landed
                        validator tests/oracle/cforacle/receipts.py)
  qualification.details.json  the width's per-test detail, gaps and SYS-22
                        record; binds qualification.json (aggregate) and lists
                        the path and SHA-256 of every receipt and the run record
                        it was derived from (inputs)
  logs/<test>.assertions.log, coverage/<test>.txt, logs/build_*.log.gz, ...

Verdict levels (owner rulings SPE-113..116, manager directives):
  full RVV  - every core and ext check passes (CPU-02/TT-03|TT-04). FAIL at every
              width while any baseline gap is open; the G1 full-RVV qualification
              gate stays OPEN (G1_STATUS).
  core      - 100% of core checks pass; reported separately in core_subset.json,
              classification FUNCTIONAL_SUBSET (512..2048) or DIAGNOSTIC_BRINGUP
              (128/256), with every excluded (ext) check reconciled against a
              baseline gap and its causal evidence (BASELINE_GAPS). It does not
              close G1.
  Widths run after a width whose full-RVV verdict is FAIL are diagnostic
  characterization only (sys22.run_mode).

Rerun hygiene (SPE-149/150): the build cache and run record are opened first; a
missing input, or a run record made after another width N-1 manifest.json than the
current one (SYS-22), refuses the reissue (exit 2) before anything is removed. Then
run_suite.invalidate removes the parent aggregates, every wider width's receipts and
run records (their SYS-22 record names this width's manifest.json) and this width's
receipts, widest first and each file only after the files that name it, so a process
killed at any point leaves no receipt bound to a removed one. An aborted reissue
removes its partial receipt set and publishes nothing; otherwise the aggregates are
regenerated (make_report.py) and the exit status is non-zero if check_results.py
rejects the tree. A test without a run record (left out of a --tests run) gets a
NOT_RUN receipt that credits no execution. qualification.json records the path
and SHA-256 of every receipt it summarizes (source_receipts) and
qualification.details.json those of its inputs;
  make_receipts.py --vlen N --rebind-only
republishes both from the receipts present without rewriting any receipt (it also
converts a width published in the pre-cforacle layout, where qualification.json was
the single detailed document, keeping its content as the details).
"""
import argparse
import collections
import datetime
import glob
import gzip
import hashlib
import json
import os
import platform
import re
import shutil
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
P1_DIR = os.path.dirname(HERE)
ROOT = os.path.dirname(os.path.dirname(P1_DIR))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(ROOT, "contracts"))
from run_suite import (ALL_TESTS, CONFIGS, GEN_TESTS, RES_ROOT, WIDTHS, invalidate,  # noqa: E402
                       publish_aggregates, remove_aggregates, sha256)
import p1agg  # noqa: E402
from cfcontracts import minischema  # noqa: E402
from cfcontracts.receipt import validate_receipt  # noqa: E402
from cfcontracts.registry import GENERATED_DIR, REGISTRY_PATH, load_registry  # noqa: E402

REG = load_registry()
SCHEMA = json.load(open(os.path.join(GENERATED_DIR, "result_receipt.schema.json")))
PROFILE = {p["vlen_bits"]: p for p in REG["hardware_profiles"]["profiles"] if p["mode"] == "BL"}
FIRTOOL = "/workspace/local_tools/firtool-1.99.1/bin/firtool"

# test -> (spec gates, description, workload.shape op, precision)
TEST_INFO = {
    "scalar": (["TT-02"], "scalar smoke: RV64IM ALU, RV64D FPU, loads/stores/AMO, CSRs, scalar traps; "
               "Zfhmin probe (info)", "data_movement", "int64, fp64"),
    "vcfg": (["SIM-T01", "SIM-T02", "IT-102"], "vlenb == VLEN/8, misa.V, vsetvl/vsetivli rules, vill, smoke",
             "data_movement", "int"),
    "traps": (["SIM-T03", "IT-108"], "precise vector illegal-instruction and memory-fault traps "
              "(mcause/mepc/mtval/vstart), post-trap liveness", "data_movement", "int32"),
    "arith_int": (["SIM-T01", "SIM-T03", "CPU-02", "CPU-04"], "full-register RVV integer arithmetic, compares, "
                  "reductions, mask ops, permutes; random vl/mask/vta/vma; LMUL mf2..m4", "elementwise",
                  "int8, int16, int32, int64"),
    "arith_div": (["CPU-02"], "integer vdiv/vdivu/vrem/vremu (ext tier, own bounded image)", "elementwise",
                  "int8, int64"),
    "arith_fp": (["SIM-T02", "TT-05", "CPU-02"], "FP16 (and FP32/FP64) arithmetic, FMA family, compares, "
                 "reductions, div/sqrt, vf forms", "elementwise", "fp16 (fp32, fp64)"),
    "strip": (["CPU-04", "SIM-T03"], "stripmined loops over odd lengths at LMUL mf2/1/2/4, vl == 0",
              "elementwise", "int8..int32, fp16, fp32"),
    "vmem": (["TT-05", "CPU-04"], "unit/strided/indexed/segment/whole-register/mask loads and stores with "
             "masks/tails, plus streaming backpressure kernels", "data_movement", "int8..int64"),
    "vstart": (["HW-SAFE-01.3 (diagnostic)"], "vstart != 0 restart probes (unmasked/masked stores, loads, "
               "arithmetic); diagnostic, not part of the core subset", "data_movement", "int8..int64"),
    "vload_lmul8": (["TT-05"], "directed unit-stride vle8..64 into full m8/m4 groups at source line offsets "
                    "0/2/8/64, vl = VLMAX and VLMAX-1, readback via vs8r/vs4r and per-register vse8",
                    "data_movement", "int8..int64"),
    "vlse_directed": (["TT-05"], "directed strided loads vlse8..64: strides +-1/2/4/64, -32/-63/-65/-128, vl "
                      "sweep, each target after a stride-64 prime (stale-data attribution)", "data_movement",
                      "int8..int64"),
}

# tests whose oracle reads generated case/pool files (<test>_cases.json)
GEN_INPUT_TESTS = ("scalar",) + GEN_TESTS

TIER_RULE = ("core/ext per owner rulings SPE-113..116: ext = integer vdiv*/vrem* (arith_div), SEW=8 "
             "slide/gather with vl > 256, negative-stride vlse/vsse, LMUL=8 with vl > 256, FP at SEW=8, misaligned "
             "vle32 (upstream LoadGen RTL assertion); vstart != 0 probes are diagnostic; everything else is core "
             "(indexed, segment and fault-only-first loads included)")

G1_STATUS = ("G1 (SPEC.md section 7) full-RVV qualification gate: OPEN at every width. The ext-tier failures are real "
             "supplied-BL RTL failures (BASELINE_GAPS: negative-stride vlse/vsse, misaligned vle32, LMUL=8 loads with "
             "vl > 256 corrupting data at 512/1024, integer divide, SEW=8 permutes past element 255, FP at SEW=8), "
             "not waived. The core-subset receipt reports the kernel-required subset separately and does not close "
             "G1")

# Baseline gaps the core subset excludes, with their causal evidence (paths relative to results/phase1/vlen_N).
BASELINE_GAPS = [
    dict(id="BL-GAP-NEG-STRIDE", excluded="vlse*/vsse* with a negative stride (vmem stride<0 rows, vlse_directed "
                                          "negative-stride targets)",
         trigger="vlse with stride < 0: |stride| >= 32 B reads (nearly) all zeros at every width; smaller negative "
                 "strides return zeros, the preceding load's data or other values for elements more than ~256 B "
                 "below the base (per-element zero/stale/other classification in verdicts/vlse_directed.json); "
                 "negative-stride vsse shares the strided address path and is excluded with it",
         rtl_site="none fires (silent data corruption); RTL line localization in the Ocelot strided-load path is "
                  "open (Phase 2, G3)",
         tests=["vlse_directed", "vmem"],
         evidence=["verdicts/vlse_directed.json", "logs/vlse_directed.log", "verdicts/vmem.json", "logs/vmem.log"]),
    dict(id="BL-GAP-LMUL8-VL256", excluded="LMUL=8 accesses with vl > 256 (vmem m8 rows, vload_lmul8 vl > 256)",
         trigger="unit-stride vle with LMUL=8, vl > 256 and a base not 8-byte aligned: the registers whose first "
                 "element index is >= 320 keep their first 8 - (base mod 8) bytes stale (load side: vs8r and "
                 "per-register vse8 readback agree); observed at VLEN 512 and 1024",
         rtl_site="none fires (silent data corruption); RTL line localization in the Ocelot OVI load path is open "
                  "(Phase 2, G3)",
         tests=["vload_lmul8", "vmem"],
         evidence=["verdicts/vload_lmul8.json", "logs/vload_lmul8.log", "verdicts/vmem.json", "logs/vmem.log"]),
    dict(id="BL-GAP-MISALIGNED-VLE32", excluded="traps case 16: vle32.v from a 4-byte-misaligned address",
         trigger="a misaligned vle32 neither completes nor raises a misaligned-access exception",
         rtl_site="LoadGen.sv:870 assertion (loadgen.scala:298) fires",
         tests=["traps"], evidence=["verdicts/traps.json", "logs/traps.assertions.log", "logs/traps.log"]),
    dict(id="BL-GAP-VDIV", excluded="integer vdiv*/vrem* (the arith_div image)",
         trigger="e8 signed results wrong at VLEN 128; pipeline hangs from 256 upward, more cases as VLEN grows "
                 "(e64 included at 2048)",
         rtl_site="hangs trip BOOM's 'Pipeline has hung' watchdog (core.scala:1479); wrong results fire none",
         tests=["arith_div"],
         evidence=["verdicts/arith_div.json", "logs/arith_div.log", "logs/arith_div.assertions.log"]),
    dict(id="BL-GAP-SEW8-PERMUTE", excluded="SEW=8 vslideup/vslidedown/vrgather with vl > 256",
         trigger="wrong results for destination element indices >= 256 (observed at VLEN 2048)",
         rtl_site="none fires", tests=["arith_int"], evidence=["verdicts/arith_int.json", "logs/arith_int.log"]),
    dict(id="BL-GAP-FP-SEW8", excluded="traps case 6: vfadd.vv at SEW=8",
         trigger="a reserved FP element width (SEW=8, no Zvfbf*/Zvfofp8) executes without an illegal-instruction "
                 "exception", rtl_site="none fires (no trap)",
         tests=["traps"], evidence=["verdicts/traps.json", "logs/traps.log"]),
]


def gap_of(t, c):
    """Baseline gap an ext-tier check belongs to (BASELINE_GAPS id)."""
    d = c.get("desc") or ""
    if t == "arith_div":
        return "BL-GAP-VDIV"
    if t == "traps":
        return {6: "BL-GAP-FP-SEW8", 16: "BL-GAP-MISALIGNED-VLE32"}.get(c.get("id"), "UNCLASSIFIED")
    if t == "arith_int":
        return "BL-GAP-SEW8-PERMUTE"
    if t == "vlse_directed" or (t == "vmem" and "stride=-" in d):
        return "BL-GAP-NEG-STRIDE"
    if t == "vload_lmul8" or (t == "vmem" and " m8 " in d):
        return "BL-GAP-LMUL8-VL256"
    return "UNCLASSIFIED"


KNOWN_BL_GAPS = [
    dict(id="BL-GAP-ZVFH-DTS", tier="known_bl_gap",
         gap="the supplied SZ330 Ocelot BL advertises no Zvfh/Zfh/Zfhmin (DTS riscv,isa = "
             "rv64imafdcvZicsr_Zifencei_Zihpm) although the Ocelot VPU executes vector FP16; BOOM's scalar FPU "
             "lacks Zfhmin (flh and fcvt.s.h raise illegal instruction, mcause 2)",
         policy="per MICROARCH_HW_SPEC.md section 1 and OS_LINUX_SPEC.md section 3 (LNX-005..011) ISA strings, DTBs "
                "and -march must not advertise/target zvfh/zfhmin/zfh until Zfhmin is qualified: tests are built "
                "with -march=rv64imafdv and vector FP16 is issued as scoped SEW=16 V encodings",
         evidence=["logs/dts.txt", "verdicts/scalar.json (Zfhmin probe)"]),
    dict(id="BL-GAP-FP-SEW8", tier="ext",
         gap="vfadd.vv at SEW=8 (a reserved FP element width without Zvfbf*/Zvfofp8) executes without raising "
             "an illegal-instruction exception",
         policy="supplied-BL RTL gap, ext tier (owner ruling); see BASELINE_GAPS BL-GAP-FP-SEW8",
         evidence=["verdicts/traps.json case 6"]),
]

INCOMPLETE_NOTE = ("incomplete qualification: {} NOT_RUN (no run record); this width receipt is FAIL until every "
                   "test has run (owner ruling on SYS-08/SYS-22: NOT_RUN tests are never BLOCKED and never make a "
                   "width PASS)")

SYS22_EXCEPTION = ("Advancing to width N+1 after capturing width N's full failure receipt and root-cause "
                   "diagnosis is a Phase-1 supplied-BL diagnostic characterization exception while width N's "
                   "full-RVV G1/TT-03/TT-04 qualification gates remain open (FAIL).")

IMAGE_PROVENANCE = ("source ELF (riscv64-unknown-elf-gcc 13.2.0, two-step compile with fixed object paths: "
                    "byte-reproducible) -> flat image of its PT_LOAD contents at 0x80000000 (objcopy -O binary) -> "
                    "64-bit hex words (scripts/elf2hex.py) -> +loadmem=<hex> +loadmem_addr=80000000 preloads the "
                    "testchipip SimDRAM backing store before reset; the program is started by a TSI (SerialAdapter) "
                    "write of the hart's CLINT MSIP and tohost/fromhost are polled over TSI "
                    "(experiments/phase1_bl_qual/harness/p1_tsi.cc). workload.binary_sha256 = source ELF, "
                    "workload.loaded_image_sha256 = the +loadmem hex actually loaded (measured at every launch). "
                    "Every Phase-1 test is loaded with +loadmem, so every receipt carries both hashes and this "
                    "conversion; no test transfers an ELF directly over TSI (that path would record the ELF "
                    "SHA-256 only).")

COUNTERS_NOTE = ("the supplied BL RTL has no CacheFlex SPM/LSQ hardware or counters: spm_reads, spm_writes and "
                 "spm_bridge_ops are recorded as integer 0, as RESULT_SCHEMA requires for BL variants; the CF > 0 "
                 "counter rule for CF variants is unaffected")

TIMEOUT_POLICY = ("deterministic cycle watchdogs, a timeout after launch is FAIL: +max-cycles per launch, +stall "
                  "cycles without a progress-word change (HANG), BOOM's 8192-idle-cycle 'Pipeline has hung' "
                  "assertion (core.scala:1479), plus a wall-clock guard per launch; a hung or asserting case is "
                  "recorded FAIL and the image is relaunched past it (+poke gen_first / traps_skip)")


def utc(s):
    """ISO-8601 UTC with Z (RESULT_SCHEMA timestamp pattern)."""
    if s is None:
        return None
    if isinstance(s, (int, float)):
        return datetime.datetime.fromtimestamp(s, datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    return s


def now():
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def compact(ts):
    return re.sub(r"[-:]", "", ts or "")[:15] + "Z"


def git(*args, cwd=ROOT):
    return subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True).stdout.strip() or None


def first_line(cmd, match=""):
    try:
        out = subprocess.run(cmd, capture_output=True, text=True)
        lines = [x.strip() for x in (out.stdout or out.stderr).splitlines() if match in x]
        return (lines or ["?"])[0]
    except OSError as e:
        return f"unavailable: {e}"


def tree_sha(files, base):
    h = hashlib.sha256()
    for f in sorted(files):
        h.update(os.path.relpath(f, base).encode() + b"\0" + sha256(f).encode() + b"\n")
    return h.hexdigest()


def concat_sha(paths):
    h = hashlib.sha256()
    for p in paths:
        with open(p, "rb") as f:
            for b in iter(lambda: f.read(1 << 20), b""):
                h.update(b)
    return h.hexdigest()


def gz(src, dst):
    with open(src, "rb") as fi, open(dst, "wb") as raw, \
            gzip.GzipFile(filename="", fileobj=raw, mode="wb", mtime=0) as fo:   # reproducible bytes
        shutil.copyfileobj(fi, fo)


class Width:
    """Width N's build cache ($P1_OUT/vlen_N) and run record. Opened before anything is invalidated:
    a missing or unreadable input raises here, with the results tree untouched."""
    def __init__(self, vlen, out, res_root=RES_ROOT):
        self.vlen, self.cfg = vlen, CONFIGS[vlen]
        self.prof = PROFILE[vlen]
        self.w = os.path.join(out, f"vlen_{vlen}")
        self.res = os.path.join(res_root, f"vlen_{vlen}")
        self.long = f"chipyard.TestHarness.{self.cfg}"
        self.gen = os.path.join(self.w, "generated-src", self.long)
        self.sim = os.path.join(self.w, f"simulator-{self.cfg}")
        self.timing = json.load(open(os.path.join(self.w, "build_timing.json")))
        self.man = json.load(open(os.path.join(self.w, "tests", "tests_manifest.json")))
        self.runs = json.load(open(os.path.join(self.res, "run_results.json")))

    def missing_inputs(self):
        """Build products the receipts hash; [] when all are present."""
        need = [os.path.join(self.gen, self.long + x) for x in (".fir", ".sfc.fir", ".dts", ".l2.json")] + [self.sim]
        return [p for p in need if not os.path.isfile(p)] + \
            ([] if self.timing.get("history") else [os.path.join(self.w, "build_timing.json") + " (no history)"])

    def make_dirs(self):
        for d in ("receipts", "logs", "coverage"):
            os.makedirs(os.path.join(self.res, d), exist_ok=True)

    def art(self, rdir, path, kind, desc):
        return dict(path=os.path.relpath(path, rdir), sha256=sha256(path), kind=kind, description=desc)


def common(W, cls, git0):
    specs = hashlib.sha256()
    for p in sorted(glob.glob(os.path.join(ROOT, "specs_cacheflex", "*.md"))):
        specs.update(open(p, "rb").read())
    cy = os.path.join(ROOT, "3rdparty", "chipyard")
    l2 = json.load(open(os.path.join(W.gen, f"{W.long}.l2.json")))["banks"][0]
    sets = 1 << len(l2["setBits"])
    boom = (git("ls-tree", "HEAD", "generators/boom", cwd=cy) or "").split()
    ocelot_direct = (git("ls-tree", "HEAD", "3rdparty/riscv-ocelot") or "").split()
    return dict(
        schema_version=REG["result_schema"]["version"], classification=cls, architecture="riscv64",
        backend_id="riscv_rvv_baseline", build_profile=W.prof["id"], variant="BL",
        source_revisions=dict(parent=git0.get("parent"), chipyard=git0.get("chipyard"),
                              ocelot=boom[2] if len(boom) > 2 else None, patch_hash=None,
                              ocelot_direct_gitlink=ocelot_direct[2] if len(ocelot_direct) > 2 else None,
                              phase1_scripts_dirty_at_run=git0.get("phase1_scripts_dirty"),
                              receipts_generated_at_parent=git("rev-parse", "HEAD"),
                              patch_note="no Chipyard/BOOM/Ocelot source modified; build-flow adaptations live in "
                                         "experiments/phase1_bl_qual (firtool shim, Verilator flags, harness)"),
        spec_revisions=dict(interface_registry_version=REG["registry"]["registry_version"],
                            interface_registry_sha256=sha256(str(REGISTRY_PATH)), specs_sha256=specs.hexdigest()),
        tools=dict(compiler=W.man.get("gcc"), simulator=first_line(["verilator", "--version"]), vivado_xrt=None,
                   host_os=f"{platform.system()} {platform.release()} {platform.machine()}",
                   firtool=first_line([FIRTOOL, "--version"], "firtool"), chisel="3.5.6 (3rdparty/chipyard/build.sbt)",
                   host_cxx=first_line([os.environ.get("CXX", "g++"), "--version"])),
        vector=dict(VLEN_bits=W.vlen, vlenb=W.vlen // 8, SEW=[8, 16, 32, 64],
                    LMUL=["mf2", "m1", "m2", "m4", "m8"], vl="per case (verdicts/<test>.json)",
                    fp16=dict(vector_fp16="executed as SEW=16 V encodings (vf*.vv/.vf, vfmacc family, vfredosum, "
                                          "vfdiv/vfsqrt)", zvfh_advertised=False, scalar_zfhmin=False),
                    isa_flags=f"-march={W.man.get('march')} -mabi={W.man.get('mabi')}", physical_lanes=None,
                    bus_width_bits=None, dts_isa="rv64imafdcvZicsr_Zifencei_Zihpm"),
        config=dict(l2_ways=l2["ways"], spm_ways=0, clock_hz=None, memory_map=REG["memory_map"]["id"], tiling=None,
                    chipyard_config=W.cfg, supplied_reference_config=W.prof["supplied_reference_config"],
                    l2=dict(kind="InclusiveCache (sifive-cache, Chipyard default)", ways=l2["ways"], sets=sets,
                            line_bytes=l2["blockBytes"], bytes=l2["ways"] * sets * l2["blockBytes"]),
                    dram="0x80000000 + 256 MiB (testchipip SimDRAM); test images use the first 16 MiB",
                    profile_note=f"build_profile {W.prof['id']} is realized by the supplied "
                                 f"{W.prof['supplied_reference_config']} (no separate <id>Config class yet)"),
    )


def counters():
    return dict(spm_reads=0, spm_writes=0, spm_bridge_ops=0, spm_lsq_ops=0)


def validate(path, rec):
    errs = ["schema: " + e for e in minischema.errors(SCHEMA, rec)]
    errs += validate_receipt(rec, REG, base_dir=os.path.dirname(path), expected_environment=rec["environment"])
    return errs


def write(path, rec, errors):
    with open(path, "w") as f:
        json.dump(rec, f, indent=1)
        f.write("\n")
    e = validate(path, rec)
    errors += [f"{os.path.relpath(path, ROOT)}: {x}" for x in e]


# ---------------------------------------------------------------------------
def assertion_log(W, t, r):
    """Per-test RTL assertion summary from every launch's simulator log."""
    path = os.path.join(W.res, "logs", f"{t}.assertions.log")
    lines = [f"# RTL assertion summary: VLEN={W.vlen} test={t} ({len(r['attempts'])} launch(es)); "
             f"Verilator --assert, all SVA/Chisel assertions active"]
    tot = 0
    for i, a in enumerate(r["attempts"]):
        txt = open(a["log"], errors="replace").read()
        msgs = collections.Counter(m.group(0).split("] ", 1)[-1] for m in
                                   re.finditer(r"\[\d+\] %Error: [^\n]*Assertion failed[^\n]*", txt))
        prog = re.findall(r"\[p1\] RTL_ASSERT_PROGRESS[^\n]*", txt)
        tot += sum(msgs.values())
        lines.append(f"launch {i}: log={os.path.basename(a['log'])} verdict={a['verdict']} "
                     f"rtl_errors={a['rtl_errors']} cycles={a['cycles']} pokes={a['pokes']}")
        for m, n in sorted(msgs.items()):
            lines.append(f"  {n:5d} x {m}")
        lines += [f"  {p}" for p in prog[:4]]
        if r.get("rtl_asserts") and msgs:
            pass
    lines.append(f"total assertion failures: {tot}; sites: {r.get('rtl_asserts') or 'none'}")
    with open(path, "w") as f:
        f.write("\n".join(lines) + "\n")
    return path


def coverage_log(W, t, ver):
    """Functional (case) coverage: checks per instruction form x SEW x LMUL x tier with pass/fail counts.
    No RTL code coverage is collected (the simulators are built without Verilator --coverage)."""
    path = os.path.join(W.res, "coverage", f"{t}.txt")
    rows = ver.get("cases") or ver.get("probes") or []
    cnt = collections.Counter()
    for c in rows:
        d = c.get("desc") or c.get("name") or f"{c.get('kind')} e{c.get('sew')} m{c.get('lmul')}"
        key = " ".join(d.split()[:3]) if t != "vstart" else f"{c['kind']} e{c['sew']} m{c['lmul']}"
        st = c.get("status") or c.get("outcome")
        cnt[(c.get("tier", "diag"), key, st)] += 1
    lines = [f"# functional coverage: VLEN={W.vlen} test={t}; {len(rows)} oracle-checked items "
             f"(case/probe rows of verdicts/{t}.json); functional test-case coverage only, no RTL code coverage "
             f"(the simulators are built without Verilator --coverage)",
             "tier  status      n  form"]
    for (tier, key, st), n in sorted(cnt.items()):
        lines.append(f"{tier:5s} {st:10s} {n:3d}  {key}")
    with open(path, "w") as f:
        f.write("\n".join(lines) + "\n")
    return path


def failure_modes(t, ver, r):
    """Concise failure classes of a test's failing rows (for blockers and the readiness matrix)."""
    out = []
    rows = ver.get("cases") or []
    for c in rows:
        if c.get("status") == "PASS" or c.get("tier") == "info":
            continue
        err = (c.get("errors") or [""])[0]
        mode = ("hang" if err.startswith("HANG") else "rtl_assertion" if "assertion" in err.lower()
                else "wrong_result")
        out.append(dict(id=c["id"], tier=c.get("tier"), mode=mode, desc=c.get("desc"), error=err))
    if t == "vstart":
        for p in ver.get("probes") or []:
            if p["outcome"] != "OK":
                out.append(dict(id=p["id"], tier="diag", mode=p["outcome"].lower(),
                                desc=f"{p['kind']} e{p['sew']} m{p['lmul']} vstart={p['vstart']} "
                                     f"({p['byte_off']} B)", error=p.get("detail")))
    return out


def binding_errors(W, t, r, mt, ver):
    """Why this run record cannot back a PASS receipt for the current artifacts (empty: bound).

    A receipt reports the execution in run_results.json, so its hashes come from
    the run record, and the record must still match: the current test image and
    ELF (manifest and file on disk), the image each launch measured when it
    loaded it, the dumps it produced, the oracle exit code, the verdict file the
    runner hashed, and the verdict's own record of the dumps and generated inputs
    it was computed from (VERIFICATION_SPEC section 6: no PASS on a hash mismatch)."""
    errs = list(r.get("stale") or [])
    for k, f in (("elf_sha256", "elf"), ("image_sha256", "hex"), ("bin_sha256", "bin")):
        if r.get(k) is None:
            errs.append(f"run record has no {k}")
        elif r[k] != mt.get(k):
            errs.append(f"{k}: run used {r[k]}, the current manifest has {mt.get(k)} (image rebuilt after the run)")
        elif not os.path.exists(mt[f]) or sha256(mt[f]) != r[k]:
            errs.append(f"{os.path.basename(mt[f])} on disk does not match the run's {k}")
    for i, a in enumerate(r.get("attempts") or []):
        if (a.get("loaded_image_sha256"), a.get("elf_sha256")) != (r.get("image_sha256"), r.get("elf_sha256")):
            errs.append(f"launch {i}: loaded image/ELF {a.get('loaded_image_sha256')}/{a.get('elf_sha256')} "
                        f"!= run record {r.get('image_sha256')}/{r.get('elf_sha256')}")
        if a.get("dump") and (not os.path.exists(a["dump"]) or sha256(a["dump"]) != a.get("dump_sha256")):
            errs.append(f"launch {i}: dump {os.path.basename(a['dump'])} changed or missing since the run")
    errs += list(r.get("image_errors") or [])
    if r.get("oracle_exit_code") != 0:
        errs.append(f"oracle exit code {r.get('oracle_exit_code')}: {r.get('oracle_error')}")
    elif r.get("oracle_error"):
        errs.append(f"oracle: {r['oracle_error']}")
    vf = r.get("verdict_file")
    if not vf or not os.path.exists(vf):
        errs.append("oracle verdict file missing")
    elif sha256(vf) != r.get("verdict_sha256"):
        errs.append("oracle verdict file changed since the run (sha256 differs from the run record)")
    inp = ver.get("inputs") or {}
    bound = [d.get("sha256") for d in inp.get("dumps") or []]
    ran = [a.get("dump_sha256") for a in r.get("attempts") or [] if a.get("dump")]
    if bound != ran:
        errs.append(f"oracle verdict was computed from dumps {bound}, the run produced {ran}")
    gen = os.path.join(W.w, "tests", "gen")
    for n, h in (inp.get("gen") or {}).items():
        if not os.path.exists(os.path.join(gen, n)) or sha256(os.path.join(gen, n)) != h:
            errs.append(f"generated input {n} changed since the oracle ran")
    if t in GEN_INPUT_TESTS and not inp.get("gen"):
        errs.append("oracle verdict does not record its generated case inputs")
    return errs


def test_receipt(W, base, t, r, build_sha, errors):
    rdir = os.path.join(W.res, "receipts")
    path = os.path.join(rdir, f"{t}.json")
    gates, desc, op, prec = TEST_INFO[t]
    mt = W.man["tests"][t]
    if r is None or not r.get("attempts"):
        # not run, or the runner raised before any launch completed (run_suite.runner_error_record):
        # no execution is credited; a runner error is a FAIL cell, never a dropped one
        st = "NOT_RUN" if r is None else "FAIL"
        rec = dict(base, run_id=f"p1-bl-{W.vlen}-{t}-" + ("notrun" if r is None else "runner-error"),
                   test_id=f"P1-BL-{t}", cell_id=f"{W.prof['id']}/BL/{t}",
                   timestamp_utc=now() if r is None else r.get("end_utc") or now(), environment="rtl_sim",
                   runtime_mode="bare_metal", status=st,
                   workload=dict(shape=dict(op=op, dims={}), layout=None, precision=prec, seed=None,
                                 input_sha256=None, output_sha256=None, binary_sha256=None, loaded_image_sha256=None),
                   execution=dict(argv=None, cwd=None, timeout_s=None, exit_code=None, start_utc=None, end_utc=None),
                   correctness=dict(oracle=None, tolerances=None, atol=None, rtol=None, norm_error=None,
                                    checksums=None, verdict=st),
                   measurements=dict(cycles=None, duration_s=None, clock_hz=None, gflops=None, bandwidth_gbps=None,
                                     counters=counters(), repetition_index=0, roi=None),
                   artifacts=[], blockers=[] if r is None else [dict(
                       reason=f"the runner raised before a launch completed: {r.get('error') or r.get('oracle_error')}",
                       prerequisite="a completed launch and a clean oracle run", evidence="run_results.json",
                       next_action="fix the runner error and rerun this test")])
        write(path, rec, errors)
        return dict(status=st, core_status=st if r is None else r.get("core_status") or "FAIL", full_status=st,
                    receipt=path, failures=[],
                    sim_verdict=None if r is None else r.get("sim_verdict"), elf_sha256=None, image_sha256=None,
                    bin_sha256=None, binding_errors=[])
    vf = r.get("verdict_file")
    ver = json.load(open(vf)) if vf and os.path.exists(vf) else {}
    att = r["attempts"]
    bind = binding_errors(W, t, r, mt, ver)
    alog, cov = assertion_log(W, t, r), coverage_log(W, t, ver)
    arts = [W.art(rdir, r["verdict_file"], "oracle_verdict", "oracle verdict (per case/probe)"),
            W.art(rdir, alog, "assertion_log", "RTL assertion summary over all launches"),
            W.art(rdir, cov, "coverage_log", "functional test-case coverage (no RTL code coverage)")]
    ol = os.path.join(W.res, "logs", f"{t}.oracle.log")
    if os.path.exists(ol):
        arts.append(W.art(rdir, ol, "oracle_log", "oracle invocation and summary"))
    arts += [W.art(rdir, a["log"], "sim_log", f"simulator stdout/stderr, launch {i} (argv on line 1)")
             for i, a in enumerate(att)]
    dumps = [a for a in att if a.get("dump")]
    core, full = r["core_status"], r["full_status"]
    status = "PASS" if full == "PASS" else "FAIL"
    blockers = []
    if bind:
        status, full = "FAIL", "FAIL"
        core = "FAIL" if core != "N/A" else core
        blockers.append(dict(reason="run record not bound to the reported artifacts: " + "; ".join(bind[:6]),
                             prerequisite="matching executable, image, dump and verdict hashes",
                             evidence="run_results.json", next_action="rerun this test on the current image"))
    vlenb_obs = vlenb_of(ver, att)
    # a run on another simulator, or one that read the wrong vlenb, backs no verdict: the receipt status, the
    # full-RVV status returned to the width receipts and the core status are all FAIL
    if r.get("simulator_sha256") != build_sha:
        status, full, core = "FAIL", "FAIL", "FAIL"
        blockers.append(dict(reason="run used a different simulator binary than the build receipt",
                             prerequisite="executable hash", evidence=str(r.get("simulator_sha256")),
                             next_action="rerun the suite on the current simulator"))
    if vlenb_obs != W.vlen // 8:
        status, full, core = "FAIL", "FAIL", "FAIL"
        blockers.append(dict(reason=f"vlenb read by the program = {vlenb_obs}, expected {W.vlen // 8}",
                             prerequisite="vlenb == VLEN_bits / 8", evidence=os.path.relpath(r["verdict_file"], rdir),
                             next_action="check the build configuration"))
    fm = failure_modes(t, ver, r)
    if fm and status != "PASS":
        by = collections.defaultdict(list)
        for f in fm:
            by[(f["tier"], f["mode"])].append(f)
        for (tier, mode), fs in sorted(by.items()):
            blockers.append(dict(
                reason=f"{len(fs)} {tier}-tier check(s) {mode}: " + "; ".join(
                    f"#{f['id']} {f['desc']}" for f in fs[:6]) + (" ..." if len(fs) > 6 else ""),
                prerequisite="supplied-BL RTL fix (Phase 2) or owner ruling",
                evidence=os.path.relpath(r["verdict_file"], rdir),
                next_action="root-cause in the Ocelot/BOOM RTL; rerun this test as the regression"))
    nfail = (ver.get("core_fail") or 0) + (ver.get("ext_fail") or 0)

    def passed(tier):
        tot = ver.get(f"{tier}_total")
        return "n/a" if tot is None else f"{tot - (ver.get(f'{tier}_fail') or 0)}/{tot}"
    oc = ver.get("outcome_counts") or {}
    rec = dict(
        base, run_id=f"p1-bl-{W.vlen}-{t}-{compact(r['start_utc'])}", test_id=f"P1-BL-{t}",
        cell_id=f"{W.prof['id']}/BL/{t}", timestamp_utc=r["end_utc"], environment="rtl_sim",
        runtime_mode="bare_metal", status=status, gates=gates,
        qualification=dict(full_rvv_status=full, core_status=core, tier_rule=TIER_RULE,
                           core=passed("core"), ext=passed("ext"),
                           diag=f"{oc.get('OK', 0)}/{sum(oc.values())}" if t == "vstart" else "n/a",
                           outcome_counts=ver.get("outcome_counts"), failures=fm[:64]),
        workload=dict(shape=dict(op=op, dims={"cases": max(1, len(ver.get("cases") or ver.get("probes") or []))}),
                      layout="RVV register groups <-> flat little-endian memory", precision=prec,
                      seed=W.man.get("seed"), description=desc,
                      input_sha256=r.get("image_sha256"),
                      output_sha256=concat_sha([a["dump"] for a in dumps]) if dumps and not bind else None,
                      binary_sha256=r.get("elf_sha256"), loaded_image_sha256=r.get("image_sha256"),
                      flat_bin_sha256=r.get("bin_sha256"), image_provenance=IMAGE_PROVENANCE,
                      hash_source="run record (results/phase1/vlen_N/run_results.json), re-checked against the "
                                  "current manifest, files, per-launch loaded-image hashes, dumps and verdict",
                      binding_errors=bind,
                      cases=ver.get("core_total", 0) + ver.get("ext_total", 0) if "core_total" in ver else None),
        execution=dict(argv=att[0]["argv"], cwd=att[0]["cwd"], timeout_s=att[0]["timeout_s"],
                       exit_code=att[-1]["exit_code"], start_utc=r["start_utc"], end_utc=r["end_utc"],
                       timeout_cycles=att[0]["timeout_cycles"], stall_cycles=att[0]["stall_cycles"],
                       timeout_policy=TIMEOUT_POLICY, sim_verdict=r["sim_verdict"],
                       launches=[dict(argv=a["argv"], start_utc=a["start_utc"], end_utc=a["end_utc"],
                                      verdict=a["verdict"], exit_code=a["exit_code"], cycles=a["cycles"],
                                      rtl_errors=a["rtl_errors"], pokes=a["pokes"], log=os.path.relpath(a["log"], rdir))
                                 for a in att],
                       hang_case_ids=r.get("hang_probe_ids", []), rtl_assert_case_ids=r.get("rtl_assert_probe_ids", [])),
        correctness=dict(oracle=ver.get("oracle", "independent RISC-V/RVV 1.0 architectural model"),
                         tolerances="exact_bitwise", atol=0.0, rtol=0.0, norm_error=0.0,
                         tolerance_detail=ver.get("tolerance", "exact"),
                         checksums=dict(dumps={os.path.basename(a["dump"]): a.get("dump_sha256") for a in dumps},
                                        verdict_sha256=r.get("verdict_sha256"),
                                        oracle_inputs=ver.get("inputs"), oracle_exit_code=r.get("oracle_exit_code")),
                         verdict="PASS" if status == "PASS" else "FAIL",
                         nan_inf_count=0 if status == "PASS" else None,
                         failing_elements=0 if status == "PASS" else None, failing_checks=nfail,
                         fp_metrics=ver.get("fp_metrics"), rtl_assertions=r.get("rtl_asserts", []),
                         vlenb_check=dict(expected=W.vlen // 8, observed=vlenb_obs),
                         nan_inf_note="counted as bit-exact mismatches: NaN/Inf outputs are checked bit-exactly "
                                      "against the oracle (canonical NaN), none outside the oracle's"),
        measurements=dict(cycles=r.get("cycles_total"), duration_s=r.get("wall_s_total"), clock_hz=None, gflops=None,
                          bandwidth_gbps=None, counters=counters(),
                          counters_note=COUNTERS_NOTE,
                          sim_khz=[a.get("khz") for a in att], repetition_index=0,
                          roi="whole program (all launches)"),
        artifacts=arts, blockers=blockers if status != "PASS" else [])
    write(path, rec, errors)
    return dict(status=status, full_status=full, core_status=core, gates=gates, receipt=path,
                core=rec["qualification"]["core"], ext=rec["qualification"]["ext"],
                diag=rec["qualification"]["diag"], failures=fm,
                sim_verdict=r["sim_verdict"], cycles=r.get("cycles_total"), wall_s=r.get("wall_s_total"),
                start_utc=r["start_utc"], end_utc=r["end_utc"], launches=len(att),
                rtl_asserts=r.get("rtl_asserts", []), outcome_counts=ver.get("outcome_counts"),
                elf_sha256=r.get("elf_sha256"), image_sha256=r.get("image_sha256"), bin_sha256=r.get("bin_sha256"),
                binding_errors=bind)


def vlenb_of(ver, attempts):
    """vlenb as read by the program: vcfg's dedicated check, else the dump header written by p1_out_init()."""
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


# ---------------------------------------------------------------------------
def build_receipt(W, base, git0, errors):
    path = os.path.join(W.res, "build_receipt.json")
    st = {k: v for k, v in W.timing.items() if k != "history"}
    logs = []
    for log in sorted(glob.glob(os.path.join(W.w, "logs", "build_*.log"))):
        dst = os.path.join(W.res, "logs", os.path.basename(log) + ".gz")
        gz(log, dst)
        logs.append(dst)
    fa = os.path.join(W.w, "logs", "firtool_argv.log")
    if os.path.exists(fa) and os.path.getsize(fa):
        gz(fa, os.path.join(W.res, "logs", "firtool_argv.log.gz"))
        logs.append(os.path.join(W.res, "logs", "firtool_argv.log.gz"))
    rep = os.path.join(W.gen, f"{W.long}.sfc.anno.fir2.report.txt")
    if os.path.exists(rep):
        shutil.copy(rep, os.path.join(W.res, "logs", "firtool_donttouch_remap_report.txt"))
        logs.append(os.path.join(W.res, "logs", "firtool_donttouch_remap_report.txt"))
    dts = os.path.join(W.res, "logs", "dts.txt")
    shutil.copy(os.path.join(W.gen, f"{W.long}.dts"), dts)
    vfiles = [f for f in glob.glob(os.path.join(W.gen, "gen-collateral", "*")) if f.endswith((".v", ".sv", ".vh", ".svh"))]
    det_p = os.path.join(W.res, "firtool_determinism.json")
    det = json.load(open(det_p)) if os.path.exists(det_p) else None
    shim = os.path.join(P1_DIR, "scripts", "bin", "firtool")
    lowering = dict(
        path=["Chisel 3.5.6 generator (sbt; unmodified Chipyard Makefile `firrtl` target) -> CHIRRTL "
              f"{W.long}.fir (FIRRTL 1.1.0)",
              "Scala FIRRTL compiler -X low (official ENABLE_CUSTOM_FIRRTL_PASS=1 switch) -> Low FIRRTL .sfc.fir",
              "firtool shim scripts/bin/firtool: relabel 'FIRRTL version 1.1.0' -> 2.0.0 in a sibling copy "
              "(.sfc.fir2.fir), drop --dedup/--emit-metadata/--repl-seq-mem-circuit (defaults / removed in "
              "firtool 1.99.1), remap DontTouch targets of flattened aggregates to Low-FIRRTL leaves "
              "(scripts/bin/p1_fix_annos.py)",
              "CIRCT firtool-1.99.1 --split-verilog -> SystemVerilog in gen-collateral/ (lowering options from "
              "Chipyard common.mk: noAlwaysComb, disallowLocalVariables, verifLabels, ...)",
              "Chipyard uniquify-module-names.py + MacroCompiler (unmodified) -> final file lists",
              "Verilator 5.026 --cc (-Wno-ENUMVALUE, --no-timing for the SimJTAG #0.1 delays) -> C++ -> g++ 14"],
        shim=dict(path=os.path.relpath(shim, ROOT), sha256=sha256(shim)),
        anno_fix=dict(path="experiments/phase1_bl_qual/scripts/bin/p1_fix_annos.py",
                      sha256=sha256(os.path.join(P1_DIR, "scripts", "bin", "p1_fix_annos.py"))),
        firtool=dict(path=FIRTOOL, sha256=sha256(FIRTOOL), version=first_line([FIRTOOL, "--version"], "firtool")),
        determinism=det,
        synthesizability=dict(
            evidence_level="lint_elaboration_only",
            note="lint/elaboration-level pre-check only, recorded in a build_only receipt; it is not "
                 "fpga_synthesis evidence (VERIFICATION_SPEC section 4 SIM-001, section 6 environments)",
            evidence=["firtool lowering options target synthesizable SV (noAlwaysComb, disallowLocalVariables); "
                      "simulation-only constructs are guarded by `ifndef SYNTHESIS` in the emitted code",
                      "Verilator 5.026 elaborates and compiles the complete design (lint waivers only: "
                      "ENUMVALUE in Ocelot tt_id.sv; --no-timing for the TestHarness-only SimJTAG delays)"],
            limits="no FPGA/ASIC synthesis run in Phase 1: Vivado synthesis of the same SV is u50-synth-<w> "
                   "(U50-CPU-05 / U50-V07)"))
    build = dict(config=W.cfg, vlen_bits=W.vlen, stages=st, stage_history=W.timing.get("history", []),
                 chirrtl_fir_sha256=sha256(os.path.join(W.gen, f"{W.long}.fir")),
                 sfc_lowfirrtl_sha256=sha256(os.path.join(W.gen, f"{W.long}.sfc.fir")),
                 generated_verilog_tree_sha256=tree_sha(vfiles, os.path.join(W.gen, "gen-collateral")),
                 generated_verilog_files=len(vfiles), dts_sha256=sha256(os.path.join(W.gen, f"{W.long}.dts")),
                 simulator_path=W.sim, simulator_sha256=sha256(W.sim),
                 harness_sha256={os.path.basename(h): sha256(h) for h in sorted(glob.glob(os.path.join(P1_DIR, "harness", "*")))},
                 lowering=lowering)
    ok = all(W.timing.get(s, {}).get("rc") == 0 for s in ("elab", "verilog", "verilate", "compile")) \
        and os.path.exists(W.sim)
    t0 = min(e["start_epoch"] for e in W.timing["history"])
    t1 = max(e["end_epoch"] for e in W.timing["history"])
    arts = [W.art(W.res, p, "build_log" if p.endswith(".gz") else "report", os.path.basename(p)) for p in logs]
    arts.append(W.art(W.res, dts, "dts", "generated device tree (riscv,isa string)"))
    if det:
        arts.append(W.art(W.res, det_p, "determinism_report", "firtool re-run vs build: emitted SV comparison"))
    rec = dict(
        base, run_id=f"p1-bl-{W.vlen}-build-{compact(utc(t0))}", test_id="BUILD-03", gates=["BUILD-03", "TT-04", "CPU-03"],
        cell_id=f"{W.prof['id']}/BL/build", timestamp_utc=utc(t1), environment="build_only", runtime_mode="none",
        status="PASS" if ok else "FAIL",
        workload=dict(shape=None, layout=None, precision=None, seed=None, input_sha256=None, output_sha256=None,
                      binary_sha256=None, simulator_sha256=build["simulator_sha256"]),
        execution=dict(argv=["bash", "experiments/phase1_bl_qual/scripts/build_sim.sh", str(W.vlen)], cwd=ROOT,
                       timeout_s=None, exit_code=0 if ok else 1, start_utc=utc(t0), end_utc=utc(t1),
                       stages={k: dict(start_utc=utc(v["start_epoch"]), end_utc=utc(v["end_epoch"]),
                                       seconds=v.get("first_successful_seconds", v["seconds"]), rc=v["rc"])
                               for k, v in st.items()}),
        correctness=dict(oracle=None, tolerances=None, atol=None, rtol=None, norm_error=None,
                         checksums=dict(generated_verilog_tree_sha256=build["generated_verilog_tree_sha256"]),
                         verdict="NOT_APPLICABLE"),
        measurements=dict(cycles=None, duration_s=round(t1 - t0, 1), clock_hz=None, gflops=None, bandwidth_gbps=None,
                          counters=None, repetition_index=0, roi="build"),
        build=build, artifacts=arts, blockers=[])
    write(path, rec, errors)
    return rec


# ---------------------------------------------------------------------------
def sys22(W):
    """Ordering evidence: this width's build stages and run vs the previous width's."""
    def info(v):
        w = os.path.join(os.path.dirname(W.w), f"vlen_{v}")
        rr = os.path.join(os.path.dirname(W.res), f"vlen_{v}", "run_results.json")
        tm = json.load(open(os.path.join(w, "build_timing.json"))) if os.path.exists(os.path.join(w, "build_timing.json")) else {}
        run = json.load(open(rr)) if os.path.exists(rr) else {}
        hist = tm.get("history", [])
        ok = [e for e in hist if e["rc"] == 0 and not e.get("noop")]
        return dict(vlen=v,
                    build_started_utc=utc(min((e["start_epoch"] for e in hist), default=None)),
                    build_compiled_utc=utc(tm.get("compile", {}).get("end_epoch")),
                    build_last_change_utc=utc(max((e["end_epoch"] for e in ok), default=None)),
                    run_started_utc=run.get("started_utc"), run_finished_utc=run.get("finished_utc"))
    me = info(W.vlen)
    i = WIDTHS.index(W.vlen)
    prev = info(WIDTHS[i - 1]) if i else None
    chk = {}
    if prev:
        chk["build_after_previous_build"] = bool(prev["build_compiled_utc"] and me["build_started_utc"]
                                                 and me["build_started_utc"] >= prev["build_compiled_utc"])
        chk["run_after_previous_run"] = bool(prev["run_finished_utc"] and me["run_started_utc"]
                                             and me["run_started_utc"] >= prev["run_finished_utc"])
    # receipt of the previous width as the runner found it before this width's first run
    inv = W.runs.get("invocations") or [{}]
    pr = inv[0].get("previous_width_receipt")
    if prev:
        chk["previous_width_receipt_captured_before_run"] = bool(pr and pr.get("status"))
    if not prev:
        mode, why = "qualification", "first width of the ascending sequence"
    elif pr and pr.get("status") == "PASS":
        mode, why = "qualification", f"VLEN={prev['vlen']} width receipt was PASS before this run"
    else:
        mode = "diagnostic_characterization_only"
        why = (f"VLEN={prev['vlen']} full-RVV receipt was {pr.get('status') if pr else 'missing'} when this width "
               f"ran: its failure receipt and causal diagnosis were captured first, and its G1/TT-03/TT-04 "
               f"qualification gates stay OPEN")
    return dict(order=WIDTHS, rule="SYS-22 per stage: build N+1 after N's build passed; run N+1's functional suite "
                                   "only after N's run completed (owner ruling)",
                run_mode=mode, run_mode_reason=why, previous_width_receipt_at_run=pr,
                diagnostic_exception=SYS22_EXCEPTION, this_width=me, previous_width=prev, checks=chk,
                note="build_started_utc is the first recorded stage start; harness relinks after the initial "
                     "ascending builds are listed in build_receipt.json stage_history")


def reconcile_excluded(W):
    """Every ext-tier (excluded-from-core) check of this width, mapped to its baseline gap with evidence.

    A gap with no failing check at this width is listed as not triggered here (it stays excluded). Ext checks
    that map to no gap are listed under `unclassified`; any failing one makes the core subset FAIL."""
    rows = collections.OrderedDict()
    for g in BASELINE_GAPS:
        rows[g["id"]] = dict(g, ext_checks=0, ext_failed=0, failing=[], rtl_asserts_observed={},
                             evidence=[dict(path=e, sha256=sha256(os.path.join(W.res, e)))
                                       for e in g["evidence"] if os.path.exists(os.path.join(W.res, e))])
    unclassified = []
    for t in ALL_TESTS:
        r = W.runs["tests"].get(t) or {}
        vf = r.get("verdict_file")
        ver = json.load(open(vf)) if vf and os.path.exists(vf) else {}
        for c in ver.get("cases") or []:
            if c.get("tier") != "ext":
                continue
            g = gap_of(t, c)
            if g not in rows:
                unclassified.append(dict(test=t, id=c.get("id"), desc=c.get("desc"), status=c.get("status")))
                continue
            x = rows[g]
            x["ext_checks"] += 1
            if c.get("status") != "PASS":
                x["ext_failed"] += 1
                x["failing"].append(f"{t}#{c['id']} {c.get('desc')}: {(c.get('errors') or [''])[0]}"[:200])
        for x in rows.values():
            if t in x["tests"] and r.get("rtl_asserts"):
                x["rtl_asserts_observed"][t] = r["rtl_asserts"]
    for x in rows.values():
        x["at_this_width"] = "FAIL" if x["ext_failed"] else ("not triggered" if x["ext_checks"] else "no checks")
        x["failing"] = x["failing"][:24]
    return dict(rule="core subset = all checks minus the ext tier (TIER_RULE); every ext check is assigned to one "
                     "baseline gap below, the vstart != 0 probes are diagnostic and arith_div is ext-only",
                gaps=list(rows.values()), unclassified=unclassified,
                reconciled=not any(u["status"] != "PASS" for u in unclassified))


def width_receipts(W, base_full, base_core, git0, tests, build_rec, errors):
    rdir = W.res
    run = W.runs
    # a test counts only if its receipt itself is PASS (test_receipt keeps full_status == status)
    full_ok = build_rec["status"] == "PASS" and all(tests[t]["status"] == tests[t]["full_status"] == "PASS"
                                                    for t in ALL_TESTS)
    core_tests = [t for t in ALL_TESTS if t not in ("vstart", "arith_div")]
    excluded = reconcile_excluded(W)
    # owner ruling (SYS-08, SYS-22): a test left out of the run stays NOT_RUN in its own receipt and the width is an
    # incomplete qualification: full RVV and core subset FAIL (never PASS, never BLOCKED), naming those tests
    not_run = [t for t in ALL_TESTS if tests[t]["status"] == "NOT_RUN"]
    core_ok = (build_rec["status"] == "PASS" and all(tests[t]["core_status"] == "PASS" for t in core_tests)
               and excluded["reconciled"] and not not_run)
    ext_fail = {t: [f for f in tests[t].get("failures", []) if f["tier"] in ("ext", "diag")]
                for t in ALL_TESTS if tests[t].get("failures")}
    agg_assert = os.path.join(W.res, "logs", "assertions.log")
    with open(agg_assert, "w") as f:
        for t in ALL_TESTS:
            p = os.path.join(W.res, "logs", f"{t}.assertions.log")
            if os.path.exists(p):
                f.write(open(p).read())
    agg_cov = os.path.join(W.res, "coverage", "summary.txt")
    with open(agg_cov, "w") as f:
        f.write(f"# functional coverage summary VLEN={W.vlen} (core/ext pass counts per test; "
                f"details in coverage/<test>.txt)\n")
        for t in ALL_TESTS:
            f.write(f"{t:14s} core {tests[t].get('core')}  ext {tests[t].get('ext')}  "
                    f"full={tests[t]['full_status']} core={tests[t]['core_status']}\n")
    arts = [W.art(rdir, os.path.join(rdir, "build_receipt.json"), "receipt", "build_only receipt"),
            W.art(rdir, os.path.join(rdir, "run_results.json"), "run_results", "per-launch run records"),
            W.art(rdir, agg_assert, "assertion_log", "RTL assertion summary, all tests"),
            W.art(rdir, agg_cov, "coverage_log", "functional test-case coverage summary (no RTL code coverage)")]
    for t in ALL_TESTS:
        if tests[t].get("receipt"):
            arts.append(W.art(rdir, tests[t]["receipt"], "receipt", f"rtl_sim receipt for {t}"))
    first = min((tests[t]["start_utc"] for t in ALL_TESTS if tests[t].get("start_utc")), default=run["started_utc"])
    last = max((tests[t]["end_utc"] for t in ALL_TESTS if tests[t].get("end_utc")), default=run["finished_utc"])
    s22 = sys22(W)
    summary = {t: {k: tests[t].get(k) for k in ("full_status", "core_status", "core", "ext", "sim_verdict",
                                                "launches", "cycles", "wall_s", "start_utc", "end_utc")}
               for t in ALL_TESTS}
    lowering = build_rec["build"]["lowering"]
    out = {}
    for scope, base, ok in (("full_rvv", base_full, full_ok), ("core_subset", base_core, core_ok)):
        name = "manifest.json" if scope == "full_rvv" else "core_subset.json"
        st = "PASS" if ok else "FAIL"
        blockers = []
        if not ok:
            for t in not_run:
                blockers.append(dict(
                    reason=f"{t}: NOT_RUN (no run record: not part of this width's run); incomplete qualification",
                    prerequisite=f"a run of {t} on this width's simulator",
                    evidence=os.path.relpath(tests[t]["receipt"], rdir) if tests[t].get("receipt") else t,
                    next_action=f"run_suite.py --vlen {W.vlen} --tests {t}, then make_receipts.py --vlen {W.vlen}"))
            for t in ALL_TESTS:
                if t in not_run:
                    continue
                fs = [f for f in tests[t].get("failures", [])
                      if scope == "full_rvv" or (f["tier"] == "core" and t in core_tests)]
                if (scope == "full_rvv" and tests[t]["full_status"] != "PASS") or \
                        (scope == "core_subset" and t in core_tests and tests[t]["core_status"] != "PASS"):
                    modes = collections.Counter(f"{f['tier']}:{f['mode']}" for f in fs)
                    blockers.append(dict(
                        reason=f"{t}: " + (", ".join(f"{n} {m}" for m, n in sorted(modes.items())) or
                                           f"status {tests[t]['full_status']}"),
                        prerequisite="supplied-BL RTL fix (Phase 2)" if scope == "full_rvv" else "core check fix",
                        evidence=os.path.relpath(tests[t]["receipt"], rdir) if tests[t].get("receipt") else t,
                        next_action="see the test receipt's qualification.failures; rerun the test after the fix"))
            if build_rec["status"] != "PASS":
                blockers.append(dict(reason="simulator build failed", prerequisite="build",
                                     evidence="build_receipt.json", next_action="rebuild"))
            if not excluded["reconciled"]:
                blockers.append(dict(reason="failing ext-tier checks that map to no baseline gap: " + "; ".join(
                    f"{u['test']}#{u['id']} {u['desc']}" for u in excluded["unclassified"][:6]),
                    prerequisite="every excluded check reconciled to a baseline gap",
                    evidence="qualification.excluded_from_core", next_action="classify or fix the check"))
        rec = dict(
            base, run_id=f"p1-bl-{W.vlen}-{scope}-{compact(run['started_utc'])}",
            test_id="TT-03" if W.vlen == 128 else "TT-04",
            gates=["G1", "CPU-02", "CPU-03", "CPU-04", "CPU-14", "SIM-001", "TT-02", "TT-05",
                   "TT-03" if W.vlen == 128 else "TT-04"],
            cell_id=f"{W.prof['id']}/BL" + ("" if scope == "full_rvv" else "/core"),
            timestamp_utc=run["finished_utc"], environment="rtl_sim", runtime_mode="bare_metal", status=st,
            qualification=dict(
                scope=scope,
                definition=("full RVV: every core and ext check of every test passes (CPU-02 / TT-03|TT-04); FAIL "
                            "while any baseline gap is open, and the G1 full-RVV gate stays OPEN"
                            if scope == "full_rvv" else
                            "kernel-required core subset: 100% of core checks pass in every core-bearing test; every "
                            "excluded (ext) check is reconciled to a baseline gap in excluded_from_core; the vstart "
                            "diagnostic is not part of it. This receipt does not close G1"),
                full_rvv_status="PASS" if full_ok else "FAIL", core_subset_status="PASS" if core_ok else "FAIL",
                tier_rule=TIER_RULE, tests=summary, ext_and_diagnostic_failures=ext_fail,
                known_bl_gaps=KNOWN_BL_GAPS, g1_status=G1_STATUS, excluded_from_core=excluded,
                sibling_receipt="core_subset.json" if scope == "full_rvv" else "manifest.json",
                **(dict(not_run_tests=not_run, incomplete_note=INCOMPLETE_NOTE.format(", ".join(not_run)))
                   if not_run else {})),
            sys22=s22,
            workload=dict(shape=dict(op="data_movement", dims={"tests": len(ALL_TESTS)}),
                          layout="bare-metal suite", precision="int8..int64, fp16, fp32, fp64",
                          seed=W.man.get("seed"),
                          input_sha256=hashlib.sha256("".join(tests[t].get("image_sha256") or ""
                                                              for t in ALL_TESTS).encode()).hexdigest(),
                          output_sha256=None,
                          binary_sha256=hashlib.sha256("".join(tests[t].get("elf_sha256") or ""
                                                               for t in ALL_TESTS).encode()).hexdigest(),
                          binaries={t: dict(elf_sha256=tests[t].get("elf_sha256"),
                                            loaded_image_sha256=tests[t].get("image_sha256"),
                                            flat_bin_sha256=tests[t].get("bin_sha256")) for t in ALL_TESTS},
                          binary_sha256_note="sha256 over the concatenated per-test ELF SHA-256 hex strings in "
                                             "suite order (input_sha256: same over the loaded images)",
                          image_provenance=IMAGE_PROVENANCE, simulator_sha256=build_rec["build"]["simulator_sha256"]),
            execution=dict(argv=[sys.executable, "experiments/phase1_bl_qual/scripts/run_suite.py", "--vlen", str(W.vlen)],
                           cwd=ROOT, timeout_s=None, exit_code=0 if full_ok else 1,
                           start_utc=first, end_utc=last, invocations=run.get("invocations"),
                           timeout_policy=TIMEOUT_POLICY,
                           entry_point="bash experiments/phase1_bl_qual/scripts/qualify_width.sh " + str(W.vlen)),
            correctness=dict(oracle="independent oracles: p1lib exact-rational RVV/IEEE-754 model (generated tests), "
                                    "architectural rules (scalar/vcfg/traps), byte-exact directed checks",
                             tolerances="exact_bitwise", atol=0.0, rtol=0.0, norm_error=0.0,
                             checksums={t: tests[t].get("image_sha256") for t in ALL_TESTS},
                             verdict=st, nan_inf_count=0 if ok else None, failing_elements=0 if ok else None,
                             vlenb_check=dict(expected=W.vlen // 8)),
            measurements=dict(cycles=sum(tests[t].get("cycles") or 0 for t in ALL_TESTS),
                              duration_s=sum(tests[t].get("wall_s") or 0 for t in ALL_TESTS), clock_hz=None,
                              gflops=None, bandwidth_gbps=None, counters=counters(), counters_note=COUNTERS_NOTE,
                              repetition_index=0, roi="all tests"),
            lowering=lowering, build=dict(simulator_sha256=build_rec["build"]["simulator_sha256"],
                                          stages=build_rec["execution"]["stages"]),
            artifacts=arts, blockers=blockers)
        write(os.path.join(rdir, name), rec, errors)
        out[scope] = st
    return out, core_tests


def inputs(res):
    """Path + SHA-256 of every receipt/run record qualification.details.json is derived from (SPE-149/150);
    sha256 None = missing, which check_results.py rejects."""
    names = (["build_receipt.json"] + [f"receipts/{t}.json" for t in ALL_TESTS] +
             ["manifest.json", "core_subset.json", "run_results.json"])
    return [dict(path=os.path.join("results", "phase1", os.path.basename(res), n),
                 sha256=sha256(os.path.join(res, n)) if os.path.isfile(os.path.join(res, n)) else None)
            for n in names]


def publish_width_aggregate(res, details):
    """Write width res's cforacle-aggregate/1 qualification.json from the receipts present, then
    qualification.details.json (details + its aggregate binding and inputs), in that order so that no
    document names one not yet written. A receipt the landed validator rejects leaves no aggregate (an
    incomplete width for check_results.py) and is recorded in the details' receipt_validation_errors.
    -> problems."""
    qa = os.path.join(res, p1agg.WIDTH_AGGREGATE)
    vl = int(os.path.basename(os.path.normpath(res)).split("_")[1])
    try:
        p1agg.write_json(qa, p1agg.width_aggregate(os.path.dirname(os.path.normpath(res)), vl, now()))
        problems, bound = [], dict(aggregate=p1agg.binding(qa, res))
    except (OSError, ValueError) as e:
        problems, bound = [f"{os.path.relpath(qa, ROOT)} not built: {e}"], {}
        details = dict(details, receipt_validation_errors=list(details.get("receipt_validation_errors") or []) +
                       problems)
    p1agg.write_json(os.path.join(res, p1agg.WIDTH_DETAILS), dict(details, inputs=inputs(res), **bound))
    return problems


def rebind(res):
    """--rebind-only: republish width res's aggregate and details from the receipts present (receipts
    unchanged). The detail content is the current qualification.details.json, or for a width published in
    the pre-cforacle layout the single detailed qualification.json (its own source binding dropped)."""
    dp, qp = os.path.join(res, p1agg.WIDTH_DETAILS), os.path.join(res, p1agg.WIDTH_AGGREGATE)
    details = json.load(open(dp if os.path.isfile(dp) else qp))
    if "aggregate_schema" in details:
        return [f"{os.path.relpath(dp, ROOT)} is missing (qualification.json is already an aggregate): reissue "
                f"the width with make_receipts.py"]
    for k in ("aggregate", "inputs", "source_receipts", "sources_bound_utc"):
        details.pop(k, None)
    return publish_width_aggregate(res, details)


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--vlen", type=int, required=True, choices=WIDTHS)
    ap.add_argument("--out", default=os.environ.get("P1_OUT"))
    ap.add_argument("--res", default=RES_ROOT, help="results tree (default results/phase1)")
    ap.add_argument("--rebind-only", action="store_true",
                    help="only republish qualification.json and qualification.details.json from the receipts "
                         "present (receipts unchanged) and the aggregates")
    a = ap.parse_args(argv)
    res = os.path.join(a.res, f"vlen_{a.vlen}")
    if a.rebind_only:
        remove_aggregates(a.res)
        problems = rebind(res)
        for p in problems:
            print("INVALID", p, file=sys.stderr)
        return publish_aggregates("make_receipts", a.res) or (1 if problems else 0)
    # open the build cache and the run record before anything is removed: a missing input, or a run record
    # made against another previous-width receipt, refuses the reissue with every receipt left in place
    try:
        W = Width(a.vlen, a.out, a.res)
        missing = W.missing_inputs() + run_order_problems(W)
    except (OSError, ValueError, TypeError, KeyError) as e:
        missing = [f"{type(e).__name__}: {e}"]
    if missing:
        print(f"[make_receipts] VLEN={a.vlen}: refused, nothing invalidated; {missing[:4]}", file=sys.stderr)
        return 2
    # every wider width's receipts and run record name this width's manifest.json (SYS-22): invalidate removes
    # them, widest first, before this width's receipts, each file only after the files naming it, so a
    # process killed at any point leaves no receipt bound to a removed one; this width's run records are kept
    gone = invalidate(a.vlen, res=a.res)
    print(f"[make_receipts] VLEN={a.vlen}: invalidated {len(gone)} outputs of this and wider widths",
          file=sys.stderr)
    rc = None
    try:
        rc = reissue(W, a)
    finally:
        if rc is None:     # aborted: remove the partial receipt set (run records kept), publish nothing
            invalidate(a.vlen, wider=False, res=a.res)
    # the aggregates are regenerated and the tree checked (make_report.py runs check_results.py): a tree the
    # checker rejects fails the reissue
    crc = publish_aggregates("make_receipts", a.res)
    if crc:
        print(f"[make_receipts] VLEN={a.vlen}: check_results.py rejects the results tree (rc={crc})", file=sys.stderr)
    return rc or (1 if crc else 0)


def run_order_problems(W):
    """SYS-22: width N's run record names the width N-1 manifest.json it ran after; receipts issued from
    it are only valid while that is still the current one (check_results.py checks the same)."""
    i = WIDTHS.index(W.vlen)
    if not i:
        return []
    pm = os.path.join(os.path.dirname(W.res), f"vlen_{WIDTHS[i - 1]}", "manifest.json")
    pr = ((W.runs.get("invocations") or [{}])[0] or {}).get("previous_width_receipt") or {}
    cur = sha256(pm) if os.path.isfile(pm) else None
    if cur is None or pr.get("sha256") != cur:
        return [f"SYS-22: run_results.json ran after VLEN={WIDTHS[i - 1]} manifest.json {pr.get('sha256')}, the "
                f"current one is {cur}: rerun VLEN={W.vlen}"]
    return []


def reissue(W, a):
    """Write width W's receipts and qualification.json (its previous receipts are already removed)."""
    W.make_dirs()
    inv = W.runs.get("invocations") or [{}]
    git0 = inv[0].get("git") or {}
    cls_full = W.prof["default_classification"]
    cls_core = "DIAGNOSTIC_BRINGUP" if a.vlen in (128, 256) else "FUNCTIONAL_SUBSET"
    base_full, base_core = common(W, cls_full, git0), common(W, cls_core, git0)
    errors = []
    build_rec = build_receipt(W, base_full, git0, errors)
    tests = {}
    for t in ALL_TESTS:
        tests[t] = test_receipt(W, base_full, t, W.runs["tests"].get(t), build_rec["build"]["simulator_sha256"], errors)
    verdicts, core_tests = width_receipts(W, base_full, base_core, git0, tests, build_rec, errors)
    q = dict(vlen_bits=a.vlen, vlenb=a.vlen // 8, config=W.cfg, build_profile=W.prof["id"],
             build_status=build_rec["status"], full_rvv=verdicts["full_rvv"], core_subset=verdicts["core_subset"],
             classification=dict(full_rvv=cls_full, core_subset=cls_core), core_tests=core_tests,
             ext_only_tests=["arith_div"], diagnostic_tests=["vstart"],
             tests={t: {k: v for k, v in tests[t].items() if k not in ("receipt",)} for t in ALL_TESTS},
             known_bl_gaps=KNOWN_BL_GAPS, g1_status=G1_STATUS, excluded_from_core=reconcile_excluded(W),
             sys22=sys22(W), receipt_validation_errors=list(errors), generated_utc=now())
    errors += publish_width_aggregate(W.res, q)
    print(json.dumps(dict(vlen=a.vlen, full_rvv=verdicts["full_rvv"], core_subset=verdicts["core_subset"],
                          tests={t: f"{tests[t]['full_status']}/{tests[t]['core_status']}" for t in ALL_TESTS},
                          validation_errors=len(errors))))
    for e in errors:
        print("INVALID", e, file=sys.stderr)
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
