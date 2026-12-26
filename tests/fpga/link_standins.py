"""Stand-ins for the two tools of a platform link: a v++ that writes the .xclbin, its clock list and a routed checkpoint, and a
Vivado that answers signoff_link.tcl with the committed route reports of the shell-only build.  Nothing real is linked."""
from __future__ import annotations

import json
import pathlib
import sys
import zipfile

import fpga_harness as h

sys.path.insert(0, str(h.U50 / "scripts"))
import run_u50_flow as flow  # noqa: E402  (the module object that link_u50 and run_u50_soc use)

CLOCKS = "Clocks\n------\n   Name:      DATA_CLK\n   Index:     0\n   Type:      DATA\n   Frequency: 50 MHz\n"
FACTS = {"black_boxes": 0, "unrouted_nets": 0, "kernel_cell": "level0_i/ulp/cacheflex_top", "part": "xcu50-fsvh2104-2-e",
         "kernel_clocks": ["clk_kernel_00"], "kernel_clock_periods_ns": [20.0], "cdc_findings": 0, "cdc_design_findings": 0,
         "vivado_version": "2025.1"}
# stops at a step when told to; a kernel that says BROKEN is not linked
VPP = r'''#!/bin/bash
here="$(dirname "$0")"
[ -x "$XILINX_VITIS/bin/v++" ] && [ -n "$XILINX_VIVADO" ] || { echo "ERROR: [v++ 84-3] Invalid Environment"; exit 1; }
echo "$*" >> "$here/calls"
while [ $# -gt 1 ]; do case "$1" in -o) out="$2";; --to_step) stop=1;; --temp_dir) tmp="$2";; esac; shift; done
grep -q BROKEN "$1" && { echo "ERROR: [v++ 60-1] broken"; exit 1; }
[ -n "$stop" ] && exit 0
impl="$tmp/link/vivado/vpl/prj/prj.runs/impl_1"
mkdir -p "$impl" && echo routed > "$impl/level0_wrapper_routed.dcp"
[ -f "$here/log" ] && cat "$here/log"
cp "$1" "$out" && cp "$here/clocks" "$out.info"
'''
VIVADO = r'''#!/bin/bash
here="$(dirname "$0")"
echo "$*" >> "$here/calls"
while [ $# -gt 0 ]; do case "$1" in out=*) out="${1#out=}";; -log) log="$2"; shift;; esac; shift; done
echo "stand-in" > "$log"
cp "$here"/reports/* "$out/"
[ ! -f "$here/fail" ]
'''


def xsa(path: pathlib.Path) -> None:
    """the hw.xsa of a platform with both copies of the clock adapter, as in xilinx_u50_gen3x16_xdma_5_202210_1"""
    with zipfile.ZipFile(path, "w") as z:
        for d, xml, hdl in (("ii_infra_ipdefs", "<old/>", "`pragma protect begin_protected\n"),
                            ("other_ipdefs", "<new/>", "assign clk_out=clk_in;")):
            z.writestr(f"iprepo/ipdefs/{d}/clk_metadata_adapter_v1_0/component.xml", xml)
            z.writestr(f"iprepo/ipdefs/{d}/clk_metadata_adapter_v1_0/hdl/a.v", hdl)


def make(tmp_path, monkeypatch, kernels=()) -> pathlib.Path:
    """a U50 platform, a complete Vitis and a Vivado, all found the way the real ones are; and packaged kernels"""
    vitis, vivado = tmp_path / "tools/Vitis", tmp_path / "tools/Vivado"
    for d, name, text in ((vitis, "v++", VPP), (vivado, "vivado", VIVADO)):
        (d / "bin").mkdir(parents=True)
        (d / "bin" / name).write_text(text)
        (d / "bin" / name).chmod(0o755)
    (vitis / "bin/clocks").write_text(CLOCKS)
    (vitis / "scripts/xsd").mkdir(parents=True)
    (vitis / "scripts/xsd/k2f.xsl").write_text("<xsl/>")
    rep = vivado / "bin/reports"
    rep.mkdir()
    route = sorted((h.U50 / "evidence").glob("*/*/u50-shell-stub-vlen128/route/reports"))[-1]
    for name in ("timing_summary", "check_timing", "cdc", "clocks", "route_status", "drc", "utilization", "utilization_slr"):
        (rep / f"{name}_routed.rpt").write_bytes((route / f"{name}_routed.rpt").read_bytes())
    for new, old in (("timing_summary_kernel", "timing_summary"), ("cdc_design", "cdc"), ("utilization_kernel", "utilization"),
                     ("utilization_slr_design", "utilization_slr")):
        (rep / f"{new}_routed.rpt").write_bytes((rep / f"{old}_routed.rpt").read_bytes())
    (rep / "facts_routed.json").write_text(json.dumps(FACTS))
    (rep / "cacheflex_top_routed_funcsim.v").write_text("// netlist stand-in\n")
    tools = flow.host_tools()
    tools["vivado"] = dict(tools["vivado"], path=str(vivado / "bin/vivado"))
    tools["vitis_rtl_link"] = {"ok": True, "installation": str(vitis)}
    monkeypatch.setattr(flow, "host_tools", lambda: tools)
    monkeypatch.setenv("TMPDIR", str(tmp_path))
    xpfm = tmp_path / "platforms" / flow.SHELL / f"{flow.SHELL}.xpfm"
    (xpfm.parent / "hw").mkdir(parents=True)
    xpfm.write_text("<platform/>")
    (xpfm.parent / "hw/hw.xsa").write_text("xsa")
    monkeypatch.setenv("PLATFORM_REPO_PATHS", str(xpfm.parents[1]))
    for pid in kernels:
        k = tmp_path / "kernels" / pid
        k.mkdir(parents=True)
        (k / "cacheflex_top.xo").write_text(pid)
        (k / "link.cfg").write_text(CONFIG)
    return tmp_path


CONFIG = "[connectivity]\nnk=cacheflex_top:1:cacheflex_top\n[clock]\nfreqHz=50000000:cacheflex_top.ap_clk\n"


# what tcl/audit_link_cattrip.tcl read from the routed design of U50CacheFlexVLEN128, long cell names shortened
CATTRIP_FACTS = {
    "kernel_cell": "level0_i/ulp/cacheflex_top/inst", "reconfigurable_cells": ["level0_i/ulp"], "port": "io_hbm_cattrip_00[0]",
    "ports_on_pin": 1, "package_pin": "J18", "bank": "68", "slr": "SLR1", "direction": "OUT", "iostandard": "LVCMOS18",
    "pulltype": "", "pad_buffers": [{"cell": "io_hbm_cattrip_00_OBUF[0]_inst", "ref": "OBUF", "tristate_pins": []}],
    "pad_drivers": ["FDRE level0_i/ii_level0_pipe/q_i_reg[0]"], "cells_traced": 5, "cells_in_kernel": [],
    "register_sources": ["HBM_SNGLBLI_INTF_APB level0_i/ulp/hmss_0/APB_INST", "FDRE level0_i/ii_level0_pipe/rst_reg"],
    "hbm_output_pins": ["level0_i/ulp/hmss_0/APB_INST/CATTRIP_PIPE"]}
