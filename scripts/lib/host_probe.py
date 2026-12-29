#!/usr/bin/env python3
"""check-host probe (BUILD_REPRO_SPEC.md section 4, 'Verified Host Toolchains').

Probes the host tools named by the spec without installing anything.
  (default)  print the live probe; exit 0 if every core tool is present at the expected version,
             1 otherwise.  Missing optional capabilities (U50 card, XRT, gem5, LLVM, the pinned guest
             Linux toolchain) are reported as BLOCKED capabilities, never as PASS.
  --write    also refresh contracts/host_tools.json (snapshot)
"""

import argparse
import json
import os
import pathlib
import re
import shutil
import subprocess
import sys
import tempfile
from collections import OrderedDict
from typing import List, Optional

ROOT = pathlib.Path(__file__).resolve().parents[2]
SNAPSHOT = ROOT / "contracts" / "host_tools.json"
RISCV_GCC = "/opt/eda_tools/vortex_tools/riscv64-gnu-toolchain/bin/riscv64-unknown-elf-gcc"
VERILATOR = "/opt/eda_tools/vortex_tools/verilator/bin/verilator"
CHISEL_ENV = "/workspace/local_tools/bin/chisel-env.sh"
CHISEL_BIN = "/workspace/local_tools/bin"
AMD = "/opt/eda_tools/AMD/2025.1"
AMD_ROOTS = ("/opt/eda_tools/AMD", "/opt/eda_tools/Xilinx", "/tools/Xilinx", "/opt/Xilinx", "/tools/AMD", "/opt/AMD",
             "/workspace/local_tools/Xilinx")
STAGED_VITIS = "/workspace/vitis_2025_1/Vitis"     # the installation above completed with the files that --link needs
AMD_VERSION = "2025.1"
K2F_XSL = "scripts/xsd/k2f.xsl"
GCC14 = "/opt/rh/gcc-toolset-14/root/usr/bin/gcc"
GXX14 = "/opt/rh/gcc-toolset-14/root/usr/bin/g++"
DISK_MIN_FREE_GIB = 100
BLOCKED_KINDS = ("fpga", "u50", "arm_reference", "linux_guest")    # missing: capability BLOCKED, core tools still pass
sys.path.insert(0, str(ROOT / "linux/scripts"))
import guest_toolchain  # noqa: E402  (linux/toolchain.lock.json, shared with linux/scripts/bundle.py)


def run(argv: List[str], timeout: int = 60, env: Optional[dict] = None) -> Optional[str]:
    try:
        r = subprocess.run(argv, capture_output=True, text=True, timeout=timeout, env=env)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return (r.stdout + r.stderr) if r.returncode == 0 else None


def first(text: Optional[str], pattern: str) -> Optional[str]:
    if not text:
        return None
    m = re.search(pattern, text)
    return m.group(1) if m else None


def tool(name, kind, path, version, expected, spec, **extra):
    present = path is not None and os.path.exists(path)
    ok = present and (expected is None or (version is not None and version.startswith(expected)))
    t = OrderedDict([("name", name), ("kind", kind), ("path", path), ("present", present),
                     ("version", version), ("expected_version", expected), ("ok", ok), ("spec", spec)])
    t.update(extra)
    return t


def probe_riscv_gcc(tmp: pathlib.Path):
    ver = first(run([RISCV_GCC, "--version"]), r"\) (\d+\.\d+\.\d+)")
    src = tmp / "probe.c"
    src.write_text("int main(void){return 0;}\n")
    march = OrderedDict()
    for m in ("rv64imafdv", "rv64imafdv_zvfh"):
        march[m] = run([RISCV_GCC, "-march=%s" % m, "-mabi=lp64d", "-c", str(src), "-o", str(tmp / "probe.o")]) is not None
    asm = tmp / "scoped.c"
    asm.write_text('void f(void){__asm__ volatile(".option push\\n.option arch, +zvfh\\n'
                   'vsetivli x0, 8, e16, m1, ta, ma\\nvfadd.vv v8, v8, v9\\n.option pop\\n");}\n')
    scoped = run([RISCV_GCC, "-march=rv64imafdv", "-mabi=lp64d", "-c", str(asm), "-o", str(tmp / "scoped.o")]) is not None
    return tool("riscv64-unknown-elf-gcc", "core", RISCV_GCC, ver, "13.2.0",
                "BUILD_REPRO_SPEC 'RISC-V RVV 1.0 + zvfh GCC 13.2.0'", march_accepted=march,
                scoped_zvfh_inline_asm=scoped,
                note="global -march is rv64imafdv (guest_abi.fp16_isa_gating); zvfh only in scoped .option regions")


