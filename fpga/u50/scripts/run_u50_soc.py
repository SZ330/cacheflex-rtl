#!/usr/bin/env python3
"""Vivado 2025.1 build of cf_u50_shell_top with the real Ocelot BL / CacheFlex SoC (GUEST_KIND=1).

  run_u50_soc.py build --mode bl|cf --vlen W --soc DIR --period NS [--steps synth,floorplan,place,route,report]
        run the listed steps in order; each is one resumable Vivado process that starts from the previous
        checkpoint in the work directory, so a long build can be split over several bounded jobs
  run_u50_soc.py status --mode bl|cf --vlen W         print the recorded steps and the last timing numbers
  run_u50_soc.py receipts --mode bl|cf --vlen W [--run-id ID] [--out-root DIR]
        write the BUILD-06, U50-P02 and BUILD-07 receipts of the recorded steps
  run_u50_soc.py package --mode bl|cf --vlen W --soc DIR
        package the same sources as the Vitis RTL kernel cacheflex_top: <work>/xo/cacheflex_top.xo + link.cfg
  run_u50_soc.py link --mode bl|cf --vlen W --platform XPFM
        v++ --link of that kernel into an .xclbin; exit 2 (BLOCKED) when the U50 platform is not installed

DIR is a staged SoC closure (soc_filelist.py stage).  The stated clock is --period: the ap_clk period written
into <work>/soc_timing.xdc (u50_kernel_timing.xdc with only that number changed), never a frequency quoted
from the shell-only build.  Work directory: $TMPDIR/cf_u50_soc/<mode><W>.  Every step appends its command,
times, exit code and input hashes to <work>/steps.json, from which the receipts are written.

What the receipts claim: the kernel is synthesized, placed and routed OUT OF CONTEXT on the bare XCU50 part
because no U50 platform is installed here.  BUILD-06 (fpga_synthesis) and U50-P02 (fpga_placed_routed, WNS/TNS at
the stated clock of this profile) can PASS on that basis and say so in config.fpga.shell; BUILD-07 also asks for
the bitstream, needs the platform, and stays BLOCKED - or FAIL when the routed design misses the stated clock.
No receipt claims a board readiness tag.
"""
from __future__ import annotations

import argparse
import datetime
import gzip
import json
import re
import shutil
import sys
import uuid
from collections import OrderedDict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import run_u50_flow as flow  # noqa: E402
import soc_filelist  # noqa: E402

STEPS = ("synth", "floorplan", "place", "route", "report")
OUTPUT = {"synth": "synth.dcp", "floorplan": "facts_floorplan.json", "place": "placed.dcp", "route": "routed.dcp", "report": "facts_routed.json"}
NEEDS = {"floorplan": "synth.dcp", "place": "synth.dcp", "route": "placed.dcp", "report": "routed.dcp"}


# (ap_clk period in ns, span both SLRs) each profile is built with by make u50-synth-<w> / u50-route-<w>.
# From VLEN 512 the SoC needs more LUTs than one SLR has.
STATED = {(m, w): (20.0, w >= 512) for m in ("bl", "cf") for w in soc_filelist.VLENS}
SYNTH_DIRECTIVE = {2048: "RuntimeOptimized"}   # twice the device: only its size matters (109 minutes with this directive)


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


def shell_sources() -> dict:
    return {str((flow.U50 / "rtl" / f).relative_to(flow.ROOT)): flow.sha256_file(flow.U50 / "rtl" / f)
            for f in (flow.U50 / "rtl/cf_u50_files.f").read_text().split()}


def load_steps(wd: Path) -> list[dict]:
    p = wd / "steps.json"
    return json.loads(p.read_text()) if p.is_file() else []


STALE = {"synth": ("*_synth.*", "*_floorplan.*", "*placed*", "*_routed*", "routed.dcp"),
         "floorplan": ("*_floorplan.*", "utilization_pblock_*_synth.rpt*", "*_synth_funcsim.v"),
         "place": ("*placed*", "*_routed*", "routed.dcp"), "route": ("*_routed*", "routed.dcp"), "report": ("*_routed*",)}


