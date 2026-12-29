#!/usr/bin/env python3
"""LINUX_RVV guest bundle: the qualified guest Linux booted with cacheflex.rvv=on, plus the U50-LNX-02..05 programs.

    source linux/env.sh
    python3 linux/rvv/build_rvv_guest.py --out DIR [--base DIR] [--hw-dts FILE] STEP [STEP ...]

Steps (in dependency order; `all` runs them all):
  base       linux/scripts/bundle.py: sources kernel driver busybox userspace, into --base, with the kernel patches of
             linux/patches/linux and linux/rvv/patches, and the OpenSBI patches of linux/opensbi/patches and
             linux/rvv/opensbi
  programs   linux/rvv/src: the RVV / CacheFlex test programs (make -C linux/rvv)
  hostshm    linux/rvv/hostshm: the TEST-ONLY module cf_hostshm.ko of LNX-T13, against the base kernel
  initramfs  the scalar guest's initramfs + those programs and that module, with linux/rvv/rootfs/cf-run-tests as the
             test list
  dtb        dtb/: one device tree per boot mode, bootargs + cacheflex.rvv=on; the CF SoC modes add the discovery node.
             u50/: the same with the card's timebase, one per boot mode and test list (U50_BOOTS)
  rtl        per boot mode, OpenSBI fw_payload with the HTIF console and the +loadmem image for the Verilator harness
  u50        OpenSBI fw_jump with the U50 mailbox console (fpga/u50/linux), for u50-run
  mailbox    per boot mode, the +loadmem image of the U50 firmware with the RTL device tree: the card's boot flow on RTL
  manifest   manifest.json: SHA-256 of every product, sources, patch sets and toolchains

The kernel configuration, driver, BusyBox and scalar userspace are those of linux/scripts/bundle.py.  The fixes in
linux/rvv/patches (vstart in the vector context) and in linux/rvv/patches + linux/rvv/opensbi (kernel and firmware run
with the vector unit off) matter only once user code has used vectors, which cacheflex.rvv=on allows.  They are not in
linux/patches/linux and linux/opensbi/patches because the scalar guest that results/phase3 was measured with is
identified by those patch sets.  RVV is selected by the command line only (LNX-012): the device tree never advertises V,
and the kernel enables it after its own probe.

Products in DIR/bundle: Image, initramfs.cpio, cacheflex.ko, cf_hostshm.ko, dtb/<boot mode>.dtb, rtl/<boot mode>/,
mailbox/<boot mode>/, u50/fw_jump.bin, u50/<boot mode>.<list>.dtb.  DIR has to be inside the repository (mkdtb.py).
"""
import argparse
import json
import pathlib
import re
import shutil
import subprocess
import sys

RVV_DIR = pathlib.Path(__file__).resolve().parent
ROOT = RVV_DIR.parents[1]
sys.path.insert(0, str(ROOT / "linux/scripts"))
import bundle as b  # noqa: E402
import mkdtb  # noqa: E402

VCROSS = "/opt/eda_tools/vortex_tools/riscv64-gnu-toolchain/bin/riscv64-unknown-elf-"
BOOTARGS = mkdtb.BOOTARGS + " cacheflex.rvv=on"
BL_DTSI = ROOT / "linux/dts/cacheflex-linux-bl.dtsi"
CF_NODE = RVV_DIR / "dts/cacheflex-node.dtsi"
U50_DTSI = RVV_DIR / "dts/u50.dtsi"
# the test lists of the card (rootfs/cf-run-tests) and the boot modes that need them: scalar for U50-LNX-01/02, context
# (short kernels, many rounds) for U50-LNX-03/05, kernels (full sizes) for U50-LNX-04, handoff for LNX-T13, which needs
# no vector unit.  LNX-T14 boots two trees in which another program takes the place of /init: one that ends at once, so
# that the kernel panics, and one that never ends
U50_LISTS = {"scalar": mkdtb.BOOTARGS, "context": BOOTARGS + " CF_ROUNDS=32", "kernels": BOOTARGS + " CF_SIZES=board",
             "handoff": mkdtb.BOOTARGS + " CF_RUN=handoff",
             "panic": mkdtb.BOOTARGS + " rdinit=/bin/false", "hang": mkdtb.BOOTARGS + " rdinit=/bin/sleep -- 1000000"}
U50_BOOTS = {"linux_bl": ("scalar", "context", "kernels", "handoff", "panic", "hang"),
             "linux_cf_disabled": ("scalar", "context", "handoff", "panic", "hang"),
             "linux_cf_enabled": ("context", "kernels", "handoff")}
