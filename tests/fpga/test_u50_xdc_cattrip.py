"""HBM_CATTRIP_LS safety and XDC templates (U50_FPGA_HOST_SPEC.md BOARD-001, BOARD-007..010; VERIFICATION_SPEC.md
U50-B02/B03 static half, U50-P01..P07 CATTRIP/XDC audit):

* fpga/u50/scripts/audit_xdc_cattrip.py passes on the repository: one board XDC per SKU with the right Vivado
  part, J18 HBM_CATTRIP_LS with IOSTANDARD + PULLDOWN, a single owner of the pin (no Flow A kernel XDC
  touches it), the RTL ORs the HBM IP trips or drives the pin Low (never floating), every clock is
  constrained (ap_clk + the asynchronous HBM-status virtual clock), ASYNC_REG and SLR0 / SLR1 pblocks;
* the audit fails closed on each kind of mutation;
* when the board XDCs have been placed by Vivado (fpga/u50/evidence board-xdc facts), J18 is fixed, pulled
  down, driven by an output buffer from constant 0, DRC-clean on both XCU50-FSVH2104-2-E and -2LV-E.
"""

import json
import shutil

import pytest

import fpga_harness as h

AUDIT = h.SCRIPTS / "audit_xdc_cattrip.py"


def test_audit_passes_on_repository():
    r = h.run_py([AUDIT])
    assert r.returncode == 0, r.stdout + r.stderr
    assert "audit_xdc_cattrip: PASS" in r.stdout


def _mutate(tmp_path, rel, old, new, append=False):
    root = tmp_path / "fpga"
    shutil.copytree(h.U50, root / "u50", ignore=shutil.ignore_patterns("evidence"))
    p = root / "u50" / rel
    text = p.read_text()
    if append:
        text += new
    else:
        assert old in text, (rel, old)
        text = text.replace(old, new)
    p.write_text(text)
    return root / "u50"


MUTATIONS = [
    ("floating_without_hbm_ip", "rtl/cf_u50_cattrip_safe.sv", "assign hbm_cattrip_ls = 1'b0;",
     "assign hbm_cattrip_ls = 1'bz;", False, "rtl_cattrip_low_without_hbm_ip"),
    ("no_or_with_hbm_ip", "rtl/cf_u50_cattrip_safe.sv", "dram_0_stat_cattrip | dram_1_stat_cattrip",
     "dram_0_stat_cattrip", False, "rtl_cattrip_or_with_hbm_ip"),
    ("second_owner_in_kernel_xdc", "xdc/u50_kernel_timing.xdc", None,
     "\nset_property PACKAGE_PIN J18 [get_ports hbm_cattrip_ls]\n", True, "cattrip_single_owner"),
    ("lv_part_swapped", "xdc/board/u50lv_A-U50-P00G-LV-G.xdc", "XCU50-FSVH2104-2LV-E", "XCU50-FSVH2104-2-E",
     False, "u50lv_A-U50-P00G-LV-G.xdc:sku_part_header"),
    ("wrong_pin", "xdc/board/u50_A-U50-P00G-PQ-G.xdc", "PACKAGE_PIN J18", "PACKAGE_PIN K18", False,
     "u50_A-U50-P00G-PQ-G.xdc:cattrip_pin_j18_once"),
    ("wrong_iostandard", "xdc/board/u50_A-U50-P00G-PQ-G.xdc", "IOSTANDARD LVCMOS18 [get_ports HBM_CATTRIP_LS]",
     "IOSTANDARD LVCMOS12 [get_ports HBM_CATTRIP_LS]", False, "u50_A-U50-P00G-PQ-G.xdc:cattrip_iostandard"),
    ("pullup_not_pulldown", "xdc/board/u50lv_A-U50-P00G-LV-G.xdc", "set_property PULLDOWN TRUE [get_ports HBM_CATTRIP_LS]",
     "set_property PULLUP TRUE [get_ports HBM_CATTRIP_LS]", False, "u50lv_A-U50-P00G-LV-G.xdc:cattrip_pulldown"),
    ("no_pulldown", "xdc/board/u50_A-U50-P00G-PQ-G.xdc", "set_property PULLDOWN TRUE [get_ports HBM_CATTRIP_LS]",
     "", False, "u50_A-U50-P00G-PQ-G.xdc:cattrip_pulldown"),
    ("another_port_on_j18", "xdc/board/u50_A-U50-P00G-PQ-G.xdc", None,
     "\nset_property PACKAGE_PIN J18 [get_ports OTHER_SIGNAL]\n", True, "u50_A-U50-P00G-PQ-G.xdc:j18_single_port"),
    ("unclocked_async_inputs", "xdc/u50_kernel_timing.xdc",
     "set_clock_groups -asynchronous -group [get_clocks ap_clk] -group [get_clocks hbm_status_vclk]", "",
     False, "timing_async_inputs_virtual_clock"),
    ("missing_kernel_clock", "xdc/u50_kernel_timing.xdc", "create_clock -name ap_clk -period 3.333 [get_ports ap_clk]",
     "", False, "timing_clock_ports_constrained"),
    ("guest_not_in_slr1", "xdc/u50_slr_pblocks.xdc", "[get_cells {u_slr_guest u_xreg_to_guest g_guest_stub.u_guest}]",
     "[get_cells {u_xreg_to_guest g_guest_stub.u_guest}]", False, "pblock_guest_in_slr1"),
    ("no_async_reg", "xdc/u50_cdc.xdc", "set_property ASYNC_REG TRUE", "set_property DONT_TOUCH TRUE", False,
     "cdc_async_reg_xdc"),
]


@pytest.mark.parametrize("name,rel,old,new,append,check", MUTATIONS, ids=[m[0] for m in MUTATIONS])
def test_audit_fails_closed(tmp_path, name, rel, old, new, append, check):
    root = _mutate(tmp_path, rel, old, new, append)
    r = h.run_py([AUDIT, "--root", root, "--json", tmp_path / "a.json"])
    assert r.returncode == 1, r.stdout
    failed = {c["check"] for c in json.loads((tmp_path / "a.json").read_text())["checks"] if not c["ok"]}
    assert check in failed, (failed, r.stdout)


def _placed_facts():
    return sorted(h.EVIDENCE.rglob("board-xdc/*/board_xdc_facts.json")) if h.EVIDENCE.is_dir() else []


def test_board_xdcs_placed_on_both_parts():
    facts = _placed_facts()
    assert facts, "no Vivado board-xdc evidence under fpga/u50/evidence (run run_u50_flow.py board-xdc)"
    latest = facts[-2:] if len(facts) >= 2 else facts
    parts = {json.loads(f.read_text())["part"].lower() for f in latest}  # Vivado reports "...-2LV-e"
    assert parts == {"xcu50-fsvh2104-2-e", "xcu50-fsvh2104-2lv-e"}, parts
    r = h.run_py([AUDIT] + sum([["--facts", f] for f in latest], []))
    assert r.returncode == 0, r.stdout
    for f in latest:
        d = json.loads(f.read_text())
        assert d["package_pin"] == "J18" and d["pulltype"] == "PULLDOWN" and d["driver_input"] == "GND", d
        assert d["bank"] == "68" and d["drc_errors_or_critical"] == 0, d
