#!/usr/bin/env python3
"""Build and run the Verilator unit suites of the U50 shell (fpga/u50/tb).

  run_tb.py builds                 list the build configurations
  run_tb.py build [NAME|all]       verilate + compile (cached by a hash of sources, parameters and tools)
  run_tb.py list NAME              list the tests of one build
  run_tb.py run [NAME|all] [TEST]  build if needed, then run all tests (or one) and print PASS / FAIL lines
  run_tb.py lint                   verilator --lint-only -Wall over every RTL parameter set

Server safety: work directories live under $TMPDIR (default /workspace/tmp), and the total number of
compiler processes is bounded by OCELOT_JOBS (clamped to 1..8).  Tools come from contracts/host_tools.json
(Verilator 5.026, gcc-toolset-14).
"""
from __future__ import annotations

import argparse
import concurrent.futures
import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

U50 = Path(__file__).resolve().parents[1]
REPO = U50.parents[1]
RTL = U50 / "rtl"
TB = U50 / "tb"
FILES_F = RTL / "cf_u50_files.f"

# capability bits (HREG-MAP-1 CAPABILITIES)
CAP_RVV, CAP_CF, CAP_HBM, CAP_CNT, CAP_GRST, CAP_PRECISE = (1 << i for i in range(6))
CAPS_CF = CAP_RVV | CAP_CF | CAP_HBM | CAP_CNT | CAP_GRST | CAP_PRECISE
CAPS_BL = CAPS_CF & ~CAP_CF
DRAM_SIM = 0x1000_0000          # MEM-MAP-1 dram_size_bytes for rtl_sim
VLENS = (128, 256, 512, 1024, 2048)


def _builds() -> dict[str, dict]:
    b: dict[str, dict] = {}
    for name, vlen, caps, base in (("hreg_bl128", 128, CAPS_BL, 0), ("hreg_cf512", 512, CAPS_CF, 0),
                                   ("hreg_cf2048_base100", 2048, CAPS_CF, 0x100)):
        b[name] = dict(top="cf_u50_hreg_ctrl", tb="tb_hreg.cpp", data_w=32,
                       params=dict(VLEN_BITS=vlen, CAPABILITIES=f"32'h{caps:08X}", HOST_REG_BASE=base, DRAIN_CYCLES=1000,
                                   DRAM_SIZE=f"64'h{DRAM_SIM:X}"),
                       defines=dict(TB_VLEN=vlen, TB_CAPS=hex(caps), TB_BASE=hex(base), TB_DRAIN=1000,
                                    TB_DRAM_SIZE=hex(DRAM_SIM)))
    for dw in (256, 512):
        b[f"guard_dw{dw}"] = dict(top="cf_u50_hbm_guard", tb="tb_guard.cpp", data_w=dw,
                                  params=dict(DATA_W=dw, DRAM_SIZE=f"64'h{DRAM_SIM:X}", HBM_BASE="64'h0",
                                              MAX_OUTSTANDING=4, RESP_TIMEOUT=2000),
                                  defines=dict(TB_DRAM_SIZE=hex(DRAM_SIM), TB_MAX_OST=4, TB_RESP_TIMEOUT=2000))
    for h in (0, 1):
        b[f"cattrip_hbm{h}"] = dict(top="cf_u50_cattrip_safe", tb="tb_cattrip.cpp", data_w=32,
                                    params=dict(HAS_HBM_IP=f"1'b{h}"), defines=dict(TB_HAS_HBM_IP=h))
    for v in VLENS:
        b[f"shell_v{v}"] = dict(top="cf_u50_shell_top", tb="tb_shell.cpp", data_w=256,
                                params=dict(VLEN_BITS=v, CF_ENABLE="1'b1", HAS_HBM_IP="1'b0",
                                            C_M_AXI_HBM_DATA_WIDTH=256, DRAM_SIZE=f"64'h{DRAM_SIM:X}",
                                            HBM_RESP_TIMEOUT=4096),
                                defines=dict(TB_VLEN=v, TB_BASE=0, TB_HAS_HBM_IP=0, TB_DRAM_SIZE=hex(DRAM_SIM),
                                             TB_CAPS=hex(CAP_HBM | CAP_CNT | CAP_GRST)))
    b["shell_v512_dw512_hbmip_base100"] = dict(
        top="cf_u50_shell_top", tb="tb_shell.cpp", data_w=512,
        params=dict(VLEN_BITS=512, CF_ENABLE="1'b0", HAS_HBM_IP="1'b1", HOST_REG_BASE=0x100,
                    C_M_AXI_HBM_DATA_WIDTH=512, DRAM_SIZE=f"64'h{DRAM_SIM:X}", HBM_RESP_TIMEOUT=4096),
        defines=dict(TB_VLEN=512, TB_BASE=0x100, TB_HAS_HBM_IP=1, TB_DRAM_SIZE=hex(DRAM_SIM),
                     TB_CAPS=hex(CAP_HBM | CAP_CNT | CAP_GRST)))
    b["tsi_host"] = dict(top="cf_u50_tsi_host", tb="tb_tsi.cpp", data_w=32, extra=["rtl/soc/cf_u50_tsi_host.sv"],
                         params=dict(POLL_CYCLES=32, SETTLE_CYCLES=64, BOOT_WAIT=8, FAULT_FLUSH_CYCLES=20000,
                                     DONE_FLUSH_CYCLES=2000000),
                         defines=dict(TB_FAULT_FLUSH=20000, TB_DONE_FLUSH=2000000))
    return b


