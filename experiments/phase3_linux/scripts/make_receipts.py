#!/usr/bin/env python3
"""Phase-3 G5L-RTL receipts for one width: normal-L2 (BL) RV64 Linux on the Phase-1 Ocelot RTL.

    make_receipts.py --vlen N --run-dir RUN_DIR [--results results/phase3]

One boot run (run_boot.py: OpenSBI -> Linux -> PID 1 -> linux/rootfs/cf-run-tests -> poweroff)
covers every LNX-T cell this RTL can exercise.  This script parses it (parse_boot_log.py),
judges the numerics on the host (oracle_check.py), decodes the kernel ring buffer (kmsg.py),
copies the raw evidence to results/phase3/vlen_N/run/ and writes one result_schema 1.0.0
receipt per cell to results/phase3/vlen_N/receipts/ plus the width aggregate
(qualification.json, cforacle-aggregate/1) and its qualification.details.json.

Cells (CELLS): LNX-T01 / T02 / T03 / T15 / T16 from the boot log; LNX-T04 split per workload
(scalar FP16 GEMM 16x16x64, W1..W7 at 1/64 scale, attention unfused / fused, L2 bench + memcpy);
LNX-T10 BLOCKED as LINUX_SCALAR_ONLY with the Phase-1 RTL blocker; LNX-T05..T09 and T11..T14
BLOCKED on the CacheFlex RTL / U50 they need.  A cell is PASS only when its evidence is in the
log and every check holds; a missing or failed check is FAIL, never PASS.
"""
import argparse
import datetime
import glob
import hashlib
import json
import os
import pathlib
import platform
import re
import shutil
import subprocess
import sys

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parents[2]
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(ROOT / "tests/oracle"))
import kmsg  # noqa: E402
import oracle_check  # noqa: E402
import parse_boot_log  # noqa: E402
from cforacle import numerics as N  # noqa: E402
from cforacle import receipts as CR  # noqa: E402

WIDTHS = (128, 256, 512, 1024, 2048)
REG = json.loads((ROOT / "contracts/interface_registry.json").read_text())
PROFILES = {p["vlen_bits"]: p for p in REG["hardware_profiles"]["profiles"] if p["mode"] == "BL"}
W_CASES = ["W%d" % i for i in range(1, 8)]
T04_CASES = ["gemm_16x16x64"] + ["gemm_%s_s64" % w for w in W_CASES] + ["attention", "attention_fused", "l2bench"]
RUN_TESTS = ["LNX-T01", "LNX-T02", "LNX-T03"] + ["LNX-T04/" + c for c in T04_CASES] + ["LNX-T15", "LNX-T16"]
CELLS = RUN_TESTS[:-2] + ["LNX-T05", "LNX-T06", "LNX-T07", "LNX-T08", "LNX-T09", "LNX-T10", "LNX-T11", "LNX-T12",
                          "LNX-T13", "LNX-T14", "LNX-T15", "LNX-T16"]
GATES = {"LNX-T01": ["G5L-RTL", "SRC-LNX-01", "FW-012..014", "LNX-005..011"],
         "LNX-T02": ["G5L-RTL", "SRC-LNX-01", "LNX-012..014"], "LNX-T03": ["G5L-RTL", "LNX-012..014"],
         "LNX-T04": ["G5L-RTL", "LNX-012..014"], "LNX-T15": ["G5L-RTL", "BE-07"], "LNX-T16": ["G5L-RTL", "LNX-T16"],
         "LNX-T10": ["G5L-RTL", "LNX-012"]}
WIDTH_AGG, WIDTH_DETAILS = "qualification.json", "qualification.details.json"
CF_BLOCKER = dict(
    reason="needs the CacheFlex RTL (SPM ways, CSRs 0x5C0-0x5C4, spm_* instructions, cause-24 delivery); the "
           "Phase-1 normal-L2 Ocelot SoC this guest boots on has none, so the driver runs fail-closed "
           "(backend=none, EOPNOTSUPP) and no SPM operation can execute",
    prerequisite="Phase-2 CacheFlex RTL (U50CacheFlexVLEN<w>: InclusiveCache X-state ways, SPM LSQ, bridges; "
                 "contracts/l2_topology_adr.md) landed and qualified at this width (G3), then the linux_cf_disabled "
                 "and linux_cf_enabled boot modes of this same bundle",
    evidence="contracts/readiness_matrix.json CPU-06/CPU-07/CPU-09; this run's driver line "
             "'/dev/cacheflex UAPI 1.0 backend=none' and LNX-T16 fail_closed_eopnotsupp",
    next_action="boot linux/ with the hw backend on the CacheFlex simulator (run_boot.py --vlen N on the Phase-2 "
                "simulator) and run sw/linux/tests/cf_uapi_test plus the LNX-T05..T09/T11/T12 programs")
U50_BLOCKER = dict(
    reason="an on-card test (U50 shell/bitstream, HBM, PCIe host <-> guest handoff, cold/warm card reset); "
           "rtl_sim has no card, host DMA path or board watchdog",
    prerequisite="U50 bitstream of this SoC with the guest boot bundle (u50-run-linux), XRT host stack",
    evidence="OS_LINUX_SPEC.md LNX-T13/LNX-T14 evidence columns (card SKU/shell/bitstream SHAs, DMA fences)",
    next_action="run on the U50 board flow (G5L-U50 / G5C-U50); not an RTL-simulation cell")


def sha256(p) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


def sha256_text(s: str) -> str:
    return hashlib.sha256(s.encode()).hexdigest()


def git(*args, cwd=ROOT):
    r = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True)
    return r.stdout.strip() if r.returncode == 0 else None