def probe_linux_gcc(tmp: pathlib.Path, pkgs: Optional[str] = None) -> OrderedDict:
    """RV64 Linux guest cross-toolchain (conda riscv-tools 1.0.3 and its four library packages).  ok means that every
    pin of linux/toolchain.lock.json matches and that the compiler and archiver run with only the pinned libraries added;
    a different or broken toolchain is as BLOCKED as a missing one, because bundle.py refuses it."""
    lock = guest_toolchain.load_lock()
    pkgs = pkgs or os.environ.get("P3_CONDA_PKGS") or lock["conda_pkgs_default"]
    ident = guest_toolchain.identify(pkgs, lock)
    cc = ident["compiler"]["path"]
    libs = guest_toolchain.library_dirs(lock, pkgs)
    env = dict(os.environ, LD_LIBRARY_PATH=":".join(libs + [d for d in [os.environ.get("LD_LIBRARY_PATH")] if d]))
    ver = first(run([cc, "--version"], env=env), r"\) (\d+\.\d+\.\d+)")
    src, obj, lib = tmp / "guest.c", tmp / "guest.o", tmp / "libguest.a"
    src.write_text("#include <stdio.h>\nint main(void){return puts(\"\") < 0;}\n")
    compiles = run([cc, "-march=rv64imafdc", "-mabi=lp64d", "-c", str(src), "-o", str(obj)], env=env) is not None
    archives = compiles and run([cc[:-len("gcc")] + "ar", "rcs", str(lib), str(obj)], env=env) is not None
    problems = list(ident["problems"])
    if os.path.exists(cc) and not (compiles and archives):
        problems.append("%s with the pinned libraries does not %s" % (cc, "archive" if compiles else "compile"))
    t = tool("riscv64-unknown-linux-gnu-gcc", "linux_guest", cc, ver, lock["compiler"]["version"],
             "BUILD_REPRO_SPEC 'RV64 Linux guest cross-toolchain (riscv64-unknown-linux-gnu-*)'",
             lock="linux/toolchain.lock.json", compiler_sha256=lock["compiler"]["sha256"], packages=ident["packages"],
             ld_library_path=libs, compiles=compiles, archives=archives, problems=problems)
    t["ok"] = t["ok"] and not problems
    if not t["ok"]:
        t["blocked_reason"] = ("the guest boot bundle (linux/scripts/bundle.py) cannot be built: %s"
                               % ("; ".join(problems) or "compiler version %s, pinned %s" % (ver, t["expected_version"])))
    return t


def vitis_candidates() -> List[pathlib.Path]:
    """Vitis 2025.1 directories to look at: $XILINX_VITIS, then both install layouts (<root>/2025.1/Vitis, the one of
    2025.1, and the older <root>/Vitis/2025.1) under the usual roots, and the staged one."""
    env = os.environ.get("XILINX_VITIS")
    dirs = [pathlib.Path(env)] if env else []
    for root in AMD_ROOTS:
        dirs += [pathlib.Path(root) / AMD_VERSION / "Vitis", pathlib.Path(root) / "Vitis" / AMD_VERSION]
    dirs.append(pathlib.Path(STAGED_VITIS))
    return list(OrderedDict.fromkeys(dirs))


def installed_edition(vitis: pathlib.Path) -> Optional[str]:
    """package name in the installer's own record (<root>/.xinstall/<version>/data/instRecord.dat)"""
    rec = vitis.parent.parent / ".xinstall" / AMD_VERSION / "data" / "instRecord.dat"
    try:
        return first(rec.read_text(errors="replace"), r"<latestInstalledPackage>([^<]+)<")
    except OSError:
        return None


