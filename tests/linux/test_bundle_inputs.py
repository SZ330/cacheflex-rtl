"""Boot-bundle inputs (REP-LNX-01..02, LNX-005..011): pinned kernel .config, DTB edits, rootfs scripts.

The bundle itself (OpenSBI / Image / DTB / initramfs) is built by linux/scripts/bundle.py into
the build cache; these checks pin what is committed: the full .config honours the fragment,
the DTB edits advertise neither V nor CacheFlex and reserve exactly the dram_layout regions,
and the init scripts run the LNX-T01..T04 / T15 / T16 programs that the Makefile builds.
"""
import pathlib
import re
import subprocess

import pytest
from conftest import ROOT

LINUX = ROOT / "linux"


def kconfig(path: pathlib.Path) -> dict:
    out = {}
    for ln in path.read_text().splitlines():
        m = re.match(r"^(CONFIG_\w+)=(.*)$", ln)
        if m:
            out[m.group(1)] = m.group(2)
            continue
        m = re.match(r"^# (CONFIG_\w+) is not set$", ln)
        if m:
            out[m.group(1)] = "n"
    return out


def test_pinned_config_honours_fragment():
    frag, full = kconfig(LINUX / "kernel/cacheflex.config"), kconfig(LINUX / "kernel/config")
    assert len(frag) > 50 and len(full) > len(frag)
    # options a dependency hides do not appear in the full .config at all; everything that does must match
    wrong = {k: (v, full[k]) for k, v in frag.items() if k in full and full[k] != v}
    assert not wrong, wrong
    for k, v in frag.items():
        if v == "n":
            assert full.get(k, "n") == "n", k
    for k in ("CONFIG_RISCV_CACHEFLEX", "CONFIG_RISCV_CACHEFLEX_RVV", "CONFIG_MODULES", "CONFIG_MODULE_UNLOAD",
              "CONFIG_BLK_DEV_INITRD", "CONFIG_HVC_RISCV_SBI", "CONFIG_SERIAL_EARLYCON_RISCV_SBI", "CONFIG_MMU",
              "CONFIG_FPU", "CONFIG_DEVTMPFS", "CONFIG_PROC_FS", "CONFIG_SYSFS"):
        assert full.get(k) == "y", k
    assert full.get("CONFIG_SMP", "n") == "n"
    assert full.get("CONFIG_LOCALVERSION") == '"-cacheflex"'
    assert full.get("CONFIG_INITRAMFS_SOURCE") == '""'


def test_dtsi_advertises_no_vector_no_cacheflex():
    dtsi = (LINUX / "dts/cacheflex-linux-bl.dtsi").read_text()
    body = re.sub(r"/\*.*?\*/", "", dtsi, flags=re.S)
    isa = re.search(r'riscv,isa = "([^"]+)"', body).group(1)
    base = re.match(r"rv64([a-z]+)", isa).group(1)
    assert "v" not in base, isa
    for x in ("zvfh", "zfh", "zfhmin", "zve"):
        assert x not in isa, isa
    assert not re.search(r"cacheflex", body.replace("sz330,boot-mode", ""), re.I)
    assert 'stdout-path = "/htif"' in body


def test_dtsi_reserved_memory_matches_dram_layout(reg):
    dtsi = (LINUX / "dts/cacheflex-linux-bl.dtsi").read_text()
    regs = {int(a, 16): int(s, 16) for a, s in re.findall(r"reg = <(0x[0-9a-f]+) (0x[0-9a-f]+)>;", dtsi)}
    layout = {r["name"]: (int(r["base"], 16), int(r["size"], 16)) for r in reg["memory_map"]["dram_layout"]}
    # one node reserves HOST_SHARED and the RUN_PARAMS page that decision R12 split off its end: the DTB of the
    # qualified bundle is unchanged, and U50_FPGA_HOST_SPEC section 3 wants the page reserved in every boot mode
    (host, host_size), (params, params_size) = layout["HOST_SHARED"], layout["RUN_PARAMS"]
    assert host + host_size == params
    want = dict([layout["CF_SPILL_BACKING"], (host, host_size + params_size), layout["MAILBOX"]])
    assert regs == want
    for a in want:
        assert re.search(r"@%x \{[^}]*no-map;" % a, dtsi, re.S), hex(a)
    # the bundle image layout uses the same contract addresses
    import bundle
    assert bundle.DRAM_BASE == layout["LINUX_OPENSBI"][0]
    assert bundle.KERNEL_BASE == layout["LINUX_KERNEL"][0]
    assert (bundle.INITRAMFS_BASE, bundle.INITRAMFS_MAX) == layout["LINUX_INITRAMFS"]
    assert bundle.DTB_BASE == layout["LINUX_DTB"][0]