def phase1_json(vlen, name, rev=None, root=ROOT):
    """results/phase1/vlen_N/<name> in the work tree, or at commit rev; None when absent."""
    rel = "results/phase1/vlen_%d/%s" % (vlen, name)
    if rev:
        text = git("show", "%s:%s" % (rev, rel), cwd=root)
    else:
        text = (root / rel).read_text() if (root / rel).exists() else None
    return json.loads(text) if text else None


def phase1_build(vlen, sim_sha, root=ROOT):
    """(build receipt, commit) of the Phase-1 simulator with this sha256; commit None = the work tree.

    A run outlives RTL changes: by the time its receipts are written the checked-out Chipyard and the
    Phase-1 receipts may describe a newer build.  So the RTL revision comes from the receipt that names
    the simulator that ran, if need be from this branch's history, and never from the checked-out tree.
    """
    name = "build_receipt.json"
    commits = (git("log", "--format=%H", "--", "results/phase1/vlen_%d/%s" % (vlen, name), cwd=root) or "").split()
    for rev in [None] + commits:
        rec = phase1_json(vlen, name, rev, root)
        if sim_sha and rec and rec.get("build", {}).get("simulator_sha256") == sim_sha:
            return rec, rev
    raise SystemExit("make_receipts: no Phase-1 build receipt of VLEN=%d names simulator sha256 %s: the RTL that ran "
                     "is unknown" % (vlen, sim_sha))


def utc_now():
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def write_json(p: pathlib.Path, obj):
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(obj, indent=1, sort_keys=True) + "\n")


def harness_result(lines):
    for ln in reversed(lines):
        if "] RESULT " in ln:
            kv = dict(x.split("=", 1) for x in ln.split("RESULT ", 1)[1].split() if "=" in x)
            return kv
    return {}


# ------------------------------------------------------------------ classification
# cf_uapi_test checks that tell the order of the ioctl checks apart (ISA_ABI_SPEC.md section 5).  A bundle older than
# that rule has none of them, so a run of it cannot give a new LNX-T16 PASS.
ABI_LNX_04_CHECKS = {"order_inherited_fd_first", "order_unreadable_version_efault", "order_bad_version_before_payload",
                     "order_no_hw_before_payload", "query_caps_copy_out_efault"}
# the privilege boundary of the current ABI: SPM management instructions and CSRs 0x5C0..0x5C4 trap in user mode.  On
# the normal-L2 RTL they do not exist, so this is no evidence for the privilege check of a CacheFlex core (ABI-03).
UMODE_TRAP_CHECKS = {"umode_spm_insns_sigill", "umode_spm_csrs_sigill"}


def chk(ok, what):
    return {"check": what, "ok": bool(ok)}


# memory_map.dram_layout regions the linux_bl DTB marks no-map (linux/dts/cacheflex-linux-bl.dtsi).  RUN_PARAMS was
# split off the end of HOST_SHARED (decision R12) and is reserved in every boot mode; the host-shared node holds both.
RESERVED_REGIONS = ("CF_SPILL_BACKING", "HOST_SHARED", "RUN_PARAMS", "MAILBOX")


def reserved_in_iomem(iomem_lines):
    """Every RESERVED_REGIONS range lies inside a top-level "start-end : Reserved" /proc/iomem entry."""
    res = []
    for ln in iomem_lines:
        m = re.match(r"^([0-9a-f]+)-([0-9a-f]+) : Reserved\s*$", ln)
        if m:
            res.append((int(m.group(1), 16), int(m.group(2), 16)))
    layout = {r["name"]: (int(r["base"], 16), int(r["size"], 16)) for r in REG["memory_map"]["dram_layout"]}
    return bool(res) and all(any(lo <= layout[n][0] and layout[n][0] + layout[n][1] - 1 <= hi for lo, hi in res)
                             for n in RESERVED_REGIONS)