def probe_vitis_link(candidates: List[pathlib.Path]) -> OrderedDict:
    """Capability to link an RTL kernel (v++ --link, BUILD-07b).  v++ alone does not prove it: system_link applies
    scripts/xsd/k2f.xsl to the kernel.xml of every .xo, and the "Vitis for HLS" that comes with Vivado ML Standard has v++
    but not that file.  The first complete installation wins; without one, the entry names the one that has v++."""
    with_vpp = [d for d in candidates if (d / "bin/v++").is_file()]
    complete = [d for d in with_vpp if (d / K2F_XSL).is_file()]
    best = (complete or with_vpp or [None])[0]
    ok = bool(complete)
    t = OrderedDict([("name", "vitis_rtl_link"), ("kind", "fpga"), ("path", str(best / K2F_XSL) if best else None),
                     ("present", ok), ("installation", str(best) if best else None),
                     ("version", AMD_VERSION if best else None), ("expected_version", AMD_VERSION), ("ok", ok),
                     ("spec", "BUILD_REPRO_SPEC 'AMD Vivado & Vitis 2025.1'; U50_FPGA_HOST_SPEC section 1 Flow A "
                              "(v++ --link of an RTL kernel)"),
                     ("version_source", "install path"), ("requires", ["bin/v++", K2F_XSL]),
                     ("installed_package", installed_edition(best) if best else None), ("searched", [str(d) for d in candidates]),
                     ("host", os.uname().nodename.split(".")[0]),
                     ("other_hosts", OrderedDict([("u50-board-host", "not probed: this project does not use remote shells")]))])
    if not ok:
        what = "%s has v++ but no %s%s" % (best, K2F_XSL, " (installed package: %s)" % t["installed_package"]
                                           if t["installed_package"] else "") if best else "no Vitis 2025.1 found"
        t["blocked_reason"] = ("%s: an RTL kernel cannot be linked, so BUILD-07b, u50-route-* and every .xclbin report "
                               "BLOCKED; out-of-context Vivado synthesis and P&R (BUILD-06, BUILD-07a) are not affected" % what)
    return t


