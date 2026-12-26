#!/usr/bin/env python3
"""v++ --link of the packaged kernels into .xclbin files, on the build host, one at a time: ascending VLEN, BL before CF.

  link_u50.py --kernels DIR --out DIR [--vlens 128,256,512] [--modes bl,cf] [--platform XPFM] [--vitis DIR]
              [--threads 8] [--from-step STEP] [--to-step STEP] [--continue-after-fail] [--dry-run]

  --kernels   DIR/<profile id>/{cacheflex_top.xo,link.cfg}: the `kernels` directory of a deployment bundle
  --out       OUT/<profile id>.xclbin (what `make_bundle.py make --xclbin OUT` takes) and OUT/<profile id>.link/ with the
              v++ log, reports, temporary files and link.json (command, times, exit code, SHA-256 of every input and output);
              OUT/ip_cache, the synthesized IP blocks of the platform (never the kernel), shared by all links into OUT; and
              OUT/platform_ip (below)
  --platform  default: xilinx_u50_gen3x16_xdma_5_202210_1 in a directory of $PLATFORM_REPO_PATHS or /opt/xilinx/platforms
  --vitis     a complete Vitis 2025.1; default: the one check_host.sh recorded as vitis_rtl_link in contracts/host_tools.json.
              "Vitis for HLS", which comes with Vivado ML Standard, has v++ but not scripts/xsd/k2f.xsl, which links an RTL
              kernel: BLOCKED

The .xo holds RTL, so v++ synthesizes, places and routes the kernel again, inside the shell; the out-of-context checkpoints
of run_u50_soc.py are evidence, not an input of this step.  A kernel whose link.json says it was linked from the same inputs
is skipped, so an interrupted series can be started again.  To split one link, end it with --to-step (for example
vpl.synth) and continue it with --from-step (vpl.impl); `v++ --link --target hw --list_steps` names the steps.

The hw.xsa of the platform holds the IP clk_metadata_adapter 1.0 (a wire from clk_in to clk_out) twice: encrypted with a key of
2019, and as plain Verilog of 2022.  Vivado 2025.1 prefers the first and cannot read it (Synth 8-5809).  The plain copy is taken
out of that hw.xsa into OUT/platform_ip, which v++ searches first (--user_ip_repo_paths); link.json has its digests.

The kernel clocks of this platform are scalable.  [clock] freqHz in link.cfg does not change them: v++ would implement the
kernel at their default, 300 MHz.  Only --kernel_frequency constrains the implementation, so it is always given, with the clock
that link.cfg states.  Vitis 2025.1 then writes the wrong constraint, 100 MHz: tcl/link_kernel_clock.tcl, called before opt_design
by OUT/<profile id>.link/kernel_clock.tcl, corrects it and stops the link unless the kernel is constrained at the stated clock.

A finished link is not a sign-off: v++ lowers a clock that does not meet timing instead of failing.  link_signoff.py therefore
runs after each finished link (reports in OUT/<profile id>.link/signoff) and judges timing, CDC, clocks and digests; the
BUILD-07b receipt (run_u50_soc.py receipts --link-dir OUT) judges the same files again.
Exit code: 0 everything selected is linked and signed off, 1 a link or its sign-off failed, 2 BLOCKED (no platform, no complete
Vitis, or no packaged kernel).
"""
from __future__ import annotations

import argparse
import json
import shlex
import shutil
import subprocess
import sys
import zipfile
from collections import OrderedDict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "board"))
import board_plan as plan  # noqa: E402
import link_signoff  # noqa: E402
import run_u50_flow as flow  # noqa: E402

ROUTABLE = "128,256,512"     # VLEN 1024 and 2048 do not fit the dynamic region (BUILD-07a UNSUPPORTED) and have no .xo
ADAPTER = "clk_metadata_adapter_v1_0"
CLOCK_TCL = Path(__file__).resolve().parents[1] / "tcl/link_kernel_clock.tcl"


def vitis_root(given: Path | None = None) -> Path:
    """--vitis, else the complete installation that check_host.sh found, else the one beside Vivado, to say what it lacks"""
    if given:
        return given.absolute()
    found = flow.host_tools().get("vitis_rtl_link", {})
    return Path(found["installation"]) if found.get("ok") else Path(flow.vivado_bin()).parents[2] / "Vitis"


def vitis_problem(vitis: Path) -> str | None:
    """why this Vitis cannot link an RTL kernel: system_link applies this style sheet to the kernel.xml of every .xo"""
    gone = [str(p) for p in (vitis / "bin/v++", vitis / "scripts/xsd/k2f.xsl") if not p.is_file()]
    return f"{vitis} is not a complete Vitis installation, {' and '.join(gone)} missing" if gone else None