U50_PATCHES = ROOT / "fpga/u50/linux"
HOSTSHM_HEADERS = (ROOT / "contracts/generated/cacheflex_memmap.h", ROOT / "host/include/u50_handoff.h")
# boot mode -> is the SoC a CacheFlex one (the device tree has the discovery node)
BOOT_MODES = {"linux_bl": False, "linux_cf_disabled": True, "linux_cf_enabled": True}
# the .insn opcodes of CacheFlex: custom-0 data operations, custom-1 management
CF_OPCODES = (0x0B, 0x2B)
HOST_SHARED = 0x8F000000


class Rvv:
    def __init__(self, out: pathlib.Path, base: pathlib.Path, dts, modes):
        self.out, self.base, self.modes = out, base, modes
        self.bundle, self.work = out / "bundle", out / "build"
        for d in (self.bundle, self.work):
            d.mkdir(parents=True, exist_ok=True)
        self.c = b.Ctx(base)
        self.dts = dts or b.hw_dts(self.c)

    def ctx(self, name: str) -> b.Ctx:
        """a bundle.py context that takes sources and kernel from the base and writes everything else to build/<name>"""
        c = b.Ctx(self.work / name)
        shutil.copy(self.base / "sources.json", c.out / "sources.json")
        for d in ("linux", "busybox", "driver"):
            ln = c.build / d
            if not ln.is_symlink():
                ln.symlink_to(self.base / "build" / d)
        return c

    @property
    def user(self) -> pathlib.Path:
        return self.work / "programs"


def with_rvv_patches(r: Rvv, name: str, scalar_dir: str, rvv_dir: pathlib.Path) -> pathlib.Path:
    """one directory with the scalar guest's patches of a source tree followed by the RVV ones"""
    files = sorted((ROOT / scalar_dir).glob("*.patch")) + sorted(rvv_dir.glob("*.patch"))
    names = [p.name for p in files]
    if names != sorted(set(names)):
        raise SystemExit("base: %s must sort after %s: %s" % (rvv_dir.relative_to(ROOT), scalar_dir, names))
    d = r.work / (name + "-patches")
    if d.exists():
        shutil.rmtree(d)
    d.mkdir()
    for p in files:
        shutil.copy(p, d / p.name)
    return d


def step_base(r: Rvv):
    scalar = dict(b.SOURCES)
    for name, sub in (("linux", "patches"), ("opensbi", "opensbi")):
        b.SOURCES[name] = (*scalar[name][:3], str(with_rvv_patches(r, name, scalar[name][3], RVV_DIR / sub)))
    try:
        for s in (b.step_sources, b.step_kernel, b.step_driver, b.step_busybox, b.step_userspace):
            s(r.c)
    finally:
        b.SOURCES.update(scalar)


def cf_instructions(elf: pathlib.Path, cross: str) -> int:
    """number of custom-0/custom-1 instruction words that objdump finds in the ELF's code"""
    txt = subprocess.run([cross + "objdump", "-d", "-M", "no-aliases", str(elf)], capture_output=True, text=True,
                         check=True).stdout
    words = re.findall(r"^\s*[0-9a-f]+:\s+([0-9a-f]{8})\s", txt, re.M)
    return sum((int(w, 16) & 0x7F) in CF_OPCODES for w in words)


def step_programs(r: Rvv):
    r.c.run("rvv-programs", ["make", "-C", RVV_DIR, "O=%s" % r.user, "CROSS=" + r.c.cross, "VCROSS=" + VCROSS,
                             "LIB=%s" % (r.base / "build/userspace/lib/libcacheflex.a"), "-j" + r.c.jobs, "all"])
    scan = {}
    for f in sorted((r.user / "rootfs").rglob("*")):
        if f.is_file():
            scan[f.name] = cf_instructions(f, VCROSS)
            if f.name.endswith("_bl_test") and scan[f.name]:
                raise SystemExit("programs: BL program %s has %d CacheFlex instructions" % (f.name, scan[f.name]))
    (r.user / "cf_insn_scan.json").write_text(json.dumps(scan, indent=1, sort_keys=True))
    print("programs: CacheFlex instructions per program: %s" % scan)


