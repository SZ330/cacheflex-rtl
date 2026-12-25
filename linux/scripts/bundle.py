#!/usr/bin/env python3
"""Reproducible RV64 guest Linux boot bundle (REP-LNX-01..02, FW-012..014, LNX-005..011).

    bundle.py [--out DIR] STEP [STEP ...]

Steps (in dependency order; `all` runs every build step):
  sources    export the pinned FireMarshal Linux / OpenSBI / BusyBox gitlinks into $P3_OUT/src
             (git archive of the recorded SHA, never the working tree) and apply the project patches
             (linux/patches/linux, linux/opensbi/patches); the read-only submodules are never written
  kconfig    regenerate the pinned full .config (linux/kernel/config) = tinyconfig + cacheflex.config
             (maintenance step; the build itself only consumes linux/kernel/config)
  kernel     Linux Image (+ in-tree modules) with the pinned .config; refuses config drift
  driver     /dev/cacheflex kernel module (linux/driver) against that kernel
  busybox    static BusyBox (pinned FireMarshal wlutil/busybox: allnoconfig + linux/rootfs/busybox.fragment)
  userspace  libcacheflex + RV64 Linux user ELFs (sw/linux) against the guest glibc sysroot
  initramfs  deterministic newc cpio (gen_init_cpio, fixed mtime) with /init, BusyBox, glibc, ELFs
  dtb        DTB from the Phase-1 BL hardware DTS + the documented edits (linux/dts/cacheflex-linux-bl.dtsi)
  opensbi    OpenSBI generic fw_payload (M-mode SBI + Image + embedded DTB, FDT relocated to 0x88000000)
  image      flat DRAM image (OpenSBI@0x80000000, Image@0x80200000, initramfs@0x84000000) + loadmem hex
  manifest   bundle_manifest.json: every artifact SHA-256, source pins, patch sets, toolchain identity

Products go to $P3_OUT (default $SOLACE_BUILD_CACHE/phase3_linux, else <repo>/out/phase3_linux).
"""
import argparse
import hashlib
import json
import os
import pathlib
import re
import shutil
import subprocess
import sys
import time

LINUX_DIR = pathlib.Path(__file__).resolve().parents[1]
ROOT = LINUX_DIR.parent
FM = ROOT / "3rdparty/chipyard/software/firemarshal"
CY = ROOT / "3rdparty/chipyard"
SOURCE_DATE_EPOCH = 1798761600  # 2027-01-01T00:00:00Z: fixed build timestamp (kernel, cpio, BusyBox)
BUILD_USER, BUILD_HOST = "cacheflex", "user-phase3"
# The "#N" of the kernel version string.  Kbuild counts the links of one output directory in .version, so a clean
# build would not match the Image of the qualified bundle, which was that directory's seventh.  step_kernel seeds the
# counter.  KBUILD_BUILD_VERSION is no substitute: it also fills the banner that Kbuild compiles before the number is
# known ("# @..."), which moves every later address.
BUILD_VERSION = 7

# memory_map.dram_layout (contracts/interface_registry.json)
DRAM_BASE = 0x80000000
KERNEL_BASE = 0x80200000
INITRAMFS_BASE = 0x84000000
INITRAMFS_MAX = 0x04000000
DTB_BASE = 0x88000000

SOURCES = {
    # name: (repo path relative to ROOT, superproject, gitlink path inside superproject, patch dir)
    "linux": ("3rdparty/chipyard/software/firemarshal/boards/default/linux",
              "3rdparty/chipyard/software/firemarshal", "boards/default/linux", "linux/patches/linux"),
    "opensbi": ("3rdparty/chipyard/software/firemarshal/boards/default/firmware/opensbi",
                "3rdparty/chipyard/software/firemarshal", "boards/default/firmware/opensbi",
                "linux/opensbi/patches"),
    "busybox": ("3rdparty/chipyard/software/firemarshal/wlutil/busybox",
                "3rdparty/chipyard/software/firemarshal", "wlutil/busybox", None),
}