def readable_adapter(xsa: Path) -> OrderedDict:
    """the files of the platform's own copy of ADAPTER that is not encrypted: name -> content; empty if the platform has none"""
    if not zipfile.is_zipfile(xsa):
        return OrderedDict()
    with zipfile.ZipFile(xsa) as z:
        copies = {}
        for name in sorted(n for n in z.namelist() if f"/{ADAPTER}/" in n and not n.endswith("/")):
            at, rel = name.split(f"/{ADAPTER}/")
            copies.setdefault(at, OrderedDict())[f"{ADAPTER}/{rel}"] = z.read(name)
    return next((c for c in copies.values() if not any(b"begin_protected" in x for x in c.values())), OrderedDict())


def command(vitis: Path, kernel: Path, out: Path, pid: str, xpfm: Path, threads: int, mhz: int, from_step=None, to_step=None,
            platform_ip: bool = False) -> list[str]:
    n = flow.threads(threads)
    jobs = 2 if n >= 4 else 1       # synthesis runs in parallel, each with its share of the threads
    wd = out / f"{pid}.link"
    return [str(vitis / "bin/v++"), "--link", "--target", "hw", "--platform", str(xpfm), "--config", str(kernel / "link.cfg"),
            "--kernel_frequency", str(mhz), "--vivado.synth.jobs", str(jobs), "--vivado.impl.jobs", "1",
            "--vivado.param", f"general.maxThreads={n // jobs}",
            "--vivado.prop", f"run.impl_1.STEPS.OPT_DESIGN.TCL.PRE={wd / 'kernel_clock.tcl'}",
            "--remote_ip_cache", str(out / "ip_cache"),
            *(["--user_ip_repo_paths", str(out / "platform_ip")] if platform_ip else []),
            "--temp_dir", str(wd / "tmp"), "--log_dir", str(wd / "logs"), "--report_dir", str(wd / "reports"), "--save-temps",
            *(["--from_step", from_step] if from_step else []), *(["--to_step", to_step] if to_step else []),
            "-o", str(out / f"{pid}.xclbin"), str(kernel / "cacheflex_top.xo")]


def environment(vitis: Path) -> dict:
    """what the settings64.sh of Vitis exports: v++ ends at once without XILINX_VIVADO"""
    beside, env = vitis.parent / "Vivado", flow.vivado_env()
    vivado = beside if beside.is_dir() else Path(flow.vivado_bin()).parents[1]
    env.update(XILINX_VIVADO=str(vivado), XILINX_VITIS=str(vitis), XILINX_HLS=str(vitis))
    env["PATH"] = f"{vitis}/bin:{vivado}/bin:{env.get('PATH', '/usr/bin:/bin')}"
    return env