BUILDS = _builds()

# extra lint-only parameter sets (synthesis configurations of the shell top)
LINT_SETS = [("cf_u50_shell_top", dict(VLEN_BITS=v, CF_ENABLE=f"1'b{cf}", HAS_HBM_IP=f"1'b{h}"))
             for v in VLENS for cf in (0, 1) for h in (0, 1)]
# the shell with the SoC adapter (GUEST_KIND=1); ChipTop / SerialRAM are port-accurate shells here
SOC_ADAPTER = ["rtl/soc/cf_u50_tsi_host.sv", "rtl/soc/cf_u50_soc_cells.sv", "rtl/soc/cf_u50_ocelot_guest.sv",
               "tb/soc_port_shells.sv", "tb/soc_lint.vlt"]
SOC_LINT_SETS = [dict(top="cf_u50_shell_top", extra=SOC_ADAPTER,
                      macros=["CF_U50_SOC_GUEST"] + (["CF_U50_SOC_CF"] if cf else []),
                      params=dict(VLEN_BITS=v, CF_ENABLE=f"1'b{cf}", GUEST_KIND=1, C_M_AXI_HBM_DATA_WIDTH=64,
                                  C_M_AXI_HBM_ID_WIDTH=4, DRAM_SIZE=f"64'h{DRAM_SIM:X}"))
                 for v in VLENS for cf in (0, 1)]
SOC_LINT_SETS += [dict(top="cacheflex_top", extra=SOC_ADAPTER + ["rtl/cacheflex_top.sv"],
                       macros=["CF_U50_SOC_GUEST"] + (["CF_U50_SOC_CF"] if cf else []),
                       params=dict(VLEN_BITS=128, CF_ENABLE=f"1'b{cf}")) for cf in (0, 1)]


def jobs() -> int:
    try:
        n = int(os.environ.get("OCELOT_JOBS", "8"))
    except ValueError:
        n = 8
    return max(1, min(8, n))


def tool(name: str) -> str:
    tools = json.loads((REPO / "contracts" / "host_tools.json").read_text())["tools"]
    for t in tools:
        if t["name"] == name:
            return t["path"]
    raise SystemExit(f"run_tb: {name} missing from contracts/host_tools.json")


def env() -> dict[str, str]:
    e = dict(os.environ)
    gcc_bin = str(Path(tool("gcc14")).parent)
    e["PATH"] = gcc_bin + os.pathsep + str(Path(tool("verilator")).parent) + os.pathsep + e.get("PATH", "")
    e.setdefault("TMPDIR", "/workspace/tmp")
    e["CXX"] = str(Path(gcc_bin) / "g++")
    e["CC"] = str(Path(gcc_bin) / "gcc")
    return e


def work_root() -> Path:
    root = Path(env()["TMPDIR"]) / "cf_u50_tb"
    root.mkdir(parents=True, exist_ok=True)
    return root


def rtl_files() -> list[Path]:
    return [RTL / ln.strip() for ln in FILES_F.read_text().splitlines() if ln.strip() and not ln.startswith("#")]


def cfg_files(cfg: dict) -> list[Path]:
    extra = [U50 / f for f in cfg.get("extra", [])]     # Verilator reads waivers (.vlt) before the sources
    return [f for f in extra if f.suffix == ".vlt"] + rtl_files() + [f for f in extra if f.suffix != ".vlt"]


def _pval(v) -> str:
    return str(v)


def verilator_cmd(cfg: dict, mdir: Path, lint_only: bool = False) -> list[str]:
    cmd = [tool("verilator"), "-Wall", "--top-module", cfg["top"]]
    cmd += [f"-G{k}={_pval(v)}" for k, v in cfg["params"].items()]
    cmd += [f"-D{m}" for m in cfg.get("macros", [])]
    if lint_only:
        return cmd + ["--lint-only"] + [str(f) for f in cfg_files(cfg)]
    defs = " ".join(f"-D{k}={v}" for k, v in {"TB_DATA_W": cfg["data_w"], **cfg["defines"]}.items())
    # verilated.mk hard-codes the compiler Verilator was configured with; use gcc-toolset-14 instead
    gxx = str(Path(tool("gcc14")).parent / "g++")
    cmd += ["--cc", "--exe", "--build", "--build-jobs", "2", "-Mdir", str(mdir), "-o", "Vtb",
            "-MAKEFLAGS", f"CXX={gxx}", "-MAKEFLAGS", f"LINK={gxx}",
            "-CFLAGS", f"-std=c++17 -O1 -I{TB} {defs}", "--x-assign", "unique", "--x-initial", "unique"]
    return cmd + [str(f) for f in cfg_files(cfg)] + [str(TB / cfg["tb"])]