def sha256_file(p) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def sha256_bytes(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


# the project's own inputs of the guest binaries (the upstream trees are pinned by gitlink in "sources")
GUEST_SOURCE_DIRS = ("linux/driver", "linux/dts", "linux/kernel", "linux/opensbi", "linux/patches", "linux/rootfs",
                     "sw/linux")


def guest_sources(root: pathlib.Path = ROOT) -> dict:
    """{path: sha256} of every file the guest is built from, whether git tracks it or not (sw/linux uses wildcards).

    tests/linux/test_published_guest.py compares the published manifests with the checked-out tree, which ties each
    receipt to the driver and the programs of a commit.
    """
    return {str(p.relative_to(root)): sha256_file(p) for d in GUEST_SOURCE_DIRS for p in sorted((root / d).rglob("*"))
            if p.is_file() and "__pycache__" not in p.parts}


def env() -> dict:
    """the linux/env.sh environment (toolchain, caps, output dirs)"""
    out = subprocess.run(["bash", "-c", 'source "$1" && env -0', "_", str(LINUX_DIR / "env.sh")],
                         capture_output=True, check=True).stdout
    e = dict(kv.split("=", 1) for kv in out.decode().split("\0") if "=" in kv)
    e["SOURCE_DATE_EPOCH"] = str(SOURCE_DATE_EPOCH)
    e["KBUILD_BUILD_TIMESTAMP"] = "@%d" % SOURCE_DATE_EPOCH
    e["KBUILD_BUILD_USER"], e["KBUILD_BUILD_HOST"] = BUILD_USER, BUILD_HOST
    e.pop("KBUILD_BUILD_VERSION", None)
    e["LC_ALL"] = "C"
    e.pop("MAKEFLAGS", None)
    e.pop("MFLAGS", None)
    return e


class Ctx:
    def __init__(self, out: pathlib.Path):
        self.env = env()
        self.out = out
        self.src = out / "src"
        self.build = out / "build"
        self.bundle = out / "bundle"
        self.logs = out / "logs"
        for d in (self.src, self.build, self.bundle, self.logs):
            d.mkdir(parents=True, exist_ok=True)
        self.jobs = str(min(int(self.env.get("OCELOT_JOBS", "8")), 16))
        self.cross = self.env["P3_CROSS"]

    def run(self, step: str, argv, cwd=None, extra_env=None, append=False, check=True):
        e = dict(self.env)
        if extra_env:
            e.update(extra_env)
        log = self.logs / ("%s.log" % step)
        with open(log, "a" if append else "w") as f:
            f.write("$ %s\n" % " ".join(str(a) for a in argv))
            f.flush()
            t0 = time.time()
            r = subprocess.run([str(a) for a in argv], cwd=cwd, env=e, stdout=f, stderr=subprocess.STDOUT)
            f.write("[rc=%d %.1fs]\n" % (r.returncode, time.time() - t0))
        if check and r.returncode != 0:
            tail = log.read_text(errors="replace").splitlines()[-40:]
            sys.stderr.write("\n".join(tail) + "\n")
            raise SystemExit("bundle: step %s failed (rc=%d), log %s" % (step, r.returncode, log))
        return r

    def kmake(self, step, *targets, append=False):
        return self.run(step, ["make", "-C", self.src_dir("linux"), "O=%s" % (self.build / "linux"),
                               "ARCH=riscv", "CROSS_COMPILE=" + self.cross, "-j" + self.jobs, *targets],
                        append=append)

    # ------------------------------------------------------------------ sources
    def pins(self) -> dict:
        p = json.loads((self.out / "sources.json").read_text())
        return p

    def src_dir(self, name) -> pathlib.Path:
        return pathlib.Path(self.pins()["sources"][name]["tree"])


def git(*args, cwd=None) -> str:
    return subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, check=True).stdout.strip()


def gitlink(superproject: pathlib.Path, path: str) -> str:
    line = git("ls-tree", "HEAD", path, cwd=superproject)
    m = re.match(r"160000 commit ([0-9a-f]{40})\t", line)
    if not m:
        raise SystemExit("bundle: %s is not a gitlink in %s" % (path, superproject))
    return m.group(1)


def patch_set(pdir: pathlib.Path):
    patches = sorted(pdir.glob("*.patch")) if pdir and pdir.is_dir() else []
    ents = [{"name": p.name, "sha256": sha256_file(p)} for p in patches]
    lines = "".join("%s:%s\n" % (e["name"], e["sha256"]) for e in ents)
    return patches, ents, sha256_bytes(lines.encode())


def guest_toolchain_identity(c: Ctx) -> dict:
    """the pinned conda toolchain (linux/toolchain.lock.json) as it is on this host; refuses anything else"""
    sys.path.insert(0, str(LINUX_DIR / "scripts"))
    import guest_toolchain  # noqa: E402
    ident = guest_toolchain.identify(c.env["P3_CONDA_PKGS"])
    if ident["compiler"]["path"] != c.cross + "gcc":
        ident["problems"].append("P3_CROSS selects %sgcc, pinned %s" % (c.cross, ident["compiler"]["path"]))
    if ident["problems"]:
        raise SystemExit("bundle: not the pinned guest toolchain (linux/toolchain.lock.json):\n  "
                         + "\n  ".join(ident["problems"]))
    return {k: ident[k] for k in ("compiler", "packages")}