def step_hostshm(r: Rvv):
    d = r.work / "hostshm"
    if d.exists():
        shutil.rmtree(d)
    shutil.copytree(RVV_DIR / "hostshm", d)
    for h in HOSTSHM_HEADERS:
        shutil.copy(h, d / h.name)
    r.c.run("rvv-hostshm", ["make", "-C", r.c.src_dir("linux"), "O=%s" % (r.base / "build/linux"), "ARCH=riscv",
                            "CROSS_COMPILE=" + r.c.cross, "M=%s" % d, "-j" + r.c.jobs, "modules"])
    ko = r.bundle / "cf_hostshm.ko"
    r.c.run("rvv-hostshm", [r.c.cross + "strip", "--strip-debug", "-o", ko, d / "cf_hostshm.ko"], append=True)
    print("hostshm: %s sha256 %s" % (ko, b.sha256_file(ko)))


def step_initramfs(r: Rvv):
    c = r.ctx("initramfs")
    root = c.build / "userspace/rootfs"
    if root.exists():
        shutil.rmtree(root)
    shutil.copytree(r.base / "build/userspace/rootfs", root, symlinks=True)
    shutil.copytree(r.user / "rootfs", root, symlinks=True, dirs_exist_ok=True)
    scalar_list = b.initramfs_list

    def rvv_list(ctx):
        txt = scalar_list(ctx)
        shutil.copy(RVV_DIR / "rootfs/cf-run-tests", ctx.build / "initramfs_stage/usr/bin/cf-run-tests")
        ko = ctx.build / "initramfs_stage/lib/modules/cf_hostshm.ko"
        shutil.copy(r.bundle / "cf_hostshm.ko", ko)
        return txt + "file /lib/modules/cf_hostshm.ko %s 0644 0 0\n" % ko

    b.initramfs_list = rvv_list
    try:
        b.step_initramfs(c)
    finally:
        b.initramfs_list = scalar_list
    shutil.copy(c.bundle / "initramfs.cpio", r.bundle / "initramfs.cpio")
    shutil.copy(r.base / "build/linux/arch/riscv/boot/Image", r.bundle / "Image")
    shutil.copy(r.base / "build/linux/System.map", r.bundle / "System.map")
    shutil.copy(r.base / "build/driver/cacheflex.stripped.ko", r.bundle / "cacheflex.ko")


def step_dtb(r: Rvv):
    end = b.INITRAMFS_BASE + (r.bundle / "initramfs.cpio").stat().st_size
    rep = {}
    trees = [("dtb/%s" % m, m, BOOTARGS) for m in r.modes]
    trees += [("u50/%s.%s" % (m, x), m, U50_LISTS[x]) for m in r.modes for x in U50_BOOTS[m]]
    for name, mode, bootargs in trees:
        w, dtb = r.work / name, r.bundle / (name + ".dtb")
        w.mkdir(parents=True, exist_ok=True)
        dtb.parent.mkdir(exist_ok=True)
        parts = [BL_DTSI] + [CF_NODE] * BOOT_MODES[mode] + [U50_DTSI] * name.startswith("u50/")
        edits = w / "edits.dtsi"
        edits.write_text("".join(p.read_text() for p in parts))
        res = mkdtb.build(r.dts, edits, dtb, initrd=(b.INITRAMFS_BASE, end), work=w, boot_mode=mode, bootargs=bootargs)
        final = (w / "final.dts").read_text()
        if ('compatible = "sz330,cacheflex"' in final) != BOOT_MODES[mode]:
            raise SystemExit("dtb: %s: wrong CacheFlex discovery node" % mode)
        res["timebase_hz"] = int(re.search(r"timebase-frequency = <(0x[0-9a-f]+)>", final).group(1), 16)
        res["edits"] = [str(p.relative_to(ROOT)) for p in parts]
        res.pop("hardware_dts")
        rep[name + ".dtb"] = res
        print("dtb: %s sha256 %s" % (name, res["dtb_sha256"]))
    (r.bundle / "dtb/report.json").write_text(json.dumps(rep, indent=1, sort_keys=True))


def step_rtl(r: Rvv):
    for mode in r.modes:
        c = r.ctx("rtl-" + mode)
        shutil.copy(r.bundle / "dtb" / (mode + ".dtb"), c.bundle / "cacheflex-bl.dtb")  # the name step_opensbi embeds
        shutil.copy(r.bundle / "initramfs.cpio", c.bundle / "initramfs.cpio")
        b.step_opensbi(c)
        b.step_image(c)
        fwb = (c.bundle / "fw_payload.bin").read_bytes()
        img = (r.bundle / "Image").read_bytes()
        off = b.KERNEL_BASE - b.DRAM_BASE
        if fwb[off:off + len(img)] != img or (r.bundle / "dtb" / (mode + ".dtb")).read_bytes() not in fwb:
            raise SystemExit("rtl: fw_payload of %s does not embed the exact Image and DTB" % mode)
        d = r.bundle / "rtl" / mode
        d.mkdir(parents=True, exist_ok=True)
        for n in ("fw_payload.elf", "dram.bin", "dram.hex", "htif.json"):
            shutil.copy(c.bundle / n, d / n)


