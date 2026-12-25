#!/usr/bin/env python3
"""Sign-off of one finished v++ --link (BUILD-07b): timing, CDC and clocks of the kernel inside the shell.

  link_signoff.py LINK_DIR [--threads 8] [--timeout 7000]      LINK_DIR = <out>/<profile id>.link of link_u50.py

run() opens the routed checkpoint that this link left behind (signoff_link.tcl) and writes LINK_DIR/signoff/.  judge() reads
those reports, link.json, link.cfg and the clocks of the .xclbin, and lists every reason why the link is not a PASS.  It fails
closed: a report, clock or digest that is missing is a reason, and nothing is taken from the out-of-context build.

  * v++ finished, and the .xclbin and all four inputs (.xo, link.cfg, .xpfm, hw.xsa) still have the recorded SHA-256
  * WNS, TNS, WHS, THS, WPWS and TPWS of the whole routed design, shell included, are >= 0; no unrouted net, no black box
  * report_cdc of the kernel instance has no Critical and no Warning and lists as many findings as Vivado counted; none of
    its endpoints is unclocked or unconstrained
  * no clock below the stated one: v++ lowers a clock that fails timing instead of failing.  The .xclbin does not say which of
    its clocks drives ap_clk, so every clock it lists must reach the stated frequency; ap_clk of the routed design must too
report_cdc of the whole design must exist: it is archived and its counts are reported, but crossings inside the platform's IP
are not judged.  Endpoints without a clock or a constraint are counted by check_timing of the kernel instance.
Exit code: 0 signed off, 1 not.
"""
from __future__ import annotations

import argparse
import json
import re
import shutil
import sys
from collections import OrderedDict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import run_u50_flow as flow  # noqa: E402

INPUTS = ("cacheflex_top.xo", "link.cfg", "xpfm", "hw.xsa")
RUNS = "tmp/link/vivado/vpl/prj/prj.runs/impl_*"       # below the --temp_dir of the link
SCALED = re.compile(r"^.*frequency is being automatically changed.*$", re.M | re.I)
SAFE = "All paths are Safely Timed."                    # what report_cdc prints when it has no finding, or, of a cell
NO_ROW = re.compile(r"^ID +Severity +Count +Description *\n-[- ]*$", re.M)     # without any crossing, this heading alone
SLACKS = ("wns_ns", "tns_ns", "whs_ns", "ths_ns", "wpws_ns", "tpws_ns")
KERNEL_CHECKS = ("no_clock", "unconstrained_internal_endpoints", "multiple_clock", "loops", "latch_loops")
NETLIST = "cacheflex_top_routed_funcsim.v"
REPORTS = [("timing_summary_routed.rpt", "timing_report", "report_timing_summary of the routed design, shell included"),
           ("timing_summary_kernel_routed.rpt", "timing_report", "report_timing_summary of the kernel instance"),
           ("check_timing_routed.rpt", "check_timing_report", "check_timing of the kernel instance"),
           ("cdc_routed.rpt", "cdc_report", "report_cdc -details of the kernel instance"),
           ("cdc_design_routed.rpt", "cdc_report", "report_cdc of the routed design, shell included (not judged)"),
           ("clocks_routed.rpt", "clock_report", "report_clocks"),
           ("route_status_routed.rpt", "route_status_report", "report_route_status"),
           ("drc_routed.rpt", "drc_report", "report_drc"),
           ("utilization_routed.rpt", "utilization_report", "report_utilization of the routed design, shell included"),
           ("utilization_slr_design_routed.rpt", "utilization_report", "report_utilization -slr, shell included"),
           ("utilization_kernel_routed.rpt", "utilization_report", "report_utilization of the kernel instance"),
           ("utilization_slr_routed.rpt", "utilization_report", "report_utilization -slr of the kernel instance"),
           ("facts_routed.json", "vivado_facts", "kernel instance, its clock, black boxes, unrouted nets (Tcl)")]


def xclbin_clocks(info: str) -> list[tuple[str, float]]:
    """(name, MHz) of every clock in the `xclbinutil --info` text that v++ writes beside the .xclbin.  `Achieved Freq` is what
    the hardware gets when the text also lists a default and a requested frequency."""
    out, name = [], None
    for ln in info.splitlines():
        if m := re.match(r"\s*Name:\s+(\S+)", ln):
            name = m[1]
        elif (m := re.match(r"\s*(?:Frequency|Achieved Freq):\s+([\d.]+)\s*MHz", ln)) and name:
            out.append((name, float(m[1])))
    return out


