"""Phase-3 receipt pipeline end to end on a synthetic boot run (no RTL needed).

The console is assembled in the exact formats OpenSBI (linux/opensbi/patches), the kernel patch,
/init, cf-run-tests and the sw/linux programs print; the GEMM / attention lines come from the
real guest C compiled natively.  make_receipts.py must turn a complete log into PASS cells
that the landed cforacle validator accepts, and must never PASS a cell whose evidence is
missing or wrong (the receipt is then FAIL, still schema-valid).
"""
import importlib.util
import json
import pathlib
import subprocess
import sys

import pytest
from conftest import ROOT, run_exe

from cforacle import receipts as CR

MAKE = ROOT / "experiments/phase3_linux/scripts/make_receipts.py"
SRCS = ["sw/linux/common/cf_lnx.c", "sw/linux/lib/cf_compute.c", "sw/linux/lib/libcacheflex.c"]


def phase1_simulator_sha(vlen):
    d = json.loads((ROOT / ("results/phase1/vlen_%d/build_receipt.json" % vlen)).read_text())
    return d["build"]["simulator_sha256"]


def opensbi_and_kernel():
    return """OpenSBI v1.2
Platform Name             : chipyard,TestHarness
Domain0 Next Address      : 0x0000000080200000
Domain0 Next Arg1         : 0x0000000088000000
Domain0 Next Mode         : S-mode
Boot HART MEDELEG         : 0x000000000000b109
CacheFlex spm_fault (cause 24) delegated to S-mode: no (medeleg[24] not writable on this RTL)
[    0.000000] Linux version 6.2.0-cacheflex (cacheflex@build-host-phase3) (riscv64-unknown-linux-gnu-gcc (g2ee5e430018) 12.2.0) #1 Fri Jan  1 00:00:00 UTC 2027
[    0.000000] cacheflex: boot handoff hart=0 a1=0x88000000 satp=0x0 sstatus=0x200000000 (S-mode entry, ok)
[    0.000000] cacheflex: boot_mode=linux_bl hw=absent (no CacheFlex DT node) l2_ways=8 l2_sets=1024 hw_vlenb=16
[    0.000000] cacheflex: errata ocelot_sfence_addr: page TLB flushes use the full sfence.vma (NBDTLB tlb.scala:339)
[    0.100000] Freeing unused kernel image (initmem) memory: 144K
[    0.100000] Run /init as init process
"""


ABI_LNX_04 = ("order_unreadable_version_efault", "order_bad_version_before_payload", "order_no_hw_before_payload",
              "query_caps_copy_out_efault", "order_inherited_fd_first")
UMODE_TRAPS = ("umode_spm_insns_sigill", "umode_spm_csrs_sigill")


