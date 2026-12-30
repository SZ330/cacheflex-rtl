#!/usr/bin/env python3
"""Vivado 2025.1 build of cf_u50_shell_top with the real Ocelot BL / CacheFlex SoC (GUEST_KIND=1).

  run_u50_soc.py build --mode bl|cf --vlen W --soc DIR --period NS [--steps synth,floorplan,place,route,report]
        run the listed steps in order; each is one resumable Vivado process that starts from the previous
        checkpoint in the work directory, so a long build can be split over several bounded jobs
  run_u50_soc.py status --mode bl|cf --vlen W         print the recorded steps and the last timing numbers
  run_u50_soc.py receipts --mode bl|cf --vlen W [--run-id ID] [--out-root DIR]
        write the BUILD-06, BUILD-07a and BUILD-07b receipts of the recorded steps
  run_u50_soc.py package --mode bl|cf --vlen W --soc DIR
        package the same sources as the Vitis RTL kernel cacheflex_top: <work>/xo/cacheflex_top.xo + link.cfg
  run_u50_soc.py link --mode bl|cf --vlen W [--platform XPFM]
        v++ --link of that kernel into <work>/xo/<profile id>.xclbin; exit 2 (BLOCKED) without the U50 platform.  link_u50.py
        links the kernels of a deployment bundle in order

DIR is a staged SoC closure (soc_filelist.py stage).  The stated clock is --period: the ap_clk period written
into <work>/soc_timing.xdc (u50_kernel_timing.xdc with only that number changed), never a frequency quoted
from the shell-only build.  Work directory: $TMPDIR/cf_u50_soc/<mode><W>.  Every step appends its command,
times, exit code and input hashes to <work>/steps.json, from which the receipts are written.

What the receipts claim: the kernel is synthesized, placed and routed OUT OF CONTEXT on the bare XCU50 part
and every receipt says so (config.build_scope, config.shell).
  BUILD-06   fpga_synthesis: clean synthesis of a design that fits the device after opt_design (FPGA-CAP-01); the
             utilization before and after opt_design is archived for every width
  BUILD-07a  fpga_placed_routed: routed, WNS / TNS >= 0 at the stated clock, clean CDC, no unconstrained endpoint, and
             each SLR within the whole chip and within the base_5 dynamic region
  BUILD-07b  fpga_placed_routed: the same kernel linked against the U50 platform into an .xclbin (link_u50.py).  PASS needs a
             finished v++ --link, WNS / TNS >= 0 and a clean CDC inside the shell, no .xclbin clock below the stated one, and
             the SHA-256 of .xo, link.cfg, .xpfm, hw.xsa and .xclbin (link_signoff.py); its numbers are never those of
             BUILD-07a.  BLOCKED while no link has run to its end, naming what is missing: the platform, or scripts/xsd/k2f.xsl
             of a complete Vitis
UNSUPPORTED means that this part cannot hold this (variant, VLEN, DLEN, lane count) after opt_design; it carries the
utilization and congestion reports and the HW-015 lane-decoupling evaluation (hw015_eval.py).  FAIL is kept for tool,
RTL, black-box and CDC errors and for negative slack of a design that fits.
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
import link_signoff  # noqa: E402
import link_u50  # noqa: E402
import run_u50_flow as flow  # noqa: E402
import soc_filelist  # noqa: E402

STEPS = ("synth", "floorplan", "place", "route", "report")
# with the optional ones: synth_report (the reports of a synthesis run with --split-synth), opt (opt_design as a step of its
# own: the capacity, FPGA-CAP-01; place continues from it) and congestion (a placed design that is not routed)
ALL_STEPS = ("synth", "synth_report", "floorplan", "opt", "place", "congestion", "route", "report")
OUTPUT = {"synth": "synth.dcp", "synth_report": "facts_synth.json", "floorplan": "facts_floorplan.json",
          "opt": "opt.dcp", "place": "placed.dcp",
          "congestion": "congestion_placed.rpt", "route": "routed.dcp", "report": "facts_routed.json"}
NEEDS = {"synth_report": "synth.dcp", "floorplan": "synth.dcp", "opt": "synth.dcp", "place": "synth.dcp",
         "congestion": "placed.dcp", "route": "placed.dcp",
         "report": "routed.dcp"}


# (ap_clk period in ns, span both SLRs) each profile is built with by make u50-synth-<w> / u50-route-<w>.
# From VLEN 512 the SoC needs more LUTs than one SLR has.
STATED = {(m, w): (20.0, w >= 512) for m in ("bl", "cf") for w in soc_filelist.VLENS}
# twice the device, so only its size matters: built with this directive and --split-synth, because synth_design alone takes about 100 minutes
SYNTH_DIRECTIVE = {2048: "RuntimeOptimized"}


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


def fixups(man: dict) -> dict:
    """{exported file: staged SHA-256} of the recorded source edits"""
    return {Path(e["path"]).name: e["staged_sha256"] for e in man["export_files"] if e.get("fixups")}


def load_steps(wd: Path) -> list[dict]:
    p = wd / "steps.json"
    return json.loads(p.read_text()) if p.is_file() else []


STALE = {"synth": ("*_synth.*", "*_floorplan.*", "*_opt.rpt*", "opt.dcp", "*placed*", "*_routed*", "routed.dcp"),
         "synth_report": ("facts_synth.json", "timing_summary_synth.rpt*", "check_timing_synth.rpt*", "cdc_synth.rpt*",
                          "drc_synth.rpt*", "clock*_synth.rpt*", "utilization_hier_synth.rpt*", "ram_utilization_synth.rpt*"),
         "floorplan": ("*_floorplan.*", "utilization_pblock_*_synth.rpt*", "*_synth_funcsim.v"),
         "opt": ("*_opt.rpt*", "opt.dcp"), "place": ("*_opt.rpt*", "*placed*", "*_routed*", "routed.dcp"),
         "congestion": ("utilization_slr_placed.rpt*", "congestion_placed.rpt*"),
         "route": ("*_routed*", "routed.dcp"), "report": ("*_routed*",)}
ALONE = ("synth_report", "floorplan", "opt", "congestion")   # re-running these leaves the later steps valid


def drop_stale(wd: Path, step: str, from_opt: bool = False) -> None:
    """remove the outputs and records that re-running a step invalidates, so no receipt can read old numbers"""
    for pat in STALE[step][int(from_opt):]:      # placement that continues from the opt step keeps its report
        for f in wd.glob(pat):
            if f.is_file():
                f.unlink()
    later = {step} if step in ALONE else set(ALL_STEPS[ALL_STEPS.index(step):])
    if step == "place" and not from_opt:      # runs opt_design again and rewrites its report
        later.add("opt")
    rec = [x for x in load_steps(wd) if x["step"] not in later]
    (wd / "steps.json").write_text(json.dumps(rec, indent=1) + "\n")


def build(a) -> int:
    man = soc_filelist.load_staged(a.soc)
    if (man["mode"], man["vlen_bits"]) != (a.mode, a.vlen):
        raise SystemExit(f"run_u50_soc: {a.soc} holds {man['mode']} {man['vlen_bits']}")
    wd = work_dir(a.mode, a.vlen)
    wd.mkdir(parents=True, exist_ok=True)
    steps = [s for s in ALL_STEPS if s in a.steps.split(",")]
    if "synth" in steps:
        write_inputs(man, wd, a.period)
        (wd / "soc_manifest.json").write_text(json.dumps(man, indent=1) + "\n")
    for s in steps:
        if s in NEEDS and not (wd / NEEDS[s]).is_file():
            print(f"[{s}] {wd / NEEDS[s]} is missing: run the previous step first")
            return 1
        out = wd / OUTPUT[s]
        opted = next((x for x in load_steps(wd) if x["step"] == "opt" and x["ok"]), None)
        from_opt = s == "place" and opted is not None and (wd / "opt.dcp").is_file() and opted["span_slrs"] == bool(a.span)
        drop_stale(wd, s, from_opt)
        if s == "synth":
            tcl, args = "synth_soc.tcl", OrderedDict([
                ("root", flow.ROOT), ("out", wd), ("vlen", a.vlen), ("cf", int(a.mode == "cf")),
                ("part", flow.PARTS["u50"][0]), ("files", wd / "soc_files.txt"), ("xdc", wd / "soc_timing.xdc")])
            if a.synth_directive:
                args["directive"] = a.synth_directive
            if a.split_synth:
                args["reports"] = 0
        else:
            tcl, args = "impl_soc.tcl", OrderedDict([("out", wd), ("step", s), ("root", flow.ROOT), ("span", int(a.span)),
                                                     ("from_opt", int(from_opt)), ("vlen", a.vlen), ("cf", int(a.mode == "cf"))])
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
            ("fixups", fixups(man)), ("shell_rtl", rtl), ("tcl_sha256", tcl_sha),
            ("output", OrderedDict([("path", str(out)), ("sha256", flow.sha256_file(out) if ok else None)]))]))
        (wd / "steps.json").write_text(json.dumps(rec, indent=1) + "\n")
        print(f"[{s}] {'ok' if ok else 'FAILED'} exit {rc}  {start} -> {end}  log {wd / log}", flush=True)
        text = (wd / log).read_text(errors="replace") if (wd / log).is_file() else ""
        for ln in [x for x in text.splitlines() if x.startswith(("ERROR", "CRITICAL WARNING"))][:20]:
            print("  " + ln[:300])
        if not ok:
            return 1
        summary(wd, {"synth": "synth", "synth_report": "synth", "floorplan": "synth", "opt": "opt", "place": "placed", "congestion": "placed"}.get(s, "routed"))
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
PLATFORM = flow.SHELL
# usable resources of the XDMA base_5 dynamic region (U50_FPGA_HOST_SPEC.md section 1, UG1120).  platforminfo of the platform
# (fpga/u50/platform/) agrees and is less rounded: LUTs 351,840 + 353,680, FFs 703,680 + 707,360, the rest identical
BASE_5 = {"SLR0": {"LUT": 351_000, "FF": 703_000, "BRAM": 552, "URAM": 272, "DSP": 2352},
          "SLR1": {"LUT": 353_000, "FF": 707_000, "BRAM": 564, "URAM": 272, "DSP": 2568}}
OVERFLOW = re.compile(r"^(ERROR: \[(?:Place|DRC|Opt|Route|Common|Synth)[^\]]*\].*)$", re.M)
OVERLAPS = re.compile(r"Number of Nodes with overlaps = (\d+)")   # the router's shorts after each negotiation pass
GZ_LIMIT = 64 << 10   # larger reports are committed gzip-compressed
HW015 = flow.U50 / "hw015_evaluation.json"    # hw015_eval.py: micro-beat lane decoupling of every width (HW-015)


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


def read(wd: Path, name: str) -> str:
    return (wd / name).read_text(errors="replace") if (wd / name).is_file() else ""


def capacity(wd: Path) -> OrderedDict | None:
    """FPGA-CAP-01: the size that counts is the one after opt_design; both sizes are kept.  None: opt_design did not run."""
    raw, opt = read(wd, "utilization_synth.rpt"), read(wd, "utilization_opt.rpt")
    if not opt:
        return None
    used = flow.parse_used(opt)
    region = {k: sum(BASE_5[s][k] for s in BASE_5) for k in BASE_5["SLR0"]}
    return OrderedDict([
        ("rule", "judged after opt_design, for every width"),
        ("after_synth_design", flow.parse_used(raw)), ("after_opt_design", used),
        ("over_whole_chip_after_synth_design", flow.over_capacity(raw)), ("over_whole_chip", flow.over_capacity(opt)),
        ("over_base_5", [f"does not fit the base_5 dynamic region: {used[k]} of {v} {k}" for k, v in region.items() if used[k] > v]),
        ("base_5_dynamic", region)])


def over_slr(per_slr: dict) -> list[str]:
    return [f"{s} exceeds its base_5 dynamic budget: {per_slr[s][k]} of {v} {k}"
            for s, row in BASE_5.items() for k, v in row.items() if per_slr[s].get(k, 0) > v]


def scope_of(prof: dict) -> OrderedDict:
    """what an UNSUPPORTED result is about: this part, variant, VLEN and datapath width, and nothing wider"""
    vlen = prof["vlen_bits"]
    return OrderedDict([("part", flow.PARTS["u50"][0].upper()), ("sku", flow.PARTS["u50"][1]),
                        ("variant", "CF-ON" if prof["mode"] == "CF" else "BL"), ("vlen_bits", vlen), ("dlen_bits", vlen),
                        ("lane_count", vlen // 64)])


def hw015(prof: dict) -> OrderedDict | None:
    """the committed lane-decoupling evaluation of this profile (what could make the width fit)"""
    if not HW015.is_file():
        return None
    d = json.loads(HW015.read_text())
    row = d["profiles"].get(prof["id"])
    return row and OrderedDict([("document", str((flow.U50 / d["document"]).relative_to(flow.ROOT))),
                                ("data", str(HW015.relative_to(flow.ROOT))), ("data_sha256", flow.sha256_file(HW015)),
                                ("conclusion", row["conclusion"]), ("options", row["options"])])


def link_attempt(args, pid: str, wd: Path) -> tuple[Path, str] | None:
    """(directory, what it shows) of the v++ --link that link_u50.py ran on the packaged kernel of this work directory"""
    d, xo = (getattr(args, "link_dir", None) or wd / "xo") / f"{pid}.link", wd / "xo/cacheflex_top.xo"
    if not ((d / "link.json").is_file() and xo.is_file()):
        return None
    k = json.loads((d / "link.json").read_text())
    if k["inputs"]["cacheflex_top.xo"] != flow.sha256_file(xo):
        return None
    errors = re.findall(r"^(?:ERROR: .*|cannot parse .*)$", read(d, "vpp_link.log"), re.M)
    return d, (f"v++ --link{' --to_step ' + k['to_step'] if k['to_step'] else ''} of this kernel, {k['start_utc']}, exit code "
               f"{k['exit_code']}" + (": " + " | ".join(e[:160] for e in errors[:3]) if errors else ""))


def link_ended(d: Path) -> bool:
    """v++ of a complete Vitis ran to its end, well or not, so the link is judged.  A link that was told to stop at a step, or
    that a Vitis without scripts/xsd/k2f.xsl ended, shows nothing about the kernel"""
    k = json.loads((d / "link.json").read_text())
    return k["ok"] or (k["exit_code"] != 0 and link_u50.vitis_problem(Path(k["argv"][0]).parents[1]) is None)


def link_tools(link: Path | None = None) -> tuple[Path | None, str | None]:
    """(U50 platform, what Vitis lacks) on this host: the recorded ones, or those the v++ --link in directory `link` was given"""
    xpfm, problem = flow.u50_platform(), link_u50.vitis_problem(link_u50.vitis_root())
    if link:
        k = json.loads((link / "link.json").read_text())
        used = Path(k["platform"])
        xpfm = xpfm or (used if used.is_file() else None)
        problem = problem if link_u50.vitis_problem(Path(k["argv"][0]).parents[1]) else None
    return xpfm, problem


def link_prerequisite(link: Path | None = None) -> str | None:
    """what this host lacks for v++ --link of an RTL kernel (the string of config.platform_blocker), None when it has all"""
    xpfm, problem = link_tools(link)
    why = [] if xpfm else [f"the U50 platform {PLATFORM} is not installed"]
    if problem:
        package = flow.host_tools().get("vitis_rtl_link", {}).get("installed_package")
        why.append(f"v++ --link of an RTL kernel needs a complete Vitis 2025.1 with scripts/xsd/k2f.xsl (BOARD-VITIS-01): {problem}"
                   + (f" (installed package: {package})" if package else ""))
    return "no .xclbin and no in-shell timing against the U50 platform: " + "; ".join(why) if why else None


def linked_result(r: dict, link: dict, status: str, reasons: list[str], out_dir: Path) -> OrderedDict:
    """BUILD-07b of a link that ran: put what was linked into config.fpga and artifacts[], return measurements.fpga"""
    k, so, facts, m = link["link"], link["signoff"], link["facts"], link["measured"]
    d, cfg = Path(link["dir"]), link["digests"]["link.cfg"]
    net = d / "signoff" / link_signoff.NETLIST
    r["config"]["fpga"].update(
        top="cacheflex_top", xdc_sha256=cfg["sha256"], xdc_files=[cfg], vivado=facts.get("vivado_version"),
        xdc_note="the .xo carries no XDC: link.cfg states the clock, every other constraint is the platform's (hw.xsa)",
        netlist_sha256=flow.netlist_sha256(net) if net.is_file() else None,
        steps=[OrderedDict([("step", "link"), ("ok", k.get("ok")), ("exit_code", k.get("exit_code")), ("start_utc", k.get("start_utc")),
                            ("end_utc", k.get("end_utc"))]),
               OrderedDict([("step", "signoff")] + [(x, so.get(x)) for x in ("exit_code", "start_utc", "end_utc", "tcl_sha256",
                                                                            "checkpoint", "checkpoint_sha256")])])
    period = m.get("kernel_clock_period_ns")
    r["measurements"]["clock_hz"] = round(1e9 / period) if period else None
    for src, kind, desc in [*link["reports"], (d / "link.json", "link_record", "v++ --link (link_u50.py)"),
                            (d / "signoff/signoff.json", "link_record", "sign-off run (link_signoff.py)"),
                            (d / "vpp_link.log", "tool_log", "log of v++ --link"),
                            (d / "signoff/vivado_signoff.log", "tool_log", "Vivado log of the sign-off")]:
        if src.is_file():
            add_report(r, out_dir, src, kind, desc)
    # what was linked and what came out stays outside git: named by absolute path and SHA-256
    for n, kind, desc in (("cacheflex_top.xo", "kernel_object", "RTL kernel"), ("link.cfg", "link_config", "v++ --config"),
                          ("xpfm", "platform", f"{PLATFORM}.xpfm"), ("hw.xsa", "platform", "hardware of the platform"),
                          ("xclbin", "bitstream", "result of v++ --link")):
        if link["digests"][n]["sha256"]:
            r["artifacts"].append(OrderedDict([*link["digests"][n].items(), ("kind", kind), ("description", desc)]))
    return OrderedDict([
        ("stage", "platform_link"), ("fpga_category", "FPGA_TIMING_PASS" if status == "PASS" else None),
        ("scope", "routed inside the shell by v++ --link: timing of the whole design, CDC and size of the kernel instance"),
        ("per_slr_source", "report_utilization -slr of the kernel instance in the linked design"), *m.items(),
        ("timing_signoff", OrderedDict([
            ("applicable", True), ("basis", "post-route report_timing_summary of the linked design, shell included"),
            ("clock", m.get("kernel_clock")), ("period_ns", period), ("target_mhz", m["stated_clock_mhz"]),
            ("met", not any(x.split(" ")[0] in link_signoff.SLACKS for x in reasons) and m.get("wns_ns") is not None)])),
        ("bitstream", link["digests"]["xclbin"]), ("status_reasons", reasons)])


def soc_receipt(args, reg: dict, man: dict, wd: Path, test_id: str) -> tuple[dict, Path, list[str]]:
    """BUILD-06: synthesis and capacity.  BUILD-07a: place, route and timing out of context.  BUILD-07b: the platform-linked
    build of the same kernel, judged on its own reports, or BLOCKED while there is no link to judge."""
    stage = "synth" if test_id == "BUILD-06" else "route"
    s = "synth" if stage == "synth" else "routed"
    last = {x["step"]: x for x in load_steps(wd)}
    opt_step = "opt" if "opt" in last else "place"     # place runs the same opt_design when there was no opt step
    size = capacity(wd) if opt_step in last else None
    prof = next(p for p in flow.profile_by_id(reg).values()
                if (p["mode"].lower(), p["vlen_bits"]) == (man["mode"], man["vlen_bits"]))
    cf, vlen = man["mode"] == "cf", man["vlen_bits"]
    unsynthesized = stage == "route" and not last.get("synth", {"ok": False})["ok"]
    chip = size["over_whole_chip"] if size else []
    infeasible = chip if stage == "synth" else chip or (size["over_base_5"] if size else [])
    placed_only = stage == "route" and bool(infeasible)
    split = ("synth_report",) if "reports=0" in map(str, last.get("synth", {}).get("argv", ())) else ()
    want = ("synth", *split, "floorplan") + (("opt",) if opt_step == "opt" else ()) if stage == "synth" else \
        ("place",) if placed_only else (("opt",) if opt_step == "opt" else ()) + ("place", "route", "report")
    steps = [last[x] for x in (("synth",) if unsynthesized else want) if x in last]
    if placed_only:
        steps = [last[x] for x in ("opt", "place", "congestion") if x in last]
    if not steps:
        raise SystemExit(f"run_u50_soc: no {'/'.join(want)} step recorded in {wd}")
    period = steps[0]["period_ns"]
    reported = last.get((*split, "synth")[0] if stage == "synth" else "report", {}).get("ok", False) and not placed_only
    rd = wd if reported else wd / "no_reports"   # never read reports a failed or missing step left behind
    facts = json.loads(read(rd, f"facts_{s}.json") or "{}")
    clocks = {n: (period if n == "ap_clk" else p) for n, p in flow.xdc_clocks().items()}
    net = wd / f"cf_u50_shell_top_{s}_funcsim.v"
    rc = next((x["exit_code"] or 1 for x in steps if not x["ok"]), 0)
    j = flow.judge(rd, stage, rc, facts, clocks, net.is_file(), capacity=False)
    reasons = j["reasons"] if reported else []   # without reports only the failed step is a reason, not every unread check
    refused = []                                 # what the placer says about a design that does not fit
    for x in () if unsynthesized else want:
        if x not in last:
            (refused if placed_only else reasons).append(f"step {x} was not run")
        elif not last[x]["ok"]:
            late = f"{x} was stopped at its time limit" if last[x]["exit_code"] == 124 else f"{x} failed without an ERROR line"
            why = [f"{x}: {e}" for e in vivado_errors(wd, x)] or [late]
            n = [int(v) for v in OVERLAPS.findall(read(wd, f"vivado_{x}.log"))]
            if n and n[-1]:
                passes = " -> ".join(str(v) for v in n if v)
                why.append(f"{x}: routing did not converge, nodes with overlaps after each pass: {passes}")
            if placed_only:
                refused += why
            else:
                reasons += why
    if stage == "synth" and last["synth"]["ok"] and size is None:
        reasons.append("opt_design was not run, so the capacity was not judged")
    if any(x["period_ns"] != period or x["export_sha256"] != man["export_sha256"] for x in steps):
        reasons.append("steps were run with different clocks or SoC exports")
    sources = shell_sources()
    adapter = {Path(e["path"]).name: e["sha256"] for e in man["adapter_files"]}
    # the build may have run from another checkout: its adapter files are named by their place in this one, so they must be the same
    here = {n: flow.sha256_file(p) if (p := soc_filelist.RTL_SOC / n).is_file() else None for n in adapter}
    if here != adapter or any(x.get("shell_rtl", sources) != sources or x["adapter"] != adapter or x.get("fixups", fixups(man)) != fixups(man)
           for x in last.values()):
        reasons.append("the RTL changed between the steps or since the build")
    if stage == "synth":
        per_slr = {f"SLR{i}": flow.parse_used(read(rd, f"utilization_pblock_slr{i}_synth.rpt")) for i in (0, 1)}
        source = "pblock assignment (impl_soc.tcl) of the synthesized netlist: guest SoC in SLR1, shell in SLR0"
        if steps[-1]["span_slrs"]:
            source = ("only the shell is assigned to an SLR before placement: the guest SoC is counted in unassigned, and no "
                      "routed design exists that would split it")
            slr = read(wd, "utilization_slr_routed.rpt")
            if last.get("report", {}).get("ok") and last["place"]["span_slrs"] and slr:
                per_slr = flow.parse_slr(slr)
                source = "report_utilization -slr of this netlist after placement and routing (the SoC spans both SLRs)"
        total = flow.parse_used(read(rd, "utilization_synth.rpt"))
    elif placed_only:
        slr = read(wd, "utilization_slr_placed.rpt") if last.get("congestion", last.get("place", {})).get("ok") else ""
        per_slr, total = flow.parse_slr(slr) if slr else None, size["after_opt_design"]
        source = "report_utilization -slr of the placed design, not routed" if slr else "not measured: the design was not placed"
        j.update(cdc_clean=None, cdc=None, ct=None, drc=None)
    else:
        per_slr, total = flow.parse_slr(read(rd, "utilization_slr_routed.rpt")), flow.parse_used(read(rd, "utilization_routed.rpt"))
        source = "report_utilization -slr of the routed design"
        if reported:
            reasons += over_slr(per_slr)
    if not reported and not placed_only:   # not measured is not zero
        reasons.append(f"no {s} reports exist, so the checks of this stage were not evaluated")
        per_slr, source, total = None, "not measured", None
        j.update(cdc_clean=None, cdc=None, ct=None, drc=None)

    scope, lanes = scope_of(prof), hw015(prof)
    status, blockers = "FAIL" if reasons else "UNSUPPORTED" if infeasible else "PASS", []
    if status == "UNSUPPORTED":
        what = "is not implementable" if stage == "synth" else "was not routed"
        blockers = [flow.blocker(
            f"{prof['id']} (VLEN {vlen}, DLEN {vlen}, {vlen // 64} lanes, {scope['variant']}) {what} on {scope['part']}: "
            + "; ".join(infeasible) + " after opt_design",
            "a smaller datapath at the same VLEN (HW-015 micro-beat lane decoupling) or a larger device; VLEN is never reduced",
            "utilization reports before and after opt_design" + ("" if stage == "synth" or not read(wd, "congestion_placed.rpt")
                                                                 else ", placed utilization per SLR and congestion report")
            + " in this receipt; " + (f"lane decoupling evaluated in {lanes['document']}: {lanes['conclusion']}" if lanes else
                                      "no lane decoupling evaluation is recorded"),
            "implement HW-015 in the vector unit, requalify it in RTL simulation, then rebuild this width")]
        if not lanes:
            reasons.append("no HW-015 lane decoupling evaluation of this profile, which UNSUPPORTED needs")
            status, blockers = "FAIL", []
    if unsynthesized:
        status = "BLOCKED"
        blockers = [flow.blocker(
            f"{prof['id']} was not placed or routed and has no .xclbin: its synthesis failed",
            "a synthesized netlist of this profile", "the BUILD-06 receipt of this profile in the same run holds the failure",
            "fix the synthesis failure, then run the place, route and report steps")]
    linked = test_id == "BUILD-07b"
    attempt = link_attempt(args, prof["id"], wd)
    tools = attempt and attempt[0]                      # the receipts of one run give one answer about this host
    xpfm, vitis = link_tools(tools)
    tried = attempt if linked else None
    link = link_signoff.judge(tried[0]) if tried and link_ended(tried[0]) else None
    lacking = link_prerequisite(tools)                  # what this host lacks; a link that nobody finished is in `unlinked` only
    unlinked = lacking
    if linked and not (link or lacking):
        unlinked = f"no .xclbin and no in-shell timing: no finished v++ --link of this kernel against the U50 platform {PLATFORM} is recorded"
    link_blocker = flow.blocker(
        f"no bitstream for {prof['id']}: {unlinked}",
        f"a finished v++ --link of this kernel against {PLATFORM}",
        "; ".join(([f"platform {xpfm}, SHA-256 of the .xpfm {flow.sha256_file(xpfm)}"] if xpfm else
                   ["no U50 platform in PLATFORM_REPO_PATHS or /opt/xilinx/platforms"]) + ([vitis] if vitis else [])
                  + [tried[1] if tried else "no link of this kernel is recorded"]),
        ("" if xpfm else "install the platform on the build host, ") + ("install the complete Vitis 2025.1, which contains "
         "scripts/xsd/k2f.xsl (Vitis for HLS, which comes with Vivado ML Standard, cannot link an RTL kernel), " if vitis else "")
        + "package the kernel (run_u50_soc.py package), link it at the stated clock and sign it off inside the shell (link_u50.py)")
    pack = kernel_package(man, wd, adapter) if linked else None
    if link:
        reasons = list(link["reasons"])
        if not pack:
            reasons.append("the linked kernel was not packaged from the SoC export and shell RTL of this build")
        if link["measured"]["stated_clock_mhz"] != round(1000 / period, 6):
            reasons.append(f"link.cfg states {link['measured']['stated_clock_mhz']} MHz, the build of this profile {1000 / period:g} MHz")
        status, blockers = "FAIL" if reasons else "PASS", []
    elif linked:
        ooc = "PASS" if status == "PASS" else status
        blockers = [link_blocker] + ([] if ooc == "PASS" else [flow.blocker(
            f"the out-of-context implementation of {prof['id']} is {ooc}", "a PASS of BUILD-07a",
            "the BUILD-07a receipt of this profile in the same run", "resolve BUILD-07a first")])
        status = "BLOCKED"
    ran = OrderedDict(argv=steps[-1]["argv"], cwd=str(wd), exit_code=2 if linked else rc, start=steps[0]["start_utc"],
                      end=steps[-1]["end_utc"], timeout_s=steps[-1].get("timeout_s"))
    if link:
        k = link["link"]
        ran = OrderedDict(argv=k["argv"], cwd=str(tried[0]), exit_code=k["exit_code"], start=k["start_utc"],
                          end=link["signoff"].get("end_utc") or k["end_utc"], timeout_s=None)
    r = flow.base_receipt(
        reg, run_id=args.run_id, test_id=test_id, cell_id=f"{prof['id']}/{'CF-ON' if cf else 'BL'}",
        environment=flow.ENVIRONMENTS[stage], runtime_mode="none", status=status,
        classification=prof["default_classification"], backend_id="riscv_rvv_cacheflex" if cf else "riscv_rvv_baseline",
        build_profile=prof["id"], variant="CF-ON" if cf else "BL", vlen=vlen, **ran)
    r["blockers"] = blockers
    if status == "BLOCKED":
        r["correctness"]["verdict"] = "NOT_RUN"
    r["vector"].update(isa_flags=reg["guest_abi"]["march"], bus_width_bits=64, physical_lanes=vlen // 64)
    timing_xdc, cdc_xdc = wd / "soc_timing.xdc", flow.U50 / "xdc/u50_cdc.xdc"
    r["config"].update(clock_hz=round(1e9 / period), spm_ways=reg["spm"]["geometry"]["max_spm_ways"] if cf else 0)
    r["config"]["spm_ways_note"] = ("largest SPM allocation of the netlist; the number of ways is set at run time"
                                    if cf else "no SPM hardware in the BL netlist")
    r["config"]["build_scope"] = "platform_linked" if linked else "out_of_context_no_shell"
    r["config"]["shell"] = PLATFORM if linked else "none_ooc"
    r["config"]["ooc_clock_xdc"] = None if linked else OrderedDict([
        ("path", timing_xdc.name), ("sha256", flow.sha256_file(timing_xdc)), ("clock", "ap_clk"), ("period_ns", period)])
    r["config"]["platform_blocker"] = lacking
    if getattr(args, "supersedes", None):
        r["config"]["supersedes_run_id"] = args.supersedes
    xdcs = [timing_xdc, cdc_xdc]
    h = flow.hashlib.sha256()
    for p in xdcs:
        h.update(p.name.encode() + b"\0" + p.read_bytes())
    r["config"]["fpga"] = OrderedDict([
        ("part", scope["part"]), ("sku", scope["sku"]), ("shell", r["config"]["shell"]),
        ("kernel_interface", "Flow A RTL kernel, ap_ctrl_none, HOST_REG_BASE 0x0000"),
        ("top", "cf_u50_shell_top"),
        ("generics", OrderedDict([("VLEN_BITS", vlen), ("CF_ENABLE", int(cf)), ("GUEST_KIND", 1),
                                  ("C_M_AXI_HBM_DATA_WIDTH", 64), ("C_M_AXI_HBM_ID_WIDTH", 4),
                                  ("DRAM_SIZE", "0x10000000"), ("HOST_REG_BASE", 0)])),
        ("dlen_bits", vlen), ("lane_count", vlen // 64),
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
        ("netlist_sha256", flow.netlist_sha256(net) if net.is_file() and not placed_only else None),
        ("netlist_sha256_rule", flow.NETLIST_RULE),
        ("rtl_files", [OrderedDict([("path", p), ("sha256", v)]) for p, v in sources.items()]
         + [OrderedDict([("path", str((soc_filelist.RTL_SOC / n).relative_to(flow.ROOT))), ("sha256", v)]) for n, v in adapter.items()]),
        ("vivado", facts.get("vivado_version")),
        ("steps", [OrderedDict((k, x[k]) for k in ("step", "ok", "exit_code", "start_utc", "end_utc", "period_ns",
                                                   "span_slrs", "tcl_sha256", "output")) for x in steps]),
    ])
    if pack:
        r["config"]["fpga"]["kernel_package"] = pack
    ts = j["ts"]
    timing = OrderedDict((k, ts.get(k)) for k in ("wns_ns", "tns_ns", "whs_ns", "ths_ns", "wpws_ns", "tpws_ns"))
    timing.update(failing_endpoints=ts.get("tns_failing"), total_endpoints=ts.get("tns_total"))
    fp = OrderedDict([
        ("stage", "platform_link" if linked else stage),
        ("fpga_category", None if status != "PASS" else "FPGA_SYNTHESIS_PASS" if stage == "synth" else "FPGA_TIMING_PASS"),
        ("scope", "platform link; the numbers below are those of BUILD-07a, out of context" if linked else
                  "out of context on the bare part; not an in-shell timing sign-off"),
        ("per_slr", per_slr), ("per_slr_source", source), ("total", total), ("capacity", size),
        ("cdc_clean", j["cdc_clean"]), ("cdc", j["cdc"]), ("check_timing", j["ct"]), ("drc", j["drc"]),
        ("black_boxes", facts.get("black_boxes")), ("clocks", facts.get("clocks")),
        ("leaf_cells", facts.get("leaf_cells")), ("clock_period_ns", period), ("stated_clock_mhz", round(1000 / period, 3)),
    ])
    if stage == "synth":
        assigned = total and {k: sum(per_slr[x][k] for x in flow.SLRS) for k in flow.RESOURCES}
        fp["unassigned"] = total and {k: round(total[k] - assigned[k], 1) for k in flow.RESOURCES}
        fp["timing_estimate"] = timing
        fp["timing_signoff"] = {"applicable": False, "basis": "post-synthesis estimate; see the routed BUILD-07a receipt"}
    elif placed_only:
        est = flow.parse_timing_summary(read(wd, "timing_summary_placed.rpt")) if last.get("place", {}).get("ok") else {}
        fp["timing_estimate"] = OrderedDict((k, est.get(k)) for k in ("wns_ns", "tns_ns", "whs_ns", "ths_ns"))
        fp["timing_signoff"] = {"applicable": False, "basis": "post-placement estimate; the design was not routed"}
        fp["placer"] = refused or ["place_design finished"]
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
        fp["unconstrained_endpoints"] = (j["ct"] or {}).get("unconstrained_internal_endpoints")
        fp["budgets"] = OrderedDict([("whole_chip", not chip), ("base_5_per_slr", reported and not over_slr(per_slr))])
    if status == "UNSUPPORTED":
        fp["unsupported_scope"], fp["hw015_evaluation"] = scope, lanes
    fp["bitstream"] = f"BLOCKED: {unlinked}" if unlinked else "see the BUILD-07b receipt of this profile"
    fp["status_reasons"] = reasons or infeasible
    r["measurements"]["clock_hz"] = r["config"]["clock_hz"]
    out_dir = flow.new_dir(args, prof["id"], test_id)
    r["measurements"]["fpga"] = linked_result(r, link, status, reasons, out_dir) if link else fp
    for f, kind in (("link.json", "link_record"), ("vpp_link.log", "tool_log")) if tried and not link else ():
        add_report(r, out_dir, tried[0] / f, kind, "v++ --link of this kernel (link_u50.py)")
    if not linked:   # a BLOCKED BUILD-07b repeats the measurements of BUILD-07a in the same run, which holds the reports
        for pat, kind, desc in flow.REPORT_KINDS + [("logic_levels_{s}.rpt", "timing_report", "logic level distribution"),
                                                    ("power_{s}.rpt", "power_report", "report_power estimate (vectorless)")]:
            p = rd / pat.format(s=s)
            if p.is_file():
                add_report(r, out_dir, p, kind, desc)
        raw = wd / "utilization_synth.rpt"
        if not (stage == "synth" and reported) and raw.is_file() and not unsynthesized:
            add_report(r, out_dir, raw, "utilization_report", "utilization after synth_design")
        if size:
            add_report(r, out_dir, wd / "utilization_opt.rpt", "utilization_report", "utilization after opt_design (decides capacity)")
        for name, kind, desc in (("utilization_slr_placed.rpt", "utilization_report", "report_utilization -slr of the placed design"),
                                 ("congestion_placed.rpt", "congestion_report", "congestion of the placed design"),
                                 ("timing_summary_placed.rpt", "timing_report", "timing estimate after placement")):
            if placed_only and (wd / name).is_file():
                add_report(r, out_dir, wd / name, kind, desc)
        for x in steps:
            log = wd / f"vivado_{x['step']}.log"
            if log.is_file():
                add_report(r, out_dir, log, "tool_log", f"Vivado log of the {x['step']} step")
        add_report(r, out_dir, timing_xdc, "constraints", "u50_kernel_timing.xdc with the stated ap_clk period")
    return r, out_dir, flow.write_receipt(reg, r, out_dir)


def kernel_package(man: dict, wd: Path, adapter: dict) -> OrderedDict | None:
    """the .xo of this work directory, when it was packaged from this SoC export and the shell RTL of this tree"""
    xo = wd / "xo/xo.json"
    k = json.loads(xo.read_text()) if xo.is_file() else None
    if not k or k["export_sha256"] != man["export_sha256"] or any(
            flow.sha256_file(flow.U50 / "rtl" / ("soc" if n in adapter else "") / n) != v for n, v in k["sources"].items()):
        return None
    return OrderedDict([("kernel", "cacheflex_top"), ("ctrl_protocol", "user_managed")]
                       + [(x, k[x]) for x in ("xo", "sha256", "bytes", "link_cfg_sha256")])


def synth_failed(wd: Path) -> bool:
    return any(x["step"] == "synth" and not x["ok"] for x in load_steps(wd))


def synth_current(wd: Path, man: dict, period: float) -> bool:
    x = {s["step"]: s for s in load_steps(wd)}.get("synth")
    return bool(x and x["ok"] and (wd / "synth.dcp").is_file() and x["export_sha256"] == man["export_sha256"]
                and x["period_ns"] == period and x.get("shell_rtl") == shell_sources() and x.get("fixups") == fixups(man)
                and x["adapter"] == {Path(e["path"]).name: e["sha256"] for e in man["adapter_files"]})


def gate(args, reg: dict, step: str, mode: str, vlen: int, soc: Path) -> str:
    """run_u50_flow.py --build-gate: build this profile at its stated clock and return the gate receipt's status."""
    period, span = STATED[(mode, vlen)]
    man, wd = soc_filelist.load_staged(soc), work_dir(mode, vlen)
    tests = ("BUILD-06",) if step == "synth" else ("BUILD-07a", "BUILD-07b")
    pid = next(p["id"] for p in flow.profile_by_id(reg).values() if (p["mode"].lower(), p["vlen_bits"]) == (mode, vlen))
    for test_id in tests:       # before hours of Vivado
        flow.new_dir(args, pid, test_id)

    def run(steps: str) -> int:
        split = vlen in SYNTH_DIRECTIVE
        if split:
            steps = steps.replace("synth,", "synth,synth_report,")
        return build(argparse.Namespace(mode=mode, vlen=vlen, soc=soc, period=period, steps=steps, span=span,
                                        synth_directive=SYNTH_DIRECTIVE.get(vlen), split_synth=split,
                                        threads=args.threads, timeout=args.timeout))

    if step == "synth":
        run("synth,floorplan,opt")
    elif run(("" if synth_current(wd, man, period) else "synth,") + "floorplan,place") == 0:
        size = capacity(wd)
        if size and not size["over_whole_chip"] and not size["over_base_5"]:   # a design that cannot fit is not routed
            run("route,report")
    man = json.loads((wd / "soc_manifest.json").read_text())
    worst = []
    for test_id in tests:
        if step == "route" and not synth_failed(wd) and not any(s["step"] == "place" for s in load_steps(wd)):
            return "FAIL"   # the floorplan did not finish: nothing was placed
        r, out_dir, errs = soc_receipt(args, reg, man, wd, test_id)
        flow.report(r, out_dir, errs)
        worst.append(r["status"] if not errs else "FAIL")
    if step == "route" and synth_failed(wd):
        return "FAIL"
    return next(x for x in ("FAIL", "UNSUPPORTED", "BLOCKED", "PASS") if x in worst)