def classify(ev, orc, man, hres):
    """{cell: {"status": PASS|FAIL, "checks": [...], ...}} for the cells this run evidences.

    Every cell also needs the simulator run itself to be clean: the Phase-1 harness RESULT line
    says PASS (the guest powered off with exit 0) and no RTL assertion fired (rtl_errors=0 and
    no Verilator %Error in the console stream)."""
    k, sbi, exits, res = ev.get("kernel", {}), ev.get("opensbi", {}), ev.get("exits", {}), ev.get("results", {})
    bad = ev.get("kernel_bad", [])
    out = {}
    handoff = k.get("handoff") or {}
    layout = man.get("layout", {})
    errata = man.get("kernel", {}).get("errata", [])
    rtl = [chk(hres.get("verdict") == "PASS" and hres.get("exit_code") == "0",
               "Phase-1 harness RESULT verdict=PASS exit_code=0 (got %s/%s)" % (hres.get("verdict"), hres.get("exit_code"))),
           chk(hres.get("rtl_errors") == "0" and not ev.get("rtl_console"),
               "no RTL assertion fired (rtl_errors=%s, %d Verilator messages)" % (hres.get("rtl_errors"),
                                                                                 len(ev.get("rtl_console", []))))]
    out["LNX-T01"] = [
        chk(str(sbi.get("version", "")).startswith("OpenSBI v1.2"), "OpenSBI v1.2 banner on the HTIF console"),
        chk(int(sbi.get("Domain0 Next Address", "0"), 16) == int(layout.get("kernel", "0x80200000"), 16),
            "OpenSBI hands off to the Image at LINUX_KERNEL 0x80200000"),
        chk(int(sbi.get("Domain0 Next Arg1", "0"), 16) == int(layout.get("dtb", "0x88000000"), 16),
            "a1 = DTB at LINUX_DTB 0x88000000"),
        chk(sbi.get("Domain0 Next Mode") == "S-mode", "next mode S-mode"),
        chk("medeleg24" in sbi, "medeleg[24] delegation reported (WARL result)"),
        chk(str(k.get("release", "")).endswith("-cacheflex"), "pinned kernel banner (-cacheflex)"),
        chk(handoff.get("hart") == 0 and handoff.get("a1") == "0x88000000" and handoff.get("satp") == "0x0",
            "kernel entry: a0 hart 0, a1 = DTB, satp = 0 (cacheflex boot handoff line)"),
        chk(sorted((k.get("errata") or {}).keys()) == sorted(errata),
            "kernel reports exactly the bundle's RTL errata workarounds (%s)" % (", ".join(errata) or "none")),
        chk(not k.get("reserved_mem_failures") and reserved_in_iomem(ev.get("blocks", {}).get("iomem", [])),
            "every DTB /reserved-memory region (%s) honoured: no 'Reserved memory: failed', /proc/iomem Reserved"
            % ", ".join(RESERVED_REGIONS)),
        chk(not bad, "no oops/panic/BUG/WARNING in the log"),
    ]
    out["LNX-T02"] = [
        chk(k.get("run_init"), "kernel 'Run /init as init process'"),
        chk(str(ev.get("pid1", "")).startswith("pid=1 "), "/init runs as PID 1 (@@CF PID1 pid=1)"),
        chk(exits.get("hello_static") == 0, "static RV64 user ELF exits 0"),
        chk(exits.get("hello_dynamic") == 0, "dynamic RV64 user ELF (glibc ld.so + libcacheflex.so.1) exits 0"),
        chk(sum(1 for e in ev.get("elf", []) if e.get("machine") == "riscv64") >= 2, "uname machine riscv64 from ELFs"),
        chk(ev.get("done") and ev.get("poweroff"), "run reached @@CF DONE and powered off"),
        chk(not bad, "no oops/panic/BUG/WARNING in the log"),
    ]
    t03 = res.get("T03", {})
    out["LNX-T03"] = [
        chk(t03.get("status") == "PASS" and t03.get("failed") == 0 and (t03.get("checks") or 0) >= 20,
            "cf_lnx_sys RESULT T03 PASS (timers, traps, VM faults, syscalls, fork/exec, signals, preemption)"),
        chk(exits.get("lnx_sys") == 0, "cf_lnx_sys exits 0"),
        chk(bool(ev.get("uname")), "uname logged"),
        chk("cpuinfo" in ev.get("blocks", {}) and "meminfo" in ev.get("blocks", {}) and "iomem" in ev.get("blocks", {}),
            "/proc/cpuinfo, /proc/meminfo, /proc/iomem logged"),
        chk(not bad, "no oops/panic/BUG/WARNING in the log"),
    ]
    gem = {g["name"]: g for g in orc.get("gemm", [])}
    for case in T04_CASES:
        cell = "LNX-T04/" + case
        if case == "gemm_16x16x64":
            g = next((x for x in gem.values() if x["M"] == 16 and x["N"] == 16 and x["K"] == 64 and x["scale"] == 1),
                     None)
            out[cell] = [chk(g and g["verdict"] == "PASS" and g["bit_exact"], "bit-exact vs fp16(gemm_ref_fp32)"),
                         chk(g and g.get("fp64_compare", {}).get("verdict") == "PASS", "FP64 gemm_ref within policy"),
                         chk(exits.get("gemm_t04") == 0, "cf_gemm exits 0")]
        elif case.startswith("gemm_W"):
            w = case.split("_")[1]
            g = gem.get(w)
            out[cell] = [chk(g and g["verdict"] == "PASS" and g["bit_exact"], "bit-exact vs fp16(gemm_ref_fp32)"),
                         chk(g and g.get("fp64_compare", {}).get("verdict") == "PASS", "FP64 gemm_ref within policy"),
                         chk(exits.get("gemm_w_scaled") == 0, "cf_gemm --w all exits 0")]
        elif case.startswith("attention"):
            fused = case.endswith("fused")
            a = [x for x in orc.get("attention", []) if x["fused"] == fused]
            if fused:  # fused run prints only its SHA: equal to the unfused (dumped, oracle-judged) output
                u = [x for x in orc.get("attention", []) if not x["fused"]]
                out[cell] = [chk(a and a[0]["guest_rc"] == 0, "fused attention rc 0"),
                             chk(a and u and a[0]["guest_sha256"] == u[0]["guest_sha256"] and u[0]["verdict"] == "PASS",
                                 "fused output SHA-256 == unfused output, which passes the FP64 oracle"),
                             chk(exits.get("attn_t04_fused") == 0, "cf_attention --fused exits 0")]
            else:
                out[cell] = [chk(a and a[0]["verdict"] == "PASS", "FP64 attention_ref within the registry policy"),
                             chk(a and a[0].get("dump_matches_sha"), "dumped output matches its reported SHA-256"),
                             chk(exits.get("attn_t04") == 0, "cf_attention exits 0")]
        else:
            l2 = [x for x in ev.get("l2", []) if "ws_kib" in x]
            mc = ev.get("memcpy", [])
            # latency by either clock: rdcycle (exact) or clock_gettime (1 us mtime resolution on the RTL)
            out[cell] = [chk(len(l2) >= 3 and all(x.get("status") != "FAIL" and
                                                  max(float(x.get("ns_per_access", 0)), float(x.get("cycles_per_access", 0))) > 0
                                                  for x in l2), "pointer-chase latency at 3 working-set sizes"),
                         chk(mc and all(x.get("equal") == "1" for x in mc), "memcpy result equal"),
                         chk(exits.get("l2bench") == 0, "cf_l2bench exits 0")]
    t16 = res.get("T16", {})
    kc = ev.get("kcounters", {})
    zero = ("spm_ops", "ctx_save", "ctx_restore", "spill", "fill", "spm_trap")
    out["LNX-T15"] = [
        chk(all(kc.get(c) == 0 for c in zero), "kernel CacheFlex counters %s all 0 after the run" % "/".join(zero)),
        chk(any(c["name"] == "zero_spm_ops" and c["status"] == "PASS" for c in ev.get("checks", [])
                if c["test"] == "T16"), "driver counters: zero SPM ops"),
        chk((k.get("cacheflex") or {}).get("hw") == "absent" and (k.get("cacheflex") or {}).get("boot_mode") == "linux_bl",
            "CacheFlex-capable kernel detects no CacheFlex hardware (boot_mode linux_bl)"),
        chk(t03.get("status") == "PASS", "scheduler/VM/timers intact (LNX-T03 checks)"),
        chk(ev.get("bootmode") == "linux_bl", "DTB boot mode linux_bl"),
        chk(not bad, "no oops/panic/BUG/WARNING in the log"),
    ]
    t16_pass = {c["name"] for c in ev.get("checks", []) if c["test"] == "T16" and c["status"] == "PASS"}
    out["LNX-T16"] = [
        chk(t16.get("status") == "PASS" and t16.get("failed") == 0 and (t16.get("checks") or 0) >= 20,
            "cf_uapi_test RESULT T16 PASS (driver load, UAPI 1.0, fail closed, EPROTO ABI mismatch, unload)"),
        chk(ABI_LNX_04_CHECKS <= t16_pass, "ioctl error precedence ABI-LNX-04: " + ", ".join(sorted(ABI_LNX_04_CHECKS))),
        chk(UMODE_TRAP_CHECKS <= t16_pass, "user-mode SPM management instructions and CSR accesses raise SIGILL (they do "
            "not exist on normal-L2 RTL): " + ", ".join(sorted(UMODE_TRAP_CHECKS))),
        chk(exits.get("uapi") == 0, "cf_uapi_test exits 0"),
        chk(exits.get("uapi_dynamic_caps") == 0 and ev.get("libcaps"), "shared libcacheflex cf_query_caps"),
        chk(any(d.get("backend") == "none" for d in k.get("driver_loads", [])), "driver dmesg: backend=none"),
        chk(not bad, "no oops/panic/BUG/WARNING in the log"),
    ]
    out = {c: v + rtl for c, v in out.items()}
    return {c: {"status": "PASS" if v and all(x["ok"] for x in v) else "FAIL", "checks": v} for c, v in out.items()}


