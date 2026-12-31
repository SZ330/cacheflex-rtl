"""On-card tests of Gate G5 and the exact commands that run them (standard library only, Python 3.6 or later).

One table for two users: board_session.py runs it on the board host, board_receipts.py quotes it in the BLOCKED
receipts.  FPGA-HW-01..12 below, with their commands and `expect`, are the accepted catalogue of the FPGA-HW gate
(VERIFICATION_SPEC section 5) under U50-V09.  A receipt counts for its own test ID only: a PASS of FPGA-HW-* is never
credited to the preflight (U50-B*) or to the SPM conversion, bridge and coherence gates (U50-S*).

Every command is a list of words; `{...}` words are filled in per profile:

  {dev}      --device argument (xrt:<BDF>)             {xclbin}  the profile's .xclbin
  {guest}    guest/<profile id>                        {other}   guest/<id of another width of the same variant>
  {otherx}   the .xclbin of that other width           {out}     output directory of the step
  {vlen}     VLEN of the profile                       {prev}    output directory of the step before
  {linux}    guest/linux/<profile id>: the start of the names of its guest Linux boot manifests

What a step must show is `expect`:
  pass       receipt status PASS: the host oracle recomputed the raw result buffer
  control    the guest ran to DONE with exit code 0 and every self-check of its log passed (no numerical claim)
  trap       STATUS.FAULT / GUEST_TRAP with mcause == `mcause`, receipt status FAIL
  timeout    device or host watchdog ended the run, receipt status FAIL
  exit       the guest ended with exit code `exit_code`, receipt status FAIL
  reject     the host refused before START
  interrupt  SIGINT after `after_s` seconds: exit code 130 and never PASS
  tool       the command exits 0, or 2 with a receipt that has no error (information tools report NOT_RUN)
  replay     every logged instruction of the run before agrees with the ISA model (replay.py exits 0 and says PASS)
  linux      a guest Linux boot (`boot_mode`) powered itself off, reached the completion categories `reached` and passed `programs`
             (linux_console.py), with SPM accesses exactly in linux_cf_enabled.  The host has no oracle for what a Linux guest
             computes, so the receipt itself stays BLOCKED, as with `control`
  linux_panic, linux_hang
             a guest Linux boot that is made to end: the kernel panics because its init ends, or init sleeps until the watchdog fires.
             The console shows it, the receipt says FAIL, and u50-run reset the guest by itself (LNX-T14)

A step with `only` = "bl" or "cf" is for that variant alone: steps(test, mode) gives the steps of one variant.
"""
from collections import OrderedDict

VLENS = (128, 256, 512, 1024, 2048)
PROFILES = OrderedDict([
    (128, (("bl", "OcelotReference128"), ("cf", "U50CacheFlexVLEN128"))),
    (256, (("bl", "OcelotReference256"), ("cf", "U50CacheFlexVLEN256"))),
    (512, (("bl", "U50CacheBaselineVLEN512"), ("cf", "U50CacheFlexVLEN512"))),
    (1024, (("bl", "U50CacheBaselineVLEN1024"), ("cf", "U50CacheFlexVLEN1024"))),
    (2048, (("bl", "U50CacheBaselineVLEN2048"), ("cf", "U50CacheFlexVLEN2048")))])
SHELL = "xilinx_u50_gen3x16_xdma_5_202210_1"
INSTALLED_SHELL = "xilinx_u50_gen3x16_xdma_base_5"

ACCEPT = {"scalar": 0x01, "fp16_fma": 0x02, "vector_registers": 0x04, "vector_ops": 0x08, "load_store_stream": 0x10,
          "vstart_store": 0x20, "layer": 0x40, "vstart_in_beat": 0x80}
GEMM = ("W1", "W2", "W3", "W4", "W5", "W6", "W7")


# HW-SAFE-01 item 3 / V-022.  Goes into every test that runs `vstart_store`; what it leaves out is U50-V09b, `vstart_in_beat`
VSTART_NOTE = ("vstart_store leaves out restarts in a register after the first one of its 64-byte store beat (possible at VLEN 128 and "
               "256), on which tt_store_buffer.sv hung before Ocelot feb6947c: a PASS certifies neither those restarts (U50-V09b does) "
               "nor RVV demand paging")
