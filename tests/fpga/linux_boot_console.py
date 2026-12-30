"""Consoles of the LINUX_RVV guest for the tests: the marker lines of real boots of linux/rvv with the check details left out.

Runs in the stand-in tools of test_u50_bundle.py too (standard library only).
"""
SYS = ("uname nanosleep_2ms clock_monotonic clock_realtime itimer_sigalrm null_load_sigsegv kernel_va_load_sigsegv text_store_sigsegv "
       "illegal_insn_sigill ebreak_sigtrap sret_from_user_sigill satp_from_user_sigill demand_paging mprotect_ro_store_sigsegv "
       "munmap_load_sigsegv pipe_rw brk proc_version getpid fork_cow_wait fork_exec_wait kill_sigterm child_segv_killed preemption "
       "sched_yield").split()
RVV_CTX = ("first_use_clean fork_copies_state exec_drops_state yield_switch forced_preemption signal_frame signal_entry_dirty "
           "signal_entry_clean demand_paging_store demand_paging_load kernel_vsave_vrestore_ran").split()
DEV = ("query_caps alloc_window alloc_reads_zero copy_in_out user_ops_and_driver_agree fence_status error_codes quota "
       "other_process_refused umode_privilege precise_faults release release_preserve").split()
SPM_CTX = ("all_ways_two_owners forced_preemption vector_state_with_spm windows_isolated kernel_switched_spm_context "
           "ways_free_after_exit fork_has_no_window sigkill_in_spm_cp sigkill_in_copy_in exit_without_fence fault_in_spm_cp "
           "exec_in_spm_cp").split()
RVV_OPS = "vlenb numeric mask tail".split()
HANDOFF = "module no_dev_mem root_only no_mmap bounds one_writer host_ready".split() + 8 * ["host_to_guest", "guest_to_host"] + [
    "guard_pages", "rounds", "module_removed"]                                 # LNX-T13 with 8 rounds
CORRUPTED = ("gemm_16x80x64", "attn_80x1x16", "attn_80x1x16_fused")            # the short sizes of kern_test.c
BOARD = tuple("gemm_W%d" % i for i in range(1, 8)) + ("attn_A256H2", "attn_A256H2_fused", "attn_A2048_fused")
# what the scalar workloads printed on the card and in RTL simulation, the same at every width
GEMM = (("custom", 1, 16, 16, 64, "ed3ee129a0614e8c8499b52b39af24b2ceedd8a12828b8fa2037a4210b3b757a"),
        ("W1", 64, 2, 172, 64, "aae34cce698f5c3ce7989b4660b4757b02913ad6b0a5e6002d7f74753489a333"),
        ("W2", 64, 4, 64, 64, "677256113d8231307d6fbeaf47b6713d90f61b457f8831756279a3d8b22a915d"),
        ("W3", 64, 4, 32, 32, "1b0ff175df639dcde27193848f17f32e3573aea06f6091675ec1eb783ea4327a"),
        ("W4", 64, 8, 12, 12, "f41df9e58860611188ccd4fd147d98fc78e9a0907150fae54aa58170642d4ac4"),
        ("W5", 64, 32, 32, 32, "1410528d51c17731363f43b666f1f8bfe796034d2529793dd5258e88cdadeec0"),
        ("W6", 64, 32, 32, 1, "2012d87f2badafe33eb70d9fab7cd0fb4d0c98fd674c20302f92fb5d5d4d0460"),
        ("W7", 64, 13, 16, 4, "7c5a27934c8b3e0da40c4d39a81519341e2818271b949a9e7a757a1a35b62a5e"))
ATTN = "c3bb6563898efedc956b592c904934708edad32c0706c5e2e740858e694b141c"
L2 = ((16, 4177920), (256, 67384384), (1024, 279570368))
SCALAR = ("gemm_t04", "gemm_w_scaled", "attn_t04", "attn_t04_fused", "l2bench")  # LNX-T04, judged by their output


def kernels(cf, works):
    out = ["user_cycle_counter"]
    for w in works:
        out += ["%s/%s/%s" % (w, a, c) for a in (("RVV_BL", "RVV_CF") if cf else ("RVV_BL",)) for c in ("cold", "warm", "oracle")]
        out += [w + "/bl_equals_cf"] if cf else []
    return out


def results(name, tests, mode):
    """[(test, checks)] of a program, the names as the guest programs print them."""
    works = BOARD if tests == "kernels" and name != "kern_bl_negative" else CORRUPTED
    handoff = HANDOFF
    if mode == "linux_cf_enabled":
        handoff = HANDOFF + ["spm_alloc", "spm_write", "spm_release"] + ["spm_pattern"] * 9
    return {"lnx_sys": [("T03", SYS)], "rvv_ctx": [("U50-LNX-05/rvv", RVV_CTX)], "rvv_ops": [("LNX-T10", RVV_OPS)],
            "kern_bl": [("U50-LNX-04/bl", kernels(0, works))], "kern_bl_negative": [("U50-LNX-04/bl", kernels(0, works))],
            "module_load": [("U50-LNX-03/module", ["insmod", "bound_to_hardware", "no_way_owned"])], "dev": [("U50-LNX-03/cf", DEV)],
            "kern_cf": [("U50-LNX-04/cf", kernels(1, works))], "spm_ctx": [("U50-LNX-05/cf", SPM_CTX)],
            "module_unload": [("U50-LNX-03/module", ["rmmod_busy", "rmmod"])],
            "handoff": [("LNX-T13/handoff", handoff)],
            "uapi": [("T16", ["c%d" % i for i in range(32)]), ("DIAG_SWMODEL", ["c%d" % i for i in range(30)])]}.get(name, [])


