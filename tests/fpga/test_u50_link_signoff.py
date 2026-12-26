"""BUILD-07b: what the receipt of a platform link accepts.  A stand-in v++ and Vivado (link_standins.py) produce the files of a
link, link_u50.py and run_u50_soc.py run unchanged; the receipts of the real links are in results/phase4."""
from __future__ import annotations

import json
import re
import zipfile
from collections import OrderedDict

import pytest

import link_standins as si
from test_u50_soc import _soc_receipts, _soc_work

import audit_link_cattrip  # noqa: E402  (link_standins put the scripts directory on sys.path)
import cattrip_gate  # noqa: E402  (audit_link_cattrip put the board directory on sys.path)
import link_signoff  # noqa: E402
import link_u50  # noqa: E402
import run_u50_soc  # noqa: E402

flow, PID = si.flow, "OcelotReference128"


@pytest.fixture
def build(tmp_path, monkeypatch):
    """a finished out-of-context build of BL 128 at 50 MHz with its packaged kernel, and the tools of a platform link"""
    si.make(tmp_path, monkeypatch)
    wd, _ = _soc_work(tmp_path, monkeypatch, "bl", 128, 20.0)
    for f in ("facts_synth.json", "facts_routed.json"):       # the borrowed shell reports were made at 300 MHz
        edit(wd / f, "ap_clk=3.333", "ap_clk=20.000")
    man, xo = json.loads((wd / "soc_manifest.json").read_text()), wd / "xo"
    xo.mkdir()
    (xo / "cacheflex_top.xo").write_text("kernel\n")
    (xo / "link.cfg").write_text(si.CONFIG)
    ours = [flow.ROOT / p for p in run_u50_soc.shell_sources()]
    (xo / "xo.json").write_text(json.dumps({
        "xo": str(xo / "cacheflex_top.xo"), "sha256": flow.sha256_file(xo / "cacheflex_top.xo"), "bytes": 7,
        "export_sha256": man["export_sha256"], "link_cfg_sha256": flow.sha256_file(xo / "link.cfg"),
        "sources": {p.name: flow.sha256_file(p) for p in ours}}))
    return tmp_path, monkeypatch, wd


def link(b, **kw) -> int:
    return link_u50.link_one(b[2] / "xo", b[2] / "xo", PID, **kw)


def gate(b) -> dict:
    return _soc_receipts(b[0], b[1], "bl")[1]


def edit(p, a: str, b: str, count: int = 1) -> None:
    s = p.read_text()
    assert a in s, (p, a)
    p.write_text(s.replace(a, b, count))


def rejson(p, change) -> None:
    d = json.loads(p.read_text())
    change(d)
    p.write_text(json.dumps(d))


def test_a_finished_and_clean_link_passes(build):
    assert link(build) == 0
    got = gate(build)
    r = got["BUILD-07b"]
    c, fp = r["config"], r["measurements"]["fpga"]
    assert (r["status"], r["blockers"], fp["fpga_category"], fp["status_reasons"]) == ("PASS", [], "FPGA_TIMING_PASS", [])
    assert (c["build_scope"], c["platform_blocker"], c["ooc_clock_xdc"]) == ("platform_linked", None, None)
    assert fp["stated_clock_mhz"] == 50.0 and fp["xclbin_clocks_mhz"] == [["DATA_CLK", 50.0]] and fp["cdc_clean"] is True
    assert fp["wns_ns"] >= 0 and fp["tns_ns"] >= 0 and fp["timing_signoff"]["met"] and "capacity" not in fp
    art = {a["kind"]: a for a in r["artifacts"]}
    by_name = {a["path"].split("/")[-1]: a["sha256"] for a in r["artifacts"]}
    xo = build[2] / "xo"
    xpfm = flow.u50_platform()
    for p in (xo / "cacheflex_top.xo", xo / "link.cfg", xpfm, xpfm.parent / "hw/hw.xsa", xo / f"{PID}.xclbin"):
        assert by_name[p.name] == flow.sha256_file(p), p
    assert art["bitstream"]["path"] == str(xo / f"{PID}.xclbin") and r["execution"]["argv"][1] == "--link"
    # with nothing missing on this host, the out-of-context receipts name no platform blocker either
    assert got["BUILD-07a"]["status"] == "PASS" and got["BUILD-07a"]["config"]["platform_blocker"] is None


