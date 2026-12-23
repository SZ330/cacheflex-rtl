#!/usr/bin/env python3
"""Vivado 2025.1 build of cf_u50_shell_top with the real Ocelot BL / CacheFlex SoC (GUEST_KIND=1).

  run_u50_soc.py build --mode bl|cf --vlen W --soc DIR --period NS [--steps synth,place,route,report]
        run the listed steps in order; each is one resumable Vivado process that starts from the previous
        checkpoint in the work directory, so a long build can be split over several bounded jobs
  run_u50_soc.py status --mode bl|cf --vlen W         print the recorded steps and the last timing numbers

DIR is a staged SoC closure (soc_filelist.py stage).  The stated clock is --period: the ap_clk period written
into <work>/soc_timing.xdc (u50_kernel_timing.xdc with only that number changed), never a frequency quoted
from the shell-only build.  Work directory: $TMPDIR/cf_u50_soc/<mode><W>.  Every step appends its command,
times, exit code and input hashes to <work>/steps.json, from which the receipts are written.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from collections import OrderedDict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import run_u50_flow as flow  # noqa: E402
import soc_filelist  # noqa: E402

STEPS = ("synth", "place", "route", "report")
OUTPUT = {"synth": "synth.dcp", "place": "placed.dcp", "route": "routed.dcp", "report": "facts_routed.json"}
NEEDS = {"place": "synth.dcp", "route": "placed.dcp", "report": "routed.dcp"}


def work_dir(mode: str, vlen: int) -> Path:
    return flow.tmpdir() / "cf_u50_soc" / f"{mode}{vlen}"


# firtool emits immediate assertions outside its SYNTHESIS guard; Vivado evaluates assert(1'h0) as a synthesis
# error.  They describe no hardware: the Vivado copy drops them, the co-simulation keeps them enabled.
ASSERTION = re.compile(r"^(\s*)(?:assert|assume|cover)__\w+: (?:assert|assume|cover)\(.*\);", re.M)


def write_inputs(man: dict, wd: Path, period: float) -> None:
    src = wd / "src"
    src.mkdir(exist_ok=True)
    lines, dropped = [], 0
    for e in man["export_files"]:
        if e["kind"] != "source":
            continue
        text, n = ASSERTION.subn(r"\1;", Path(e["path"]).read_text(errors="surrogateescape"))
        path = e["path"]
        if n:
            path = str(src / Path(path).name)
            Path(path).write_text(text, errors="surrogateescape")
            e["vivado_assertions_dropped"] = n
            dropped += n
        lines.append(f"source {path}")
    man["vivado_assertions_dropped"] = dropped
    lines += [f"source {e['path']}" for e in man["adapter_files"]]
    lines += [f"include {d}" for d in man["include_dirs"]] + [f"define {d}" for d in man["defines"]]
    (wd / "soc_files.txt").write_text("\n".join(lines) + "\n")
    base = (flow.U50 / "xdc/u50_kernel_timing.xdc").read_text()
    xdc, n = re.subn(r"(create_clock -name ap_clk -period )[\d.]+", rf"\g<1>{period:.3f}", base)
    if n != 1:
        raise SystemExit("run_u50_soc: ap_clk create_clock line not found in u50_kernel_timing.xdc")
    (wd / "soc_timing.xdc").write_text(xdc)


def load_steps(wd: Path) -> list[dict]:
    p = wd / "steps.json"
    return json.loads(p.read_text()) if p.is_file() else []


def build(a) -> int:
    man = soc_filelist.load_staged(a.soc)
    if (man["mode"], man["vlen_bits"]) != (a.mode, a.vlen):
        raise SystemExit(f"run_u50_soc: {a.soc} holds {man['mode']} {man['vlen_bits']}")
    wd = work_dir(a.mode, a.vlen)
    wd.mkdir(parents=True, exist_ok=True)
    steps = [s for s in STEPS if s in a.steps.split(",")]
    if "synth" in steps:
        write_inputs(man, wd, a.period)
        (wd / "soc_manifest.json").write_text(json.dumps(man, indent=1) + "\n")
        (wd / "steps.json").write_text("[]\n")
    for s in steps:
        if s in NEEDS and not (wd / NEEDS[s]).is_file():
            print(f"[{s}] {wd / NEEDS[s]} is missing: run the previous step first")
            return 1
        out = wd / OUTPUT[s]
        if out.exists():
            out.unlink()
        if s == "synth":
            tcl, args = "synth_soc.tcl", OrderedDict([
                ("root", flow.ROOT), ("out", wd), ("vlen", a.vlen), ("cf", int(a.mode == "cf")),
                ("part", flow.PARTS["u50"][0]), ("files", wd / "soc_files.txt"), ("xdc", wd / "soc_timing.xdc")])
        else:
            tcl, args = "impl_soc.tcl", OrderedDict([("out", wd), ("step", s), ("root", flow.ROOT), ("span", int(a.span))])
        args["threads"] = flow.threads(a.threads)
        log = f"vivado_{s}.log"
        rc, argv, start, end = flow.run_vivado(tcl, args, wd, log, a.timeout)
        ok = rc == 0 and out.is_file()
        rec = load_steps(wd)
        rec.append(OrderedDict([
            ("step", s), ("ok", ok), ("exit_code", rc), ("argv", argv), ("start_utc", start), ("end_utc", end),
            ("period_ns", a.period), ("span_slrs", bool(a.span)), ("export_sha256", man["export_sha256"]),
            ("adapter", {Path(e["path"]).name: e["sha256"] for e in man["adapter_files"]}),
            ("tcl_sha256", flow.sha256_file(flow.U50 / "tcl" / tcl)),
            ("output", OrderedDict([("path", str(out)), ("sha256", flow.sha256_file(out) if ok else None)]))]))
        (wd / "steps.json").write_text(json.dumps(rec, indent=1) + "\n")
        print(f"[{s}] {'ok' if ok else 'FAILED'} exit {rc}  {start} -> {end}  log {wd / log}", flush=True)
        text = (wd / log).read_text(errors="replace") if (wd / log).is_file() else ""
        for ln in [x for x in text.splitlines() if x.startswith(("ERROR", "CRITICAL WARNING"))][:20]:
            print("  " + ln[:300])
        if not ok:
            return 1
        summary(wd, "synth" if s == "synth" else "placed" if s == "place" else "routed")
    return 0


def summary(wd: Path, s: str) -> None:
    p = wd / f"timing_summary_{s}.rpt"
    if p.is_file():
        t = flow.parse_timing_summary(p.read_text(errors="replace"))
        print(f"  {s}: WNS {t.get('wns_ns')} TNS {t.get('tns_ns')} ({t.get('tns_failing')} of {t.get('tns_total')}) "
              f"WHS {t.get('whs_ns')} WPWS {t.get('wpws_ns')}", flush=True)
    u = wd / f"utilization_{s}.rpt"
    if u.is_file():
        print(f"  {s}: used {json.dumps(flow.parse_used(u.read_text(errors='replace')))}", flush=True)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("cmd", choices=("build", "status"))
    ap.add_argument("--mode", choices=("bl", "cf"), required=True)
    ap.add_argument("--vlen", type=int, choices=soc_filelist.VLENS, required=True)
    ap.add_argument("--soc", type=Path)
    ap.add_argument("--period", type=float, default=20.0, help="stated ap_clk period in ns")
    ap.add_argument("--steps", default=",".join(STEPS))
    ap.add_argument("--span", action="store_true", help="let the SoC use both SLRs")
    ap.add_argument("--threads", type=int, default=8)
    ap.add_argument("--timeout", type=int, default=7000, help="seconds per Vivado step")
    a = ap.parse_args()
    if a.cmd == "status":
        wd = work_dir(a.mode, a.vlen)
        for s in load_steps(wd):
            print(f"{s['step']:7s} {'ok' if s['ok'] else 'FAILED'} exit {s['exit_code']} {s['start_utc']} -> {s['end_utc']}")
        for s in ("synth", "placed", "routed"):
            summary(wd, s)
        return 0
    if a.soc is None or set(a.steps.split(",")) - set(STEPS):
        ap.error("build needs --soc and steps out of " + ",".join(STEPS))
    return build(a)


if __name__ == "__main__":
    sys.exit(main())