VSTART_FIX = ("U50-V09b PASS on the card, on BL and on CF, at VLEN 128 and at VLEN 256, with bitstreams whose Ocelot is feb6947c or newer: "
              "masked and unmasked regular RVV stores with vstart in a register after the first one of its 64-byte beat, such as e8/m8 "
              "with vstart=32 and vl>32, byte for byte against the host oracle")

NO_SPM = ["--no-spm"]     # only `layer` uses the SPM: the other sections run as CF-OFF on a CacheFlex card


def order(vlens=VLENS, modes=("bl", "cf")):
    """(vlen, mode, profile id) in the only permitted order: ascending VLEN, BL before CF."""
    return [(v, m, p) for v in VLENS if v in vlens for m, p in PROFILES[v] if m in modes]


def patience(timeout_s):
    """Seconds the session gives a u50-run with this --timeout-ms: the tool itself gives up at most 10 % late, then writes its receipt."""
    return timeout_s + timeout_s // 10 + 120


def run(prog, expect, oracle=(), params=(), timeout_s=600, only=None, xclbin="{xclbin}", guest="{guest}", extra=(), **kw):
    cmd = ["u50-run", "--device", "{dev}", "--program", xclbin, "--elf", guest + "/" + prog + ".elf",
           "--manifest", guest + "/" + prog + ".manifest.json", "--require-telemetry",
           "--timeout-ms", str(timeout_s * 1000), "--console-out", "{out}/console.txt"]
    if oracle:
        cmd += ["--oracle", ",".join(oracle)]
    for name, value in params:
        cmd += ["--param", "%s=%s" % (name, value)]
    return dict(cmd=cmd + list(extra), expect=expect, only=only, timeout_s=patience(timeout_s), **kw)


def accept(*sections, **kw):
    params = [("CF_ACCEPT_TESTS", hex(sum(ACCEPT[s] for s in sections)))] + list(kw.pop("params", ()))
    extra = list(kw.pop("extra", ())) + ([] if "layer" in sections else NO_SPM)
    return run("u50_accept", "pass", sections, params, extra=extra, **kw)


def fault(kind, expect, **kw):
    return run("u50_accept", expect, (), [("CF_ACCEPT_TESTS", "0x1"), ("CF_ACCEPT_FAULT", kind)], extra=NO_SPM, **kw)


def tool(*cmd, **kw):
    return dict(cmd=list(cmd), expect=kw.pop("expect", "tool"), only=kw.pop("only", None), timeout_s=300, **kw)


def info(**kw):
    return tool("u50-info", "--device", "{dev}", "--program", "{xclbin}", "--require-telemetry", **kw)


# the test lists that linux/rvv/build_rvv_guest.py (U50_LISTS) boots with cacheflex.rvv=on
USER_RVV = ("context", "kernels")
DEFAULT_LINUX_HEARTBEAT_STALL_MS = 120000


def linux(mode, tests, programs, reached, timeout_s, stall_ms=DEFAULT_LINUX_HEARTBEAT_STALL_MS):
    """One boot of the LINUX_RVV guest (linux/rvv) in `mode` with the test list `tests` of its /init."""
    cmd = ["u50-run", "--device", "{dev}", "--program", "{xclbin}", "--manifest", "{linux}.%s.%s.manifest.json" % (mode, tests),
           "--require-telemetry", "--timeout-ms", str(timeout_s * 1000), "--heartbeat-stall-ms", str(stall_ms),
           "--console-out", "{out}/console.txt"]
    return dict(cmd=cmd, expect="linux", only="bl" if mode == "linux_bl" else "cf", timeout_s=patience(timeout_s), boot_mode=mode,
                programs=programs, reached=reached, user_rvv=tests in USER_RVV,
                uses_spm=mode == "linux_cf_enabled")


def stopped(mode, how, timeout_s):
    """One boot that is made to end early, `how` = "panic" or "hang"."""
    return dict(linux(mode, how, (), ("kernel_banner",), timeout_s), expect="linux_" + how)


def reset(mode):
    return tool("u50-reset", "--device", "{dev}", "--program", "{xclbin}", "--mode", mode)