# ------------------------------------------------------------------ receipt
class Width:
    def __init__(self, vlen, run_dir, results):
        self.vlen, self.run = vlen, pathlib.Path(run_dir).resolve()
        self.prof = PROFILES[vlen]
        self.res = pathlib.Path(results).resolve() / ("vlen_%d" % vlen)
        self.rdir = self.res / "receipts"
        self.runj = json.loads((self.run / "run.json").read_text())
        self.bundle = pathlib.Path(self.runj["bundle"])
        self.man = json.loads((self.bundle / "bundle_manifest.json").read_text())


def publish_run(W):
    """Copy the raw evidence into results/phase3/vlen_N/run (immutable inputs of every receipt)."""
    d = W.res / "run"
    if d.exists():
        shutil.rmtree(d)
    d.mkdir(parents=True)
    for f in ("console.log", "harness.log", "run.json"):
        if (W.run / f).exists():
            shutil.copy(W.run / f, d / f)
    shutil.copy(W.bundle / "bundle_manifest.json", d / "bundle_manifest.json")
    if (W.run / "sequence.json").exists():
        shutil.copy(W.run / "sequence.json", d / "sequence.json")
    ev = parse_boot_log.parse_run(W.run)
    orc = oracle_check.check(ev)
    write_json(d / "boot_evidence.json", ev)
    write_json(d / "oracle.json", orc)
    klog = None
    if (W.run / "log_buf.bin").exists() and (W.run / "printk_infos.bin").exists():
        try:
            recs, problems = kmsg.decode((W.run / "log_buf.bin").read_bytes(),
                                         (W.run / "printk_infos.bin").read_bytes())
        except ValueError as e:     # the console stays the primary evidence; record why the dump is unusable
            recs, problems = [], [str(e)]
        (d / "kernel_log.txt").write_text(kmsg.render(recs) + "".join("kmsg: %s\n" % p for p in problems))
        klog = {"records": len(recs), "problems": problems}
    hl = (W.run / "harness.log").read_text(errors="replace").splitlines() if (W.run / "harness.log").exists() else []
    hres = harness_result(hl)
    asserts = [ln for ln in hl if "Assertion" in ln or "assert" in ln.lower() or "] RESULT " in ln]
    rtl_con = ev.get("rtl_console", [])
    (d / "assertions.log").write_text(
        "RTL assertion summary of the boot run (Verilator assertions enabled in the Phase-1 simulator build)\n"
        "rtl_errors=%s (harness RESULT line)\nverilator_console_messages=%d\n%s%s"
        % (hres.get("rtl_errors"), len(rtl_con), "".join(x + "\n" for x in asserts),
           "".join("console: %s\n" % x for x in rtl_con[:64])))
    return ev, orc, hres, klog