def drop_stale(wd: Path, step: str) -> None:
    """remove the outputs and records that re-running a step invalidates, so no receipt can read old numbers"""
    for pat in STALE[step]:
        for f in wd.glob(pat):
            if f.is_file():
                f.unlink()
    later = {"floorplan"} if step == "floorplan" else set(STEPS[STEPS.index(step):])
    rec = [x for x in load_steps(wd) if x["step"] not in later]
    (wd / "steps.json").write_text(json.dumps(rec, indent=1) + "\n")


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
    for s in steps:
        if s in NEEDS and not (wd / NEEDS[s]).is_file():
            print(f"[{s}] {wd / NEEDS[s]} is missing: run the previous step first")
            return 1
        out = wd / OUTPUT[s]
        drop_stale(wd, s)
        if s == "synth":
            tcl, args = "synth_soc.tcl", OrderedDict([
                ("root", flow.ROOT), ("out", wd), ("vlen", a.vlen), ("cf", int(a.mode == "cf")),
                ("part", flow.PARTS["u50"][0]), ("files", wd / "soc_files.txt"), ("xdc", wd / "soc_timing.xdc")])
            if a.synth_directive:
                args["directive"] = a.synth_directive
        else:
            tcl, args = "impl_soc.tcl", OrderedDict([("out", wd), ("step", s), ("root", flow.ROOT), ("span", int(a.span))])
        args["threads"] = flow.threads(a.threads)
        log = f"vivado_{s}.log"
        rtl, tcl_sha = shell_sources(), flow.sha256_file(flow.U50 / "tcl" / tcl)   # as Vivado reads them, before it runs
        rc, argv, start, end = flow.run_vivado(tcl, args, wd, log, a.timeout)
        ok = rc == 0 and out.is_file()
        rec = load_steps(wd)
        rec.append(OrderedDict([
            ("step", s), ("ok", ok), ("exit_code", rc), ("argv", argv), ("start_utc", start), ("end_utc", end),
            ("timeout_s", a.timeout), ("period_ns", a.period), ("span_slrs", bool(a.span)), ("export_sha256", man["export_sha256"]),
            ("adapter", {Path(e["path"]).name: e["sha256"] for e in man["adapter_files"]}),
            ("shell_rtl", rtl), ("tcl_sha256", tcl_sha),
            ("output", OrderedDict([("path", str(out)), ("sha256", flow.sha256_file(out) if ok else None)]))]))
        (wd / "steps.json").write_text(json.dumps(rec, indent=1) + "\n")
        print(f"[{s}] {'ok' if ok else 'FAILED'} exit {rc}  {start} -> {end}  log {wd / log}", flush=True)
        text = (wd / log).read_text(errors="replace") if (wd / log).is_file() else ""
        for ln in [x for x in text.splitlines() if x.startswith(("ERROR", "CRITICAL WARNING"))][:20]:
            print("  " + ln[:300])
        if not ok:
            return 1
        summary(wd, "synth" if s in ("synth", "floorplan") else "placed" if s == "place" else "routed")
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


# ---------------------------------------------------------------------------------------------- receipts
SHELL = "flow_a_rtl_kernel_out_of_context(ap_ctrl_none, HOST_REG_BASE=0x0000, platform=not_installed, GUEST_KIND=1)"
NO_BITSTREAM = ("the kernel is implemented out of context on the bare part; linking it into an .xclbin needs the "
                "installed U50 platform (xpfm / xsa of xilinx_u50_gen3x16_xdma_5_202210_1), absent on this host")
OVERFLOW = re.compile(r"^(ERROR: \[(?:Place|DRC|Opt|Route|Common|Synth)[^\]]*\].*)$", re.M)
# step: (when, report) of the utilization a step writes before its long part, readable when the step fails later
EARLY_SIZE = {"synth": ("after synth_design", "utilization_synth.rpt"), "place": ("after opt_design", "utilization_placed.rpt")}
OVERLAPS = re.compile(r"Number of Nodes with overlaps = (\d+)")   # the router's shorts after each negotiation pass
GZ_LIMIT = 64 << 10   # larger reports are committed gzip-compressed


def add_report(r: dict, out_dir: Path, src: Path, kind: str, description: str) -> None:
    if src.stat().st_size > GZ_LIMIT:
        gz = src.with_name(src.name + ".gz")
        with open(gz, "wb") as f, gzip.GzipFile(filename="", mode="wb", fileobj=f, mtime=0) as z:
            z.write(src.read_bytes())
        src, description = gz, description + " (gzip)"
    flow.add_artifact(r, out_dir, src, kind, description)


def vivado_errors(wd: Path, step: str) -> list[str]:
    log = wd / f"vivado_{step}.log"
    return OVERFLOW.findall(log.read_text(errors="replace"))[:6] if log.is_file() else []