def gemm(names, **kw):
    return run("gemm_bench", "pass", ["gemm_" + n for n in names], [("CF_GEMM_CASES", hex(sum(1 << GEMM.index(n) for n in names)))],
               timeout_s=7200, **kw)


SELFTEST = run("cf_selftest", "control", timeout_s=900)
STREAM = [("CF_ACCEPT_COPY_N", 1048576)]
STREAM_BUF = ["--result-gpa", "0x8f000000", "--result-size", "0x900000"]
EDGES = ("E-M1", "E-N1", "E-K1", "E-odd", "E-ntail", "E-ktail", "E-stride", "E-1x1x1", "E-misalign")
# case number of each edge case in sw/apps/gemm_bench.c (tests/fpga checks it)
EDGE_BITS = {"E-M1": 7, "E-N1": 8, "E-K1": 9, "E-1x1x1": 10, "E-odd": 11, "E-ntail": 12, "E-ktail": 13, "E-stride": 14,
             "E-misalign": 15}
PER_WIDTH = "every profile"
ONCE = "first profile"
CF = "cf"
BASIC = (128, 256)

# Known fault of the vector unit in every U50 bitstream so far (contracts/decision_log.md R14, item 6).  Nothing here hides it: a
# guest that it stops is a FAIL, and board_session.py names it as a possible cause.
ERRATUM = OrderedDict([
    ("id", "OCELOT-RESERVED-OPV"),
    ("ocelot", "feb6947c2b3c05e0663e6b1f49a90380cff483c6"),
    ("what", "While mstatus.VS / sstatus.VS is not Off, an instruction word with a reserved OP-V encoding (0xc70330d7 for one) goes to "
             "the vector unit even when it is only fetched on a mispredicted path.  The load queue entry it takes there is never "
             "released, and a later vsetvl, vector CSR access or vector restore, of any privilege, waits for ever: the core stops, "
             "without a trap."),
    ("where", "tt_id.sv, tt_lq.sv and tt_vec_illegal.sv of the Ocelot vector unit"),
    ("exposed", "code that runs with VS on: user programs with RVV under Linux, and bare-metal vector programs.  The guest's Linux "
                "and OpenSBI keep VS Off outside their vector save and restore and do not leak an entry, but the kernel's next "
                "restore stops when a user program did.  Ordinary compiled code has such words across two instructions (0x069300d7 "
                "in the C library).  Both boots of the fixed guest that ended on the RTL, at VLEN 128, stopped: expect it on the card"),
    ("rule", "a guest that stops is FAIL; this erratum is named as a possible cause, the run is not repeated and not excused"),
    ("bitstreams", "every current U50 bitstream: the six .xclbin of this bundle, both BL and CF at VLEN 128, 256 and 512"),
    ("fix", "RTL: decode reserved OP-V words as illegal instructions before issue, release the load queue entries of killed ones "
            "(ISA_ABI_SPEC.md ISA-DEC-01, MICROARCH_HW_SPEC.md HW-SAFE-01), then new bitstreams.  The work item Phase2-Ocelot-OPV-Fix "
            "has the RTL change; it is not in this bundle"),
    ("evidence", ["results/phase4/u50-linux-rvv/rtl_sim/vctx_%s_vlen%d/receipt.json" % (name, n)
                  for name in ("wrongpath_shipped", "user_reserved_word") for n in (128, 256, 512)]),
])
# Ocelot commits with the RTL change of ERRATUM["fix"]; make_bundle.py lists the erratum unless every .xclbin is proven to be from one
FIXED_IN = ("abf2db00c5a40e3665d24084922e62d2a2e57fd1",)


def has_erratum(index):
    """do the bitstreams of a bundle (its INDEX.json) have ERRATUM; an index that does not say so either way counts as yes"""
    return ERRATUM["id"] in [e["id"] for e in index.get("errata", [ERRATUM])]


T = OrderedDict()