FEATURES = {"linux_bl": 'hw_present=0 dt_node=0 reason="no sz330,cacheflex device-tree node (normal-L2 SoC)" spm_isa_version=0x0',
            "linux_cf_disabled": 'hw_present=0 dt_node=1 reason="CacheFlex present but disabled by boot mode linux_cf_disabled" '
                                 "spm_isa_version=0x100",
            "linux_cf_enabled": 'hw_present=1 dt_node=1 reason="present" spm_isa_version=0x100'}


def programs(mode, tests):
    """What linux/rvv/rootfs/cf-run-tests runs for a boot mode and a test list (scalar, context, kernels, handoff; panic and hang:
    nothing)."""
    if tests in STOPPED:
        return []
    if tests == "handoff":
        if mode == "linux_cf_enabled":
            return ["module_load", "handoff", "handoff_unload", "lnx_sys"]
        return ["handoff", "lnx_sys"]
    rvv = tests != "scalar"
    out = ["hello", "lnx_sys"] if tests in ("scalar", "kernels") else []
    out += ["rvv_ctx"] if rvv else list(SCALAR)
    out += ["rvv_ops"] if tests == "kernels" else []
    out += ["kern_bl"] if rvv else []
    out += ["kern_bl_negative"] if tests == "kernels" else []
    if mode != "linux_cf_enabled":
        return out + ["uapi"]
    return out + (["module_load", "dev", "kern_cf", "spm_ctx", "module_unload"] if rvv else [])


def outputs(name):
    """The output lines of the scalar workloads."""
    gemm = {"gemm_t04": GEMM[:1], "gemm_w_scaled": GEMM[1:]}.get(name, ())
    return (["@@CF GEMM name=%s scale=%d M=%d N=%d K=%d seed=1 algo=0 rc=0 ns=2583000 macs=1 sha256=%s" % g for g in gemm] +
            ["@@CF ATTN tokens=16 heads=2 head_dim=16 seed=42756 fused=%d rc=0 ns=3079000 sha256=%s" % (name.endswith("fused"), ATTN)
             for _ in range(name.startswith("attn_t04"))] +
            ["@@CF L2 ws_kib=%d lines=1 accesses=512 ns=90000 checksum=%d" % x for x in (L2 if name == "l2bench" else ())])


# the end of a boot whose init is not /init: LNX-T14
STOPPED = {"panic": ["[    0.217200] Run /bin/false as init process",
                     "[    0.226100] Kernel panic - not syncing: Attempted to kill init! exitcode=0x00000100",
                     "[    0.226900] CPU: 0 PID: 1 Comm: false Not tainted 6.2.0-cacheflex #7", "[    0.227800] Call Trace:", ""],
           "hang": ["[    0.217200] Run /bin/sleep as init process", ""]}


def console(mode, tests, vlen, fail=None, without=()):
    """The console of a boot; `fail` names a program with a failing check, `without` programs the guest does not have and checks it
    does not print."""
    if tests in STOPPED:
        return "\n".join(["OpenSBI v1.2", "[    0.000000] Linux version 6.2.0-cacheflex (cacheflex@build-host-phase3) #7 @1798761600"] +
                         STOPPED[tests])
    out = ["OpenSBI v1.2", "[    0.000000] Linux version 6.2.0-cacheflex (cacheflex@build-host-phase3) #7 @1798761600",
           "[    0.217200] Run /init as init process", "@@CF PID1 pid=1 comm=init cmdline=earlycon=sbi console=hvc0 rdinit=/init",
           "@@CF STAGE pid1 uptime=0.25", "@@CF UNAME Linux cacheflex 6.2.0-cacheflex #7 @1798761600 riscv64", "@@CF BOOTMODE " + mode,
           "@@CF ISA rv64imafdc_zicsr_zifencei_zihpm", "@@CF BEGIN cacheflex_features",
           "boot_mode=%s %s l2_ways=8 l2_sets=1024 hw_vlenb=%d rvv=%s" % (
               mode, FEATURES[mode], vlen // 8,
               "off linux_label=LINUX_SCALAR_ONLY" if tests in ("scalar", "handoff") else "enabled linux_label=LINUX_RVV"),
           "@@CF END cacheflex_features"]
    for name in [p for p in programs(mode, tests) if p not in without]:
        out.append("@@CF STAGE %s uptime=1.00" % name)
        out += outputs(name)
        negative = name == "kern_bl_negative"
        for test, checks in results(name, tests, mode):
            checks = [c for c in checks if c.split("/")[0] not in without]
            bad = [c + "/RVV_BL/oracle" for c in CORRUPTED] if negative else ["some_check"] if name == fail else []
            out += ["@@CF CHECK %s %s PASS value=1" % (test, c) for c in checks if c not in bad]
            out += ["@@CF CHECK %s %s FAIL failing=1" % (test, c) for c in bad]
            out.append("@@CF RESULT %s %s checks=%d failed=%d" % (test, "FAIL" if bad else "PASS", len(checks), len(bad)))
        out.append("@@CF EXIT %s rc=%d" % (name, negative or name == fail))
    if tests != "handoff":
        out += ["@@CF STAGE counters uptime=2.00", "@@CF KCOUNTER spm_ops=%d" % (1200591 if "kern_cf" in programs(mode, tests) else 0),
                "@@CF KCOUNTER vstate_first_use=%d" % (0 if tests == "scalar" else 7)]
    out += ["@@CF STAGE done uptime=2.01", "@@CF DONE", "@@CF STAGE poweroff uptime=2.01", "@@CF POWEROFF",
            "[    2.020000] reboot: Power down", ""]
    return "\n".join(out)