def step_sources(c: Ctx):
    guest_toolchain_identity(c)
    lock = json.loads((LINUX_DIR / "sources.lock.json").read_text())
    cy_sha = git("rev-parse", "HEAD", cwd=CY)
    fm_link = gitlink(CY, "software/firemarshal")
    fm_head = git("rev-parse", "HEAD", cwd=FM)
    if fm_head != fm_link:
        raise SystemExit("bundle: firemarshal HEAD %s != chipyard gitlink %s" % (fm_head, fm_link))
    # The guest sources hang off FireMarshal.  An RTL change moves the Chipyard commit but not this gitlink; the
    # commit the bundle was built from goes into the manifest.
    if fm_link != lock["firemarshal"]:
        raise SystemExit("bundle: firemarshal %s differs from linux/sources.lock.json" % fm_link)
    for name in SOURCES:
        if gitlink(ROOT / SOURCES[name][1], SOURCES[name][2]) != lock["sources"][name]["sha"]:
            raise SystemExit("bundle: %s gitlink differs from linux/sources.lock.json" % name)
    rec = {"chipyard": cy_sha, "firemarshal": fm_link, "sources": {}}
    for name, (repo, superp, path, pdir) in SOURCES.items():
        sha = gitlink(ROOT / superp, path)
        head = git("rev-parse", "HEAD", cwd=ROOT / repo)
        if head != sha:
            raise SystemExit("bundle: %s HEAD %s != pinned gitlink %s" % (repo, head, sha))
        patches, ents, pset = patch_set(ROOT / pdir if pdir else None)
        tree = c.src / ("%s-%s-p%s" % (name, sha[:12], pset[:12]))
        stamp = tree / ".cacheflex_export.json"
        want = {"repo": repo, "sha": sha, "patches": ents, "patch_set_sha256": pset}
        if not (stamp.exists() and json.loads(stamp.read_text()) == want):
            if tree.exists():
                shutil.rmtree(tree)
            tmp = tree.with_name(tree.name + ".tmp")
            if tmp.exists():
                shutil.rmtree(tmp)
            tmp.mkdir(parents=True)
            arch = subprocess.Popen(["git", "archive", "--format=tar", sha], cwd=ROOT / repo, stdout=subprocess.PIPE)
            subprocess.run(["tar", "-x", "-C", str(tmp)], stdin=arch.stdout, check=True)
            if arch.wait() != 0:
                raise SystemExit("bundle: git archive %s failed" % repo)
            for p in patches:
                c.run("sources-%s" % name, ["patch", "-p1", "--forward", "--batch", "-i", p], cwd=tmp, append=True)
            (tmp / ".cacheflex_export.json").write_text(json.dumps(want, indent=1, sort_keys=True))
            tmp.rename(tree)
        rec["sources"][name] = {"repo": repo, "gitlink_path": "%s:%s" % (superp, path), "sha": sha,
                                "patches": ents, "patch_set_sha256": pset, "tree": str(tree)}
    # the busybox and buildroot pins are recorded even where only the config is consumed
    rec["buildroot"] = gitlink(FM, "boards/default/distros/br/buildroot")
    (c.out / "sources.json").write_text(json.dumps(rec, indent=1, sort_keys=True))
    print("sources: firemarshal %s linux %s opensbi %s busybox %s" % (
        fm_link[:12], rec["sources"]["linux"]["sha"][:12], rec["sources"]["opensbi"]["sha"][:12],
        rec["sources"]["busybox"]["sha"][:12]))


# ------------------------------------------------------------------ kernel
def step_kconfig(c: Ctx):
    b = c.build / "linux"
    b.mkdir(parents=True, exist_ok=True)
    c.kmake("kconfig", "tinyconfig")
    frag = LINUX_DIR / "kernel/cacheflex.config"
    c.run("kconfig", [c.src_dir("linux") / "scripts/kconfig/merge_config.sh", "-m", "-O", b, b / ".config", frag],
          cwd=b, extra_env={"ARCH": "riscv", "CROSS_COMPILE": c.cross}, append=True)
    c.kmake("kconfig", "olddefconfig", append=True)
    got = parse_config((b / ".config").read_text())
    bad = []
    for k, v in parse_config(frag.read_text()).items():
        if got.get(k, "n") != v:
            bad.append("%s: requested %s, got %s" % (k, v, got.get(k, "n")))
    if bad:
        raise SystemExit("kconfig: fragment options not honoured:\n  " + "\n  ".join(bad))
    shutil.copy(b / ".config", LINUX_DIR / "kernel/config")
    print("kconfig: linux/kernel/config regenerated (%d options)" % len(got))