def link_one(kernel: Path, out: Path, pid: str, platform: Path | None = None, threads: int = 8, from_step=None, to_step=None,
             dry_run: bool = False, vitis: Path | None = None) -> int:
    kernel, out, vitis = kernel.resolve(), out.resolve(), vitis_root(vitis)
    xpfm = platform or flow.u50_platform()
    if not (kernel / "cacheflex_top.xo").is_file():
        print(f"[link] BLOCKED {pid}: {kernel}/cacheflex_top.xo is missing: run package first")
        return 2
    if not (xpfm and xpfm.is_file()):
        print(f"[link] BLOCKED {pid}: platform {xpfm or flow.SHELL} is not installed (--platform, or set PLATFORM_REPO_PATHS)")
        return 2
    xpfm = xpfm.absolute()
    files = OrderedDict([("cacheflex_top.xo", kernel / "cacheflex_top.xo"), ("link.cfg", kernel / "link.cfg"), ("xpfm", xpfm),
                         ("hw.xsa", xpfm.parent / "hw/hw.xsa")])
    if gone := [str(p) for p in files.values() if not p.is_file()]:
        print(f"[link] BLOCKED {pid}: {' and '.join(gone)} missing")
        return 2
    mhz = link_signoff.stated_mhz(files["link.cfg"])
    if not mhz or mhz != int(mhz):
        print(f"[link] FAILED {pid}: {files['link.cfg']} does not state the clock of cacheflex_top.ap_clk as a whole number of MHz")
        return 1
    adapter = readable_adapter(files["hw.xsa"])
    argv = command(vitis, kernel, out, pid, xpfm, threads, int(mhz), from_step, to_step, bool(adapter))
    if dry_run:
        print(" ".join(map(shlex.quote, argv)))
        return 0
    if why := vitis_problem(vitis):
        print(f"[link] BLOCKED {pid}: {why}")
        return 2
    wd, xclbin = out / f"{pid}.link", out / f"{pid}.xclbin"
    inputs = OrderedDict((n, flow.sha256_file(p)) for n, p in files.items())
    rec = wd / "link.json"
    if rec.is_file() and xclbin.is_file():
        old = json.loads(rec.read_text())
        if old["ok"] and old["inputs"] == inputs and old["xclbin"]["sha256"] == flow.sha256_file(xclbin):
            print(f"[link] {pid}: already linked from these inputs, {xclbin}")
            return signoff(wd, threads)
    if not from_step:       # never mistake the result of an earlier link, or the netlist of its kernel, for this one
        xclbin.unlink(missing_ok=True)
        for entry in {f.parent for f in (out / "ip_cache").rglob("*cacheflex_top*")}:
            shutil.rmtree(entry)
    wd.mkdir(parents=True, exist_ok=True)
    (out / "ip_cache").mkdir(exist_ok=True)
    for name, content in adapter.items():
        f = out / "platform_ip" / name
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_bytes(content)
    (wd / "kernel_clock.tcl").write_text(f"source {{{CLOCK_TCL}}}\ncf_link_kernel_clock {int(mhz)}\n")
    start = flow.now_utc()
    with open(wd / "vpp_link.log", "a" if from_step else "w") as fh:
        rc = subprocess.run(argv, cwd=wd, env=environment(vitis), stdout=fh, stderr=subprocess.STDOUT).returncode
    done = rc == 0 and xclbin.is_file()
    info = Path(str(xclbin) + ".info")
    rec.write_text(json.dumps(OrderedDict([
        ("profile", pid), ("ok", done), ("exit_code", rc), ("to_step", to_step), ("from_step", from_step), ("argv", argv),
        ("start_utc", start), ("end_utc", flow.now_utc()), ("platform", str(xpfm)), ("inputs", inputs),
        ("input_paths", OrderedDict((n, str(p)) for n, p in files.items())),
        ("platform_ip", OrderedDict((n, flow.sha256_file(out / "platform_ip" / n)) for n in adapter)),
        ("kernel_clock_tcl", OrderedDict([("sha256", flow.sha256_file(CLOCK_TCL)), ("mhz", int(mhz))])),
        ("xclbin_clocks_mhz", link_signoff.xclbin_clocks(info.read_text(errors="replace")) if done and info.is_file() else None),
        ("xclbin", OrderedDict([("path", str(xclbin)), ("bytes", xclbin.stat().st_size), ("sha256", flow.sha256_file(xclbin))])
         if done else None)]), indent=1) + "\n")
    state = "linked" if done else f"stopped after {to_step}" if rc == 0 and to_step else "FAILED"
    print(f"[link] {pid}: {state}, exit {rc}, {start} -> {flow.now_utc()}, {wd / 'vpp_link.log'}", flush=True)
    return signoff(wd, threads) if done else 1 if state == "FAILED" else 0


def signoff(wd: Path, threads: int) -> int:
    """0 when this link meets timing, CDC and clocks inside the shell; the reports are made once per link"""
    if link_signoff.judge(wd)["reasons"]:
        link_signoff.run(wd, threads)
    why = link_signoff.judge(wd)["reasons"]
    print(f"[link] {wd.name}: " + ("signed off" if not why else "NOT signed off: " + "; ".join(why)), flush=True)
    return 1 if why else 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--kernels", type=Path, required=True)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--vlens", default=ROUTABLE)
    ap.add_argument("--modes", default="bl,cf")
    ap.add_argument("--platform", type=Path)
    ap.add_argument("--vitis", type=Path)
    ap.add_argument("--threads", type=int, default=8)
    ap.add_argument("--from-step")
    ap.add_argument("--to-step")
    ap.add_argument("--continue-after-fail", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args(argv)
    seen = []
    for _, _, pid in plan.order(tuple(int(v) for v in a.vlens.split(",")), tuple(a.modes.split(","))):
        seen.append(link_one(a.kernels / pid, a.out, pid, a.platform, a.threads, a.from_step, a.to_step, a.dry_run, a.vitis))
        if seen[-1] == 1 and not a.continue_after_fail:
            print("[link] stopped: diagnose this width before the next one")
            break
    return 1 if 1 in seen else 2 if 2 in seen or not seen else 0


if __name__ == "__main__":
    sys.exit(main())