def user_lines(gemm, attn):
    out = ["@@CF PID1 pid=1 comm=init cmdline=earlycon=sbi console=hvc0 rdinit=/init",
           "@@CF STAGE pid1 uptime=0.12",
           "@@CF UNAME Linux cacheflex 6.2.0-cacheflex #1 riscv64 GNU/Linux"]
    for blk in ("cpuinfo", "meminfo"):
        out += ["@@CF BEGIN %s" % blk, "line of %s" % blk, "@@CF END %s" % blk]
    out += ["@@CF BEGIN iomem", "80000000-8003ffff : Reserved", "80200000-8dffffff : System RAM",
            "  80201000-80cc64bf : Kernel image", "8e000000-8fffffff : Reserved", "@@CF END iomem"]
    out += ["@@CF BOOTMODE linux_bl", "@@CF ISA rv64imafdc_zicsr_zifencei_zihpm",
            "@@CF ELF name=/usr/bin/cf_hello pid=40 ppid=1 uid=0 machine=riscv64 release=6.2.0-cacheflex",
            "@@CF EXIT hello_static rc=0",
            "@@CF ELF name=/usr/bin/cf_hello.dyn pid=41 ppid=1 uid=0 machine=riscv64 release=6.2.0-cacheflex",
            "@@CF EXIT hello_dynamic rc=0"]
    out += ["@@CF BEGIN T03 pid=22"]     # test sections have no END: never raw blocks
    out += ["@@CF CHECK T03 check%02d PASS ok" % i for i in range(30)]
    out += ["@@CF RESULT T03 PASS checks=30 failed=0", "@@CF EXIT lnx_sys rc=0",
            "@@CF CHECK T10_DIAG kernel_hw_vlenb PASS 16", "@@CF CHECK T10_DIAG user_rvv_off_sigill PASS ok",
            "@@CF LABEL T10 LINUX_SCALAR_ONLY", "@@CF RESULT T10_DIAG PASS checks=2 failed=0", "@@CF EXIT rvv_probe rc=0"]
    out += gemm
    out += attn
    out += ["@@CF L2BENCH rdcycle=1 accesses=512",
            "@@CF L2 ws_kib=16 lines=256 accesses=512 ns=1 ns_per_access=12.0 cycles_per_access=4.0 checksum=1",
            "@@CF L2 ws_kib=256 lines=4096 accesses=512 ns=1 ns_per_access=30.0 cycles_per_access=9.0 checksum=1",
            "@@CF L2 ws_kib=1024 lines=16384 accesses=512 ns=1 ns_per_access=90.0 cycles_per_access=30.0 checksum=1",
            "@@CF MEMCPY kib=64 ns=1 bytes_per_us=10.0 equal=1 sha256=" + "ab" * 32, "@@CF EXIT l2bench rc=0",
            "[    1.000000] cacheflex: /dev/cacheflex UAPI 1.0 backend=none (no CacheFlex hardware: fail closed)"]
    out += ["@@CF BEGIN T16 pid=35 uid=0"]
    out += ["@@CF CHECK T16 check%02d PASS ok" % i for i in range(30)]
    out += ["@@CF CHECK T16 %s PASS ok" % n for n in ABI_LNX_04 + UMODE_TRAPS]
    out += ["@@CF CHECK T16 zero_spm_ops PASS spm_ops=0", "@@CF RESULT T16 PASS checks=38 failed=0",
            "@@CF BEGIN DIAG_SWMODEL", "@@CF RESULT DIAG_SWMODEL PASS checks=40 failed=0", "@@CF EXIT uapi rc=0",
            "@@CF LIBCAPS name=/usr/bin/cf_hello.dyn rc=0 (ok) abi_version=0x00010000 flags=0x1",
            "@@CF EXIT uapi_dynamic_caps rc=0"]
    out += ["@@CF KCOUNTER %s=0" % c for c in ("spm_ops", "ctx_save", "ctx_restore", "spill", "fill", "spm_trap",
                                                "exec_flush", "fork_copy", "task_release", "vstate_first_use")]
    out += ["@@CF BEGIN interrupts", "  5:        207  RISC-V INTC   5 Edge      riscv-timer", "@@CF END interrupts"]
    out += ["@@CF STAGE done uptime=2.5", "@@CF DONE", "@@CF STAGE poweroff uptime=2.6", "@@CF POWEROFF"]
    return "\n".join(out) + "\n"


@pytest.fixture(scope="module")
def guest_workload_lines(host_build):
    gemm = host_build("cf_gemm_p", ["sw/linux/workloads/cf_gemm.c", *SRCS])
    attn = host_build("cf_attention_p", ["sw/linux/workloads/cf_attention.c", *SRCS])
    lines = []
    for argv, name in (([gemm, "--shape", "16", "16", "64", "--seed", "0xCF04"], "gemm_t04"),
                       ([gemm, "--w", "all", "--scale", "64"], "gemm_w_scaled"),
                       ([attn, "--tokens", "16", "--heads", "2", "--head-dim", "16", "--seed", "0xA704", "--dump"],
                        "attn_t04"),
                       ([attn, "--tokens", "16", "--heads", "2", "--head-dim", "16", "--seed", "0xA704", "--fused"],
                        "attn_t04_fused")):
        r = run_exe(argv)
        assert r.returncode == 0
        lines.append((name, r.stdout.splitlines() + ["@@CF EXIT %s rc=0" % name]))
    return lines


HARNESS_PASS = "verdict=PASS exit_code=0 cycles=123456789 wall_s=3600.0 khz=3.0 rtl_errors=0"