def common(W, ev, hres, cell, status, binary_sha, klog):
    test_id = cell.split("/")[0]
    arts = W.man["artifacts"]
    spec = hashlib.sha256()
    for p in sorted(glob.glob(str(ROOT / "specs_cacheflex" / "*.md"))):
        spec.update(open(p, "rb").read())
    srcs = W.man["sources"]["sources"]
    patch_hash = sha256_text("".join("%s:%s\n" % (n, srcs[n]["patch_set_sha256"]) for n in sorted(srcs)))
    elves = W.man["user_elves_sha256"]
    tc = W.man.get("toolchains", {}).get("linux_gnu_gcc", {})
    conda = W.man.get("toolchains", {}).get("conda")    # absent from bundles built before the package pins
    p1b, p1rev = W.phase1
    run = W.runj
    rec = {
        "schema_version": REG["result_schema"]["version"],
        "run_id": "p3-lnx-bl-%d-%s-%s" % (W.vlen, run.get("tag") or "run", run["start_utc"].replace(":", "").replace("-", "")),
        "test_id": test_id,
        "cell_id": "%s/BL/linux_bl/%s" % (W.prof["id"], cell),
        "timestamp_utc": utc_now(),
        "environment": "rtl_sim",
        "runtime_mode": "linux_guest",
        "status": status,
        "classification": W.prof["default_classification"],
        "architecture": "riscv64",
        "backend_id": "riscv_rvv_baseline",
        "build_profile": W.prof["id"],
        "variant": "BL",
        "linux_label": "LINUX_SCALAR_ONLY",
        "gates": GATES.get(test_id, ["G5C-RTL"] if test_id not in ("LNX-T13", "LNX-T14") else ["G5C-U50"]),
        "source_revisions": {
            "parent": git("rev-parse", "HEAD"), "chipyard": p1b["source_revisions"]["chipyard"],
            "ocelot": p1b["source_revisions"]["ocelot"], "patch_hash": patch_hash,
            "firemarshal": W.man["sources"]["firemarshal"],
            "linux": srcs["linux"]["sha"], "opensbi": srcs["opensbi"]["sha"], "busybox": srcs["busybox"]["sha"],
            "patch_sets": {n: srcs[n]["patch_set_sha256"] for n in sorted(srcs)},
            "patch_note": "Linux / OpenSBI patched out of tree (linux/patches/linux, linux/opensbi/patches); no file in "
                          "3rdparty/ modified; the Phase-1 simulator is reused unmodified",
        },
        "spec_revisions": {"interface_registry_version": REG["registry"]["registry_version"],
                           "interface_registry_sha256": sha256(ROOT / "contracts/interface_registry.json"),
                           "specs_sha256": spec.hexdigest()},
        "tools": {"compiler": tc.get("version_line"), "compiler_toolchain_sha256": tc.get("toolchain_sha256"),
                  "guest_toolchain_packages": conda,
                  "simulator": p1b["tools"]["simulator"],
                  "simulator_sha256": run.get("simulator_sha256"), "vivado_xrt": None,
                  "host_os": "%s %s %s" % (platform.system(), platform.release(), platform.machine())},
        "vector": {"VLEN_bits": W.vlen, "vlenb": W.vlen // 8, "SEW": [], "LMUL": [], "vl": None,
                   "fp16": {"vector_fp16": "not used: LINUX_SCALAR_ONLY guest (V not advertised); FP16 data is "
                                           "converted and computed in scalar FP32", "zvfh_advertised": False,
                            "scalar_zfhmin": False},
                   "isa_flags": "-march=rv64imafdc -mabi=lp64d", "physical_lanes": None, "bus_width_bits": None,
                   "dts_isa_hardware": W.man["dtb"]["isa_hardware"], "dts_isa_advertised": W.man["dtb"]["isa_advertised"],
                   "kernel_hw_vlenb": (ev.get("kernel", {}).get("cacheflex") or {}).get("hw_vlenb")},
        "config": {"l2_ways": 8, "spm_ways": 0, "clock_hz": None, "memory_map": REG["memory_map"]["id"],
                   "tiling": None, "chipyard_config": run.get("config"),
                   "supplied_reference_config": W.prof.get("supplied_reference_config"),
                   "linux": {"opensbi_sha256": arts["opensbi_fw_payload"]["sha256"],
                             "image_sha256": arts["kernel_image"]["sha256"], "dtb_sha256": arts["dtb"]["sha256"],
                             "initramfs_sha256": arts["initramfs"]["sha256"],
                             "elf_sha256": binary_sha or elves.get("usr/bin/cf-tools"),
                             "boot_mode": "linux_bl", "kernel_release": W.man["kernel"]["version"],
                             "kernel_config_sha256": W.man["kernel"]["config_sha256"],
                             "kernel_errata": W.man["kernel"].get("errata", []),
                             "cmdline": W.man["kernel"]["cmdline"], "driver_sha256": arts["driver_module"]["sha256"],
                             "busybox_sha256": arts["busybox"]["sha256"],
                             "dram_image_sha256": arts["dram_image"]["sha256"],
                             "bundle_manifest_sha256": sha256(W.bundle / "bundle_manifest.json"),
                             "simulator_build_receipt": "%sresults/phase1/vlen_%d/build_receipt.json"
                             % (p1rev + ":" if p1rev else "", W.vlen)}},
        "workload": None,
        "execution": {"argv": run.get("argv"), "cwd": run.get("cwd"), "timeout_s": run.get("wall_timeout_s"),
                      "timeout_scope": "run", "exit_code": run.get("exit_code"), "start_utc": run.get("start_utc"),
                      "end_utc": run.get("end_utc"), "harness_verdict": hres.get("verdict"),
                      "wall_timeout_hit": run.get("wall_timeout_hit")},
        "correctness": None,
        "measurements": {"cycles": int(hres["cycles"]) if hres.get("cycles", "").isdigit() else None,
                         "duration_s": run.get("wall_s"), "clock_hz": None, "gflops": None, "bandwidth_gbps": None,
                         "counters": {"spm_reads": 0, "spm_writes": 0, "spm_bridge_ops": 0, "spm_lsq_ops": 0},
                         "counters_note": "the normal-L2 BL RTL has no CacheFlex SPM/LSQ hardware or counters: recorded "
                                          "as integer 0 as RESULT_SCHEMA requires for BL; the guest kernel's own "
                                          "CacheFlex counters are in kernel_counters",
                         "kernel_counters": ev.get("kcounters"), "sim_khz": float(hres["khz"]) if hres.get("khz") else None,
                         "repetition_index": 0, "roi": "whole boot run (one simulator launch)",
                         "guest_stage_uptime_s": {s["stage"]: s["uptime_s"] for s in ev.get("stages", [])},
                         "kernel_log_records": klog["records"] if klog else None},
        "artifacts": [],
        "blockers": [],
    }
    return rec