def u50_opensbi_patches():
    """the RVV guest's OpenSBI patches with the RTL-simulation HTIF host replaced by the U50 mailbox console"""
    rtl = sorted((ROOT / "linux/opensbi/patches").glob("*.patch"))
    common = [p for p in rtl if "htif-cacheflex-rtl-sim-host" not in p.name]
    if len(common) != len(rtl) - 1:
        raise SystemExit("u50: the RTL-simulation HTIF patch is not in linux/opensbi/patches")
    return common + sorted((RVV_DIR / "opensbi").glob("*.patch")) + sorted(U50_PATCHES.glob("*.patch"))


def step_u50(r: Rvv):
    repo = ROOT / b.SOURCES["opensbi"][0]
    sha = r.c.pins()["sources"]["opensbi"]["sha"]
    w = r.work / "opensbi-u50"
    if w.exists():
        shutil.rmtree(w)
    src = w / "src"
    src.mkdir(parents=True)
    arch = subprocess.Popen(["git", "archive", "--format=tar", sha], cwd=repo, stdout=subprocess.PIPE)
    subprocess.run(["tar", "-x", "-C", str(src)], stdin=arch.stdout, check=True)
    if arch.wait() != 0:
        raise SystemExit("u50: git archive of OpenSBI %s failed" % sha)
    for i, p in enumerate(u50_opensbi_patches()):
        r.c.run("rvv-u50-patch", ["patch", "-p1", "--forward", "--batch", "-i", p], cwd=src, append=i > 0)
    r.c.run("rvv-u50-opensbi", [
        "make", "-C", src, "O=%s" % (w / "o"), "-j" + r.c.jobs, "CROSS_COMPILE=" + r.c.cross, "PLATFORM=generic",
        "PLATFORM_DEFCONFIG=cacheflex_defconfig", "PLATFORM_RISCV_XLEN=64",
        "PLATFORM_RISCV_ISA=rv64imafdc_zicsr_zifencei", "PLATFORM_RISCV_ABI=lp64d",
        "FW_TEXT_START=0x%x" % b.DRAM_BASE, "FW_JUMP=y", "FW_JUMP_ADDR=0x%x" % b.KERNEL_BASE,
        "FW_JUMP_FDT_ADDR=0x%x" % b.DTB_BASE, "BUILD_INFO=n", "OPENSBI_CC_SUPPORT_VECTOR=n"])
    (r.bundle / "u50").mkdir(exist_ok=True)
    for n in ("fw_jump.bin", "fw_jump.elf"):
        shutil.copy(w / "o/platform/generic/firmware" / n, r.bundle / "u50" / n)
    if (r.bundle / "u50/fw_jump.bin").stat().st_size > b.KERNEL_BASE - b.DRAM_BASE:
        raise SystemExit("u50: fw_jump overlaps the kernel")
    print("u50: fw_jump.bin sha256 %s" % b.sha256_file(r.bundle / "u50/fw_jump.bin"))


def step_mailbox(r: Rvv):
    """what u50-run loads, as one memory image for the RTL harness.  The harness finds neither console nor exit code in
    the mailbox: give it a word that stays 0 as tohost, watch the log's tail with +progress, and dump the mailbox when
    the tail stops moving (+stall).  See experiments/phase4_u50_linux/scripts/mailbox_console.py"""
    for mode in r.modes:
        parts = ((b.DRAM_BASE, "u50/fw_jump.bin"), (b.KERNEL_BASE, "Image"), (b.INITRAMFS_BASE, "initramfs.cpio"),
                 (b.DTB_BASE, "dtb/%s.dtb" % mode))
        flat = bytearray()
        for base, name in parts:
            data = (r.bundle / name).read_bytes()
            if len(flat) > base - b.DRAM_BASE:
                raise SystemExit("mailbox: %s overlaps the part before it" % name)
            flat += bytes(base - b.DRAM_BASE - len(flat)) + data
        flat += bytes(-len(flat) % 16)
        d = r.bundle / "mailbox" / mode
        d.mkdir(parents=True, exist_ok=True)
        (d / "dram.bin").write_bytes(flat)
        with open(d / "dram.hex", "w") as f:  # the encoding of bundle.py's step_image
            for i in range(0, len(flat), 16):
                f.write(flat[i:i + 16][::-1].hex() + "\n")
        words = {"tohost": "0x%x" % HOST_SHARED, "fromhost": "0x%x" % (HOST_SHARED + 8)}
        (d / "htif.json").write_text(json.dumps(words, indent=1))
        print("mailbox: %s dram.bin %d bytes" % (mode, len(flat)))