def synth_run(tmp: pathlib.Path, workload, drop=(), vlen=128, harness=HARNESS_PASS, rtl_console=(),
              simulator_sha=None, conda=None):
    bundle = tmp / "bundle"
    bundle.mkdir(parents=True)
    h = "1" * 64
    man = {
        "artifacts": {k: {"path": "x", "sha256": h} for k in ("opensbi_fw_payload", "kernel_image", "dtb", "initramfs",
                                                              "dram_image", "driver_module", "busybox")},
        "sources": {"chipyard": "0e7b02473accdf99ce06bf4e4b1036bcf86e6f78", "firemarshal": "f" * 40,
                    "sources": {n: {"sha": "a" * 40, "patch_set_sha256": h} for n in ("linux", "opensbi", "busybox")}},
        "user_elves_sha256": {"usr/bin/cf-tools": "2" * 64},
        "toolchains": {"linux_gnu_gcc": {"version_line": "riscv64-unknown-linux-gnu-gcc 12.2.0", "toolchain_sha256": h}},
        "dtb": {"isa_hardware": "rv64imafdcvZicsr_Zifencei_Zihpm", "isa_advertised": "rv64imafdc_zicsr_zifencei_zihpm"},
        "kernel": {"version": "6.2.0-cacheflex", "config_sha256": h, "cmdline": "earlycon=sbi console=hvc0 rdinit=/init",
                   "errata": ["ocelot_sfence_addr"]},
        "layout": {"kernel": "0x80200000", "dtb": "0x88000000"},
    }
    if conda:
        man["toolchains"]["conda"] = conda
    (bundle / "bundle_manifest.json").write_text(json.dumps(man))
    run = tmp / "run"
    run.mkdir()
    gem, att = [], []
    for name, lines in workload:
        (att if name.startswith("attn") else gem).extend(lines)
    text = opensbi_and_kernel() + user_lines(gem, att)
    for d in drop:
        text = "\n".join(ln for ln in text.splitlines() if d not in ln) + "\n"
    if rtl_console:     # Verilator prints failed assertions into the same stdout stream
        lines = text.splitlines()
        text = "\n".join(lines[:12] + list(rtl_console) + lines[12:]) + "\n"
    (run / "console.log").write_text(text)
    (run / "harness.log").write_text("[p1] RESULT %s\n" % harness)
    (run / "run.json").write_text(json.dumps({
        "vlen": vlen, "bundle": str(bundle), "tag": "synthetic", "start_utc": "2026-12-21T00:00:00Z",
        "end_utc": "2026-12-21T01:00:00Z", "wall_s": 3600.0, "wall_timeout_s": 86400, "exit_code": 0,
        "argv": ["sim", "+loadmem=dram.hex"], "cwd": str(run), "config": "SmallBobcatV128Config",
        "simulator_sha256": simulator_sha or phase1_simulator_sha(vlen)}))
    return run


def make(run, results, vlen=128):
    return subprocess.run([sys.executable, str(MAKE), "--vlen", str(vlen), "--run-dir", str(run), "--results",
                           str(results)], capture_output=True, text=True, timeout=300)


def receipts(results, vlen=128):
    d = results / ("vlen_%d" % vlen) / "receipts"
    return {json.loads(p.read_text())["cell_id"].split("/linux_bl/")[1]: json.loads(p.read_text())
            for p in d.glob("*.json")}