def parse_config(text: str) -> dict:
    d = {}
    for line in text.splitlines():
        m = re.match(r"^(CONFIG_\w+)=(.*)$", line)
        if m:
            d[m.group(1)] = m.group(2)
            continue
        m = re.match(r"^# (CONFIG_\w+) is not set$", line)
        if m:
            d[m.group(1)] = "n"
    return d


def step_kernel(c: Ctx):
    b = c.build / "linux"
    b.mkdir(parents=True, exist_ok=True)
    pinned = LINUX_DIR / "kernel/config"
    shutil.copy(pinned, b / ".config")
    c.kmake("kernel", "olddefconfig")
    if (b / ".config").read_text() != pinned.read_text():
        diff = subprocess.run(["diff", str(pinned), str(b / ".config")], capture_output=True, text=True).stdout
        raise SystemExit("kernel: pinned .config drifts under olddefconfig (regenerate with `kconfig`):\n" + diff[:3000])
    uts = b / "include/generated/utsversion.h"
    if uts.exists() and '"#%d ' % BUILD_VERSION not in uts.read_text():
        (b / "vmlinux").unlink(missing_ok=True)     # linked with another number: link again
    (b / ".version").write_text("%d\n" % (BUILD_VERSION - 1))
    c.kmake("kernel", "Image", "modules", append=True)
    if '"#%d ' % BUILD_VERSION not in uts.read_text():
        raise SystemExit("kernel: linked as %s, not #%d" % (uts.read_text().strip(), BUILD_VERSION))
    img = b / "arch/riscv/boot/Image"
    print("kernel: %s (%d bytes) sha256 %s" % (img, img.stat().st_size, sha256_file(img)))


def step_driver(c: Ctx):
    d = c.build / "driver"
    if d.exists():
        shutil.rmtree(d)
    shutil.copytree(LINUX_DIR / "driver", d)
    shutil.copy(ROOT / "contracts/generated/cacheflex_uapi.h", d / "cacheflex_uapi.h")
    c.run("driver", ["make", "-C", c.src_dir("linux"), "O=%s" % (c.build / "linux"), "ARCH=riscv",
                     "CROSS_COMPILE=" + c.cross, "M=%s" % d, "-j" + c.jobs, "modules"])
    ko = d / "cacheflex.ko"
    c.run("driver", [c.cross + "strip", "--strip-debug", "-o", d / "cacheflex.stripped.ko", ko], append=True)
    print("driver: %s sha256 %s" % (ko, sha256_file(d / "cacheflex.stripped.ko")))


# ------------------------------------------------------------------ userspace
def step_busybox(c: Ctx):
    b = c.build / "busybox"
    if b.exists():
        shutil.rmtree(b)
    b.mkdir(parents=True)
    frag_text = (LINUX_DIR / "rootfs/busybox.fragment").read_text()
    frag = parse_config(frag_text)
    src = c.src_dir("busybox")
    # allnoconfig, the fragment's symbols set on top, then oldconfig with every new prompt's default
    c.run("busybox", ["make", "-C", src, "O=%s" % b, "allnoconfig"])
    lines = [ln for ln in (b / ".config").read_text().splitlines()
             if not (re.match(r"^(?:# )?(CONFIG_\w+)[= ]", ln) and re.match(r"^(?:# )?(CONFIG_\w+)", ln).group(1)
                     in frag)]
    lines += ["# %s is not set" % k if v == "n" else "%s=%s" % (k, v) for k, v in frag.items()]
    (b / ".config").write_text("\n".join(lines) + "\n")
    c.run("busybox", ["bash", "-c", 'yes "" | make -C "$1" O="$2" oldconfig', "_", src, b], append=True)
    c.run("busybox", ["make", "-C", src, "O=%s" % b, "-j" + c.jobs, "CROSS_COMPILE=" + c.cross,
                      "CONFIG_EXTRA_CFLAGS=", "busybox", "busybox.links"], append=True)
    got = parse_config((b / ".config").read_text())
    bad = ["%s=%s (want %s)" % (k, got.get(k, "n"), v) for k, v in frag.items() if got.get(k, "n") != v]
    if bad:
        raise SystemExit("busybox: config fragment not honoured: " + ", ".join(bad))
    links = {pathlib.PurePosixPath(x).name for x in (b / "busybox.links").read_text().split()}
    missing = sorted(set((LINUX_DIR / "rootfs/applets.txt").read_text().split()) - links)
    if missing:
        raise SystemExit("busybox: applets.txt names applets that are not compiled in: %s" % missing)
    print("busybox: %s sha256 %s (%d bytes, %d applets)" % (b / "busybox", sha256_file(b / "busybox"),
                                                            (b / "busybox").stat().st_size, len(links)))