def rvv_sources() -> dict:
    """{path: sha256} of what this bundle is built from besides bundle.py's inputs and the pinned upstream trees"""
    files = [p for p in sorted(RVV_DIR.rglob("*")) if p.is_file() and "__pycache__" not in p.parts]
    files += sorted(U50_PATCHES.glob("*.patch")) + sorted((ROOT / "sw/kernels").glob("*.[ch]"))
    files += [*HOSTSHM_HEADERS, ROOT / "linux/env.sh", ROOT / "linux/scripts/bundle.py", ROOT / "linux/scripts/mkdtb.py"]
    return {str(p.relative_to(ROOT)): b.sha256_file(p) for p in files}


def step_manifest(r: Rvv):
    sys.path.insert(0, str(ROOT / "sw/compiler"))
    import cacheflex_asm  # noqa: E402
    tc = {"conda": b.guest_toolchain_identity(r.c)}
    flags = ["-march=rv64imafdv", "-mabi=lp64d", "-O2"]
    ident = cacheflex_asm.toolchain_identity(VCROSS + "gcc", cflags=flags, triple="riscv64-unknown-elf", ldflags=flags,
                                             tools=[VCROSS + "objdump"])
    tc["bare_metal_v_gcc"] = {k: ident[k] for k in ("cc", "target_triple", "version_line", "toolchain_sha256")}
    man = {
        "manifest_schema": "cacheflex-linux-rvv-bundle/1",
        "bundle": "linux_rvv", "boot_modes": list(r.modes), "bootargs": {"dtb": BOOTARGS, "u50": U50_LISTS},
        "kernel_release": b.kernel_release(r.c),
        "sources": r.c.pins(), "guest_sources_sha256": b.guest_sources(), "rvv_sources_sha256": rvv_sources(),
        "u50_opensbi_patches": [str(p.relative_to(ROOT)) for p in u50_opensbi_patches()],
        "layout": {"opensbi": "0x%x" % b.DRAM_BASE, "kernel": "0x%x" % b.KERNEL_BASE,
                   "initramfs": "0x%x" % b.INITRAMFS_BASE, "dtb": "0x%x" % b.DTB_BASE},
        "dtb": json.loads((r.bundle / "dtb/report.json").read_text()),
        "programs_sha256": {str(f.relative_to(r.user / "rootfs")): b.sha256_file(f)
                            for f in sorted((r.user / "rootfs").rglob("*")) if f.is_file()},
        "programs_cf_instructions": json.loads((r.user / "cf_insn_scan.json").read_text()),
        "toolchains": tc, "source_date_epoch": b.SOURCE_DATE_EPOCH,
        "files": {str(f.relative_to(r.bundle)): {"sha256": b.sha256_file(f), "bytes": f.stat().st_size}
                  for f in sorted(r.bundle.rglob("*")) if f.is_file() and f.name != "manifest.json"},
    }
    (r.bundle / "manifest.json").write_text(json.dumps(man, indent=1, sort_keys=True) + "\n")
    print("manifest: %s sha256 %s" % (r.bundle / "manifest.json", b.sha256_file(r.bundle / "manifest.json")))


STEPS = {"base": step_base, "programs": step_programs, "hostshm": step_hostshm, "initramfs": step_initramfs, "dtb": step_dtb, "rtl": step_rtl,
         "u50": step_u50, "mailbox": step_mailbox, "manifest": step_manifest}


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--out", type=pathlib.Path, required=True)
    ap.add_argument("--base", type=pathlib.Path, help="bundle.py output directory (default: OUT/base)")
    ap.add_argument("--hw-dts", type=pathlib.Path, help="Chipyard-generated hardware DTS (default: the Phase-1 one)")
    ap.add_argument("--boot-mode", action="append", choices=sorted(BOOT_MODES), help="default: all")
    ap.add_argument("steps", nargs="+", choices=[*STEPS, "all"])
    a = ap.parse_args()
    out = a.out.resolve()
    if ROOT not in out.parents:
        ap.error("--out must be inside the repository")
    r = Rvv(out, (a.base or out / "base").resolve(), a.hw_dts, tuple(a.boot_mode or BOOT_MODES))
    for s in (STEPS if "all" in a.steps else a.steps):
        STEPS[s](r)


if __name__ == "__main__":
    main()
