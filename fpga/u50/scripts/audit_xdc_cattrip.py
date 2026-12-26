#!/usr/bin/env python3
"""Static CATTRIP / XDC audit of the U50 platform (U50_FPGA_HOST_SPEC.md BOARD-001, BOARD-007..010;
VERIFICATION_SPEC.md U50-B02/B03 static half and U50-P01..P07 CATTRIP/XDC audit).

Checks, without Vivado:
  * board XDCs (fpga/u50/xdc/board/): one per SKU, header SKU <-> Vivado part exactly as BOARD-001
    (A-U50-P00G-PQ-G <-> XCU50-FSVH2104-2-E, A-U50-P00G-LV-G <-> XCU50-FSVH2104-2LV-E), HBM_CATTRIP_LS on
    PACKAGE_PIN J18 exactly once, an IOSTANDARD and PULLDOWN TRUE, and no other port on J18;
  * single owner: no other file under fpga/ places a pin or constrains HBM_CATTRIP_LS, and the Flow A kernel
    XDCs never touch HBM_CATTRIP_LS or any PACKAGE_PIN (the XDMA static shell owns the pin under Flow A);
  * RTL: cf_u50_cattrip_safe ORs DRAM_0/1_STAT_CATTRIP with HBM IP and drives the pin Low (never floating,
    never undriven) without it; the Flow B safe top drives HBM_CATTRIP_LS through it with HAS_HBM_IP = 0;
    the shell top exports the module's output;
  * timing / CDC / floorplan XDCs: every clock port of the kernel has a create_clock, synchronizers carry
    ASYNC_REG (RTL and XDC), pblock_slr0 / pblock_slr1 cover SLR0 / SLR1;
  * optionally (--facts) the Vivado placement facts written by fpga/u50/tcl/audit_board_xdc.tcl.

  audit_xdc_cattrip.py [--facts board_xdc_facts.json ...] [--json report.json]
exit 0 = every check passed, 1 = at least one failure (each printed as FAIL <check>: <detail>).
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

U50 = Path(__file__).resolve().parents[1]
XDC = U50 / "xdc"
RTL = U50 / "rtl"
FPGA = U50.parent

# BOARD-001 SKU <-> Vivado part (U50_FPGA_HOST_SPEC.md section 1)
SKU_PART = {"A-U50-P00G-PQ-G": "XCU50-FSVH2104-2-E", "A-U50-P00G-LV-G": "XCU50-FSVH2104-2LV-E"}
CATTRIP_PIN = "J18"
CATTRIP_IOSTANDARD = "LVCMOS18"
CATTRIP_PORT = "HBM_CATTRIP_LS"
KERNEL_XDCS = ("u50_kernel_timing.xdc", "u50_cdc.xdc", "u50_slr_pblocks.xdc")


def strip_comments(text: str) -> str:
    return "\n".join(ln.split("#", 1)[0] for ln in text.splitlines())


def strip_sv_comments(text: str) -> str:
    text = re.sub(r"/\*.*?\*/", "", text, flags=re.S)
    return "\n".join(ln.split("//", 1)[0] for ln in text.splitlines())


class Audit:
    def __init__(self) -> None:
        self.results: list[dict] = []

    def check(self, name: str, ok: bool, detail: str = "") -> bool:
        self.results.append({"check": name, "ok": bool(ok), "detail": detail})
        return ok

    @property
    def ok(self) -> bool:
        return all(r["ok"] for r in self.results)


def prop_cmds(text: str, prop: str, port: str) -> list[str]:
    """values of `set_property <prop> <value> [get_ports <port>]` (also -dict forms)."""
    vals = []
    for m in re.finditer(r"set_property\s+(-dict\s+\{([^}]*)\}|(\S+)\s+(\S+))\s+\[get_ports\s+\{?([^\]\}]+)\}?\]", text):
        ports = m.group(5).split()
        if port not in ports:
            continue
        if m.group(2) is not None:
            toks = m.group(2).split()
            for k, v in zip(toks[::2], toks[1::2]):
                if k.upper() == prop:
                    vals.append(v)
        elif m.group(3).upper() == prop:
            vals.append(m.group(4))
    return vals


def audit_board_xdcs(a: Audit) -> None:
    files = sorted((XDC / "board").glob("*.xdc"))
    a.check("board_xdc_count", len(files) == len(SKU_PART), f"{[f.name for f in files]}")
    seen = set()
    for f in files:
        raw = f.read_text()
        m = re.search(r"SKU:\s*(\S+)\s+part:\s*(\S+)", raw)
        sku, part = (m.group(1), m.group(2)) if m else (None, None)
        a.check(f"{f.name}:sku_part_header", m is not None and SKU_PART.get(sku) == part,
                f"header SKU={sku} part={part}, BOARD-001 expects {SKU_PART.get(sku)}")
        a.check(f"{f.name}:file_named_for_sku", sku is not None and sku in f.name, f"{f.name} vs {sku}")
        seen.add(sku)
        body = strip_comments(raw)
        pins = prop_cmds(body, "PACKAGE_PIN", CATTRIP_PORT)
        a.check(f"{f.name}:cattrip_pin_j18_once", pins == [CATTRIP_PIN], f"PACKAGE_PIN values {pins}")
        std = prop_cmds(body, "IOSTANDARD", CATTRIP_PORT)
        a.check(f"{f.name}:cattrip_iostandard", std == [CATTRIP_IOSTANDARD], f"IOSTANDARD values {std}")
        pull = prop_cmds(body, "PULLDOWN", CATTRIP_PORT)
        a.check(f"{f.name}:cattrip_pulldown", [p.upper() for p in pull] == ["TRUE"], f"PULLDOWN values {pull}")
        others = [m.group(0) for m in re.finditer(r"PACKAGE_PIN\s+J18\s+\[get_ports\s+\{?([^\]\}]+)\}?\]", body)
                  if CATTRIP_PORT not in m.group(1).split()]
        a.check(f"{f.name}:j18_single_port", not others, f"other ports on J18: {others}")
        a.check(f"{f.name}:flow_b_only_note", "Flow B" in raw and "static" in raw and "owns" in raw,
                "header must state Flow B only / static shell owns the pin under Flow A")
    a.check("board_xdc_skus", seen == set(SKU_PART), f"SKUs {sorted(s for s in seen if s)}")


def audit_single_owner(a: Audit) -> None:
    board = {p.resolve() for p in (XDC / "board").glob("*.xdc")}
    writes = re.compile(r"set_property\b[^\n]*\b(PACKAGE_PIN|LOC)\b[^\n]*get_ports"
                        r"|set_property\b[^\n]*get_ports\s+\{?[^\]]*\b" + CATTRIP_PORT + r"\b"
                        r"|\bJ18\b")
    offenders = []
    for p in sorted(FPGA.rglob("*")):
        if not p.is_file() or p.suffix.lower() not in (".xdc", ".tcl") or p.resolve() in board:
            continue
        if writes.search(strip_comments(p.read_text(errors="replace"))):
            offenders.append(str(p.relative_to(FPGA.parent)))
    a.check("cattrip_single_owner", not offenders, f"pin / CATTRIP constraints outside board XDCs: {offenders}")
    for name in KERNEL_XDCS:
        body = strip_comments((XDC / name).read_text())
        a.check(f"{name}:no_pin_constraints", "PACKAGE_PIN" not in body and CATTRIP_PORT not in body,
                "Flow A kernel XDC must not place pins or drive HBM_CATTRIP_LS")


def audit_rtl(a: Audit) -> None:
    src = strip_sv_comments((RTL / "cf_u50_cattrip_safe.sv").read_text())
    has_ip = re.search(r"if\s*\(\s*HAS_HBM_IP\s*\)\s*begin\s*:\s*\w+(.*?)\bend\s+else\s+begin\s*:\s*\w+(.*?)\bend\b", src, re.S)
    a.check("rtl_cattrip_generate_branches", has_ip is not None, "if (HAS_HBM_IP) ... else ... generate")
    if has_ip:
        on, off = has_ip.group(1), has_ip.group(2)
        a.check("rtl_cattrip_or_with_hbm_ip",
                re.search(r"assign\s+hbm_cattrip_ls\s*=\s*dram_0_stat_cattrip\s*\|\s*dram_1_stat_cattrip\s*;", on) is not None
                or re.search(r"assign\s+hbm_cattrip_ls\s*=\s*dram_1_stat_cattrip\s*\|\s*dram_0_stat_cattrip\s*;", on) is not None,
                "HAS_HBM_IP=1: HBM_CATTRIP_LS = DRAM_0_STAT_CATTRIP | DRAM_1_STAT_CATTRIP")
        a.check("rtl_cattrip_low_without_hbm_ip",
                re.search(r"assign\s+hbm_cattrip_ls\s*=\s*1'b0\s*;", off) is not None, "HAS_HBM_IP=0: driven 1'b0")
    a.check("rtl_cattrip_never_z", not re.search(r"'[bB]?[zZ]|1'bz|tri\b|inout\b", src), "no Z / tristate / inout")
    a.check("rtl_cattrip_output_logic", re.search(r"output\s+logic\s+hbm_cattrip_ls", src) is not None, "output logic")
    top = strip_sv_comments((RTL / "board" / "cf_u50_flowb_safe_top.sv").read_text())
    a.check("rtl_flowb_top_drives_pin",
            re.search(r"cf_u50_cattrip_safe\s*#\s*\(\s*\.HAS_HBM_IP\s*\(\s*1'b0\s*\)\s*\)", top) is not None
            and re.search(r"\.hbm_cattrip_ls\s*\(\s*HBM_CATTRIP_LS\s*\)", top) is not None,
            "Flow B safe top: HBM_CATTRIP_LS from cf_u50_cattrip_safe with HAS_HBM_IP=0")
    shell = strip_sv_comments((RTL / "cf_u50_shell_top.sv").read_text())
    a.check("rtl_shell_exports_cattrip",
            re.search(r"cf_u50_cattrip_safe\s*#\s*\(\s*\.HAS_HBM_IP\s*\(\s*HAS_HBM_IP\s*\)\s*\)", shell) is not None
            and re.search(r"assign\s+hbm_cattrip_ls\s*=\s*cattrip_any\s*;", shell) is not None,
            "shell top: hbm_cattrip_ls driven by cf_u50_cattrip_safe")
    sync = strip_sv_comments((RTL / "cf_u50_sync.sv").read_text())
    a.check("rtl_sync_async_reg", '(* ASYNC_REG = "TRUE" *)' in (RTL / "cf_u50_sync.sv").read_text()
            and "sync_q" in sync, "cf_u50_sync stages carry ASYNC_REG")


def audit_timing_xdcs(a: Audit) -> None:
    timing = strip_comments((XDC / "u50_kernel_timing.xdc").read_text())
    top = strip_sv_comments((RTL / "cf_u50_shell_top.sv").read_text())
    clk_ports = re.findall(r"input\s+logic\s+(\w*clk\w*)\s*,", top)
    clocks = {port: float(period) for _, period, port in
              re.findall(r"create_clock\s+-name\s+(\S+)\s+-period\s+([\d.]+)\s+\[get_ports\s+(\w+)\]", timing)}
    a.check("timing_clock_ports_constrained", bool(clk_ports) and all(p in clocks for p in clk_ports),
            f"clock ports {clk_ports}, create_clock on {sorted(clocks)}")
    a.check("timing_clock_period_positive", all(v > 0 for v in clocks.values()), f"{clocks}")
    vclk = re.search(r"create_clock\s+-name\s+(\w+)\s+-period\s+[\d.]+\s*$", timing, re.M)
    a.check("timing_async_inputs_virtual_clock",
            vclk is not None
            and re.search(rf"set_input_delay\s+-clock\s+{vclk.group(1)}\s+[\d.]+\s+\[get_ports\s+\{{hbm_cal_done\s+"
                          r"dram_0_stat_cattrip\s+dram_1_stat_cattrip\}\]", timing) is not None
            and re.search(rf"set_clock_groups\s+-asynchronous\s+-group\s+\[get_clocks\s+ap_clk\]\s+-group\s+"
                          rf"\[get_clocks\s+{vclk.group(1)}\]", timing) is not None,
            "asynchronous HBM status inputs: explicit virtual clock, asynchronous clock group to ap_clk")
    a.check("timing_cattrip_pin_unclocked", re.search(r"set_false_path\s+-to\s+\[get_ports\s+hbm_cattrip_ls\]", timing)
            is not None, "combinational CATTRIP pin driver excluded from timing")
    a.check("timing_io_delays", "set_input_delay" in timing and "set_output_delay" in timing, "I/O delays on synchronous ports")
    cdc = strip_comments((XDC / "u50_cdc.xdc").read_text())
    a.check("cdc_async_reg_xdc", re.search(r"set_property\s+ASYNC_REG\s+TRUE", cdc) is not None, "ASYNC_REG on synchronizers")
    pb = strip_comments((XDC / "u50_slr_pblocks.xdc").read_text())
    for blk, slr in (("pblock_slr0", "SLR0"), ("pblock_slr1", "SLR1")):
        a.check(f"pblock_{slr}", re.search(rf"resize_pblock\s+\[get_pblocks\s+{blk}\]\s+-add\s+{slr}\b", pb) is not None,
                f"{blk} covers {slr}")
    a.check("pblock_guest_in_slr1", re.search(r"pblock_slr1\]\s+\[get_cells\s+\{[^}]*u_slr_guest[^}]*\}", pb) is not None,
            "guest-side register slice in SLR1")
    a.check("pblock_hbm_side_in_slr0", re.search(r"pblock_slr0\]\s+\[get_cells\s+\{[^}]*u_guard[^}]*u_slr_hbm[^}]*\}", pb) is not None,
            "guard and HBM-side register slice in SLR0 (HBM attached to SLR0)")


def audit_facts(a: Audit, paths: list[str]) -> None:
    for p in paths:
        f = json.loads(Path(p).read_text())
        tag = f"facts[{f.get('part')}]"
        a.check(f"{tag}:pin", f.get("package_pin") == CATTRIP_PIN, f"PACKAGE_PIN {f.get('package_pin')}")
        a.check(f"{tag}:fixed", str(f.get("is_fixed")) in ("1", "true", "True"), f"IS_LOC_FIXED {f.get('is_fixed')}")
        a.check(f"{tag}:pulldown", f.get("pulltype") == "PULLDOWN", f"PULLTYPE {f.get('pulltype')}")
        a.check(f"{tag}:driven_low", f.get("driver_buffers") == 1 and f.get("driver_input") == "GND",
                f"{f.get('driver_buffers')} output buffer(s), input {f.get('driver_input')}")
        a.check(f"{tag}:drc", f.get("drc_errors_or_critical") == 0, f"{f.get('drc_errors_or_critical')} DRC errors / critical")
        a.check(f"{tag}:bank_1v8_capable", f.get("bank_type") in ("BT_HIGH_PERFORMANCE", "HIGH_PERFORMANCE", "HP"),
                f"bank {f.get('bank')} type {f.get('bank_type')} with IOSTANDARD {f.get('iostandard')}")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--facts", action="append", default=[], help="board_xdc_facts.json from audit_board_xdc.tcl")
    ap.add_argument("--json", help="write the audit result as JSON")
    ap.add_argument("--root", help="audit another copy of fpga/u50 (tests use mutated copies)")
    args = ap.parse_args()
    if args.root:
        global U50, XDC, RTL, FPGA
        U50 = Path(args.root).resolve()
        XDC, RTL, FPGA = U50 / "xdc", U50 / "rtl", U50.parent
    a = Audit()
    audit_board_xdcs(a)
    audit_single_owner(a)
    audit_rtl(a)
    audit_timing_xdcs(a)
    audit_facts(a, args.facts)
    for r in a.results:
        print(f"{'PASS' if r['ok'] else 'FAIL'} {r['check']}" + ("" if r["ok"] else f": {r['detail']}"))
    if args.json:
        Path(args.json).write_text(json.dumps({"ok": a.ok, "checks": a.results}, indent=2) + "\n")
    print(f"audit_xdc_cattrip: {'PASS' if a.ok else 'FAIL'} ({sum(r['ok'] for r in a.results)}/{len(a.results)} checks)")
    return 0 if a.ok else 1


if __name__ == "__main__":
    sys.exit(main())