def soc_receipt(args, reg: dict, man: dict, wd: Path, stage: str, test_id: str) -> tuple[dict, Path, list[str]]:
    """stage synth: BUILD-06; stage route: U50-P02 or BUILD-07 (the same measurements, plus the missing bitstream)."""
    s = "synth" if stage == "synth" else "routed"
    want = ("synth", "floorplan") if stage == "synth" else ("place", "route", "report")
    last = {x["step"]: x for x in load_steps(wd)}
    steps = [last[x] for x in want if x in last]
    unsynthesized = stage == "route" and not steps and not last.get("synth", {"ok": True})["ok"]
    if unsynthesized:
        steps = [last["synth"]]
    if not steps:
        raise SystemExit(f"run_u50_soc: no {'/'.join(want)} step recorded in {wd}")
    period = steps[0]["period_ns"]
    prof = next(p for p in flow.profile_by_id(reg).values()
                if (p["mode"].lower(), p["vlen_bits"]) == (man["mode"], man["vlen_bits"]))
    cf, vlen = man["mode"] == "cf", man["vlen_bits"]
    reported = last.get("synth" if stage == "synth" else "report", {}).get("ok", False)
    rd = wd if reported else wd / "no_reports"   # never read reports a failed or missing step left behind
    facts_p = rd / f"facts_{s}.json"
    facts = json.loads(facts_p.read_text()) if facts_p.is_file() else {}
    clocks = {n: (period if n == "ap_clk" else p) for n, p in flow.xdc_clocks().items()}
    net = wd / f"cf_u50_shell_top_{s}_funcsim.v"
    rc = next((x["exit_code"] or 1 for x in steps if not x["ok"]), 0)
    j = flow.judge(rd, stage, rc, facts, clocks, net.is_file())
    reasons = j["reasons"] if reported else []   # without reports only the failed step is a reason, not every unread check
    for x in want:
        if x not in last:
            reasons.append(f"step {x} was not run")
        elif not last[x]["ok"]:
            late = f"{x} was stopped at its time limit" if last[x]["exit_code"] == 124 else f"{x} failed without an ERROR line"
            reasons += [f"{x}: {e}" for e in vivado_errors(wd, x)] or [late]
            log = wd / f"vivado_{x}.log"
            n = [int(v) for v in OVERLAPS.findall(log.read_text(errors="replace"))] if log.is_file() else []
            if n and n[-1]:
                passes = " -> ".join(str(v) for v in n if v)
                reasons.append(f"{x}: routing did not converge, nodes with overlaps after each pass: {passes}")
            when, util = EARLY_SIZE.get(x, ("", ""))
            if util and (wd / util).is_file():
                reasons += [f"{when}: {e}" for e in flow.over_capacity((wd / util).read_text(errors="replace"))]
    opt_util = wd / EARLY_SIZE["place"][1]
    after_opt = opt_util.read_text(errors="replace") if "place" in last and opt_util.is_file() else ""
    if stage == "synth" and after_opt:   # still a failure of the synthesized netlist, but say what opt_design makes of it
        luts = flow.parse_used(after_opt)["LUT"]
        reasons = [f"{x} ({luts} after opt_design)" if x.startswith("does not fit the device") else x for x in reasons]
    if any(x["period_ns"] != period or x["export_sha256"] != man["export_sha256"] for x in steps):
        reasons.append("steps were run with different clocks or SoC exports")
    sources = shell_sources()
    adapter = {Path(e["path"]).name: e["sha256"] for e in man["adapter_files"]}
    if any(x.get("shell_rtl", sources) != sources or x["adapter"] != adapter for x in last.values()):
        reasons.append("the RTL changed between the steps or since the build")
    text = lambda name: (rd / name).read_text(errors="replace") if (rd / name).is_file() else ""  # noqa: E731
    if stage == "synth":
        per_slr = {f"SLR{i}": flow.parse_used(text(f"utilization_pblock_slr{i}_synth.rpt")) for i in (0, 1)}
        source = "pblock assignment (impl_soc.tcl) of the synthesized netlist: guest SoC in SLR1, shell in SLR0"
        if steps[-1]["span_slrs"]:
            source = ("only the shell is assigned to an SLR before placement: the guest SoC is counted in unassigned, and no "
                      "routed design exists that would split it")
            slr = wd / "utilization_slr_routed.rpt"
            if last.get("report", {}).get("ok") and last["place"]["span_slrs"] and slr.is_file():
                per_slr = flow.parse_slr(slr.read_text(errors="replace"))
                source = "report_utilization -slr of this netlist after placement and routing (the SoC spans both SLRs)"
    else:
        per_slr = flow.parse_slr(text("utilization_slr_routed.rpt"))
        source = "report_utilization -slr of the routed design"
    total = flow.parse_used(text(f"utilization_{s}.rpt"))
    if not reported:   # not measured is not zero
        reasons.append(f"no {s} reports exist, so the checks of this stage were not evaluated")
        per_slr, source, total = None, "not measured", None
        j.update(cdc_clean=None, cdc=None, ct=None, drc=None)

    status, blockers = ("FAIL" if reasons else "PASS"), []
    if unsynthesized:
        status = "BLOCKED"
        blockers = [flow.blocker(
            f"{prof['id']} was not placed or routed and has no .xclbin: its synthesis failed",
            "a synthesized netlist of this profile", "the BUILD-06 receipt of this profile in the same run holds the failure",
            "fix the synthesis failure, then run the place, route and report steps")]
    if test_id == "BUILD-07" and not reasons:
        status = "BLOCKED"
        blockers = [flow.blocker(
            f"no bitstream / .xclbin for {prof['id']}: " + NO_BITSTREAM,
            "U50 Vitis platform xilinx_u50_gen3x16_xdma_5_202210_1 for v++ --link",
            f"placed and routed out of context at the stated {1000 / period:.3f} MHz with WNS {j['ts'].get('wns_ns')} "
            f"TNS {j['ts'].get('tns_ns')}: the U50-P02 receipt of this profile in the same run",
            "install the platform on the build host, package the kernel, link with v++ at the stated clock and "
            "re-run timing sign-off inside the shell")]
    r = flow.base_receipt(
        reg, run_id=args.run_id, test_id=test_id, cell_id=f"{prof['id']}/{'CF-ON' if cf else 'BL'}",
        environment=flow.ENVIRONMENTS[stage], runtime_mode="none", status=status,
        classification=prof["default_classification"], backend_id="riscv_rvv_cacheflex" if cf else "riscv_rvv_baseline",
        build_profile=prof["id"], variant="CF-ON" if cf else "BL", vlen=vlen, argv=steps[-1]["argv"], cwd=str(wd),
        exit_code=rc, start=steps[0]["start_utc"], end=steps[-1]["end_utc"],
        timeout_s=steps[-1].get("timeout_s"))
    r["blockers"] = blockers
    if status == "BLOCKED":
        r["correctness"]["verdict"] = "NOT_RUN"
    r["vector"].update(isa_flags=reg["guest_abi"]["march"], bus_width_bits=64)
    r["config"]["clock_hz"] = round(1e9 / period)
    r["config"]["spm_ways"] = reg["spm"]["geometry"]["max_spm_ways"] if cf else 0
    r["config"]["spm_ways_note"] = ("largest SPM allocation of the netlist; the number of ways is set at run time"
                                    if cf else "no SPM hardware in the BL netlist")
    timing_xdc, cdc_xdc = wd / "soc_timing.xdc", flow.U50 / "xdc/u50_cdc.xdc"
    xdcs = [timing_xdc, cdc_xdc]
    h = flow.hashlib.sha256()
    for p in xdcs:
        h.update(p.name.encode() + b"\0" + p.read_bytes())
    r["config"]["fpga"] = OrderedDict([
        ("part", flow.PARTS["u50"][0].upper()), ("sku", flow.PARTS["u50"][1]), ("shell", SHELL),
        ("top", "cf_u50_shell_top"),
        ("generics", OrderedDict([("VLEN_BITS", vlen), ("CF_ENABLE", int(cf)), ("GUEST_KIND", 1),
                                  ("C_M_AXI_HBM_DATA_WIDTH", 64), ("C_M_AXI_HBM_ID_WIDTH", 4),
                                  ("DRAM_SIZE", "0x10000000"), ("HOST_REG_BASE", 0)])),
        ("guest_core", f"Chipyard ChipTop of {man['config']} (SmallBOOM + Ocelot VPU + inclusive L2"
                       f"{' + CacheFlex SPM' if cf else ''}) with SerialRAM, single clock"),
        ("soc_export", OrderedDict([
            ("config", man["config"]), ("export_sha256", man["export_sha256"]),
            ("export_dir", man["export_dir"]), ("files", len(man["export_files"])),
            ("source_edits", [OrderedDict([("file", Path(e["path"]).name), ("fixups", e["fixups"]),
                                           ("staged_sha256", e["staged_sha256"])])
                              for e in man["export_files"] if e.get("fixups")]),
            ("assertions_dropped_for_vivado", man.get("vivado_assertions_dropped", 0))])),
        ("xdc_sha256", h.hexdigest()),
        ("xdc_files", [OrderedDict([("path", p.name if p is timing_xdc else str(p.relative_to(flow.ROOT))),
                                    ("sha256", flow.sha256_file(p))]) for p in xdcs]),
        ("netlist_sha256", flow.netlist_sha256(net) if net.is_file() else None),
        ("netlist_sha256_rule", flow.NETLIST_RULE),
        ("rtl_files", [OrderedDict([("path", p), ("sha256", v)]) for p, v in sources.items()]
         + [OrderedDict([("path", str(Path(e["path"]).relative_to(flow.ROOT))), ("sha256", e["sha256"])])
            for e in man["adapter_files"]]),
        ("vivado", facts.get("vivado_version")),
        ("steps", [OrderedDict((k, x[k]) for k in ("step", "ok", "exit_code", "start_utc", "end_utc", "period_ns",
                                                   "span_slrs", "tcl_sha256", "output")) for x in steps]),
    ])
    xo = wd / "xo/xo.json"
    if test_id == "BUILD-07" and xo.is_file():
        k = json.loads(xo.read_text())
        if k["export_sha256"] == man["export_sha256"] and all(
                flow.sha256_file(flow.U50 / "rtl" / ("soc" if n in adapter else "") / n) == v for n, v in k["sources"].items()):
            r["config"]["fpga"]["kernel_package"] = OrderedDict(
                [("kernel", "cacheflex_top"), ("ctrl_protocol", "user_managed")]
                + [(x, k[x]) for x in ("xo", "sha256", "bytes", "link_cfg_sha256")])
    ts = j["ts"]
    timing = OrderedDict((k, ts.get(k)) for k in ("wns_ns", "tns_ns", "whs_ns", "ths_ns", "wpws_ns", "tpws_ns"))
    timing.update(failing_endpoints=ts.get("tns_failing"), total_endpoints=ts.get("tns_total"))
    fp = OrderedDict([
        ("stage", stage),
        ("fpga_category", None if reasons else "FPGA_SYNTHESIS_PASS" if stage == "synth" else "FPGA_TIMING_PASS"),
        ("scope", "out of context on the bare part; not an in-shell timing sign-off"),
        ("per_slr", per_slr), ("per_slr_source", source), ("total", total),
        ("cdc_clean", j["cdc_clean"]), ("cdc", j["cdc"]), ("check_timing", j["ct"]), ("drc", j["drc"]),
        ("black_boxes", facts.get("black_boxes")), ("clocks", facts.get("clocks")),
        ("leaf_cells", facts.get("leaf_cells")), ("clock_period_ns", period), ("stated_clock_mhz", round(1000 / period, 3)),
    ])
    if after_opt:
        fp["total_after_opt_design"] = flow.parse_used(after_opt)
    if stage == "synth":
        assigned = total and {k: sum(per_slr[x][k] for x in flow.SLRS) for k in flow.RESOURCES}
        fp["unassigned"] = total and {k: round(total[k] - assigned[k], 1) for k in flow.RESOURCES}
        fp["timing_estimate"] = timing
        fp["timing_signoff"] = {"applicable": False, "basis": "post-synthesis estimate; see the routed U50-P02 receipt"}
    else:
        fp.update(timing)
        wns = ts.get("wns_ns")
        ok = isinstance(wns, (int, float))
        fp["timing_signoff"] = OrderedDict([
            ("applicable", True), ("basis", "post-route report_timing_summary, out of context"), ("clock", "ap_clk"),
            ("period_ns", period), ("target_mhz", round(1000 / period, 3)),
            ("met", ok and not any(x.split(" ")[0] in timing for x in reasons))])
        fp["achieved_fmax_mhz"] = round(1000 / (period - wns), 2) if ok else None
        fp["unrouted_nets"] = facts.get("unrouted_nets")
    fp["bitstream"] = "BLOCKED: " + NO_BITSTREAM
    fp["status_reasons"] = reasons
    r["measurements"]["fpga"] = fp
    r["measurements"]["clock_hz"] = r["config"]["clock_hz"]
    out_dir = flow.run_dir(args, prof["id"], test_id)
    if out_dir.exists():
        shutil.rmtree(out_dir)
    if test_id != "BUILD-07":   # BUILD-07 has the measurements of U50-P02 in the same run, which holds the reports
        for pat, kind, desc in flow.REPORT_KINDS + [("logic_levels_{s}.rpt", "timing_report", "logic level distribution"),
                                                    ("power_{s}.rpt", "power_report", "report_power estimate (vectorless)")]:
            p = rd / pat.format(s=s)
            if p.is_file():
                add_report(r, out_dir, p, kind, desc)
        when, util = EARLY_SIZE["synth" if stage == "synth" else "place"]
        if not reported and (wd / util).is_file():
            add_report(r, out_dir, wd / util, "utilization_report", f"utilization {when}")
        for x in steps:
            log = wd / f"vivado_{x['step']}.log"
            if log.is_file():
                add_report(r, out_dir, log, "tool_log", f"Vivado log of the {x['step']} step")
        add_report(r, out_dir, timing_xdc, "constraints", "u50_kernel_timing.xdc with the stated ap_clk period")
    return r, out_dir, flow.write_receipt(reg, r, out_dir)