def art(W, path, kind, desc):
    return {"path": os.path.relpath(path, W.rdir), "sha256": sha256(path), "kind": kind, "description": desc}


def run_artifacts(W, cell, checks):
    d = W.res / "run"
    cov = W.res / "coverage" / (cell.replace("/", "__") + ".txt")
    cov.parent.mkdir(parents=True, exist_ok=True)
    cov.write_text("functional coverage of %s (directed checks evaluated on the boot log; no RTL code coverage)\n%s"
                   % (cell, "".join("%s %s\n" % ("PASS" if c["ok"] else "FAIL", c["check"]) for c in checks)))
    a = [art(W, d / "console.log", "boot_log", "HTIF console: OpenSBI, kernel, /init and user ELF output"),
         art(W, d / "assertions.log", "assertion_log", "RTL assertion summary of the boot run"),
         art(W, cov, "coverage_log", "checks evaluated for this cell"),
         art(W, d / "run.json", "run_record", "simulator argv, SHA-256 of simulator / image, timing, exit"),
         art(W, d / "harness.log", "harness_log", "Phase-1 TSI/HTIF harness log (RESULT line)"),
         art(W, d / "boot_evidence.json", "evidence", "parsed console (parse_boot_log.py)"),
         art(W, d / "bundle_manifest.json", "bundle_manifest", "boot bundle: every artifact SHA-256, pins, patches")]
    if (d / "kernel_log.txt").exists():
        a.append(art(W, d / "kernel_log.txt", "kernel_log", "complete printk ring buffer (memory dump at exit)"))
    if cell.startswith("LNX-T04"):
        a.append(art(W, d / "oracle.json", "oracle_verdict", "host cforacle verdicts of every guest GEMM/attention"))
    if (d / "sequence.json").exists():
        a.append(art(W, d / "sequence.json", "sequence_record", "SYS-22 ascending-order check before this run"))
    return a


def plain_correctness(status, what, checksums=None):
    return {"oracle": what, "tolerances": "exact_bitwise", "atol": 0.0, "rtol": 0.0, "norm_error": 0.0,
            "nan_inf_count": 0, "failing_elements": 0, "checksums": checksums or {},
            "verdict": "PASS" if status == "PASS" else "FAIL"}