REPORTS = "tools/Vivado/bin/reports"


def test_crossings_inside_the_platform_are_archived_and_not_judged(build):
    (build[0] / REPORTS / "cdc_design_routed.rpt").open("a").write("CDC-1  Critical  3  1-bit unknown CDC circuitry\n")
    _facts(build[0], cdc_design_findings=3)
    assert link(build) == 0
    r = gate(build)["BUILD-07b"]
    fp = r["measurements"]["fpga"]
    assert r["status"] == "PASS" and fp["cdc_shell_included"]["critical"] == 3 and fp["cdc"]["critical"] == 0
    assert {"cdc_routed.rpt", "cdc_design_routed.rpt"} <= {a["path"].split("/")[-1] for a in r["artifacts"]}


# what Vivado 2025.1 writes about a kernel that has no path to another clock: the heading and no sentence
NO_CROSSING = "CDC Report\n\nID  Severity  Count  Description\n--  --------  -----  -----------\n\n"


def test_a_kernel_without_any_crossing_is_clean(build):
    (build[0] / REPORTS / "cdc_routed.rpt").write_text(NO_CROSSING)
    assert link(build) == 0
    fp = gate(build)["BUILD-07b"]["measurements"]["fpga"]
    assert fp["cdc_clean"] and fp["cdc"] == {"critical": 0, "warning": 0, "info": 0, "rules": {}}


def two_clocks(kernel: str, other: str) -> str:
    row = "   Name:      %s\n   Type:      %s\n   Default Freq:   300 MHz\n   Achieved Freq:  %s MHz\n\n"
    return "Clocks\n" + row % ("KERNEL_CLK", "KERNEL", other) + row % ("ap_clk_00", "DATA", kernel)