def build_hash(name: str, cfg: dict) -> str:
    h = hashlib.sha256(json.dumps(cfg, sort_keys=True).encode())
    for f in cfg_files(cfg) + sorted(TB.glob("*.h")) + [TB / cfg["tb"], Path(__file__)]:
        h.update(f.name.encode())
        h.update(f.read_bytes())
    h.update(tool("verilator").encode())
    h.update(tool("gcc14").encode())
    return h.hexdigest()[:16]


def binary(name: str) -> Path:
    cfg = BUILDS[name]
    return work_root() / f"{name}-{build_hash(name, cfg)}" / "Vtb"


def build(name: str, quiet: bool = False) -> Path:
    cfg = BUILDS[name]
    exe = binary(name)
    if exe.exists():
        return exe
    mdir = exe.parent
    mdir.mkdir(parents=True, exist_ok=True)
    log = mdir / "build.log"
    with open(log, "w") as fh:
        r = subprocess.run(verilator_cmd(cfg, mdir), cwd=mdir, env=env(), stdout=fh, stderr=subprocess.STDOUT)
    if r.returncode != 0 or not exe.exists():
        tail = log.read_text()[-6000:]
        raise RuntimeError(f"build {name} failed (log {log}):\n{tail}")
    if not quiet:
        print(f"built {name}: {exe}")
    return exe


def build_many(names: list[str]) -> dict[str, Path]:
    workers = max(1, jobs() // 2)   # each build runs two compiler jobs
    out: dict[str, Path] = {}
    errors = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as ex:
        futs = {ex.submit(build, n, True): n for n in names}
        for f in concurrent.futures.as_completed(futs):
            try:
                out[futs[f]] = f.result()
            except Exception as e:   # noqa: BLE001 - report every failed build
                errors.append(str(e))
    if errors:
        raise RuntimeError("\n\n".join(errors))
    return out


def list_tests(name: str) -> list[str]:
    exe = build(name, quiet=True)
    r = subprocess.run([str(exe), "--list"], capture_output=True, text=True, check=True, env=env())
    return [t for t in r.stdout.split() if t]


def run(name: str, test: str = "all", timeout: int = 600) -> subprocess.CompletedProcess:
    exe = build(name, quiet=True)
    return subprocess.run([str(exe), test], capture_output=True, text=True, timeout=timeout, env=env())


def lint() -> int:
    sets = [{k: c[k] for k in ("top", "params", "extra") if k in c} for c in BUILDS.values()]
    sets += [dict(top=t, params=p) for t, p in LINT_SETS] + SOC_LINT_SETS
    seen, rc = set(), 0
    for cfg in sets:
        top, params = cfg["top"], cfg["params"]
        key = (top, json.dumps(params, sort_keys=True))
        if key in seen:
            continue
        seen.add(key)
        cmd = verilator_cmd(cfg, Path("."), lint_only=True)
        r = subprocess.run(cmd, cwd=RTL, env=env(), capture_output=True, text=True)
        status = "PASS" if r.returncode == 0 and "%Warning" not in r.stderr else "FAIL"
        print(f"{status} lint {top} {params}")
        if status == "FAIL":
            rc = 1
            print(r.stdout + r.stderr)
    return rc


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("builds")
    p = sub.add_parser("build"); p.add_argument("name", nargs="?", default="all")
    p = sub.add_parser("list"); p.add_argument("name")
    p = sub.add_parser("run"); p.add_argument("name", nargs="?", default="all"); p.add_argument("test", nargs="?", default="all")
    sub.add_parser("lint")
    a = ap.parse_args()
    if a.cmd == "builds":
        for n, c in BUILDS.items():
            print(n, c["top"], json.dumps(c["params"]))
        return 0
    if a.cmd == "lint":
        return lint()
    names = list(BUILDS) if getattr(a, "name", "all") == "all" else [a.name]
    for n in names:
        if n not in BUILDS:
            raise SystemExit(f"unknown build {n}; see 'run_tb.py builds'")
    if a.cmd == "build":
        for n, exe in sorted(build_many(names).items()):
            print(f"built {n}: {exe}")
        return 0
    if a.cmd == "list":
        print("\n".join(list_tests(a.name)))
        return 0
    build_many(names)
    rc = 0
    for n in names:
        r = run(n, a.test)
        for line in r.stdout.splitlines():
            print(f"[{n}] {line}")
        if r.returncode != 0:
            rc = 1
            if r.stderr:
                print(f"[{n}] stderr: {r.stderr[-2000:]}")
    return rc


if __name__ == "__main__":
    sys.exit(main())