def synth_failed(wd: Path) -> bool:
    return any(x["step"] == "synth" and not x["ok"] for x in load_steps(wd))


def synth_current(wd: Path, man: dict, period: float) -> bool:
    x = {s["step"]: s for s in load_steps(wd)}.get("synth")
    return bool(x and x["ok"] and (wd / "synth.dcp").is_file() and x["export_sha256"] == man["export_sha256"]
                and x["period_ns"] == period and x.get("shell_rtl") == shell_sources()
                and x["adapter"] == {Path(e["path"]).name: e["sha256"] for e in man["adapter_files"]})


def gate(args, reg: dict, step: str, mode: str, vlen: int, soc: Path) -> str:
    """run_u50_flow.py --build-gate: build this profile at its stated clock and return the gate receipt's status."""
    period, span = STATED[(mode, vlen)]
    man, wd = soc_filelist.load_staged(soc), work_dir(mode, vlen)
    steps = ["synth", "floorplan"] if step == "synth" else list(STEPS)
    if step == "route" and synth_current(wd, man, period):
        steps.remove("synth")
    build(argparse.Namespace(mode=mode, vlen=vlen, soc=soc, period=period, steps=",".join(steps), span=span,
                             synth_directive=SYNTH_DIRECTIVE.get(vlen), threads=args.threads, timeout=args.timeout))
    man = json.loads((wd / "soc_manifest.json").read_text())
    status = "FAIL"
    for test_id in ("BUILD-06",) if step == "synth" else ("BUILD-07",) if synth_failed(wd) else ("U50-P02", "BUILD-07"):
        if step == "route" and not synth_failed(wd) and not any(s["step"] == "place" for s in load_steps(wd)):
            return "FAIL"   # the floorplan did not finish: nothing was placed
        r, out_dir, errs = soc_receipt(args, reg, man, wd, step, test_id)
        flow.report(r, out_dir, errs)
        status = r["status"] if not errs else "FAIL"
    return "FAIL" if step == "route" and synth_failed(wd) else status