def test(tid, what, *steps, **kw):
    """`scope`: PER_WIDTH or ONCE; `mode`: runtime_mode of its receipts; `missing`: why nothing can be run yet;
    `needs`: tests that must have passed before this one, on BL and on CF, at every width up to its own; a needed test
    has no needs itself.  U50-V09b for the tests that run RVV code on demand-paged memory, where any store can be restarted at any
    vstart (VERIFICATION_SPEC.md section 5); a booted guest and the SPM instructions for the driver checks (decision_log.md R14)."""
    T[tid] = dict(what=what, steps=list(steps), scope=kw.pop("scope", PER_WIDTH), mode=kw.pop("mode", "bare_metal"),
                  vlens=kw.pop("vlens", VLENS), variant=kw.pop("variant", None), missing=kw.pop("missing", None),
                  note=kw.pop("note", None), needs=kw.pop("needs", ()))
    if any("vstart_store" in w.split(",") for s in steps for w in s["cmd"]):
        T[tid]["note"] = "; ".join(x for x in (T[tid]["note"], VSTART_NOTE) if x)
    assert not kw, kw


def exposure(tid):
    """How ERRATUM can show in a test: the receipts say it for every test of a bundle whose bitstreams have it (has_erratum)."""
    steps = T[tid]["steps"]
    if any(s.get("user_rvv") for s in steps):
        return "exposed, a stop is likely: programs use RVV in user mode under Linux"
    if any(s["expect"].startswith("linux") for s in steps):
        return "not exposed: user mode has no RVV in these boots, kernel and firmware keep VS Off"
    if any(s["cmd"][0] in ("u50-run", "python3") and s["expect"] != "reject" for s in steps):
        return "exposed: bare-metal programs run with VS on from the start"
    return "no guest code: nothing of this test runs on the core, or no command is packaged"


# ---- preflight: a hard gate, nothing below runs before all of it has passed -----------------------------------------
XBUTIL = ("xbutil", "examine", "--device", "{bdf}", "--report")
test("U50-B01", "SKU, serial number and PCIe ID", tool(*XBUTIL + ("platform",)), info(), scope=ONCE, mode="none")
test("U50-B02", "installed shell is the platform the .xclbin was linked for",
     tool(*XBUTIL + ("platform",), stdout_has=(SHELL, INSTALLED_SHELL)), scope=ONCE, mode="none")
test("U50-B03", "HBM_CATTRIP_LS is owned by the static shell (Flow A)", scope=ONCE, mode="none",
     missing="a person compares pin J18 of every .xclbin, by its SHA-256 in evidence/link_cattrip.json, with the UG1371 master XDC "
             "installed on this host and fills in the form of `board_session.py attest` (--attest U50-B03=FILE)")
test("U50-B04", "airflow, power limit and telemetry", tool(*XBUTIL + ("electrical", "thermal", "mechanical")), info(),
     scope=ONCE, mode="none")
test("U50-B05", "PCIe / XRT link", tool(*XBUTIL + ("pcie-info",)),
     tool("xbutil", "validate", "--device", "{bdf}", "--run", "pcie-link", "--run", "sc-version"),
     scope=ONCE, mode="none")
test("U50-B06", "volatile, golden-safe load", tool("xbmgmt", "examine", keep="flash"),
     tool("u50-load", "--device", "{dev}", "--program", "{xclbin}", "--elf", "{guest}/u50_accept.elf", "--manifest",
          "{guest}/u50_accept.manifest.json"),
     tool("xbmgmt", "examine", same_as="flash"), scope=ONCE, mode="none")
test("U50-B07", "HBM calibration and 4 KiB AXI stress", info(),
     accept("load_store_stream", params=STREAM, extra=STREAM_BUF + ["--repeat", "8"]), scope=ONCE)
test("U50-B08", "host reset and recovery", reset("halt"), reset("soft"), reset("clear"), reset("full"), info(),
     accept("scalar"), scope=ONCE)

# ---- core baseline --------------------------------------------------------------------------------------------------
test("U50-C00", "supplied-fork RVV bring-up at VLEN 128, then 256", accept("vector_registers", "vector_ops", "vstart_store"),
     vlens=BASIC)
test("U50-C01", "scalar SoC, clock, HBM and host ABI", info(), accept("scalar"))
test("U50-C02", "PCIe-loaded scalar run against the host oracle", accept("scalar"))
test("U50-C03", "warm-cache HBM host / guest handoff", accept("scalar", "load_store_stream", extra=["--repeat", "5"]),
     accept("scalar", params=[("CF_ACCEPT_N", 333)]), accept("scalar", "load_store_stream"),
     note="the second run writes another image into the lines the first left in the L2; the host reads HBM only")