def test_complete_log_passes_every_run_cell(tmp_path, guest_workload_lines):
    run = synth_run(tmp_path, guest_workload_lines)
    r = make(run, tmp_path / "results")
    assert r.returncode == 0, r.stdout[-3000:] + r.stderr[-3000:]
    recs = receipts(tmp_path / "results")
    run_cells = [c for c, x in recs.items() if x["status"] == "PASS"]
    assert len(run_cells) == 16, sorted(run_cells)            # T01-T03, 11 T04 cells, T15, T16
    for cell in ("LNX-T05", "LNX-T06", "LNX-T07", "LNX-T08", "LNX-T09", "LNX-T10", "LNX-T11", "LNX-T12",
                 "LNX-T13", "LNX-T14"):
        assert recs[cell]["status"] == "BLOCKED" and recs[cell]["blockers"], cell
    assert recs["LNX-T10"]["linux_label"] == "LINUX_SCALAR_ONLY"
    assert recs["LNX-T04/gemm_W1_s64"]["correctness"]["tolerances"] == "exact_bitwise"
    assert recs["LNX-T04/attention"]["workload"]["shape"]["op"] == "attention"
    d = tmp_path / "results/vlen_128"
    for p in (d / "receipts").glob("*.json"):
        assert CR.validate_receipt_file(str(p), expected_environment="rtl_sim") == [], p.name
    assert CR.validate_aggregate_file(str(d / "qualification.json")) == []
    det = json.loads((d / "qualification.details.json").read_text())
    assert det["g5l_rtl_width_status"] == "PASS"
    assert det["aggregate"]["sha256"] == CR.sha256_file(str(d / "qualification.json"))
    # cross-width aggregates: the other four widths are NOT_RUN entries, never missing
    s = subprocess.run([sys.executable, str(MAKE.with_name("summarize.py")), "--results", str(tmp_path / "results")],
                       capture_output=True, text=True, timeout=300)
    assert s.returncode == 0, s.stderr[-3000:]
    res = tmp_path / "results"
    for name in ("linux_qualification_summary.json", "readiness_matrix.json"):
        assert CR.validate_aggregate_file(str(res / name)) == [], name
        agg = json.loads((res / name).read_text())
        st = {(e["vlen_bits"], e["cell_id"].split("/linux_bl/")[1]): e["status"] for e in agg["entries"]}
        assert st[(128, "LNX-T02")] == "PASS" and st[(2048, "LNX-T02")] == "NOT_RUN"
        det = json.loads((res / name.replace(".json", ".details.json")).read_text())
        assert det["aggregate"]["sha256"] == CR.sha256_file(str(res / name))
    rd = json.loads((res / "readiness_matrix.details.json").read_text())["linux_readiness"]
    assert rd["linux_boot_pid1_rtl"]["per_width"] == {"128": "PASS", "256": "NOT_RUN", "512": "NOT_RUN",
                                                      "1024": "NOT_RUN", "2048": "NOT_RUN"}
    assert rd["linux_rvv_userspace"]["label"] == "LINUX_SCALAR_ONLY"


def test_order_check_refuses_out_of_order_width(tmp_path):
    q = MAKE.with_name("qualify.py")
    r = subprocess.run([sys.executable, str(q), "--vlen", "256", "--order-check-only", "--results", str(tmp_path)],
                       capture_output=True, text=True)
    assert r.returncode == 2 and json.loads(r.stdout)["previous_width_status"] == "missing"
    r = subprocess.run([sys.executable, str(q), "--vlen", "128", "--order-check-only", "--results", str(tmp_path)],
                       capture_output=True, text=True)
    assert r.returncode == 0 and json.loads(r.stdout)["allowed"]
    (tmp_path / "vlen_128").mkdir()
    (tmp_path / "vlen_128/qualification.details.json").write_text(json.dumps({"g5l_rtl_width_status": "FAIL"}))
    r = subprocess.run([sys.executable, str(q), "--vlen", "256", "--order-check-only", "--results", str(tmp_path)],
                       capture_output=True, text=True)
    assert r.returncode == 2


@pytest.mark.parametrize("drop, cell", [
    ("@@CF DONE", "LNX-T02"),
    ("Run /init as init process", "LNX-T02"),
    ("@@CF RESULT T03", "LNX-T03"),
    ("boot handoff", "LNX-T01"),
    ("errata ocelot_sfence_addr", "LNX-T01"),
    ("@@CF KCOUNTER spm_ops", "LNX-T15"),
    ("@@CF RESULT T16", "LNX-T16"),
    ("order_inherited_fd_first", "LNX-T16"),        # a guest from before ABI-LNX-04
    ("umode_spm_insns_sigill", "LNX-T16"),
    ("umode_spm_csrs_sigill", "LNX-T16"),
    ("@@CF EXIT attn_t04 rc", "LNX-T04/attention"),
])
def test_missing_evidence_is_fail_not_pass(tmp_path, guest_workload_lines, drop, cell):
    run = synth_run(tmp_path, guest_workload_lines, drop=(drop,))
    r = make(run, tmp_path / "results")
    assert r.returncode == 1, r.stdout[-2000:] + r.stderr[-2000:]
    recs = receipts(tmp_path / "results")
    assert recs[cell]["status"] == "FAIL" and recs[cell]["failure"], recs[cell].get("checks")
    assert CR.validate_receipt_file(str(tmp_path / "results/vlen_128/receipts" / (cell.replace("/", "__") + ".json")),
                                    expected_environment="rtl_sim") == []