def receipts(a) -> int:
    wd = work_dir(a.mode, a.vlen)
    man = json.loads((wd / "soc_manifest.json").read_text())
    stamp = datetime.datetime.now(datetime.timezone.utc)
    a.run_id = a.run_id or f"{stamp.strftime('%Y%m%dT%H%M%SZ')}-u50soc-{uuid.uuid4().hex[:6]}"
    a.date = f"{a.run_id[:4]}-{a.run_id[4:6]}-{a.run_id[6:8]}" if re.match(r"\d{8}T", a.run_id) else stamp.strftime("%Y-%m-%d")
    reg = flow.load_registry()
    done = {x["step"] for x in load_steps(wd)}
    rc = 0
    todo = [("synth", "BUILD-06")] + ([("route", "U50-P02"), ("route", "BUILD-07")] if "place" in done else
                                     [("route", "BUILD-07")] if synth_failed(wd) else [])
    for stage, test_id in todo:
        rc |= flow.report(*soc_receipt(a, reg, man, wd, stage, test_id))
    return rc


def registers() -> str:
    """name:offset:bits:description of every host register; _LO / _HI pairs become one 64-bit register"""
    regs = {x["name"]: int(str(x["offset"]), 0) for x in flow.load_registry()["host_registers"]["registers"]}
    out = []
    for n, off in regs.items():
        if n.endswith("_HI") or n == "RESERVED":
            continue
        wide = n.endswith("_LO")
        name = n[:-3] if wide else n
        out.append(f"{name}:0x{off:03x}:{64 if wide else 32}:HREG-MAP-1 {name}")
    return ";".join(out)