test("U50-C04", "trap and privilege receipts", fault(1, "trap", mcause=2), fault(2, "trap", mcause=5), fault(3, "trap", mcause=2),
     accept("scalar"))

# ---- vector gate of every width -------------------------------------------------------------------------------------
test("U50-V02", "runtime vlenb", accept("vector_registers"),
     note="the mailbox reports the vlenb the guest read; u50-run refuses a value other than the profile's")
test("U50-V03", "full-register roundtrip", accept("vector_registers"))
test("U50-V04", "FP16 FMA against the host oracle", accept("fp16_fma"))
test("U50-V05", "mask, tail, LMUL and stripmining", accept("vector_ops", "vstart_store"))
test("U50-V06", "vector load / store backpressure", accept("load_store_stream", params=STREAM, extra=STREAM_BUF))
test("U50-V09", "V02..V06 in one run", accept("scalar", "fp16_fma", "vector_registers", "vector_ops", "load_store_stream",
                                                "vstart_store"))
# not part of Gate G5 (FPGA-HW-06 stays as it is) or of scalar Linux: it decides about RVV under demand paging, U50-LNX-04 and 05
test("U50-V09b", "stores that restart in a register after the first one of its 64-byte beat", accept("vstart_in_beat"), vlens=BASIC)
HW = (("scalar", accept("scalar")), ("full registers and vlenb", accept("vector_registers")),
      ("FP16 FMA", accept("fp16_fma")), ("masks, tails, LMUL, strides, indices", accept("vector_ops")),
      ("load / store stream", accept("load_store_stream", params=STREAM, extra=STREAM_BUF)),
      ("stores that start at vstart != 0", accept("vstart_store")), ("GEMM W1..W3", gemm(GEMM[:3])),
      ("GEMM W4 and W5", gemm(GEMM[3:5])), ("GEMM W6 and W7", gemm(GEMM[5:])),
      ("odd-edge GEMM", run("gemm_bench", "pass", ["gemm_" + e for e in EDGES],
                            [("CF_GEMM_CASES", hex(sum(1 << EDGE_BITS[e] for e in EDGES)))], timeout_s=1800)),
      ("unfused and fused attention", run("attn_bench", "pass", ["attn"], timeout_s=7200)),
      ("attention followed by a dense layer", accept("layer")))
for _i, (_w, _s) in enumerate(HW, 1):
    test("FPGA-HW-%02d" % _i, "directed on-board check: " + _w, _s)

# ---- CacheFlex ------------------------------------------------------------------------------------------------------
REPLAY = ("python3", "src/experiments/u50_rvv/replay.py")
OPS_GPA, OPS_BYTES = "0x8f000000", "0x80000"     # p1_outbuf of experiments/u50_rvv/board.ld


def directed(prog, *cases):
    """A directed Phase 2 program (experiments/u50_rvv), then the replay of its instruction log on the ISA model."""
    return [run(prog, "control", timeout_s=900, extra=["--result-gpa", OPS_GPA, "--result-size", OPS_BYTES, "--output", "{out}/ops.bin",
                                                       "--output-size", OPS_BYTES]),
            tool(*REPLAY + ("--program", prog, "--vlen", "{vlen}", "--ops", "{prev}/ops.bin", "--console", "{prev}/console.txt",
                            "--cases", ",".join(cases), "--json", "{out}/replay.json"), expect="replay")]


CF_GEMM = gemm(GEMM[3:4])
test("U50-S01", "way allocation and release", SELFTEST, variant=CF)
test("U50-S02", "clean 64 B conversion", *directed("cf_vec", "V-005/"), variant=CF)
test("U50-S03", "dirty 64 B conversion", *directed("cf_vec", "V-006/"), variant=CF)
test("U50-S04", "spm_st / spm_ld", SELFTEST, CF_GEMM, variant=CF)
test("U50-S05", "coherent spm_cp", CF_GEMM, variant=CF)
test("U50-S06", "coherent spm_wb", *directed("cf_bridge", "V-009/"), variant=CF)
test("U50-S07", "concurrent normal and SPM accesses", CF_GEMM, variant=CF)
test("U50-S08", "branch squash", *directed("cf_bridge", "V-012/"), variant=CF)
test("U50-S09", "faulting bridge", *directed("cf_bridge", "V-011/", "O-11/"), variant=CF,
     note="physical addresses outside the DRAM; translation faults are in cf_vm.c, which is not packaged")