# what is changed before the link runs -> what the receipt says
BEFORE = {
    "negative setup slack": (lambda t: _slack(t, 0, "-0.120"), "wns_ns = -0.12"),
    "negative total slack": (lambda t: _slack(t, 1, "-3.500"), "tns_ns = -3.5"),
    "negative hold slack": (lambda t: _slack(t, 4, "-0.010"), "whs_ns = -0.01"),
    "negative total hold slack": (lambda t: _slack(t, 5, "-0.020"), "ths_ns = -0.02"),
    "negative pulse width slack": (lambda t: _slack(t, 8, "-0.030"), "wpws_ns = -0.03"),
    "negative total pulse width slack": (lambda t: _slack(t, 9, "-0.040"), "tpws_ns = -0.04"),
    "dirty CDC": (lambda t: (t / REPORTS / "cdc_routed.rpt").open("a").write(
        "CDC-1  Critical  3  1-bit unknown CDC circuitry\n"), "report_cdc of the kernel is not clean"),
    "CDC warning": (lambda t: (t / REPORTS / "cdc_routed.rpt").open("a").write(
        "CDC-2  Warning  1  1-bit synchronized with missing ASYNC_REG property\n"), "report_cdc of the kernel is not clean"),
    "empty CDC report": (lambda t: (t / REPORTS / "cdc_routed.rpt").write_text("CDC Report\n\n"), "missing or unreadable"),
    "CDC report cut off below its heading": (lambda t: [(t / REPORTS / "cdc_routed.rpt").write_text(NO_CROSSING),
                                                        _facts(t, cdc_findings=1)], "lists 0 findings, Vivado counted 1"),
    "CDC findings not counted": (lambda t: _facts(t, cdc_findings=None), "lists 0 findings, Vivado counted None"),
    "CDC report of the whole design cut off": (lambda t: _facts(t, cdc_design_findings=2939), "lists 0 findings, Vivado counted 2939"),
    "no CDC report": (lambda t: (t / REPORTS / "cdc_routed.rpt").unlink(), "missing or unreadable"),
    "no CDC report of the whole design": (lambda t: (t / REPORTS / "cdc_design_routed.rpt").unlink(),
                                          "report_cdc of the whole design is missing or unreadable"),
    "empty CDC report of the whole design": (lambda t: (t / REPORTS / "cdc_design_routed.rpt").write_text("CDC Report\n\n"),
                                             "report_cdc of the whole design is missing or unreadable"),
    "only the kernel clock is low": (lambda t: (t / "tools/Vitis/bin/clocks").write_text(two_clocks("41.7", "300")),
                                     "ap_clk_00 of the .xclbin runs at 41.7 MHz"),
    "no clock in the xclbin": (lambda t: (t / "tools/Vitis/bin/clocks").write_text("Clocks\n"), "are not known"),
    "v++ says it lowered a clock": (lambda t: (t / "tools/Vitis/bin/log").write_text(
        "WARNING: [VPL 60-732] Link warning: One or more timing paths failed timing targeting 50 MHz for kernel clock 'x'. "
        "The frequency is being automatically changed to 41.7 MHz to enable proper functionality\n"), "v++ lowered a clock"),
    "slow ap_clk in the design": (lambda t: _facts(t, kernel_clock_periods_ns=[24.0]), "ap_clk of the routed design runs at 41.6667"),
    "ap_clk without a clock": (lambda t: _facts(t, kernel_clocks=[], kernel_clock_periods_ns=[]), "run on 0 clocks"),
    "unrouted net": (lambda t: _facts(t, unrouted_nets=1), "unrouted_nets = 1"),
    "black box": (lambda t: _facts(t, black_boxes=2), "black_boxes = 2"),
    "another part": (lambda t: _facts(t, part="xcu280-fsvh2892-2L-e"), "not an Alveo U50"),
    "endpoint without a clock": (lambda t: edit(t / REPORTS / "check_timing_routed.rpt", "no_clock (0)", "no_clock (4)", -1),
                                 "check_timing no_clock = 4"),
    "unconstrained endpoint": (lambda t: edit(t / REPORTS / "check_timing_routed.rpt", "unconstrained_internal_endpoints (0)",
                                              "unconstrained_internal_endpoints (2)", -1),
                               "check_timing unconstrained_internal_endpoints = 2"),
    "no timing report": (lambda t: (t / REPORTS / "timing_summary_routed.rpt").unlink(), "wns_ns = None"),
    "no netlist": (lambda t: (t / REPORTS / "cacheflex_top_routed_funcsim.v").unlink(), "no netlist"),
    "the sign-off crashed": (lambda t: (t / "tools/Vivado/bin/fail").write_text(""), "sign-off reports of this link are missing"),
}


def _slack(t, column: int, value: str) -> None:
    p = t / REPORTS / "timing_summary_routed.rpt"
    lines = p.read_text().splitlines(keepends=True)
    i = next(i for i, ln in enumerate(lines) if ln.strip().startswith("WNS(ns)")) + 2
    cells = lines[i].split()
    cells[column] = value
    lines[i] = "  ".join(cells) + "\n"
    p.write_text("".join(lines))


def _facts(t, **new) -> None:
    rejson(t / REPORTS / "facts_routed.json", lambda d: d.update(new))


@pytest.mark.parametrize("what", BEFORE)
def test_a_link_with_a_defect_fails(build, what):
    change, says = BEFORE[what]
    change(build[0])
    assert link(build) == 1
    got = gate(build)
    r = got["BUILD-07b"]
    fp = r["measurements"]["fpga"]
    assert r["status"] == "FAIL" and not r["blockers"] and fp["fpga_category"] is None, what
    assert says in "; ".join(fp["status_reasons"]), fp["status_reasons"]
    assert got["BUILD-07a"]["status"] == "PASS"         # out of context everything is as before, and nothing of it is used here
    if what == "no timing report":
        assert fp["wns_ns"] is None and not fp["timing_signoff"]["met"]