def stated_mhz(link_cfg: Path) -> float | None:
    """the clock that link.cfg asks for: [clock] freqHz=<Hz>:cacheflex_top.ap_clk"""
    m = re.findall(r"^\s*freqHz\s*=\s*(\d+):cacheflex_top\.ap_clk\s*$", link_cfg.read_text() if link_cfg.is_file() else "", re.M)
    return int(m[0]) / 1e6 if len(m) == 1 else None


def checkpoint(d: Path) -> tuple[Path | None, str]:
    """the final routed checkpoint of the link; v++ keeps one implementation run, whose last step may be phys_opt_design"""
    for tail in ("_postroute_physopt.dcp", "_routed.dcp"):
        found = sorted(d.glob(f"{RUNS}/*{tail}"))
        if found:
            return (found[0], "") if len(found) == 1 else (None, f"{len(found)} routed checkpoints under {d / 'tmp'}")
    return None, f"no routed checkpoint under {d / 'tmp'} (the link needs --save-temps)"


def cdc_unread(cdc: dict, text: str, counted) -> str:
    """why a report_cdc says nothing: it is empty or cut off, or it does not list the findings that Vivado counted; else \"\""""
    if not cdc["rules"] and SAFE not in text and not NO_ROW.search(text):
        return "is missing or unreadable"
    n = cdc["critical"] + cdc["warning"] + cdc["info"]
    return "" if n == counted else f"lists {n} findings, Vivado counted {counted}"


def run(d: Path, threads: int = 8, timeout_s: int = 7000) -> int:
    out = d / "signoff"
    if out.exists():
        shutil.rmtree(out)
    out.mkdir()
    dcp, why = checkpoint(d)
    rec = OrderedDict([("link_json_sha256", flow.sha256_file(d / "link.json")), ("checkpoint", dcp and str(dcp))])
    if dcp:
        rc, argv, start, end = flow.run_vivado("signoff_link.tcl", OrderedDict([
            ("dcp", dcp), ("out", out), ("threads", flow.threads(threads))]), out, "vivado_signoff.log", timeout_s)
        rec.update(checkpoint_sha256=flow.sha256_file(dcp), exit_code=rc, argv=argv, start_utc=start, end_utc=end,
                   tcl_sha256=flow.sha256_file(flow.U50 / "tcl/signoff_link.tcl"))
    else:
        rec.update(exit_code=None, error=why)
    (out / "signoff.json").write_text(json.dumps(rec, indent=1) + "\n")
    return 0 if rec["exit_code"] == 0 else 1