test("U50-S10", "O-01..12 ordering hazards", *directed("cf_bridge", *["O-%02d/" % i for i in range(1, 13)]), variant=CF)
test("U50-S11", "HBM backpressure", gemm(GEMM[4:5]), variant=CF)
test("U50-S12", "owner reuse", SELFTEST, variant=CF)
test("U50-S13", "context switch with live SPM state", SELFTEST, variant=CF,
     note="the monitor's context-switch checks; the OS half is U50-LNX-05")
test("U50-S14", "reset in the middle of a bridge transfer", dict(CF_GEMM, expect="interrupt", after_s=5), reset("soft"),
     SELFTEST, variant=CF)
test("U50-S15", "SPM counters: BL zero, CF non-zero", dict(CF_GEMM, spm="by variant"))

# ---- Linux ----------------------------------------------------------------------------------------------------------
# Test lists of the LINUX_RVV guest: `scalar` (kernel without RVV for user code, LINUX_SCALAR_ONLY), `context` (vector and SPM
# state under forced preemption), `kernels` (vector operations, GEMM W1..W7 and attention against their oracle, then `context`)
# and `handoff` (LNX-T13; LINUX_SCALAR_ONLY).
# 01..03 judge the programs they are about; 04 and 05, the claims that need everything, judge every program of their boots.  A boot is
# asked for the categories it can show by itself.  LINUX_CF_SINGLE_TASK and LINUX_CF_PREEMPTIVE stand for lists of tests
# (contracts/decision_log.md R14): board_session.py judges them at the end of a session, per width, with linux_console.qualify().
CF_ON = ("module_load", "dev", "kern_cf", "spm_ctx", "module_unload")
SYSTEM_BOOT = ("kernel_banner", "PID1")
SCALAR = [("linux_bl", "scalar"), ("linux_cf_disabled", "scalar")]


def scalar(programs, reached):
    return [linux(mode, tests, programs, SYSTEM_BOOT + reached, 300) for mode, tests in SCALAR]


def context(mode):
    return linux(mode, "context", ("rvv_ctx", "kern_bl") + (CF_ON if mode == "linux_cf_enabled" else ("uapi",)),
                 SYSTEM_BOOT + ("LINUX_RVV",), 600)


def kernels(mode):
    return linux(mode, "kernels", ("hello", "lnx_sys", "rvv_ctx", "rvv_ops", "kern_bl", "kern_bl_negative") +
                 (CF_ON if mode == "linux_cf_enabled" else ("uapi",)), SYSTEM_BOOT + ("LINUX_RVV",), 14400)


def handoff(mode, rounds):
    """LNX-T13: exchange data in HOST_SHARED, then run the system tests after unloading the modules."""
    programs = ("handoff", "lnx_sys")
    if mode == "linux_cf_enabled":
        programs = ("module_load", "handoff", "handoff_unload", "lnx_sys")
    step = linux(mode, "handoff", programs, SYSTEM_BOOT + ("LINUX_SCALAR_ONLY",), 300)
    return dict(step, cmd=step["cmd"] + ["--handoff", str(rounds)], handoff=rounds)


# LNX-T04: the scalar workloads of the bare Linux gate
WORKLOADS = ("gemm_t04", "gemm_w_scaled", "attn_t04", "attn_t04_fused", "l2bench")

test("U50-LNX-01", "normal-L2 Linux to PID 1", *scalar(("hello",) + WORKLOADS, ()), mode="linux_guest",
     note="the scalar workloads of LNX-T04 run in the same boot and are judged here")