def test_wrong_gemm_result_is_fail(tmp_path, guest_workload_lines):
    wl = []
    for name, lines in guest_workload_lines:
        if name == "gemm_w_scaled":
            lines = [ln.replace("sha256=", "sha256=0") [:-1] if " name=W3 " in ln else ln for ln in lines]
        wl.append((name, lines))
    run = synth_run(tmp_path, wl)
    r = make(run, tmp_path / "results")
    assert r.returncode == 1
    recs = receipts(tmp_path / "results")
    assert recs["LNX-T04/gemm_W3_s64"]["status"] == "FAIL"
    assert recs["LNX-T04/gemm_W2_s64"]["status"] == "PASS"


NBDTLB = ("[22695000] %Error: NBDTLB.sv:691: Assertion failed in TOP.TestHarness.chiptop.system.tile_prci_domain."
          "tile_reset_domain_boom_tile.lsu.dtlb.assert__assert_1: 'assert' failed.")


@pytest.mark.parametrize("harness, console", [
    ("verdict=RTL_ASSERT_STORM exit_code=125 cycles=13366892 wall_s=4000.0 khz=3.0 rtl_errors=200", ()),
    ("verdict=PASS exit_code=0 cycles=123456789 wall_s=3600.0 khz=3.0 rtl_errors=2", ()),
    (HARNESS_PASS, (NBDTLB,)),
    ("verdict=HANG exit_code=124 cycles=123456789 wall_s=3600.0 khz=3.0 rtl_errors=0", ()),
])
def test_rtl_assertion_or_bad_harness_verdict_fails_every_run_cell(tmp_path, guest_workload_lines, harness, console):
    """A complete guest log is still FAIL everywhere when an RTL assertion fired or the run did not end in PASS."""
    run = synth_run(tmp_path, guest_workload_lines, harness=harness, rtl_console=console)
    r = make(run, tmp_path / "results")
    assert r.returncode == 1, r.stdout[-2000:] + r.stderr[-2000:]
    recs = receipts(tmp_path / "results")
    assert not [c for c, x in recs.items() if x["status"] == "PASS"]
    assert recs["LNX-T02"]["status"] == "FAIL" and recs["LNX-T04/gemm_16x16x64"]["status"] == "FAIL"
    alog = (tmp_path / "results/vlen_128/run/assertions.log").read_text()
    assert all(x in alog for x in console)
    for p in (tmp_path / "results/vlen_128/receipts").glob("*.json"):
        assert CR.validate_receipt_file(str(p), expected_environment="rtl_sim") == [], p.name


def test_every_page_of_the_reserved_regions_is_checked(make_receipts_module):
    """All 32 MiB are reserved; giving any region's last page back to System RAM is caught (RUN_PARAMS is one page)."""
    M = make_receipts_module
    assert M.reserved_in_iomem(["8e000000-8fffffff : Reserved"])
    layout = {r["name"]: (int(r["base"], 16), int(r["size"], 16)) for r in M.REG["memory_map"]["dram_layout"]}
    assert sum(layout[n][1] for n in M.RESERVED_REGIONS) == 0x2000000
    for name in M.RESERVED_REGIONS:
        page = sum(layout[name]) - 0x1000
        iomem = ["8e000000-%08x : Reserved" % (page - 1), "%08x-%08x : System RAM" % (page, page + 0xfff),
                 "%08x-8fffffff : Reserved" % (page + 0x1000)]
        assert not M.reserved_in_iomem(iomem), name


def test_unhonoured_reserved_memory_fails_t01(tmp_path, guest_workload_lines):
    """The first VLEN=128 kernel could not reserve the MAILBOX no-map region (top MiB of RAM)."""
    wl = [(n, ls) for n, ls in guest_workload_lines]
    run = synth_run(tmp_path, wl)
    con = (run / "console.log").read_text()
    con = con.replace("8e000000-8fffffff : Reserved", "8e000000-8fefffff : Reserved\n8ff00000-8fffffff : System RAM")
    con = con.replace("[    0.100000] Freeing unused",
                      "[    0.000000] OF: fdt: Reserved memory: failed to reserve memory for node 'mailbox@8ff00000': "
                      "base 0x000000008ff00000, size 1 MiB\n[    0.100000] Freeing unused")
    (run / "console.log").write_text(con)
    r = make(run, tmp_path / "results")
    assert r.returncode == 1
    recs = receipts(tmp_path / "results")
    assert recs["LNX-T01"]["status"] == "FAIL" and recs["LNX-T02"]["status"] == "PASS"