def judge(d: Path) -> OrderedDict:
    """the measurements of this link and every reason why it is not signed off; `reasons` empty means it is"""
    out, reasons = d / "signoff", []
    load = lambda p: json.loads(p.read_text()) if p.is_file() else {}  # noqa: E731
    text = lambda n: (out / n).read_text(errors="replace") if (out / n).is_file() else ""  # noqa: E731
    link, so, facts = load(d / "link.json"), load(out / "signoff.json"), load(out / "facts_routed.json")
    paths, digests = link.get("input_paths") or {}, OrderedDict()

    if not link.get("ok") or link.get("exit_code") != 0:
        reasons.append(f"v++ --link did not finish: exit code {link.get('exit_code')}")
    for n in INPUTS:
        want, p = (link.get("inputs") or {}).get(n), Path(paths.get(n) or "/nonexistent")
        digests[n] = OrderedDict([("path", paths.get(n)), ("sha256", want)])
        if not want:
            reasons.append(f"no SHA-256 of {n} was recorded")
        elif not p.is_file() or flow.sha256_file(p) != want:
            reasons.append(f"{n} is missing or is not the file that was linked: {p}")
    x = link.get("xclbin") or {}
    digests["xclbin"] = OrderedDict([("path", x.get("path")), ("sha256", x.get("sha256"))])
    if not x.get("sha256") or not Path(x["path"]).is_file() or flow.sha256_file(Path(x["path"])) != x["sha256"]:
        reasons.append("the .xclbin is missing or is not the one that was linked")

    stated = stated_mhz(Path(paths.get("link.cfg") or "/nonexistent"))
    if stated is None:
        reasons.append("link.cfg states no single clock for cacheflex_top.ap_clk")
    clocks = [(n, f) for n, f in link.get("xclbin_clocks_mhz") or []]
    if not clocks:
        reasons.append("the achieved clocks of the .xclbin are not known")
    for n, f in clocks:
        if stated is None or f < stated:
            reasons.append(f"clock {n} of the .xclbin runs at {f:g} MHz, below the stated {stated or 0:g} MHz")
    log = d / "vpp_link.log"
    for ln in SCALED.findall(log.read_text(errors="replace"))[:3] if log.is_file() else ():
        reasons.append("v++ lowered a clock: " + ln.strip()[:240])

    m = OrderedDict([("stated_clock_mhz", stated), ("xclbin_clocks_mhz", clocks),
                     ("lowest_xclbin_clock_mhz", min((f for _, f in clocks), default=None))])
    if so.get("link_json_sha256") != (flow.sha256_file(d / "link.json") if link else None) or so.get("exit_code") != 0 or not facts:
        reasons.append(so.get("error") or f"the sign-off reports of this link are missing: signoff_link.tcl exit code {so.get('exit_code')}")
        return OrderedDict([("dir", str(d)), ("reasons", reasons), ("link", link), ("signoff", so), ("facts", {}),
                            ("digests", digests), ("reports", []), ("measured", m)])
    ts, kt = (flow.parse_timing_summary(text(n)) for n in ("timing_summary_routed.rpt", "timing_summary_kernel_routed.rpt"))
    ct, drc = flow.parse_check_timing(text("check_timing_routed.rpt")), flow.parse_drc(text("drc_routed.rpt"))
    cdc, shell_cdc = flow.parse_cdc(text("cdc_routed.rpt")), flow.parse_cdc(text("cdc_design_routed.rpt"))
    for k in SLACKS:
        if not isinstance(ts.get(k), (int, float)) or ts[k] < 0:
            reasons.append(f"{k} = {ts.get(k)}")
    unread = cdc_unread(cdc, text("cdc_routed.rpt"), facts.get("cdc_findings"))
    clean = not unread and cdc["critical"] == 0 and cdc["warning"] == 0
    if not clean:
        found = cdc["critical"] or cdc["warning"]
        reasons.append("report_cdc of the kernel " + (f"is not clean: {cdc}" if found else unread))
    if why := cdc_unread(shell_cdc, text("cdc_design_routed.rpt"), facts.get("cdc_design_findings")):
        reasons.append("report_cdc of the whole design " + why)
    reasons += [f"check_timing {k} = {ct.get(k)}" for k in KERNEL_CHECKS if ct.get(k) != 0]
    if not text("drc_routed.rpt") or drc["errors"]:
        reasons.append(f"DRC {drc}")
    for k in ("black_boxes", "unrouted_nets"):
        if facts.get(k) != 0:
            reasons.append(f"{k} = {facts.get(k)}")
    periods = facts.get("kernel_clock_periods_ns") or []
    if len(periods) != 1:
        reasons.append(f"the cells of cacheflex_top run on {len(periods)} clocks, not on ap_clk alone: {facts.get('kernel_clocks')}")
    elif stated is None or 1000 / periods[0] < stated * (1 - 1e-6):
        reasons.append(f"ap_clk of the routed design runs at {1000 / periods[0]:g} MHz, below the stated {stated or 0:g} MHz")
    if not str(facts.get("part", "")).startswith("xcu50-"):
        reasons.append(f"part {facts.get('part')} is not an Alveo U50")
    if not (out / NETLIST).is_file():
        reasons.append("no netlist of the routed kernel")
    m.update([(k, ts.get(k)) for k in SLACKS])
    m.update(failing_endpoints=ts.get("tns_failing"), total_endpoints=ts.get("tns_total"),
             kernel_wns_ns=kt.get("wns_ns"), kernel_clock=(facts.get("kernel_clocks") or [None])[0],
             kernel_clock_period_ns=periods[0] if len(periods) == 1 else None, cdc_clean=clean, cdc=cdc,
             cdc_shell_included=OrderedDict((k, shell_cdc[k]) for k in ("critical", "warning", "info")), check_timing=ct, drc=drc,
             black_boxes=facts.get("black_boxes"), unrouted_nets=facts.get("unrouted_nets"),
             per_slr=flow.parse_slr(text("utilization_slr_routed.rpt")), total=flow.parse_used(text("utilization_kernel_routed.rpt")))
    return OrderedDict([("dir", str(d)), ("reasons", reasons), ("link", link), ("signoff", so), ("facts", facts), ("digests", digests),
                        ("reports", [(out / n, k, t) for n, k, t in REPORTS if (out / n).is_file()]), ("measured", m)])


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("link_dir", type=Path)
    ap.add_argument("--threads", type=int, default=8)
    ap.add_argument("--timeout", type=int, default=7000, help="seconds for Vivado")
    a = ap.parse_args(argv)
    d = a.link_dir.resolve()
    if not (d / "link.json").is_file():
        ap.error(f"{d} has no link.json of link_u50.py")
    run(d, a.threads, a.timeout)
    why = judge(d)["reasons"]
    print(f"[signoff] {d.name}: " + ("timing, CDC and clocks met" if not why else "NOT signed off\n  " + "\n  ".join(why)))
    return 1 if why else 0


if __name__ == "__main__":
    sys.exit(main())