def step_userspace(c: Ctx):
    u = c.build / "userspace"
    c.run("userspace", ["make", "-C", ROOT / "sw/linux", "O=%s" % u, "CROSS=" + c.cross, "-j" + c.jobs, "all"])
    print("userspace: %s" % u)


def initramfs_list(c: Ctx) -> str:
    """gen_init_cpio file list: directories, device nodes, /init, BusyBox applets, glibc, ELFs, driver"""
    u = c.build / "userspace"
    sysroot = pathlib.Path(c.env["P3_SYSROOT"])
    stage = c.build / "initramfs_stage"
    if stage.exists():
        shutil.rmtree(stage)
    stage.mkdir(parents=True)
    ents = []
    for d in ("/bin", "/sbin", "/usr", "/usr/bin", "/usr/sbin", "/usr/lib", "/usr/libexec", "/usr/libexec/cacheflex",
              "/lib", "/lib/modules", "/dev",
              "/proc", "/sys", "/tmp", "/root", "/etc", "/home", "/run"):
        mode = "1777" if d == "/tmp" else "0755"
        ents.append("dir %s %s 0 0" % (d, mode))
    ents.append("dir /home/user 0755 1000 1000")  # unprivileged user for the EPERM checks
    ents.append("nod /dev/console 0600 0 0 c 5 1")
    ents.append("nod /dev/null 0666 0 0 c 1 3")

    def add(src, dst, mode="0755"):
        # strip a copy: the bundle hash covers exactly what the guest executes
        tgt = stage / dst.lstrip("/")
        tgt.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(src, tgt)
        ents.append("file %s %s %s 0 0" % (dst, tgt, mode))
        return tgt

    add(LINUX_DIR / "rootfs/init", "/init")
    if (LINUX_DIR / "rootfs/cf-run-tests").exists():
        add(LINUX_DIR / "rootfs/cf-run-tests", "/usr/bin/cf-run-tests")
    add(c.build / "busybox/busybox", "/bin/busybox")
    applets = (LINUX_DIR / "rootfs/applets.txt").read_text().split()
    for a in applets:
        where = "/sbin" if a in ("poweroff", "reboot", "insmod", "rmmod", "lsmod", "halt", "init") else "/bin"
        ents.append("slink %s/%s /bin/busybox 0777 0 0" % (where, a))
    # glibc runtime for the dynamically linked ELFs (libcacheflex.so consumers: DT_NEEDED is
    # libcacheflex.so.1, libm.so.6, libc.so.6 -- checked by tests/linux)
    for lib in ("ld-linux-riscv64-lp64d.so.1", "libc.so.6", "libm.so.6"):
        real = (sysroot / "lib" / lib).resolve()
        t = add(real, "/lib/" + lib)
        c.run("initramfs", [c.cross + "strip", "--strip-unneeded", t], append=True)
    ents.append("slink /lib64 /lib 0777 0 0")
    for f in sorted((u / "rootfs").rglob("*")):
        dst = "/" + str(f.relative_to(u / "rootfs"))
        if f.is_symlink():  # multi-call program names -> cf-tools
            ents.append("slink %s %s 0777 0 0" % (dst, os.readlink(f)))
        elif f.is_file():
            add(f, dst, "0644" if dst.endswith((".so", ".json")) or ".so." in dst else "0755")
    ko = c.build / "driver/cacheflex.stripped.ko"
    if ko.exists():
        add(ko, "/lib/modules/cacheflex.ko", "0644")
    add(LINUX_DIR / "rootfs/passwd", "/etc/passwd", "0644")
    add(LINUX_DIR / "rootfs/group", "/etc/group", "0644")
    # every DT_NEEDED of every dynamic ELF in the image is in the image
    libs = {p.name for p in stage.glob("lib/*")} | {p.name for p in stage.glob("usr/lib/*")}
    for f in sorted(stage.rglob("*")):
        if f.is_file() and f.read_bytes()[:4] == b"\x7fELF":
            dyn = subprocess.run([c.cross + "readelf", "-d", str(f)], capture_output=True, text=True, env=c.env).stdout
            need = set(re.findall(r"\(NEEDED\)\s+Shared library: \[([^\]]+)\]", dyn))
            if need - libs:
                raise SystemExit("initramfs: %s needs %s, not in the image" % (f.relative_to(stage), need - libs))
    return "\n".join(e for e in ents if e) + "\n"