def make_cell(W, ev, orc, hres, klog, cell, verdict):
    status, checks = verdict["status"], verdict["checks"]
    elves = W.man["user_elves_sha256"]
    multi = elves.get("usr/bin/cf-tools")
    dram = W.man["artifacts"]["dram_image"]["sha256"]
    test_id = cell.split("/")[0]
    binary = {"LNX-T01": dram, "LNX-T02": multi, "LNX-T03": multi, "LNX-T15": multi, "LNX-T16": multi}.get(test_id, multi)
    rec = common(W, ev, hres, cell, status, binary, klog)
    rec["checks"] = checks
    con_sha = sha256(W.res / "run/console.log")
    data_shape = {"op": "data_movement", "dims": {}}
    if test_id in ("LNX-T01", "LNX-T02", "LNX-T03", "LNX-T15", "LNX-T16"):
        desc = {"LNX-T01": "firmware -> OpenSBI -> Linux entry (HTIF console trace, handoff registers, manifest)",
                "LNX-T02": "kernel reaches PID 1; /init and static + dynamic RV64 user ELFs execute",
                "LNX-T03": "timers, traps, VM faults, syscalls, fork/exec, signals, two-task preemption (cf_lnx_sys)",
                "LNX-T15": "CacheFlex-capable kernel + driver on normal-L2 RTL: zero SPM ops, normal cache/scheduler",
                "LNX-T16": "/dev/cacheflex driver load, UAPI 1.0 discovery, fail-closed, ABI mismatch, unload"}[test_id]
        rec["workload"] = {"shape": data_shape, "layout": "n/a (boot and system checks)", "precision": "n/a",
                           "seed": None, "input_sha256": W.man["artifacts"]["dram_image"]["sha256"],
                           "output_sha256": con_sha, "binary_sha256": binary, "description": desc}
        rec["correctness"] = plain_correctness(status, "directed checks on the boot log (make_receipts.classify) and "
                                                       "the guest's own @@CF CHECK results", {"console_log": con_sha})
        if test_id == "LNX-T16":
            rec["diagnostics"] = {"DIAG_SWMODEL": ev.get("results", {}).get("DIAG_SWMODEL"),
                                  "note": "driver policy re-checked against the module's DIAGNOSTIC software SPM model "
                                          "(swmodel=1; never a CacheFlex claim): alloc/copy/release/quota/EFAULT/EBADF/"
                                          "exec/fork/close paths"}
    else:
        case = cell.split("/")[1]
        g = None
        if case.startswith("gemm"):
            g = next((x for x in orc["gemm"] if (case == "gemm_16x16x64" and x["scale"] == 1 and x["M"] == 16)
                      or case == "gemm_%s_s64" % x["name"]), None)
            rec["workload"] = {"shape": N.gemm_shape(g["M"], g["N"], g["K"]) if g else {"op": "gemm", "dims": {}},
                               "layout": "row-major FP16 A[M,K], B[K,N] -> C[M,N]", "precision": "fp16 in, fp32 "
                               "sequential FMA accumulate, fp16 out", "seed": hex(g["seed"]) if g else None,
                               "input_sha256": sha256_text(json.dumps([g["seed"], g["M"], g["N"], g["K"]])) if g else None,
                               "output_sha256": g["guest_sha256"] if g else None, "binary_sha256": multi,
                               "description": "libcacheflex scalar cf_gemm_fp16 in the guest (%s)" % case,
                               "guest_ns": g["guest_ns"] if g else None}
            rec["correctness"] = dict(g["correctness"]) if g and "correctness" in g else plain_correctness("FAIL", "none")
            if g and "fp64_correctness" in g:
                rec["correctness"]["fp64_reference"] = g["fp64_correctness"]
        elif case.startswith("attention"):
            fused = case.endswith("fused")
            a = next((x for x in orc["attention"] if x["fused"] == fused), None)
            u = next((x for x in orc["attention"] if not x["fused"]), None)
            src = u if fused else a
            rec["workload"] = {"shape": N.attention_shape(a["tokens"], a["heads"], a["head_dim"]) if a else
                               {"op": "attention", "dims": {}}, "layout": "[heads][tokens][head_dim] FP16 Q/K/V/O",
                               "precision": "fp16 in, fp32 softmax and accumulate, fp16 out",
                               "seed": hex(a["seed"]) if a else None,
                               "input_sha256": sha256_text(json.dumps([a["seed"], a["tokens"], a["heads"], a["head_dim"]]))
                               if a else None, "output_sha256": a["guest_sha256"] if a else None, "binary_sha256": multi,
                               "description": "libcacheflex scalar cf_attention_fp16 (%s)" % ("fused flag 0x10" if fused
                                                                                              else "unfused"),
                               "guest_ns": a["guest_ns"] if a else None}
            rec["correctness"] = dict(src["correctness"]) if src and "correctness" in src else \
                plain_correctness("FAIL", "none")
            if fused:
                rec["correctness"]["note"] = ("fused output is SHA-identical to the unfused output; the numbers are "
                                              "the unfused dump's FP64 comparison")
            if status != "PASS":
                rec["correctness"]["verdict"] = "FAIL"
        else:
            rec["workload"] = {"shape": data_shape, "layout": "Sattolo pointer chase (64 B nodes), memcpy",
                               "precision": "n/a", "seed": None, "input_sha256": None,
                               "output_sha256": (ev.get("memcpy") or [{}])[0].get("sha256"), "binary_sha256": multi,
                               "description": "normal-L2 microbenchmark: load-to-use latency at 16/256/1024 KiB and a "
                                              "64 KiB memcpy with result check",
                               "l2": ev.get("l2"), "memcpy": ev.get("memcpy")}
            rec["correctness"] = plain_correctness(status, "memcpy destination == source (guest compare + SHA-256)")
    rec["artifacts"] = run_artifacts(W, cell, checks)
    if status != "PASS":
        rec["failure"] = [c["check"] for c in checks if not c["ok"]]
    return rec


def blocked_cell(W, ev, hres, klog, cell):
    rec = common(W, ev, hres, cell, "BLOCKED", None, klog)
    rec["workload"] = {"shape": {"op": "data_movement", "dims": {}}, "layout": None, "precision": None, "seed": None,
                       "input_sha256": None, "output_sha256": None, "binary_sha256": None,
                       "description": "not executable on this RTL"}
    rec["correctness"] = {"oracle": None, "tolerances": None, "atol": None, "rtol": None, "norm_error": None,
                          "checksums": {}, "verdict": "NOT_RUN"}
    rec["execution"] = {"argv": None, "cwd": None, "timeout_s": None, "exit_code": None, "start_utc": None,
                        "end_utc": None}
    rec["measurements"] = {"cycles": None, "duration_s": None, "clock_hz": None, "gflops": None,
                           "bandwidth_gbps": None, "counters": {}, "repetition_index": None, "roi": None}
    if cell == "LNX-T10":
        t10 = [c for c in ev.get("checks", []) if c["test"] == "T10_DIAG"]
        rec["linux_label"] = ev.get("labels", {}).get("T10", "LINUX_SCALAR_ONLY")
        rec["diagnostics"] = {"T10_DIAG": t10, "result": ev.get("results", {}).get("T10_DIAG")}
        p1s = (phase1_json(W.vlen, "receipts/vstart.json", W.phase1[1]) or {}).get("status", "missing")
        rec["blockers"] = [{
            "reason": "LINUX_SCALAR_ONLY: V is not advertised in the DTB and user RVV is off (vector use traps "
                      "SIGILL, T10_DIAG) because the Phase-1 Ocelot BL RTL does not restart vector instructions from "
                      "vstart != 0 (precise vector traps / context save-restore cannot be trusted; OS_LINUX_SPEC "
                      "LNX-012: boot with V disabled and label LINUX_SCALAR_ONLY); Linux vlenb readback is therefore "
                      "kernel-only (kernel_hw_vlenb in vector)",
            "prerequisite": "Ocelot RTL that passes the Phase-1 vstart != 0 restart probes at this width "
                            "(results/phase1/vlen_%d vstart receipt, currently %s), then the kernel's RVV "
                            "context path (CONFIG_RISCV_CACHEFLEX_RVV, linux/patches/linux) enabled and V advertised"
                            % (W.vlen, p1s),
            "evidence": "results/phase1/vlen_%d/receipts/vstart.json; results/phase3/vlen_%d/run/console.log "
                        "(@@CF CHECK T10_DIAG, @@CF LABEL T10 LINUX_SCALAR_ONLY)" % (W.vlen, W.vlen),
            "next_action": "requalify the vstart restart probes on a fixed Ocelot, rebuild the DTB with V and rerun "
                           "LNX-T10 (vlenb readback + numeric/mask/tail) ascending 128 -> 2048"}]
    elif cell in ("LNX-T13", "LNX-T14"):
        rec["blockers"] = [dict(U50_BLOCKER)]
    else:
        rec["blockers"] = [dict(CF_BLOCKER)]
    rec["artifacts"] = []
    return rec