test("U50-LNX-02", "VM, timers, scheduler, fork / exec, reboot", *(
    scalar(("lnx_sys",), ("LINUX_SCALAR_ONLY",)) + [reset("soft")] + scalar(("lnx_sys",), ("LINUX_SCALAR_ONLY",)) + [reset("full")] +
    scalar(("lnx_sys",), ("LINUX_SCALAR_ONLY",))), mode="linux_guest",
     note="the reboot is a reset of the guest by the host and a clean second boot to PID 1 on the loaded bitstream (decision_log.md "
          "R14), never a reboot of the host or a flash cycle: the mailbox firmware cannot load the images again, so a `reboot` by the "
          "guest itself needs the host too")
test("U50-LNX-03", "CacheFlex driver, UAPI, privilege", *(
    scalar(("uapi",), ()) + [linux("linux_cf_enabled", "context", ("module_load", "dev", "module_unload"), SYSTEM_BOOT, 600)]),
     mode="linux_guest", needs=("U50-LNX-01", "U50-LNX-02", "U50-S01"),
     note="U50-V09b is not needed: the owner's answer in contracts/decision_log.md R14")
# RVV user code on demand-paged memory
test("U50-LNX-04", "guest Linux BL / CF GEMM and attention", kernels("linux_bl"), kernels("linux_cf_enabled"),
     mode="linux_guest", needs=("U50-V09b",),
     note="W1..W7 at the sizes of BENCHMARK_PERF_SPEC section 2; the numeric oracle runs in the guest")
test("U50-LNX-05", "forced preemption and exit in the middle of a bridge transfer", context("linux_bl"),
     context("linux_cf_disabled"), context("linux_cf_enabled"), mode="linux_guest", needs=("U50-V09b",))
# the two board gates of OS_LINUX_SPEC.md section 3 that U50-LNX-01..05 do not contain
test("LNX-T13", "guest Linux and host DMA: fence, flush, invalidate, isolation, hashes", *[
    handoff(m, 8) for m in ("linux_bl", "linux_cf_disabled", "linux_cf_enabled")], mode="linux_guest",
     note="both sides hash what they wrote and what they read, each round with new data; the guest has old copies of the data in its "
          "caches from the second round on.  cf_hostshm handles DMA (decision_log.md R15, R16).  In enabled mode the guest "
          "holds and checks a /dev/cacheflex SPM allocation throughout the exchange.")
test("LNX-T14", "guest Linux cold boot, warm boot, panic and watchdog recovery", *(
    [tool("u50-info", "--device", "{dev}", "--program", "{otherx}", "--require-telemetry")] + scalar(("lnx_sys",), ("LINUX_SCALAR_ONLY",)) +
    [reset("soft")] + scalar(("lnx_sys",), ("LINUX_SCALAR_ONLY",)) +
    [stopped(m, "panic", 300) for m, _ in SCALAR] + scalar(("lnx_sys",), ("LINUX_SCALAR_ONLY",)) +
    [stopped(m, "hang", 60) for m, _ in SCALAR] + scalar(("lnx_sys",), ("LINUX_SCALAR_ONLY",))), mode="linux_guest",
     note="XRT keeps an image that is already loaded, so the bitstream of another width goes in first and the cold boot loads this "
          "one anew.  u50-run resets the guest after the panic and after the timeout by itself; no other reset comes before the next "
          "boot.  Only volatile images, never the QSPI")

# ---- workloads and physical sign-off --------------------------------------------------------------------------------
test("U50-W01", "scalar and FP16", accept("scalar", "fp16_fma"))
test("U50-W02", "GEMM W1..W7, BL and CF", *[gemm((n,)) for n in GEMM])
test("U50-W03", "odd-edge GEMM", HW[9][1])
test("U50-W04", "FlashAttention", HW[10][1])
test("U50-W05", "layer composition", accept("layer"))
test("U50-W06", "optional port sweeps", missing="optional: every profile has one 64-bit HBM port, a sweep needs other builds")
test("U50-P05", "temperature and power <= 75 W", dict(gemm(GEMM[4:5]), telemetry=True), info(), mode="bare_metal")
test("U50-P06", "stress and recovery", accept("scalar", "fp16_fma", "vector_registers", "vector_ops", "load_store_stream",
                                               extra=["--repeat", "50"], timeout_s=1200),
     fault(1, "trap", mcause=2), fault(4, "timeout", timeout_s=20), accept("scalar", "fp16_fma"))