# what is changed after a clean link
def _forget(name):
    def change(d):
        rec, so = d / "link.json", d / "signoff/signoff.json"
        rejson(rec, lambda k: k["inputs"].pop(name))
        rejson(so, lambda k: k.update(link_json_sha256=flow.sha256_file(rec)))
    return change


AFTER = {
    **{f"no digest of {n}": (_forget(n), f"no SHA-256 of {n}") for n in link_signoff.INPUTS if n != "cacheflex_top.xo"},
    "another xclbin": (lambda d: (d.parent / f"{PID}.xclbin").write_text("x"), "the .xclbin is missing or is not the one"),
    "another hw.xsa": (lambda d: (flow.u50_platform().parent / "hw/hw.xsa").write_text("x"), "hw.xsa is missing or is not the file"),
    "reports of another link": (lambda d: rejson(d / "link.json", lambda k: k.update(start_utc="2026-12-24T00:00:00Z")),
                                "sign-off reports of this link are missing"),
    "no sign-off": (lambda d: (d / "signoff/signoff.json").unlink(), "sign-off reports of this link are missing"),
    "another stated clock": (lambda d: rejson(d.parents[1] / "steps.json", lambda k: [x.update(period_ns=16.0) for x in k]),
                             "link.cfg states 50.0 MHz, the build of this profile 62.5 MHz"),
    "a kernel of other RTL": (lambda d: rejson(d.parent / "xo.json", lambda k: k["sources"].update(
        {next(iter(k["sources"])): "0" * 64})), "not packaged from the SoC export and shell RTL"),
}


@pytest.mark.parametrize("what", AFTER)
def test_a_link_that_changed_afterwards_fails(build, what):
    assert link(build) == 0
    change, says = AFTER[what]
    change(build[2] / f"xo/{PID}.link")
    r = gate(build)["BUILD-07b"]
    assert r["status"] == "FAIL" and says in "; ".join(r["measurements"]["fpga"]["status_reasons"]), r["measurements"]["fpga"]


def test_a_failed_link_is_a_fail_and_not_blocked(build):
    (build[2] / "xo/cacheflex_top.xo").write_text("BROKEN\n")
    rejson(build[2] / "xo/xo.json", lambda k: k.update(sha256=flow.sha256_file(build[2] / "xo/cacheflex_top.xo")))
    assert link(build) == 1
    r = gate(build)["BUILD-07b"]
    assert r["status"] == "FAIL" and "v++ --link did not finish: exit code 1" in r["measurements"]["fpga"]["status_reasons"]
    assert r["measurements"]["fpga"]["bitstream"]["sha256"] is None


def test_without_a_link_the_receipt_is_blocked(build):
    """a link that was stopped at a step, or none at all: nothing is judged.  This host has all that a link needs, so
    platform_blocker is null and blockers[] says that the link is missing"""
    for step in (None, "vpl.synth"):
        if step:
            assert link(build, to_step=step) == 0
        got = gate(build)
        r = got["BUILD-07b"]
        assert r["status"] == "BLOCKED" and "no finished v++ --link" in r["blockers"][0]["reason"]
        assert {x["config"]["platform_blocker"] for x in got.values()} == {None} and len(got) == 3
        assert (r["config"]["build_scope"], r["config"]["ooc_clock_xdc"]) == ("platform_linked", None)
        bitstream = r["measurements"]["fpga"]["bitstream"]
        assert bitstream.startswith("BLOCKED") and "no finished v++ --link" in bitstream
        assert got["BUILD-07a"]["measurements"]["fpga"]["bitstream"] == "see the BUILD-07b receipt of this profile"