def identity(vlen, cell):
    prof = PROFILES[vlen]["id"]
    return {"test_id": cell.split("/")[0], "cell_id": "%s/BL/linux_bl/%s" % (prof, cell), "environment": "rtl_sim",
            "vlen_bits": vlen, "variant": "BL"}


def receipt_name(cell):
    return cell.replace("/", "__") + ".json"


def width_aggregate(W, generated):
    paths = [str(W.rdir / receipt_name(c)) for c in CELLS if (W.rdir / receipt_name(c)).exists()]
    return CR.build_aggregate(paths, [identity(W.vlen, c) for c in CELLS], str(W.res), kind="qualification_summary",
                              description="Phase-3 G5L-RTL normal-L2 RV64 Linux on the Phase-1 Ocelot BL RTL at "
                                          "VLEN=%d (%s): every LNX-T cell of this width; narrative in %s"
                                          % (W.vlen, W.prof["id"], WIDTH_DETAILS), generated_utc=generated)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--vlen", type=int, required=True, choices=WIDTHS)
    ap.add_argument("--run-dir", required=True)
    ap.add_argument("--results", default=str(ROOT / "results/phase3"))
    a = ap.parse_args()
    W = Width(a.vlen, a.run_dir, a.results)
    if W.runj.get("vlen") != a.vlen:
        raise SystemExit("run %s is VLEN %s, not %d" % (W.run, W.runj.get("vlen"), a.vlen))
    W.phase1 = phase1_build(a.vlen, W.runj.get("simulator_sha256"))     # before anything published is replaced
    for d in ("receipts", "coverage"):
        if (W.res / d).exists():
            shutil.rmtree(W.res / d)
    for f in (WIDTH_DETAILS, WIDTH_AGG):
        if (W.res / f).exists():
            (W.res / f).unlink()
    ev, orc, hres, klog = publish_run(W)
    verdicts = classify(ev, orc, W.man, hres)
    W.rdir.mkdir(parents=True, exist_ok=True)
    for cell in CELLS:
        rec = make_cell(W, ev, orc, hres, klog, cell, verdicts[cell]) if cell in verdicts else \
            blocked_cell(W, ev, hres, klog, cell)
        p = W.rdir / receipt_name(cell)
        write_json(p, rec)
        errs = CR.validate_receipt_file(str(p), expected_environment="rtl_sim")
        if errs:
            raise SystemExit("%s rejected by cforacle: %s" % (p, errs))
    gen = utc_now()
    agg = width_aggregate(W, gen)
    write_json(W.res / WIDTH_AGG, agg)
    errs = CR.validate_aggregate_file(str(W.res / WIDTH_AGG), required_scope=[identity(W.vlen, c) for c in CELLS])
    if errs:
        raise SystemExit("aggregate rejected: %s" % errs)
    run_cells = {c: verdicts[c]["status"] for c in RUN_TESTS}
    details = {
        "aggregate": {"path": WIDTH_AGG, "sha256": sha256(W.res / WIDTH_AGG)},
        "inputs": sorted(os.path.relpath(p, W.res) for p in W.res.rglob("*")
                         if p.is_file() and p.name not in (WIDTH_AGG, WIDTH_DETAILS)),
        "vlen_bits": W.vlen, "build_profile": W.prof["id"], "variant": "BL", "boot_mode": "linux_bl",
        "linux_label": "LINUX_SCALAR_ONLY",
        "g5l_rtl_cells": run_cells,
        "g5l_rtl_width_status": "PASS" if all(v == "PASS" for v in run_cells.values()) else "FAIL",
        "blocked_cells": [c for c in CELLS if c not in verdicts],
        "harness": hres, "kernel_log": klog,
        "cycles_to_stage": {s["stage"]: s["uptime_s"] for s in ev.get("stages", [])},
        "sequence": json.loads((W.run / "sequence.json").read_text()) if (W.run / "sequence.json").exists() else None,
        "generated_utc": gen,
    }
    write_json(W.res / WIDTH_DETAILS, details)
    print(json.dumps({"vlen": W.vlen, "width_status": details["g5l_rtl_width_status"], "cells": run_cells}, indent=1))
    return 0 if details["g5l_rtl_width_status"] == "PASS" else 1


if __name__ == "__main__":
    sys.exit(main())
