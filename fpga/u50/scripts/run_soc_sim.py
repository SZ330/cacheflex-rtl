#!/usr/bin/env python3
"""Verilator co-simulation of the U50 shell with the real Ocelot BL / CacheFlex SoC (GUEST_KIND=1).

  run_soc_sim.py build --mode bl|cf --vlen N --soc DIR     verilate + compile (DIR from soc_filelist.py stage)
  run_soc_sim.py run   --mode bl|cf --vlen N --soc DIR -- <tb_soc options>

This is the pre-synthesis check of the exact RTL file list the Vivado flow builds: same SoC sources, same
adapter, same shell parameters.  Work directories live under $TMPDIR/cf_u50_soc_sim; OCELOT_JOBS (1..8)
bounds the compiler processes.  It is manual (a build takes minutes); the committed test suite only lints
the adapter against port-accurate SoC shells.
"""
from __future__ import annotations

import argparse
import hashlib
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import run_tb  # noqa: E402
import soc_filelist  # noqa: E402

SOC_PARAMS = dict(GUEST_KIND=1, C_M_AXI_HBM_DATA_WIDTH=64, C_M_AXI_HBM_ID_WIDTH=4, DRAM_SIZE="64'h10000000")
HOST_INC = run_tb.REPO / "host" / "include"
WNO = ["-Wno-fatal", "-Wno-lint", "-Wno-style", "-Wno-WIDTH", "-Wno-UNOPTFLAT", "-Wno-MULTIDRIVEN", "-Wno-LATCH",
       "-Wno-COMBDLY", "-Wno-CASEOVERLAP", "-Wno-BLKANDNBLK", "-Wno-INITIALDLY", "-Wno-TIMESCALEMOD", "-Wno-ENUMVALUE"]


def soc_sources(soc: Path) -> tuple[list[str], dict]:
    man = soc_filelist.load_staged(soc)
    src = [e["path"] for e in man["export_files"] if e["kind"] == "source"] + [e["path"] for e in man["adapter_files"]]
    return src, man


def work_dir(mode: str, vlen: int, soc: Path, threads: int, extra: list[Path]) -> Path:
    src, man = soc_sources(soc)
    h = hashlib.sha256(f"{mode}{vlen}{threads}{man['export_sha256']}".encode())
    h.update("".join(e.get("staged_sha256", "") for e in man["export_files"]).encode())  # the recorded fix-ups
    for f in [Path(e["path"]) for e in man["adapter_files"]] + run_tb.rtl_files() + \
            [run_tb.TB / "tb_soc.cpp", run_tb.TB / "tb_common.h", HOST_INC / "u50_result_fmt.h", HOST_INC / "u50_mailbox_ext.h",
             Path(__file__)] + extra:
        h.update(f.read_bytes())
    return Path(run_tb.env()["TMPDIR"]) / "cf_u50_soc_sim" / f"{mode}{vlen}-{h.hexdigest()[:16]}"


def build(mode: str, vlen: int, soc: Path, threads: int, extra: list[Path] | None = None) -> Path:
    extra = [f.resolve() for f in extra or []]
    mdir = work_dir(mode, vlen, soc, threads, extra)
    exe = mdir / "Vtb_soc"
    if exe.exists():
        return exe
    mdir.mkdir(parents=True, exist_ok=True)
    src, man = soc_sources(soc)
    if (man["mode"], man["vlen_bits"]) != (mode, vlen):
        raise SystemExit(f"run_soc_sim: {soc} holds {man['mode']} {man['vlen_bits']}")
    params = dict(VLEN_BITS=vlen, CF_ENABLE=f"1'b{int(mode == 'cf')}", **SOC_PARAMS)
    gxx = str(Path(run_tb.tool("gcc14")).parent / "g++")
    cmd = [run_tb.tool("verilator"), "--cc", "--exe", "--build", "--build-jobs", str(run_tb.jobs()), "-j", str(run_tb.jobs()),
           "--top-module", "cf_u50_shell_top", "--threads", str(threads), "-O3", "--no-timing", "--assert",
           "--output-split", "20000", "--output-split-cfuncs", "2000", "--x-assign", "fast", "--x-initial", "fast",
           "-Mdir", str(mdir), "-o", "Vtb_soc", "-MAKEFLAGS", f"CXX={gxx}", "-MAKEFLAGS", f"LINK={gxx}",
           "-CFLAGS", f"-std=c++20 -O2 -I{run_tb.TB} -I{HOST_INC} -I{run_tb.REPO / 'contracts/generated'} -DTB_VLEN={vlen} -DTB_CF={int(mode == 'cf')}"] + WNO
    cmd += [f"-G{k}={v}" for k, v in params.items()] + [f"-D{d}" for d in man["defines"]]
    cmd += [f"-I{d}" for d in man["include_dirs"]] + [str(f) for f in run_tb.rtl_files() + extra] + src
    cmd += [str(run_tb.TB / "tb_soc.cpp")]
    log = mdir / "build.log"
    with open(log, "w") as fh:
        r = subprocess.run(cmd, cwd=mdir, env=run_tb.env(), stdout=fh, stderr=subprocess.STDOUT)
    if r.returncode or not exe.exists():
        err = [ln for ln in log.read_text(errors="replace").splitlines() if "%Error" in ln or "error:" in ln]
        raise SystemExit(f"run_soc_sim: build failed (log {log}):\n" + "\n".join(err[:40]))
    return exe


def main() -> int:
    argv, extra = sys.argv[1:], []
    if "--" in argv:
        i = argv.index("--")
        argv, extra = argv[:i], argv[i + 1:]
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("action", choices=("build", "run"))
    ap.add_argument("--mode", choices=("bl", "cf"), required=True)
    ap.add_argument("--vlen", type=int, choices=run_tb.VLENS, required=True)
    ap.add_argument("--soc", type=Path, required=True)
    ap.add_argument("--threads", type=int, default=4, choices=range(1, 9))
    ap.add_argument("--extra", type=Path, action="append", help="additional SystemVerilog file (debug binds)")
    a = ap.parse_args(argv)
    exe = build(a.mode, a.vlen, a.soc.resolve(), a.threads, a.extra)
    print(exe)
    if a.action == "build":
        return 0
    return subprocess.run([str(exe), "--threads", str(a.threads), *extra], env=run_tb.env()).returncode


if __name__ == "__main__":
    sys.exit(main())