@pytest.mark.parametrize("linked_by_it", [False, True])
def test_vitis_for_hls_blocks_and_names_the_missing_file(build, linked_by_it):
    """k2f.xsl missing: BUILD-07b is BLOCKED citing the file, also when that v++ was tried; the out-of-context PASS stays"""
    if linked_by_it:
        (build[2] / "xo/cacheflex_top.xo").write_text("BROKEN\n")
        assert link(build) == 1
    (build[0] / "tools/Vitis/scripts/xsd/k2f.xsl").unlink()
    got = gate(build)
    r = got["BUILD-07b"]
    assert r["status"] == "BLOCKED" and "scripts/xsd/k2f.xsl" in r["config"]["platform_blocker"]
    assert "scripts/xsd/k2f.xsl" in r["blockers"][0]["reason"] and "k2f.xsl" in r["blockers"][0]["evidence"]
    for t in ("BUILD-06", "BUILD-07a"):
        assert got[t]["status"] == "PASS" and "scripts/xsd/k2f.xsl" in got[t]["config"]["platform_blocker"]


@pytest.mark.parametrize("elsewhere", ["vitis", "platform"])
def test_a_link_with_tools_given_by_hand_shows_what_this_host_has(build, elsewhere):
    """--vitis / --platform name an installation that check_host.sh did not record: the host has it all the same, so none of the
    three receipts names a missing prerequisite.  Once it is gone they all do, whatever the link had shown"""
    tmp, monkeypatch, _ = build
    if elsewhere == "vitis":
        given = {"vitis": tmp / "tools/Vitis"}
        tools = dict(flow.host_tools(), vitis_rtl_link={"ok": True, "installation": str(tmp / "incomplete")})
        monkeypatch.setattr(flow, "host_tools", lambda: tools)
        needed, says = tmp / "tools/Vitis/scripts/xsd/k2f.xsl", "k2f.xsl"
    else:
        given = {"platform": flow.u50_platform()}
        monkeypatch.setattr(flow, "u50_platforms", lambda: [])
        needed, says = given["platform"], "is not installed"
    assert says in run_u50_soc.link_prerequisite()       # without a link nobody knows of the other one
    assert link(build, **given) == 0
    got = gate(build)
    assert {t: (r["status"], r["config"]["platform_blocker"]) for t, r in got.items()} == dict.fromkeys(
        ("BUILD-06", "BUILD-07a", "BUILD-07b"), ("PASS", None))
    assert not [a for t in ("BUILD-06", "BUILD-07a") for a in got[t]["artifacts"] if a["kind"] == "link_record"]
    needed.unlink()
    assert all(says in r["config"]["platform_blocker"] for r in gate(build).values())


def test_checkpoint_of_the_link(tmp_path):
    impl = tmp_path / "tmp/link/vivado/vpl/prj/prj.runs/impl_1"
    impl.mkdir(parents=True)
    assert link_signoff.checkpoint(tmp_path)[0] is None
    for name in ("top_placed.dcp", "top_routed.dcp"):
        (impl / name).write_text("")
    assert link_signoff.checkpoint(tmp_path)[0].name == "top_routed.dcp"
    (impl / "top_postroute_physopt.dcp").write_text("")       # the last step of the run is the design in the .xclbin
    assert link_signoff.checkpoint(tmp_path)[0].name == "top_postroute_physopt.dcp"
    (impl.parent / "impl_2").mkdir()
    (impl.parent / "impl_2/top_postroute_physopt.dcp").write_text("")
    assert link_signoff.checkpoint(tmp_path)[0] is None       # which of the two is in the .xclbin is not guessed


def test_signoff_script_reads_the_reports_it_writes():
    """every report that judge() reads or the receipt archives is written by signoff_link.tcl, and only with an explicit scope"""
    tcl = (flow.U50 / "tcl/signoff_link.tcl").read_text()
    for name, _, _ in link_signoff.REPORTS:
        assert f'"$out/{name}"' in tcl, name
    assert re.search(r'report_cdc -details -cells \$k -file "\$out/cdc_routed\.rpt"', tcl)
    assert re.search(r'^report_timing_summary -max_paths 10 -report_unconstrained -file "\$out/timing_summary_routed\.rpt"', tcl, re.M)


FACTS = si.CATTRIP_FACTS
T_LOW = {"pin": "x/T", "net_type": "GROUND", "inverted": False}


def _buf(ref, *tristate):
    return [{"cell": "x", "ref": ref, "tristate_pins": list(tristate)}]