# ---- the receipts name the RTL that ran, not the RTL checked out when they are written

@pytest.fixture(scope="module")
def make_receipts_module():
    spec = importlib.util.spec_from_file_location("make_receipts", MAKE)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_receipts_refuse_a_simulator_no_phase1_build_describes(tmp_path, guest_workload_lines):
    run = synth_run(tmp_path, guest_workload_lines, simulator_sha="3" * 64)
    r = make(run, tmp_path / "results")
    assert r.returncode != 0 and "no Phase-1 build receipt" in r.stderr, r.stderr[-2000:]
    assert not receipts(tmp_path / "results")


def test_receipts_name_the_rtl_of_the_simulator(tmp_path, guest_workload_lines):
    run = synth_run(tmp_path, guest_workload_lines)
    assert make(run, tmp_path / "results").returncode == 0
    p1 = json.loads((ROOT / "results/phase1/vlen_128/build_receipt.json").read_text())
    for cell, x in receipts(tmp_path / "results").items():
        for k in ("chipyard", "ocelot"):
            assert x["source_revisions"][k] == p1["source_revisions"][k], (cell, k)
        assert x["tools"]["simulator"] == p1["tools"]["simulator"], cell


def test_receipts_record_the_guest_toolchain_packages(tmp_path, guest_workload_lines):
    conda = {"compiler": {"path": "/pkgs/x-gcc", "sha256": "4" * 64},
             "packages": [{"name": "riscv-tools", "version": "1.0.3", "archive_sha256": "5" * 64}]}
    (tmp_path / "new").mkdir()
    assert make(synth_run(tmp_path / "new", guest_workload_lines, conda=conda), tmp_path / "new/results").returncode == 0
    assert all(x["tools"]["guest_toolchain_packages"] == conda for x in receipts(tmp_path / "new/results").values())
    files = sorted((tmp_path / "new/results/vlen_128/receipts").glob("*.json"))
    assert len(files) == 26
    for p in files:
        assert CR.validate_receipt_file(str(p), expected_environment="rtl_sim") == [], p.name
    # a manifest from before the pins: recorded as unknown, never filled in from this host
    (tmp_path / "old").mkdir()
    assert make(synth_run(tmp_path / "old", guest_workload_lines), tmp_path / "old/results").returncode == 0
    assert all(x["tools"]["guest_toolchain_packages"] is None for x in receipts(tmp_path / "old/results").values())


def test_a_replaced_phase1_build_is_found_in_history(tmp_path, make_receipts_module):
    """An RTL fix rebuilds the Phase-1 simulator while a boot of the old one is still running."""
    d = tmp_path / "results/phase1/vlen_128"
    (d / "receipts").mkdir(parents=True)

    def git(*args):
        r = subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", *args], cwd=tmp_path,
                           capture_output=True, text=True)
        assert r.returncode == 0, r.stderr
        return r.stdout.strip()

    def build(sha, ocelot, vstart):
        (d / "build_receipt.json").write_text(json.dumps(
            {"build": {"simulator_sha256": sha}, "source_revisions": {"ocelot": ocelot}}))
        (d / "receipts/vstart.json").write_text(json.dumps({"status": vstart}))
        git("add", "-A")
        git("commit", "-q", "-m", ocelot)
        return git("rev-parse", "HEAD")

    git("init", "-q")
    old = build("a" * 64, "old-rtl", "FAIL")
    build("b" * 64, "new-rtl", "PASS")
    M = make_receipts_module
    rec, rev = M.phase1_build(128, "a" * 64, root=tmp_path)
    assert (rec["source_revisions"]["ocelot"], rev) == ("old-rtl", old)
    assert M.phase1_json(128, "receipts/vstart.json", rev, root=tmp_path)["status"] == "FAIL"
    rec, rev = M.phase1_build(128, "b" * 64, root=tmp_path)
    assert (rec["source_revisions"]["ocelot"], rev) == ("new-rtl", None)
    assert M.phase1_json(128, "receipts/vstart.json", rev, root=tmp_path)["status"] == "PASS"
    for unknown in ("c" * 64, None):
        with pytest.raises(SystemExit, match="no Phase-1 build receipt"):
            M.phase1_build(128, unknown, root=tmp_path)