def step_initramfs(c: Ctx):
    lst = initramfs_list(c)
    lf = c.build / "initramfs.list"
    lf.write_text(lst)
    gen = c.build / "linux/usr/gen_init_cpio"
    if not gen.exists():
        raise SystemExit("initramfs: %s missing (run the kernel step)" % gen)
    # gen_init_cpio -t only dates directories, nodes and links; regular files carry their own
    # mtime, so pin the staged files too (otherwise every rebuild yields a different cpio)
    for ln in lst.splitlines():
        p = ln.split()
        if p and p[0] == "file":
            os.utime(p[2], (SOURCE_DATE_EPOCH, SOURCE_DATE_EPOCH))
    out = c.bundle / "initramfs.cpio"
    with open(out, "wb") as f:
        r = subprocess.run([str(gen), "-t", str(SOURCE_DATE_EPOCH), str(lf)], stdout=f, stderr=subprocess.PIPE)
    if r.returncode != 0:
        raise SystemExit("initramfs: gen_init_cpio failed: %s" % r.stderr.decode()[:2000])
    size = out.stat().st_size
    if size > INITRAMFS_MAX:
        raise SystemExit("initramfs: %d bytes exceeds the LINUX_INITRAMFS region (%d)" % (size, INITRAMFS_MAX))
    print("initramfs: %s (%d bytes) sha256 %s" % (out, size, sha256_file(out)))


# ------------------------------------------------------------------ DTB + firmware
def hw_dts(c: Ctx, vlen=128) -> pathlib.Path:
    cfg = {128: "SmallBobcatV128Config", 256: "SmallBobcatConfig", 512: "SmallBobcatV512Config",
           1024: "SmallBobcatV1024Config", 2048: "SmallBobcatV2048Config"}[vlen]
    long = "chipyard.TestHarness." + cfg
    return pathlib.Path(c.env["P1_OUT"]) / ("vlen_%d" % vlen) / "generated-src" / long / (long + ".dts")


def step_dtb(c: Ctx):
    sys.path.insert(0, str(LINUX_DIR / "scripts"))
    import mkdtb  # noqa: E402
    dts = [hw_dts(c, w) for w in (128, 256, 512, 1024, 2048)]
    for p in dts:
        if not p.exists():
            raise SystemExit("dtb: Phase-1 hardware DTS %s missing" % p)
    texts = {p.read_text() for p in dts}
    if len(texts) != 1:
        raise SystemExit("dtb: the Phase-1 hardware DTS differs between widths; one bundle per width needed")
    cpio = c.bundle / "initramfs.cpio"
    res = mkdtb.build(dts[0], LINUX_DIR / "dts/cacheflex-linux-bl.dtsi", c.bundle / "cacheflex-bl.dtb",
                      initrd=(INITRAMFS_BASE, INITRAMFS_BASE + cpio.stat().st_size), work=c.build / "dtb")
    (c.bundle / "dtb_report.json").write_text(json.dumps(res, indent=1, sort_keys=True))
    print("dtb: %s sha256 %s" % (c.bundle / "cacheflex-bl.dtb", sha256_file(c.bundle / "cacheflex-bl.dtb")))


def step_opensbi(c: Ctx):
    b = c.build / "opensbi"
    if b.exists():
        shutil.rmtree(b)
    img = c.build / "linux/arch/riscv/boot/Image"
    c.run("opensbi", ["make", "-C", c.src_dir("opensbi"), "O=%s" % b, "-j" + c.jobs,
                      "CROSS_COMPILE=" + c.cross, "PLATFORM=generic", "PLATFORM_DEFCONFIG=cacheflex_defconfig",
                      "PLATFORM_RISCV_XLEN=64",
                      "PLATFORM_RISCV_ISA=rv64imafdc_zicsr_zifencei", "PLATFORM_RISCV_ABI=lp64d",
                      "FW_TEXT_START=0x%x" % DRAM_BASE, "FW_PAYLOAD=y", "FW_PAYLOAD_PATH=%s" % img,
                      "FW_PAYLOAD_OFFSET=0x%x" % (KERNEL_BASE - DRAM_BASE),
                      "FW_PAYLOAD_FDT_ADDR=0x%x" % DTB_BASE, "FW_FDT_PATH=%s" % (c.bundle / "cacheflex-bl.dtb"),
                      "BUILD_INFO=n", "OPENSBI_CC_SUPPORT_VECTOR=n"])
    fw = b / "platform/generic/firmware"
    shutil.copy(fw / "fw_payload.elf", c.bundle / "fw_payload.elf")
    shutil.copy(fw / "fw_payload.bin", c.bundle / "fw_payload.bin")
    print("opensbi: fw_payload sha256 %s" % sha256_file(c.bundle / "fw_payload.elf"))