test("U50-P07", "golden QSPI image protection", *T["U50-B06"]["steps"], scope=ONCE, mode="none")

# ---- host integration -----------------------------------------------------------------------------------------------
test("HOST-T01", "board and shell enumeration", info(), scope=ONCE, mode="none")
test("HOST-T02", "wrong image rejection", run("u50_accept", "reject", xclbin="{otherx}"), mode="none")
test("HOST-T03", "HBM buffer alignment, upload, download",
     tool("u50-load", "--device", "{dev}", "--program", "{xclbin}", "--elf", "{guest}/gemm_bench.elf", "--manifest",
          "{guest}/gemm_bench.manifest.json"), accept("load_store_stream", params=STREAM, extra=STREAM_BUF), mode="bare_metal")
test("HOST-T04", "scalar boot, run, readback", accept("scalar"))
test("HOST-T05", "guest ABI / vlenb mismatch rejection", run("u50_accept", "reject", guest="{other}"), mode="none")
test("HOST-T06", "warm-cache DMA handoff", *T["U50-C03"]["steps"])
test("HOST-T07", "repeated launch and reset", accept("scalar", extra=["--repeat", "20"]), reset("soft"), accept("scalar"),
     reset("full"), accept("scalar"))
test("HOST-T08", "trap and timeout receipts", fault(1, "trap", mcause=2), fault(5, "exit", exit_code=7),
     fault(4, "timeout", timeout_s=20), accept("scalar"))
test("HOST-T09", "host SIGINT gives no false PASS", fault(4, "interrupt", timeout_s=120, after_s=5), reset("soft"), accept("scalar"))
test("HOST-T10", "bad address rejection",
     run("u50_accept", "reject", extra=["--result-gpa", "0x90000000", "--result-size", "0x1000"]),
     run("u50_accept", "reject", extra=["--result-gpa", "0x80000000", "--result-size", "0x1000"]), mode="none")
test("HOST-T11", "power and thermal telemetry", dict(info(), telemetry=True), scope=ONCE, mode="none")
test("HOST-T12", "BL / CF receipts of every width", accept("scalar", "fp16_fma", "vector_registers", "vector_ops",
                                                             "load_store_stream", "vstart_store", "layer"))

PREFLIGHT = tuple(t for t in T if t.startswith("U50-B"))


def applies(tid, vlen, mode):
    t = T[tid]
    return vlen in t["vlens"] and t["variant"] in (None, mode)


def steps(tid, mode):
    return [s for s in T[tid]["steps"] if s["only"] in (None, mode)]


def needed(tid, vlen):
    """[(test, profile id)] that must have passed before `tid` runs on either variant of this width: both variants of every width up
    to it.  CF comes after BL, so `tid` waits for the other tests of both (board_session.jobs)."""
    return [(n, p) for n in T[tid]["needs"] for v, m, p in order() if v <= vlen and applies(n, v, m)]


def fill(cmd, **kw):
    out = []
    for w in cmd:
        for k, v in kw.items():
            w = w.replace("{%s}" % k, str(v))
        out.append(w)
    return out


def example(tid):
    """The commands of a test for its first profile, with the placeholders the board host fills in.  A test whose variants differ is
    shown for the first profile of each."""
    first = [x for x in order() if applies(tid, x[0], x[1])]
    shown = [next(x for x in first if x[1] == mode) for mode in ("bl", "cf") if any(x[1] == mode for x in first)]
    if all(s["only"] is None for s in T[tid]["steps"]):
        shown = first[:1]
    out = []
    for v, m, p in shown:
        oid = dict(PROFILES[256 if v == 128 else 128])[m]
        kw = dict(dev="xrt:$U50_BDF", bdf="$U50_BDF", mgmt="$U50_MGMT_BDF", xclbin="xclbin/%s.xclbin" % p, guest="guest/" + p,
                  linux="guest/linux/" + p, other="guest/" + oid, otherx="xclbin/%s.xclbin" % oid, out="$OUT", prev="$OUT", vlen=v)
        out += [" ".join(fill(s["cmd"], **kw)) for s in steps(tid, m)]
    return out
