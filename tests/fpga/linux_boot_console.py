"""Consoles of the LINUX_RVV guest for the tests: the marker lines of real boots of linux/rvv with the check details left out.

Runs in the stand-in tools of test_u50_bundle.py too (standard library only).
"""
RESULTS = {      # program -> [(test, checks)] as printed by the guest programs
    "hello": [], "lnx_sys": [("T03", 25)], "rvv_ctx": [("U50-LNX-05/rvv", 11)], "kern_bl": [("U50-LNX-04/bl", 10)],
    "kern_bl_negative": [("U50-LNX-04/bl", 10)], "module_load": [("U50-LNX-03/module", 3)], "dev": [("U50-LNX-03/cf", 13)],
    "kern_cf": [("U50-LNX-04/cf", 22)], "spm_ctx": [("U50-LNX-05/cf", 12)], "module_unload": [("U50-LNX-03/module", 2)],
    "uapi": [("T16", 32), ("DIAG_SWMODEL", 30)]}
CORRUPTED = ("gemm_16x80x64", "attn_80x1x16", "attn_80x1x16_fused")
FEATURES = {"linux_bl": 'hw_present=0 dt_node=0 reason="no sz330,cacheflex device-tree node (normal-L2 SoC)" spm_isa_version=0x0',
            "linux_cf_disabled": 'hw_present=0 dt_node=1 reason="CacheFlex present but disabled by boot mode linux_cf_disabled" '
                                 "spm_isa_version=0x100",
            "linux_cf_enabled": 'hw_present=1 dt_node=1 reason="present" spm_isa_version=0x100'}


def programs(mode, tests):
    """What linux/rvv/rootfs/cf-run-tests runs for a boot mode and a test list (scalar, context, kernels)."""
    rvv = tests != "scalar"
    out = ["hello", "lnx_sys"] if tests in ("scalar", "kernels") else []
    out += ["rvv_ctx", "kern_bl"] if rvv else []
    out += ["kern_bl_negative"] if tests == "kernels" else []
    if mode != "linux_cf_enabled":
        return out + ["uapi"]
    return out + (["module_load", "dev", "kern_cf", "spm_ctx", "module_unload"] if rvv else [])


def console(mode, tests, vlen, fail=None):
    """The console of a boot; `fail` names a program with a failing check."""
    out = ["OpenSBI v1.2", "[    0.000000] Linux version 6.2.0-cacheflex (cacheflex@build-host-phase3) #7 @1798761600",
           "[    0.217200] Run /init as init process", "@@CF PID1 pid=1 comm=init cmdline=earlycon=sbi console=hvc0 rdinit=/init",
           "@@CF STAGE pid1 uptime=0.25", "@@CF UNAME Linux cacheflex 6.2.0-cacheflex #7 @1798761600 riscv64", "@@CF BOOTMODE " + mode,
           "@@CF ISA rv64imafdc_zicsr_zifencei_zihpm", "@@CF BEGIN cacheflex_features",
           "boot_mode=%s %s l2_ways=8 l2_sets=1024 hw_vlenb=%d rvv=%s" % (
               mode, FEATURES[mode], vlen // 8,
               "off linux_label=LINUX_SCALAR_ONLY" if tests == "scalar" else "enabled linux_label=LINUX_RVV"),
           "@@CF END cacheflex_features"]
    for name in programs(mode, tests):
        out.append("@@CF STAGE %s uptime=1.00" % name)
        negative = name == "kern_bl_negative"
        for test, checks in RESULTS[name]:
            bad = [c + "/RVV_BL/oracle" for c in CORRUPTED] if negative else ["some_check"] if name == fail else []
            out.append("@@CF CHECK %s first PASS" % test)
            out += ["@@CF CHECK %s %s FAIL failing=1" % (test, c) for c in bad]
            out.append("@@CF RESULT %s %s checks=%d failed=%d" % (test, "FAIL" if bad else "PASS", checks, len(bad)))
        out.append("@@CF EXIT %s rc=%d" % (name, negative or name == fail))
    out += ["@@CF STAGE counters uptime=2.00", "@@CF KCOUNTER spm_ops=%d" % (1200591 if "kern_cf" in programs(mode, tests) else 0),
            "@@CF KCOUNTER vstate_first_use=%d" % (0 if tests == "scalar" else 7), "@@CF STAGE done uptime=2.01", "@@CF DONE",
            "@@CF STAGE poweroff uptime=2.01", "@@CF POWEROFF", "[    2.020000] reboot: Power down", ""]
    return "\n".join(out)