@pytest.mark.parametrize("change", [
    {}, {"pulltype": "PULLDOWN"}, {"pulltype": "NONE"}, {"pad_buffers": _buf("OBUFT", T_LOW)},
    {"pad_buffers": _buf("OBUFT", {"pin": "x/T", "net_type": "POWER", "inverted": True})}], ids=str)
def test_cattrip_audit_of_a_link_accepts_the_shell_as_the_only_driver(change):
    assert all(audit_link_cattrip.judge({**FACTS, **change}).values())


PORT_CHECK, STD_CHECK, PULL_CHECK = "one_output_port_on_j18", "lvcmos18_in_bank_68_of_slr1", "pull_is_pulldown_or_unset"
BUFFER_CHECK, REGISTER_CHECK = "one_output_buffer_always_drives_the_pad", "one_register_of_the_static_shell_drives_it"
HBM_CHECK, KERNEL_CHECK = "the_register_samples_hbm_cattrip", "no_cell_of_the_kernel_on_the_way"


@pytest.mark.parametrize("change, check", [
    ({"package_pin": "K18"}, PORT_CHECK), ({"direction": "IN"}, PORT_CHECK), ({"direction": "INOUT"}, PORT_CHECK),
    ({"ports_on_pin": 0}, PORT_CHECK), ({"ports_on_pin": 2}, PORT_CHECK),
    ({"iostandard": "LVCMOS12"}, STD_CHECK), ({"iostandard": None}, STD_CHECK), ({"bank": "67"}, STD_CHECK), ({"slr": "SLR0"}, STD_CHECK),
    ({"pulltype": "PULLUP"}, PULL_CHECK), ({"pulltype": "KEEPER"}, PULL_CHECK), ({"pulltype": "PULLUP PULLDOWN"}, PULL_CHECK),
    ({"pulltype": None}, PULL_CHECK),
    ({"pad_buffers": []}, BUFFER_CHECK), ({"pad_buffers": _buf("OBUF") * 2}, BUFFER_CHECK), ({"pad_buffers": _buf("IOBUF", T_LOW)}, BUFFER_CHECK),
    ({"pad_buffers": _buf("OBUFT")}, BUFFER_CHECK), ({"pad_buffers": _buf("OBUFT", {**T_LOW, "net_type": "SIGNAL"})}, BUFFER_CHECK),
    ({"pad_buffers": _buf("OBUFT", {**T_LOW, "net_type": "POWER"})}, BUFFER_CHECK),
    ({"pad_buffers": _buf("OBUFT", {**T_LOW, "inverted": True})}, BUFFER_CHECK),
    ({"pad_drivers": []}, REGISTER_CHECK), ({"pad_drivers": FACTS["pad_drivers"] * 2}, REGISTER_CHECK),
    ({"pad_drivers": ["GND level0_i/GND"]}, REGISTER_CHECK),
    ({"pad_drivers": ["FDRE level0_i/ulp/cacheflex_top/inst/x_reg"]}, REGISTER_CHECK),
    ({"pad_drivers": ["FDRE level0_i/ulp/hmss_0/x_reg"]}, REGISTER_CHECK),          # user region, though not the kernel
    ({"reconfigurable_cells": []}, REGISTER_CHECK),                                 # static or not cannot be told
    ({"hbm_output_pins": []}, HBM_CHECK), ({"hbm_output_pins": ["level0_i/ulp/hmss_0/APB_INST/PRDATA[0]"]}, HBM_CHECK),
    ({"cells_in_kernel": ["level0_i/ulp/cacheflex_top/inst/lut"]}, KERNEL_CHECK), ({"cells_traced": 0}, KERNEL_CHECK)], ids=str)
def test_cattrip_audit_of_a_link_rejects(change, check):
    assert [k for k, ok in audit_link_cattrip.judge({**FACTS, **change}).items() if not ok] == [check]