def probe(tmp: pathlib.Path) -> OrderedDict:
    tools = []
    tools.append(probe_riscv_gcc(tmp))
    tools.append(probe_linux_gcc(tmp))
    vout = run([VERILATOR, "--version"])
    tools.append(tool("verilator", "core", VERILATOR, first(vout, r"Verilator (\d+\.\d+)"), "5.026",
                      "BUILD_REPRO_SPEC 'Verilator 5.026'"))
    fver = first(run([CHISEL_BIN + "/firtool", "--version"]), r"firtool-(\d+\.\d+\.\d+)")
    if fver is None:
        fver = first(os.path.realpath(CHISEL_BIN + "/firtool"), r"firtool-(\d+\.\d+\.\d+)")
    env_text = pathlib.Path(CHISEL_ENV).read_text() if os.path.exists(CHISEL_ENV) else ""
    java_home = first(env_text, r"export JAVA_HOME=(\S+)")
    jver = first(run([java_home + "/bin/java", "-version"]) if java_home else None, r'version "([^"]+)"')
    tools.append(tool("chisel-env", "core", CHISEL_ENV, fver, "1.99.1",
                      "BUILD_REPRO_SPEC 'Chisel / Scala: chisel-env.sh (sbt, firtool 1.99.1, mill, java)'",
                      firtool=fver, java=jver,
                      sbt_present=os.path.exists(CHISEL_BIN + "/sbt"), mill_present=os.path.exists(CHISEL_BIN + "/mill"),
                      note="chisel-env.sh keeps a caller-provided SBT_OPTS; scripts export SBT_OPTS='-Xmx8g -Xss8m' first"))
    for prod, binary in (("Vivado", "vivado"), ("Vitis", "v++")):
        p = "%s/%s/bin/%s" % (AMD, prod, binary)
        tools.append(tool(prod.lower(), "fpga", p, "2025.1" if os.path.exists(p) else None, "2025.1",
                          "BUILD_REPRO_SPEC 'AMD Vivado & Vitis 2025.1'", version_source="install path"))
    tools.append(probe_vitis_link(vitis_candidates()))
    tools.append(tool("gcc14", "core", GCC14, first(run([GCC14, "--version"]), r"\) (\d+\.\d+\.\d+)"), "14.",
                      "BUILD_REPRO_SPEC 'Host C/C++: gcc-toolset-14'", gxx=os.path.exists(GXX14)))
    py = shutil.which("python3")
    tools.append(tool("python3", "core", py, first(run([py, "--version"]) if py else None, r"Python (\S+)"), "3.",
                      "test harness interpreter"))
    desc = run(["bash", "-c", "source '%s/scripts/lib/common.sh' && cf_pytest_describe" % ROOT])
    m = re.match(r"(\S+) (\d+\.\d+\.\d+)", desc.strip().splitlines()[-1]) if desc and desc.strip() else None
    tools.append(tool("pytest", "core", m.group(1) if m else None, m.group(2) if m else None, None,
                      "scripts/lib/common.sh cf_find_pytest (CF_PYTEST_PYTHON, python3 -m pytest, pytest on PATH, "
                      "then EDA-bundled interpreters; nothing installed)"))
    xrt = next((p for p in ("/opt/xilinx/xrt/bin/xrt-smi", "/opt/xilinx/xrt/bin/xbutil") if os.path.exists(p)), None)
    tools.append(tool("xrt", "u50", xrt, None, None, "U50 host runtime (u50-run-*)"))
    lspci = run(["lspci", "-d", "10ee:"])
    cards = [l for l in (lspci or "").splitlines() if l.strip()]
    tools.append(OrderedDict([("name", "u50_card"), ("kind", "u50"), ("present", bool(cards)), ("ok", bool(cards)),
                              ("pcie_devices", cards), ("spec", "Physical Alveo U50 (u50-run-*)")]))
    gem5 = ROOT / "3rdparty/cacheflex-ae/build/ARM/gem5.opt"
    tools.append(OrderedDict([("name", "gem5_arm"), ("kind", "arm_reference"), ("path", str(gem5.relative_to(ROOT))),
                              ("present", gem5.exists()), ("ok", gem5.exists()),
                              ("spec", "BENCHMARK_PERF_SPEC arm_reference_gem5 (build/ARM/gem5.opt)")]))
    clang = shutil.which("clang")
    tools.append(tool("llvm_clang", "optional", clang, first(run([clang, "--version"]) if clang else None,
                                                             r"version (\S+)"), None, "check-host LLVM probe"))
    st = os.statvfs("/data2")
    free = st.f_bavail * st.f_frsize
    disk = OrderedDict([("path", "/data2"), ("free_gib", round(free / 2 ** 30, 1)),
                        ("min_free_gib", DISK_MIN_FREE_GIB), ("ok", free >= DISK_MIN_FREE_GIB * 2 ** 30),
                        ("tmpdir", os.environ.get("TMPDIR")),
                        ("tmpdir_on_data2", str(os.environ.get("TMPDIR", "")).startswith("/data2/"))])
    core_ok = all(t["ok"] for t in tools if t["kind"] == "core") and disk["ok"] and disk["tmpdir_on_data2"]
    blocked = OrderedDict()
    for t in tools:
        if not t["ok"] and t["kind"] in BLOCKED_KINDS:
            blocked[t["name"]] = t.get("blocked_reason", "missing: targets needing %s report BLOCKED" % t["name"])
    return OrderedDict([("snapshot_version", 1), ("generator", "scripts/check_host.sh --write"),
                        ("core_ok", core_ok), ("tools", tools), ("disk", disk),
                        ("server_safety", OrderedDict([("SBT_OPTS", os.environ.get("SBT_OPTS")),
                                                       ("OCELOT_JOBS", os.environ.get("OCELOT_JOBS")),
                                                       ("make_jobs", 8)])),
                        ("blocked_capabilities", blocked)])


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--write", action="store_true")
    args = ap.parse_args(argv)
    with tempfile.TemporaryDirectory(prefix="cf-host-") as d:
        res = probe(pathlib.Path(d))
    for t in res["tools"]:
        state = "OK" if t["ok"] else ("BLOCKED" if t["kind"] in BLOCKED_KINDS else
                                      ("absent" if t["kind"] == "optional" else "FAIL"))
        print("check_host: %-29s %-8s %s" % (t["name"], state, t.get("version") or t.get("path") or ""))
    print("check_host: /data2 free %.1f GiB (min %d) TMPDIR=%s" % (res["disk"]["free_gib"], DISK_MIN_FREE_GIB,
                                                                 res["disk"]["tmpdir"]))
    if args.write:
        SNAPSHOT.write_text(json.dumps(res, indent=2) + "\n", encoding="utf-8")
        print("check_host: wrote %s" % SNAPSHOT.relative_to(ROOT))
    print("check_host: %s" % ("PASS (core tools present)" if res["core_ok"] else "FAIL (core tool missing)"))
    return 0 if res["core_ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