def symbols(c: Ctx, elf) -> dict:
    out = subprocess.run([c.cross + "nm", str(elf)], capture_output=True, text=True, env=c.env, check=True).stdout
    d = {}
    for line in out.splitlines():
        p = line.split()
        if len(p) == 3:
            d[p[2]] = int(p[0], 16)
    return d


def step_image(c: Ctx):
    fw = (c.bundle / "fw_payload.bin").read_bytes()
    cpio = (c.bundle / "initramfs.cpio").read_bytes()
    if DRAM_BASE + len(fw) > INITRAMFS_BASE:
        raise SystemExit("image: fw_payload (%d bytes) overlaps LINUX_INITRAMFS" % len(fw))
    flat = fw + b"\0" * (INITRAMFS_BASE - DRAM_BASE - len(fw)) + cpio
    flat += b"\0" * (-len(flat) % 16)
    (c.bundle / "dram.bin").write_bytes(flat)
    # testchipip mm_t +loadmem hex (same encoding as experiments/phase1_bl_qual/scripts/elf2hex.py)
    with open(c.bundle / "dram.hex", "w") as f:
        for i in range(0, len(flat), 16):
            f.write(flat[i:i + 16][::-1].hex() + "\n")
    syms = symbols(c, c.bundle / "fw_payload.elf")
    htif = {"tohost": syms["tohost"], "fromhost": syms["fromhost"]}
    (c.bundle / "htif.json").write_text(json.dumps({k: "0x%x" % v for k, v in htif.items()}, indent=1))
    print("image: dram.bin %d bytes; tohost 0x%x fromhost 0x%x" % (len(flat), htif["tohost"], htif["fromhost"]))