def missing_includes(headers: dict, sources: dict) -> dict:
    """{source: headers to include}: some exported files use macros that only an earlier file of the build order
    defines.  An IP does not keep that order, so the packaged copy includes the defining header itself."""
    inc = re.compile(r'^\s*`include\s+"([^"]+)"', re.M)
    defs = {h: set(re.findall(r"^\s*`define\s+(\w+)", x, re.M)) for h, x in headers.items()}

    def reach(text: str, seen: set) -> set:
        for h in inc.findall(text):
            if h in headers and h not in seen:
                seen.add(h)
                reach(headers[h], seen)
        return seen
    provides = {h: set().union(*(defs[x] for x in reach(headers[h], {h}))) for h in headers}
    out = {}
    for name, text in sources.items():
        have = set(re.findall(r"^\s*`define\s+(\w+)", text, re.M)).union(*(defs[h] for h in reach(text, set())))
        need = set(re.findall(r"`(\w+)", re.sub(r"//.*", "", text))) - have
        add = []
        for m in sorted(need & set().union(*defs.values())):
            if any(m in provides[h] for h in add):
                continue
            home = [h for h in headers if m in defs[h]]
            if len(home) != 1:
                raise SystemExit(f"run_u50_soc: macro {m} used by {name} is defined in {home}")
            add.append(home[0])
        if add:
            out[name] = add
    return out