def _audited_link(tmp_path, member="cacheflex_top/constraints/kernel.xdc", text="set_false_path -to [get_ports ap_clk]\n", **sha):
    d = tmp_path / "U50CacheFlexVLEN128.link"
    d.mkdir()
    (d / "kernel_clock.tcl").write_text(f"source {audit_link_cattrip.CLOCK_TCL}\n")
    (d / "link.cfg").write_text("[connectivity]\n")
    with zipfile.ZipFile(d / "cacheflex_top.xo", "w") as z:
        z.writestr(member, text)
    x = d.with_suffix(".xclbin")
    x.write_bytes(b"bitstream")
    (d / "link.json").write_text(json.dumps({
        "xclbin": {"path": str(x), "sha256": sha.get("xclbin") or flow.sha256_file(x)},
        "inputs": {n: sha.get(n) or flow.sha256_file(d / n) for n in ("cacheflex_top.xo", "link.cfg")},
        "kernel_clock_tcl": {"sha256": flow.sha256_file(audit_link_cattrip.CLOCK_TCL)}}))
    return d


def _failed(d, facts=FACTS, rc=0):
    e = audit_link_cattrip.entry(d, facts, rc, OrderedDict())
    covered = cattrip_gate.covered(json.loads(json.dumps(audit_link_cattrip.record([e]))))
    assert e["pass"] == (e["xclbin_sha256"] in covered)
    return e["pass"], [c for c, ok in e["checks"].items() if not ok]


def test_cattrip_audit_covers_the_digest_of_the_linked_xclbin(tmp_path):
    assert _failed(_audited_link(tmp_path)) == (True, [])


@pytest.mark.parametrize("kw", [
    {"text": "set_property PULLUP true [get_ports -of [get_package_pins J18]]\n"}, {"text": "set_property IOB TRUE [get_ports hbm_cattrip]\n"},
    {"member": "xgui/x.tcl", "text": "place_ports x J18\n"}, {"link.cfg": "0" * 64}, {"cacheflex_top.xo": "0" * 64}], ids=str)
def test_cattrip_audit_rejects_a_link_input_that_touches_the_pin(tmp_path, kw):
    assert _failed(_audited_link(tmp_path, **kw)) == (False, ["no_link_input_constrains_the_pin"])


def test_cattrip_audit_is_about_the_file_that_was_linked(tmp_path):
    assert _failed(_audited_link(tmp_path, xclbin="0" * 64)) == (False, ["the_xclbin_is_the_one_that_was_linked"])


def test_cattrip_audit_does_not_pass_when_the_design_was_not_read(tmp_path):
    assert _failed(_audited_link(tmp_path), rc=1)[0] is False


@pytest.mark.parametrize("change", [
    {"schema": "u50-link-cattrip/1"}, {"facts": {**FACTS, "pulltype": "PULLUP"}}, {"pass": False}, {"xclbin_sha256": "abc"},
    {"checks": {}}, {"twice": True}], ids=lambda c: next(iter(c)))
def test_a_record_covers_nothing_when_its_facts_do_not_pass(tmp_path, change):
    """the board runner judges the recorded facts itself: an edited verdict does not cover a digest"""
    e = audit_link_cattrip.entry(_audited_link(tmp_path), FACTS, 0, OrderedDict())
    r = json.loads(json.dumps(audit_link_cattrip.record([e])))
    assert list(cattrip_gate.covered(r)) == [e["xclbin_sha256"]]
    if "schema" in change:
        r.update(change)
    elif "twice" in change:
        r["links"] *= 2
    else:
        r["links"][0].update(change)
    assert not cattrip_gate.covered(r)


def test_cattrip_audit_without_facts_fails():
    assert not any(audit_link_cattrip.judge({}).values())


def test_cattrip_audit_only_reads_the_linked_design():
    tcl = (flow.U50 / "tcl/audit_link_cattrip.tcl").read_text()
    changes = r"\b(?:set|reset|create|connect|disconnect|place|route|opt|phys_opt|write)_(?!param\b)\w+"
    assert re.findall(changes, tcl) == []
    assert re.findall(changes, tcl + "set_property IOSTANDARD LVCMOS18 $port\nwrite_checkpoint x.dcp") == [
        "set_property", "write_checkpoint"]