def step_manifest(c: Ctx):
    sys.path.insert(0, str(ROOT / "sw/compiler"))
    import cacheflex_asm  # noqa: E402
    pins = c.pins()
    arts = {}
    for name, kind in (("fw_payload.elf", "opensbi_fw_payload"), ("fw_payload.bin", "opensbi_fw_payload_bin"),
                       ("cacheflex-bl.dtb", "dtb"), ("initramfs.cpio", "initramfs"), ("dram.bin", "dram_image"),
                       ("dram.hex", "loadmem_hex")):
        p = c.bundle / name
        arts[kind] = {"path": str(p), "sha256": sha256_file(p), "bytes": p.stat().st_size}
    img = c.build / "linux/arch/riscv/boot/Image"
    shutil.copy(img, c.bundle / "Image")
    arts["kernel_image"] = {"path": str(c.bundle / "Image"), "sha256": sha256_file(img), "bytes": img.stat().st_size}
    shutil.copy(c.build / "linux/vmlinux", c.bundle / "vmlinux")
    arts["vmlinux"] = {"path": str(c.bundle / "vmlinux"), "sha256": sha256_file(c.bundle / "vmlinux")}
    # kernel symbols for the run's harness progress word / ring-buffer dumps (experiments/phase3_linux)
    shutil.copy(c.build / "linux/System.map", c.bundle / "System.map")
    arts["system_map"] = {"path": str(c.bundle / "System.map"), "sha256": sha256_file(c.bundle / "System.map")}
    shutil.copy(c.build / "driver/cacheflex.stripped.ko", c.bundle / "cacheflex.ko")
    arts["driver_module"] = {"path": str(c.bundle / "cacheflex.ko"), "sha256": sha256_file(c.bundle / "cacheflex.ko")}
    shutil.copy(c.build / "busybox/busybox", c.bundle / "busybox")
    arts["busybox"] = {"path": str(c.bundle / "busybox"), "sha256": sha256_file(c.bundle / "busybox")}
    elves = {}
    for f in sorted((c.build / "userspace/rootfs").rglob("*")):
        if f.is_file():
            elves[str(f.relative_to(c.build / "userspace/rootfs"))] = sha256_file(f)
    # fw_payload embeds Image + DTB: record that the embedded copies are byte-identical
    fwb = (c.bundle / "fw_payload.bin").read_bytes()
    emb_img = fwb[KERNEL_BASE - DRAM_BASE:KERNEL_BASE - DRAM_BASE + img.stat().st_size]
    dtb = (c.bundle / "cacheflex-bl.dtb").read_bytes()
    tc = {}
    for role, cc, fl in (("linux_gnu_gcc", c.cross + "gcc", ["-march=rv64imafdc", "-mabi=lp64d", "-O2"]),):
        try:
            ident = cacheflex_asm.toolchain_identity(cc, cflags=fl, triple="riscv64-unknown-linux-gnu",
                                                     ldflags=fl, tools=[c.cross + "objcopy", c.cross + "strip"])
            tc[role] = {k: ident[k] for k in ("cc", "target_triple", "version", "version_line", "pkgversion",
                                               "commit", "commit_note", "components", "toolchain_sha256")}
        except ValueError as e:
            raise SystemExit("manifest: toolchain identity: %s" % e)
    tc["conda"] = guest_toolchain_identity(c)
    htif = json.loads((c.bundle / "htif.json").read_text())
    kcfg = LINUX_DIR / "kernel/config"
    man = {
        "manifest_schema": "cacheflex-linux-bundle/1",
        "bundle": "linux_bl",
        "boot_modes": ["linux_bl", "linux_cf_disabled"],
        "sources": {k: v for k, v in pins.items()},
        "guest_sources_sha256": guest_sources(),
        # generated from contracts/interface_registry.json, whose hash each of them carries
        "generated_headers_sha256": {p.name: sha256_file(p) for p in sorted((ROOT / "contracts/generated").glob("*.h"))},
        "build_scripts_sha256": {str(p.relative_to(ROOT)): sha256_file(p) for p in
                                 [LINUX_DIR / "env.sh", *sorted((LINUX_DIR / "scripts").glob("*.py"))]},
        "kernel": {"version": kernel_release(c), "config_path": "linux/kernel/config",
                   "config_sha256": sha256_file(kcfg), "fragment_sha256": sha256_file(LINUX_DIR / "kernel/cacheflex.config"),
                   "cmdline": json.loads((c.bundle / "dtb_report.json").read_text())["bootargs"],
                   # RTL errata worked around in the kernel; each one prints "cacheflex: errata <name>: ..."
                   "errata": sorted(k[len("CONFIG_RISCV_ERRATA_"):].lower()
                                    for k, v in parse_config(kcfg.read_text()).items()
                                    if k.startswith("CONFIG_RISCV_ERRATA_") and v == "y")},
        "layout": {"opensbi": "0x%x" % DRAM_BASE, "kernel": "0x%x" % KERNEL_BASE,
                   "initramfs": "0x%x" % INITRAMFS_BASE, "dtb": "0x%x" % DTB_BASE,
                   "loadmem_addr": "0x%x" % DRAM_BASE},
        "htif": htif,
        "embedded": {"fw_payload_image_matches_kernel_image": emb_img == img.read_bytes(),
                     "fw_payload_embeds_dtb": dtb in fwb},
        "artifacts": arts,
        "user_elves_sha256": elves,
        "toolchains": tc,
        "dtb": json.loads((c.bundle / "dtb_report.json").read_text()),
        "source_date_epoch": SOURCE_DATE_EPOCH,
    }
    if not all(man["embedded"].values()):
        raise SystemExit("manifest: fw_payload does not embed the exact Image/DTB: %s" % man["embedded"])
    (c.bundle / "bundle_manifest.json").write_text(json.dumps(man, indent=1, sort_keys=True))
    print("manifest: %s" % (c.bundle / "bundle_manifest.json"))


def kernel_release(c: Ctx) -> str:
    p = c.build / "linux/include/config/kernel.release"
    return p.read_text().strip() if p.exists() else ""


STEPS = {"sources": step_sources, "kconfig": step_kconfig, "kernel": step_kernel, "driver": step_driver,
         "busybox": step_busybox, "userspace": step_userspace, "initramfs": step_initramfs, "dtb": step_dtb,
         "opensbi": step_opensbi, "image": step_image, "manifest": step_manifest}
ALL = ["sources", "kernel", "driver", "busybox", "userspace", "initramfs", "dtb", "opensbi", "image", "manifest"]


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--out", help="output directory (default $P3_OUT from linux/env.sh)")
    ap.add_argument("steps", nargs="+", choices=list(STEPS) + ["all"])
    a = ap.parse_args()
    out = pathlib.Path(a.out) if a.out else pathlib.Path(env()["P3_OUT"])
    c = Ctx(out)
    steps = []
    for s in a.steps:
        steps += ALL if s == "all" else [s]
    for s in steps:
        t0 = time.time()
        STEPS[s](c)
        print("[%s %.1fs]" % (s, time.time() - t0), flush=True)


if __name__ == "__main__":
    main()