def package(a) -> int:
    """one flat source directory with the defines and parameter values written into the sources, then an .xo"""
    man, wd = soc_filelist.load_staged(a.soc), work_dir(a.mode, a.vlen) / "xo"
    if (man["mode"], man["vlen_bits"]) != (a.mode, a.vlen):
        raise SystemExit(f"run_u50_soc: {a.soc} holds {man['mode']} {man['vlen_bits']}")
    if wd.exists():
        shutil.rmtree(wd)
    src = wd / "src"
    src.mkdir(parents=True)
    ours = [flow.ROOT / p for p in shell_sources()] + [Path(e["path"]) for e in man["adapter_files"]]
    ours.append(flow.U50 / "rtl/cacheflex_top.sv")
    defines = "".join(f"`define {d}\n" for d in man["defines"])
    for p in ours:
        text = p.read_text()
        if p.name == "cacheflex_top.sv":
            for name, val in (("VLEN_BITS", str(a.vlen)), ("CF_ENABLE", f"1'b{int(a.mode == 'cf')}")):
                text, n = re.subn(rf"(parameter .*\b{name}\s*= )[^,]+,", rf"\g<1>{val},", text)
                if n != 1:
                    raise SystemExit(f"run_u50_soc: parameter {name} not found in cacheflex_top.sv")
        elif "`ifdef CF_U50_SOC" in text or "`ifndef CF_U50_SOC" in text:
            text = defines + text
        (src / p.name).write_text(text)
    text = {k: {Path(e["path"]).name: Path(e["path"]).read_text(errors="surrogateescape")
                for e in man["export_files"] if (e["kind"] == "source") == k} for k in (True, False)}
    includes = missing_includes(text[False], text[True])
    for name, x in {**text[False], **text[True]}.items():
        if (src / name).exists():
            raise SystemExit(f"run_u50_soc: two kernel sources are called {name}")
        x = "".join(f'`include "{h}"\n' for h in includes.get(name, [])) + ASSERTION.sub(r"\1;", x)
        (src / name).write_text(x, errors="surrogateescape")
    order = [e["path"] for e in man["export_files"] if e["kind"] == "source"]   # headers, then the order of synth_soc.tcl
    order = ([e["path"] for e in man["export_files"] if e["kind"] != "source"] + ours[:len(shell_sources())] + order
             + ours[len(shell_sources()):])
    (wd / "files.txt").write_text("\n".join(Path(p).name for p in order) + "\n")
    period = a.period or STATED[(a.mode, a.vlen)][0]
    (wd / "link.cfg").write_text(
        f"# v++ --link configuration of {a.mode.upper()} VLEN {a.vlen} (MEM-MAP-1: guest DRAM is HBM PC0..PC7)\n"
        "[connectivity]\nnk=cacheflex_top:1:cacheflex_top\nsp=cacheflex_top.m_axi_hbm:HBM[0:7]\n"
        f"[clock]\nfreqHz={round(1e9 / period)}:cacheflex_top.ap_clk\n")
    xo = wd / "cacheflex_top.xo"
    rc, _, start, end = flow.run_vivado("package_kernel.tcl", OrderedDict([
        ("src", src), ("out", wd), ("part", flow.PARTS["u50"][0]), ("xo", xo), ("regs", registers()),
        ("threads", flow.threads(a.threads))]), wd, "vivado_package.log", a.timeout)
    ok = rc == 0 and xo.is_file()
    if ok:
        (wd / "xo.json").write_text(json.dumps(OrderedDict([
            ("xo", str(xo)), ("sha256", flow.sha256_file(xo)), ("bytes", xo.stat().st_size), ("start_utc", start),
            ("end_utc", end), ("export_sha256", man["export_sha256"]), ("link_cfg_sha256", flow.sha256_file(wd / "link.cfg")),
            ("includes_added", includes), ("sources", {p.name: flow.sha256_file(p) for p in ours})]), indent=1) + "\n")
    print(f"[package] {'ok' if ok else 'FAILED'} exit {rc} {start} -> {end}  {xo if ok else wd / 'vivado_package.log'}")
    return 0 if ok else 1