def receipts(a) -> int:
    wd = work_dir(a.mode, a.vlen)
    man = json.loads((wd / "soc_manifest.json").read_text())
    try:
        soc_filelist.require_pinned(man, f"{a.mode.upper()} VLEN {a.vlen} in {wd}")
    except soc_filelist.ExportError as e:
        raise SystemExit(f"run_u50_soc: no receipts: {e}") from None
    stamp = datetime.datetime.now(datetime.timezone.utc)
    a.run_id = a.run_id or f"{stamp.strftime('%Y%m%dT%H%M%SZ')}-u50soc-{uuid.uuid4().hex[:6]}"
    a.date = flow.run_date(a.run_id, stamp)
    reg = flow.load_registry()
    done = {x["step"] for x in load_steps(wd)}
    rc = 0
    for test_id in ["BUILD-06"] + (["BUILD-07a", "BUILD-07b"] if "place" in done or synth_failed(wd) else []):
        rc |= flow.report(*soc_receipt(a, reg, man, wd, test_id))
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
        f"# v++ --link configuration of {a.mode.upper()} VLEN {a.vlen} (256 MiB of guest DRAM: HBM PC0)\n"
        "[connectivity]\nnk=cacheflex_top:1:cacheflex_top\nsp=cacheflex_top.m_axi_hbm:HBM[0]\n"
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
    prof = next(p["id"] for p in flow.profile_by_id(flow.load_registry()).values() if (p["mode"].lower(), p["vlen_bits"]) == (a.mode, a.vlen))
    wd = work_dir(a.mode, a.vlen) / "xo"
    return link_u50.link_one(wd, wd, prof, a.platform, a.threads)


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
    ap.add_argument("--split-synth", action="store_true",
                    help="end the synth step after the checkpoint; the step synth_report writes its reports")
    ap.add_argument("--threads", type=int, default=8)
    ap.add_argument("--timeout", type=int, default=7000, help="seconds per Vivado step")
    ap.add_argument("--platform", type=Path, help="link: the U50 .xpfm (default: found through PLATFORM_REPO_PATHS)")
    ap.add_argument("--link-dir", type=Path, help="receipts: the --out directory of link_u50.py (default: <work>/xo)")
    ap.add_argument("--run-id")
    ap.add_argument("--supersedes", help="receipts: run id of the earlier run these receipts replace")
    ap.add_argument("--out-root", default=str(flow.ROOT / "out"))
    a = ap.parse_args()
    if a.cmd in ("receipts", "link"):
        return receipts(a) if a.cmd == "receipts" else link(a)
    if a.cmd == "status":
        wd = work_dir(a.mode, a.vlen)
        for s in load_steps(wd):
            print(f"{s['step']:7s} {'ok' if s['ok'] else 'FAILED'} exit {s['exit_code']} {s['start_utc']} -> {s['end_utc']}")
        for s in ("synth", "opt", "placed", "routed"):
            summary(wd, s)
        return 0
    if a.soc is None or set(a.steps.split(",")) - set(ALL_STEPS):
        ap.error("build / package need --soc and steps out of " + ",".join(ALL_STEPS))
    if a.cmd == "package":
        return package(a)
    a.period = a.period or STATED[(a.mode, a.vlen)][0]
    return build(a)


if __name__ == "__main__":
    sys.exit(main())