def test_mkdtb_on_phase1_hardware_dts(tmp_path):
    """When the Phase-1 hardware DTS and dtc are present, the real merge passes every mkdtb check."""
    import os
    import shutil
    import mkdtb
    cache = os.environ.get("SOLACE_BUILD_CACHE") or str(ROOT / "out")
    long = "chipyard.TestHarness.SmallBobcatV128Config"
    hw = pathlib.Path(cache) / "phase1_bl_qual/vlen_128/generated-src" / long / (long + ".dts")
    if not hw.exists() or shutil.which("dtc") is None:
        pytest.skip("Phase-1 hardware DTS (%s) or dtc not available" % hw)
    res = mkdtb.build(hw, LINUX / "dts/cacheflex-linux-bl.dtsi", tmp_path / "t.dtb", initrd=(0x84000000, 0x84400000),
                      work=tmp_path / "w")
    assert "v" not in re.match(r"rv64([a-z]+)", res["isa_advertised"]).group(1)
    assert "v" in re.match(r"rv64([a-z]+)", res["isa_hardware"]).group(1)
    final = (tmp_path / "w/final.dts").read_text()
    assert "linux,initrd-start = <0x84000000>" in final


def test_init_scripts_run_every_qualification_program():
    init = (LINUX / "rootfs/init").read_text()
    runs = (LINUX / "rootfs/cf-run-tests").read_text()
    assert init.startswith("#!/bin/sh")
    assert ". /usr/bin/cf-run-tests" in init or "source /usr/bin/cf-run-tests" in init
    assert "@@CF PID1" in init and "poweroff -f" in init
    progs = set(re.findall(r"/usr/(?:bin|libexec/cacheflex)/(cf_\w+)", runs))
    srcs = {p.stem for d in ("tests", "workloads", "diag") for p in (ROOT / "sw/linux" / d).glob("*.c")}
    assert progs <= srcs, progs - srcs
    assert {"cf_hello", "cf_lnx_sys", "cf_rvv_probe", "cf_gemm", "cf_attention", "cf_l2bench",
            "cf_uapi_test"} <= progs
    for c in ("spm_ops", "ctx_save", "ctx_restore", "spill", "fill", "spm_trap"):
        assert c in runs
    for script in (LINUX / "rootfs/init", LINUX / "rootfs/cf-run-tests"):
        r = subprocess.run(["sh", "-n", str(script)], capture_output=True, text=True)
        assert r.returncode == 0, (script, r.stderr)


def test_insn_scan_classifier():
    import importlib.util
    spec = importlib.util.spec_from_file_location("scan_insns", ROOT / "sw/linux/scan_insns.py")
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    assert m.classify(0x0000102B) == "cacheflex"            # spm_allocate x0, x0
    assert m.classify(0x0000200B) == "cacheflex"            # spm_cp x0, x0
    assert m.classify(0x0C307057) == "rvv"                  # vsetvli
    assert m.classify(0x02057007) == "rvv"                  # vle8.v v0,(a0)
    assert m.classify(0xC2202573) == "rvv"                  # csrr a0, vlenb
    assert m.classify(0x00053007) == "other"                # fld f0,0(a0)
    assert m.classify(0x00A50533) == "other"                # add a0,a0,a0


def test_boot_cost_settings_are_pinned():
    """Two boot-time costs found by profiling the bundle under Spike stay removed: the CRNG is
    seeded from a fixed, documented /chosen/rng-seed (otherwise every get_random_*() runs
    extract_entropy with blake2s), and the blake2s library self-test is disabled."""
    import hashlib
    dtsi = (LINUX / "dts/cacheflex-linux-bl.dtsi").read_text()
    m = re.search(r"rng-seed = \[([0-9a-f\s]+)\];", dtsi)
    assert m, "no /chosen rng-seed"
    seed = bytes.fromhex("".join(m.group(1).split()))
    assert seed == hashlib.sha512(b"cacheflex-phase3 linux_bl rng-seed v1").digest()
    cfg = kconfig(LINUX / "kernel/config")
    assert cfg.get("CONFIG_CRYPTO") == "y" and cfg.get("CONFIG_CRYPTO_MANAGER_DISABLE_TESTS") == "y"
    assert not [k for k, v in cfg.items() if k.startswith("CONFIG_CRYPTO_") and v == "y"
                and k not in ("CONFIG_CRYPTO_MANAGER_DISABLE_TESTS", "CONFIG_CRYPTO_LIB_BLAKE2S_GENERIC",
                              "CONFIG_CRYPTO_LIB_UTILS")], "no crypto algorithm is built in"