def link(a) -> int:
    wd = work_dir(a.mode, a.vlen) / "xo"
    xo, out = wd / "cacheflex_top.xo", wd / "cacheflex_top.xclbin"
    if not xo.is_file():
        print(f"[link] {xo} is missing: run package first")
        return 1
    if a.platform is None or not a.platform.is_file():
        print(f"[link] BLOCKED: platform {a.platform or '(none given)'} is not installed; {NO_BITSTREAM}")
        return 2
    vpp = Path(flow.vivado_bin()).parents[2] / "Vitis/bin/v++"
    argv = [str(vpp), "--link", "--target", "hw", "--platform", str(a.platform), "--config", str(wd / "link.cfg"),
            "--jobs", str(flow.threads(a.threads)), "--temp_dir", str(wd / "link"), "--log_dir", str(wd / "link_logs"),
            "--report_dir", str(wd / "link_reports"), "--save-temps", "-o", str(out), str(xo)]
    start = flow.now_utc()
    with open(wd / "vpp_link.log", "w") as fh:
        rc = flow.subprocess.run(argv, cwd=wd, env=flow.vivado_env(), stdout=fh, stderr=flow.subprocess.STDOUT).returncode
    ok = rc == 0 and out.is_file()
    print(f"[link] {'ok ' + flow.sha256_file(out) if ok else 'FAILED'} exit {rc} {start} -> {flow.now_utc()} {wd / 'vpp_link.log'}")
    return 0 if ok else 1


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("cmd", choices=("build", "status", "receipts", "package", "link"))
    ap.add_argument("--mode", choices=("bl", "cf"), required=True)
    ap.add_argument("--vlen", type=int, choices=soc_filelist.VLENS, required=True)
    ap.add_argument("--soc", type=Path)
    ap.add_argument("--period", type=float, help="stated ap_clk period in ns (default: STATED)")
    ap.add_argument("--steps", default=",".join(STEPS))
    ap.add_argument("--span", action="store_true", help="let the SoC use both SLRs, with logic-spreading directives")
    ap.add_argument("--synth-directive", help="synth_design -directive (default: none)")
    ap.add_argument("--threads", type=int, default=8)
    ap.add_argument("--timeout", type=int, default=7000, help="seconds per Vivado step")
    ap.add_argument("--platform", type=Path, help="link: the installed U50 .xpfm")
    ap.add_argument("--run-id")
    ap.add_argument("--out-root", default=str(flow.ROOT / "out"))
    a = ap.parse_args()
    if a.cmd in ("receipts", "link"):
        return receipts(a) if a.cmd == "receipts" else link(a)
    if a.cmd == "status":
        wd = work_dir(a.mode, a.vlen)
        for s in load_steps(wd):
            print(f"{s['step']:7s} {'ok' if s['ok'] else 'FAILED'} exit {s['exit_code']} {s['start_utc']} -> {s['end_utc']}")
        for s in ("synth", "placed", "routed"):
            summary(wd, s)
        return 0
    if a.soc is None or set(a.steps.split(",")) - set(STEPS):
        ap.error("build / package need --soc and steps out of " + ",".join(STEPS))
    if a.cmd == "package":
        return package(a)
    a.period = a.period or STATED[(a.mode, a.vlen)][0]
    return build(a)


if __name__ == "__main__":
    sys.exit(main())
