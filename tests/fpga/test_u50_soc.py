"""Ocelot BL / CacheFlex SoC in the U50 guest slot (GUEST_KIND=1): file list, fix-ups and Vivado inputs.

No SoC export or Vivado run is needed: the exports are multi-hour Chipyard builds kept outside git.  The
run-control FSM suite (tb_tsi.cpp) and the GUEST_KIND=1 lint sets run with test_u50_rtl.py; here:

* soc_filelist.py takes exactly the modules reachable from ChipTop / SerialRAM, refuses harness models,
  applies every fix-up exactly once and detects a changed staged file;
* the latch-removal fix-up of tt_mask_fsm.sv is cycle-equivalent to the original under random stimulus;
* run_u50_soc.py changes only the ap_clk period and drops only assertion statements;
* the lint shells have the port lists of a real export (when $SOLACE_BUILD_CACHE holds one).
"""

import json
import os
import pathlib
import re
import subprocess
import sys
import time

import pytest

import fpga_harness as h

sys.path.insert(0, str(h.SCRIPTS))
import run_u50_soc  # noqa: E402
import soc_filelist as sf  # noqa: E402

VPU = h.REPO_ROOT / "3rdparty/chipyard/generators/boom/src/main/resources/vsrc/vpu"


def _export(root, mode="bl", vlen=128, extra=None, drop=()):
    """a miniature export tree with the real directory layout"""
    d = sf.profile_dir(root, mode, vlen) / "gen-collateral"
    d.mkdir(parents=True)
    files = {
        "ChipTop.sv": "module ChipTop;\n Core core(); // SimDRAM in a comment is not a use\nendmodule\n",
        "Core.sv": '`include "core.vi"\nmodule Core;\n EICG_wrapper g(); ClockDividerN d(); tt_id id();\n'
                   " tt_mask_fsm m(); tt_store_buffer s();\nendmodule\n",
        "core.vi": "// header\n",
        "pkg.sv": "package tt_pkg; endpackage\n",
        "tt_id.sv": "module tt_id; import tt_pkg::*;\n" + "\n".join(o for o, _, _ in sf.FIXUPS["tt_id.sv"]) + "\nendmodule\n",
        "tt_mask_fsm.sv": "module tt_mask_fsm;\n" + "\n".join(o for o, _, _ in sf.FIXUPS["tt_mask_fsm.sv"]) + "\nendmodule\n",
        "tt_store_buffer.sv": "module tt_store_buffer;\n" + "\n".join(o for o, _, _ in sf.FIXUPS["tt_store_buffer.sv"])
                              + "\nendmodule\n",
        "SerialRAM.sv": "module SerialRAM;\nendmodule\n",
        "EICG_wrapper.v": "module EICG_wrapper;\nendmodule\n",
        "ClockDividerN.sv": "module ClockDividerN;\nendmodule\n",
        "SimDRAM.v": "module SimDRAM;\nendmodule\n",
        "Unused.sv": "module Unused;\nendmodule\n",
    }
    files.update(extra or {})
    for n, t in files.items():
        if n not in drop:
            (d / n).write_text(t)
    return d


def test_closure_and_stage(tmp_path):
    src = _export(tmp_path / "cache")
    before = {p.name: p.read_bytes() for p in src.iterdir()}
    man = sf.stage(tmp_path / "cache", "bl", 128, tmp_path / "soc")
    names = [e["path"] for e in man["export_files"]]
    assert names[0] == "pkg.sv"                                    # packages first
    assert set(names) == {"pkg.sv", "ChipTop.sv", "Core.sv", "SerialRAM.sv", "tt_id.sv", "tt_mask_fsm.sv",
                          "tt_store_buffer.sv", "core.vi"}
    assert {p.name: p.read_bytes() for p in src.iterdir()} == before    # the export is never written
    got = sf.load_staged(tmp_path / "soc")
    fixed = {pathlib.Path(e["path"]).name: e for e in got["export_files"] if "fixups" in e}
    assert set(fixed) == set(sf.FIXUPS)
    for name, e in fixed.items():
        text = pathlib.Path(e["path"]).read_text()
        for old, new, _ in sf.FIXUPS[name]:
            assert text.count(new) == 1
        assert e["sha256"] == sf.sha256(src / name) != e["staged_sha256"]
    (tmp_path / "soc" / "Core.sv").write_text("module Core; endmodule\n")
    with pytest.raises(sf.ExportError, match="does not match"):
        sf.load_staged(tmp_path / "soc")


def test_harness_models_and_missing_modules_are_refused(tmp_path):
    _export(tmp_path / "a", extra={"Core.sv": "module Core;\n SimDRAM m();\nendmodule\n"})
    with pytest.raises(sf.ExportError, match="SimDRAM"):
        sf.collect(tmp_path / "a", "bl", 128)
    _export(tmp_path / "b", drop=("SerialRAM.sv",))
    with pytest.raises(sf.ExportError, match="SerialRAM"):
        sf.collect(tmp_path / "b", "bl", 128)
    with pytest.raises(sf.ExportError, match="no CF VLEN=256 export"):
        sf.collect(tmp_path / "b", "cf", 256)


def test_fixup_that_no_longer_applies_is_an_error(tmp_path):
    _export(tmp_path, extra={"tt_id.sv": "module tt_id;\nendmodule\n"})
    with pytest.raises(sf.ExportError, match="occurs 0 times"):
        sf.stage(tmp_path, "bl", 128, tmp_path / "soc")


def test_cf_skips_the_baseline_store_buffer_fixup(tmp_path):
    _export(tmp_path, "cf", 512, extra={"tt_store_buffer.sv": "module tt_store_buffer;\nendmodule\n"})
    man = sf.stage(tmp_path, "cf", 512, tmp_path / "soc")
    assert "CF_U50_SOC_CF" in man["defines"]
    assert not [e for e in man["export_files"] if e["path"] == "tt_store_buffer.sv" and "fixups" in e]


def test_vivado_inputs(tmp_path):
    body = ("module Core;\n  EICG_wrapper g();\n  always @(posedge c) begin\n    if (x)\n"
            "      assert__assert_3: assert(1'h0);\t// @[a.scala:1:2]\n    r <= 1'h1;\n  end\nendmodule\n")
    _export(tmp_path / "cache", extra={"Core.sv": body})
    sf.stage(tmp_path / "cache", "bl", 128, tmp_path / "soc")
    man = sf.load_staged(tmp_path / "soc")
    wd = tmp_path / "wd"
    wd.mkdir()
    run_u50_soc.write_inputs(man, wd, 21.5)
    assert man["vivado_assertions_dropped"] == 1
    assert (wd / "src" / "Core.sv").read_text() == body.replace("assert__assert_3: assert(1'h0);", ";")
    lines = (wd / "soc_files.txt").read_text().split("\n")
    assert f"source {wd / 'src' / 'Core.sv'}" in lines and "define CF_U50_SOC_GUEST" in lines
    assert [ln for ln in lines if ln.startswith("source")][-1].endswith("cf_u50_ocelot_guest.sv")
    base = (h.U50 / "xdc/u50_kernel_timing.xdc").read_text().splitlines()
    new = (wd / "soc_timing.xdc").read_text().splitlines()
    diff = [(a, b) for a, b in zip(base, new) if a != b]
    assert len(base) == len(new) and len(diff) == 1
    assert diff[0][1] == "create_clock -name ap_clk -period 21.500 [get_ports ap_clk]"


DIFF_TOP = """
module top #(parameter VLEN = 128) (input logic clk, output int unsigned n_err, output int unsigned n_wait,
                                    output int unsigned n_send);
  localparam W = $clog2(VLEN+1);
  logic rst_n = 0;
  logic masked, indexed, idx_v, last, start, credit;
  logic [VLEN-1:0] mdata, idata;
  logic [W-1:0] vl, vstart;
  logic [1:0] eew;
  logic a_d, a_v, a_l, b_d, b_v, b_l;
  logic [64:0] a_i, b_i;
  int unsigned cyc = 0, owed = 0;
  logic give;
  `define P(D, I, V, L) .i_clk(clk), .i_reset_n(rst_n), .i_is_masked_memop(masked), .i_is_indexed(indexed), \\
    .i_mask_data(mdata), .i_index_data(idata), .i_index_data_valid(idx_v), .i_last_index(last), \\
    .i_memop_sync_start_next(start), .i_vl(vl), .i_vstart(vstart), .i_eew(eew), .i_mask_idx_credit(credit), \\
    .o_draining_mask_idx(D), .o_mask_idx_item(I), .o_mask_idx_valid(V), .o_mask_idx_last_idx(L)
  mask_fsm_old #(.VLEN(VLEN)) a (`P(a_d, a_i, a_v, a_l));
  tt_mask_fsm  #(.VLEN(VLEN)) b (`P(b_d, b_i, b_v, b_l));
  wire [1:0] a_st = a.mask_fsm_state;     // IDLE 0, WAIT 1, SEND 2
  wire [1:0] b_st = b.mask_fsm_state;
  always @(posedge clk) begin
    cyc <= cyc + 1;
    rst_n <= !(cyc < 4 || cyc % 5000 < 3);
    for (int i = 0; i < VLEN; i += 32) begin mdata[i +: 32] <= $urandom; idata[i +: 32] <= $urandom; end
    masked <= $urandom_range(0, 1) == 0; indexed <= $urandom_range(0, 1) == 0;
    // legal traffic only: at most 8 index registers per memop (the buffer size), credits returned once each
    idx_v <= $urandom_range(0, 2) == 0 && 32'(b.idx_buffer_wptr) <= 5 * VLEN / 8; last <= $urandom_range(0, 2) == 0; start <= $urandom_range(0, 3) == 0;
    give = rst_n && owed != 0 && $urandom_range(0, 1) == 0;
    credit <= give;
    owed <= rst_n ? owed + 32'(a_v) - 32'(give) : 0;
    vl <= W'($urandom_range(0, ($urandom_range(0, 3) == 0) ? VLEN : 6));
    vstart <= W'($urandom_range(0, 3) == 0 ? $urandom_range(0, 5) : 0);
    eew <= 2'($urandom);
    if (cyc > 4) begin
      if ({a_d, a_i, a_v, a_l} !== {b_d, b_i, b_v, b_l} || a.num_transactions !== b.num_transactions
          || a_st != b_st || a.idx_buffer_wptr !== b.idx_buffer_wptr
          || a.drain_index_buffer !== b.drain_index_buffer) n_err <= n_err + 1;
      n_wait <= n_wait + 32'(b_st == 2'd1);
      n_send <= n_send + 32'(b_st == 2'd2);
    end
  end
endmodule
"""
DIFF_MAIN = """
#include "Vtop.h"
#include <cstdio>
int main() { Vtop t; for (int i = 0; i < 400000; i++) { t.clk = i & 1; t.eval(); }
  printf("err=%u wait=%u send=%u\\n", t.n_err, t.n_wait, t.n_send); t.final(); return 0; }
"""


@pytest.mark.skipif(not (VPU / "tt_mask_fsm.sv").is_file(), reason="boom submodule is not checked out")
@pytest.mark.parametrize("vlen", [128, 1024])
def test_mask_fsm_latch_fixup_is_cycle_equivalent(tmp_path, vlen):
    old = (VPU / "tt_mask_fsm.sv").read_text()
    new = old
    for o, n, _ in sf.FIXUPS["tt_mask_fsm.sv"]:
        assert new.count(o) == 1
        new = new.replace(o, n)
    (tmp_path / "old.sv").write_text(re.sub(r"\bmodule tt_mask_fsm\b", "module mask_fsm_old", old))
    (tmp_path / "new.sv").write_text(new)
    (tmp_path / "top.sv").write_text(DIFF_TOP)
    (tmp_path / "main.cpp").write_text(DIFF_MAIN)
    gxx = str(pathlib.Path(h.run_tb.tool("gcc14")).parent / "g++")
    r = subprocess.run([h.run_tb.tool("verilator"), "--cc", "--exe", "--build", "--build-jobs", "2", "-Wno-fatal", "-Wno-lint",
                        "-Wno-style", "--top-module", "top", f"-GVLEN={vlen}", "-Mdir", "obj", "-MAKEFLAGS", f"CXX={gxx}",
                        "-MAKEFLAGS", f"LINK={gxx}", "-CFLAGS", "-std=c++17", "old.sv", "new.sv", "top.sv", "main.cpp"],
                       cwd=tmp_path, env=h.run_tb.env(), capture_output=True, text=True, timeout=900)
    assert r.returncode == 0, (r.stdout + r.stderr)[-3000:]
    r = subprocess.run([str(tmp_path / "obj" / "Vtop")], capture_output=True, text=True, timeout=600)
    m = re.fullmatch(r"err=(\d+) wait=(\d+) send=(\d+)", r.stdout.strip())
    assert m and int(m[1]) == 0, r.stdout
    assert int(m[2]) > 1000 and int(m[3]) > 1000, r.stdout      # both states were really exercised


def _ports(text, module):
    body = re.search(r"^module %s\((.*?)^\);" % module, text, re.S | re.M).group(1)
    return [ln.split() for ln in re.sub(r"//[^\n]*", "", body).splitlines() if ln.strip()]


def test_lint_shells_match_a_real_export():
    root = os.environ.get("SOLACE_BUILD_CACHE")
    dirs = [sf.profile_dir(pathlib.Path(root), m, v) / "gen-collateral" for m in ("bl", "cf") for v in sf.VLENS] if root else []
    dirs = [d for d in dirs if (d / "ChipTop.sv").is_file()]
    if not dirs:
        pytest.skip("no SoC export in $SOLACE_BUILD_CACHE")
    shells = (h.U50 / "tb" / "soc_port_shells.sv").read_text()
    for d in dirs:
        for mod in ("ChipTop", "SerialRAM"):
            assert _ports((d / (mod + ".sv")).read_text(), mod) == _ports(shells, mod), d


def test_steps_file_is_json(tmp_path):
    assert run_u50_soc.load_steps(tmp_path) == []
    (tmp_path / "steps.json").write_text(json.dumps([{"step": "synth"}]))
    assert run_u50_soc.load_steps(tmp_path)[0]["step"] == "synth"


# ---------------------------------------------------------------------------------------- SoC build receipts
def _soc_work(tmp_path, monkeypatch, mode="cf", vlen=128, period=3.333):
    """a finished SoC work directory made of the committed shell reports (same Vivado report formats)"""
    monkeypatch.setenv("TMPDIR", str(tmp_path / "tmp"))
    wd = run_u50_soc.work_dir(mode, vlen)
    wd.mkdir(parents=True)
    run = sorted((h.U50 / "evidence").glob("*/*/u50-shell-stub-vlen%d/route" % vlen))[-1].parent
    for stage in ("synth", "route"):
        for f in (run / stage / "reports").iterdir():
            (wd / f.name).write_bytes(f.read_bytes())
    for s in ("synth", "routed"):
        (wd / ("cf_u50_shell_top_%s_funcsim.v" % s)).write_text("// netlist stand-in\n")
    for s in ("floorplan", "place", "report"):
        (wd / ("vivado_%s.log" % s)).write_text("log\n")
    export, soc = tmp_path / ("cache_" + mode), tmp_path / ("soc_" + mode)
    _export(export, mode, vlen)
    sf.stage(export, mode, vlen, soc)
    man = sf.load_staged(soc)
    run_u50_soc.write_inputs(man, wd, period)
    (wd / "soc_manifest.json").write_text(json.dumps(man))
    rec = []
    for i, s in enumerate(run_u50_soc.STEPS):
        rec.append({"step": s, "ok": True, "exit_code": 0, "argv": ["vivado", s],
                    "start_utc": "2026-12-22T0%d:00:00Z" % i, "end_utc": "2026-12-22T0%d:30:00Z" % i,
                    "period_ns": period, "span_slrs": False, "export_sha256": man["export_sha256"],
                    "adapter": {pathlib.Path(e["path"]).name: e["sha256"] for e in man["adapter_files"]},
                    "shell_rtl": run_u50_soc.shell_sources(), "tcl_sha256": "0" * 64,
                    "output": {"path": str(wd / run_u50_soc.OUTPUT[s]), "sha256": "0" * 64}})
    (wd / "steps.json").write_text(json.dumps(rec))
    return wd, rec


def _soc_receipts(tmp_path, monkeypatch, mode="cf", vlen=128):
    monkeypatch.setattr(sys, "argv", ["run_u50_soc.py", "receipts", "--mode", mode, "--vlen", str(vlen),
                                      "--run-id", "20261222T000000Z-u50soc-pytest", "--out-root", str(tmp_path / "out")])
    rc = run_u50_soc.main()
    out = {}
    for p in (tmp_path / "out/2026-12-22").rglob("manifest.json"):
        assert not h.flow.validate_file(h.flow.load_registry(), p), p
        r = h.load(p)
        out[r["test_id"]] = r
    return rc, out


@pytest.mark.parametrize("mode,profile,variant,ways", [("bl", "OcelotReference128", "BL", 0),
                                                       ("cf", "U50CacheFlexVLEN128", "CF-ON", 7)])
def test_soc_receipts_of_a_clean_build(tmp_path, monkeypatch, mode, profile, variant, ways):
    _soc_work(tmp_path, monkeypatch, mode)
    rc, got = _soc_receipts(tmp_path, monkeypatch, mode)
    assert rc == 0
    assert {t: r["status"] for t, r in got.items()} == {"BUILD-06": "PASS", "U50-P02": "PASS", "BUILD-07": "BLOCKED"}
    for r in got.values():
        assert (r["build_profile"], r["variant"], r["config"]["spm_ways"]) == (profile, variant, ways)
        assert "out_of_context" in r["config"]["fpga"]["shell"] and "not_installed" in r["config"]["fpga"]["shell"]
        assert r["measurements"]["fpga"]["bitstream"].startswith("BLOCKED")
        text = json.dumps(r)
        assert "_READY" not in text and "FPGA_FUNCTIONAL_PASS" not in text
    assert "wns_ns" not in got["BUILD-06"]["measurements"]["fpga"]
    assert "bitstream" in got["BUILD-07"]["blockers"][0]["reason"]
    assert [f["file"] for f in got["BUILD-06"]["config"]["fpga"]["soc_export"]["source_edits"]] == \
        ["tt_id.sv", "tt_mask_fsm.sv"] + (["tt_store_buffer.sv"] if mode == "bl" else [])


@pytest.mark.parametrize("routed", [True, False])
def test_soc_receipt_of_a_profile_that_spans_both_slrs(tmp_path, monkeypatch, routed):
    """BUILD-06 takes the per-SLR split from the placed design, or says that nothing splits the SoC"""
    wd, rec = _soc_work(tmp_path, monkeypatch)
    for x in rec:
        x["span_slrs"] = True
    (wd / "utilization_pblock_slr1_synth.rpt").unlink()   # no SLR1 pblock in this floorplan
    (wd / "steps.json").write_text(json.dumps(rec if routed else rec[:2]))
    rc, got = _soc_receipts(tmp_path, monkeypatch)
    fp = got["BUILD-06"]["measurements"]["fpga"]
    assert rc == 0 and got["BUILD-06"]["status"] == "PASS" and set(got) == (
        {"BUILD-06", "U50-P02", "BUILD-07"} if routed else {"BUILD-06"})
    if routed:
        assert fp["per_slr"] == got["U50-P02"]["measurements"]["fpga"]["per_slr"] and fp["per_slr"]["SLR1"]["LUT"] > 0
    else:
        assert fp["per_slr"]["SLR1"]["LUT"] == 0 and fp["unassigned"]["LUT"] > 0 and "unassigned" in fp["per_slr_source"]


FULL = """
| Site Type | Used | Fixed | Prohibited | Available | Util% |
+-----------+------+-------+------------+-----------+-------+
| CLB LUTs* | 876245 | 0 | 0 | 871680 | 100.52 |
"""


@pytest.mark.parametrize("what", ["slack", "place_failed", "clock_mismatch", "latches", "rtl_changed", "missing_step",
                                  "too_big"])
def test_soc_receipts_fail_closed(tmp_path, monkeypatch, what):
    wd, rec = _soc_work(tmp_path, monkeypatch)
    synth_status = "PASS"
    if what == "slack":
        p = wd / "timing_summary_routed.rpt"
        t = p.read_text().splitlines()
        i = next(k for k, ln in enumerate(t) if ln.strip().startswith("WNS(ns)")) + 2
        vals = t[i].split()
        vals[0], vals[1] = "-0.250", "-9.000"
        t[i] = "  ".join(vals)
        p.write_text("\n".join(t))
        reason = "wns_ns = -0.25"
    elif what == "place_failed":
        rec = rec[:3]
        rec[2].update(ok=False, exit_code=1)
        (wd / "vivado_place.log").write_text("ERROR: [Place 30-487] The packing of instances into the device could not be obeyed\n")
        (wd / "utilization_placed.rpt").write_text(FULL)
        reason = "Place 30-487"
    elif what == "clock_mismatch":
        rec[3]["period_ns"] = 9.0
        reason = "different clocks"
    elif what == "latches":
        for s in ("synth", "routed"):
            p = wd / ("check_timing_%s.rpt" % s)
            p.write_text(p.read_text().replace("checking no_clock (0)", "checking no_clock (13)"))
        reason, synth_status = "no_clock = 13", "FAIL"
    elif what == "rtl_changed":
        for x in rec:
            x["shell_rtl"] = dict(x["shell_rtl"], **{next(iter(x["shell_rtl"])): "f" * 64})
        reason, synth_status = "RTL changed", "FAIL"
    elif what == "too_big":
        for s in ("synth", "routed"):
            p = wd / ("utilization_%s.rpt" % s)
            row = next(x for x in p.read_text().splitlines() if x.startswith("| CLB LUTs"))
            p.write_text(p.read_text().replace(row, "| CLB LUTs* | 876245 | 0 | 0 | 871680 | 100.52 |"))
        reason, synth_status = "does not fit the device: 876245 of 871680 CLB LUTs", "FAIL"
    else:
        rec = [x for x in rec if x["step"] != "report"]
        reason = "step report was not run"
    (wd / "steps.json").write_text(json.dumps(rec))
    rc, got = _soc_receipts(tmp_path, monkeypatch)
    assert rc == 1
    assert {t: r["status"] for t, r in got.items()} == {"BUILD-06": synth_status, "U50-P02": "FAIL", "BUILD-07": "FAIL"}
    fp = got["U50-P02"]["measurements"]["fpga"]
    assert fp["fpga_category"] is None and any(reason in x for x in fp["status_reasons"]), fp["status_reasons"]
    if what == "place_failed":
        assert "after opt_design: does not fit the device: 876245 of 871680 CLB LUTs" in fp["status_reasons"]
        assert any("utilization_placed" in a["path"] for a in got["U50-P02"]["artifacts"])
    if what in ("place_failed", "missing_step"):   # the old routed reports in the directory are not read
        assert fp["wns_ns"] is fp["total"] is fp["per_slr"] is None and not any("= None" in x for x in fp["status_reasons"])


def test_soc_receipts_of_a_failed_synthesis(tmp_path, monkeypatch):
    """BUILD-06 FAILs with Vivado's reason; BUILD-07 is BLOCKED on it and reads none of the older routed reports"""
    wd, rec = _soc_work(tmp_path, monkeypatch)
    rec[0].update(ok=False, exit_code=1)
    (wd / "steps.json").write_text(json.dumps(rec[:1]))
    (wd / "vivado_synth.log").write_text("ERROR: [Synth 8-4556] size of variable 'data_mux' is too large to handle\n")
    rc, got = _soc_receipts(tmp_path, monkeypatch)
    assert rc == 1 and {t: r["status"] for t, r in got.items()} == {"BUILD-06": "FAIL", "BUILD-07": "BLOCKED"}
    assert any("Synth 8-4556" in x for x in got["BUILD-06"]["measurements"]["fpga"]["status_reasons"])
    fp = got["BUILD-07"]["measurements"]["fpga"]
    assert "synthesis failed" in got["BUILD-07"]["blockers"][0]["reason"] and "xclbin" in json.dumps(got["BUILD-07"])
    assert fp["wns_ns"] is fp["total"] is fp["per_slr"] is fp["cdc"] is fp["fpga_category"] is None


def test_soc_receipt_of_a_route_that_did_not_converge(tmp_path, monkeypatch):
    wd, rec = _soc_work(tmp_path, monkeypatch)
    rec = rec[:4]
    rec[3].update(ok=False, exit_code=124)
    (wd / "steps.json").write_text(json.dumps(rec))
    (wd / "vivado_route.log").write_text("".join(" Number of Nodes with overlaps = %d\n" % n for n in (0, 1981603, 1208733)))
    _, got = _soc_receipts(tmp_path, monkeypatch)
    why = got["U50-P02"]["measurements"]["fpga"]["status_reasons"]
    assert {t: r["status"] for t, r in got.items()} == {"BUILD-06": "PASS", "U50-P02": "FAIL", "BUILD-07": "FAIL"}
    assert "route was stopped at its time limit" in why and "step report was not run" in why
    assert "route: routing did not converge, nodes with overlaps after each pass: 1981603 -> 1208733" in why


@pytest.mark.parametrize("opt,status", [("841019", "PASS"), ("871681", "FAIL")])
def test_soc_receipt_of_a_netlist_that_only_fits_after_opt_design(tmp_path, monkeypatch, opt, status):
    """synth_design needs more LUTs than there are; whether that fails BUILD-06 is decided by the size opt_design reaches"""
    wd, rec = _soc_work(tmp_path, monkeypatch)
    rec = rec[:3]
    rec[2].update(ok=False, exit_code=1)
    (wd / "steps.json").write_text(json.dumps(rec))
    p = wd / "utilization_synth.rpt"
    row = next(x for x in p.read_text().splitlines() if x.startswith("| CLB LUTs"))
    p.write_text(p.read_text().replace(row, FULL.splitlines()[3]))
    (wd / "utilization_placed.rpt").write_text(FULL.replace("876245", opt))
    _, got = _soc_receipts(tmp_path, monkeypatch)
    fp = got["BUILD-06"]["measurements"]["fpga"]
    assert got["BUILD-06"]["status"] == status, fp["status_reasons"]
    assert (fp["total"]["LUT"], fp["total_after_opt_design"]["LUT"]) == (876245, int(opt))
    assert got["U50-P02"]["status"] == got["BUILD-07"]["status"] == "FAIL"


def test_soc_receipt_of_a_synthesis_that_ran_out_of_time(tmp_path, monkeypatch):
    """the size written right after synth_design is still reported, the later reports are not"""
    wd, rec = _soc_work(tmp_path, monkeypatch)
    rec[0].update(ok=False, exit_code=124)
    (wd / "steps.json").write_text(json.dumps(rec[:1]))
    (wd / "utilization_synth.rpt").write_text(FULL)
    rc, got = _soc_receipts(tmp_path, monkeypatch)
    r = got["BUILD-06"]
    assert rc == 1 and r["status"] == "FAIL" and got["BUILD-07"]["status"] == "BLOCKED"
    why = r["measurements"]["fpga"]["status_reasons"]
    assert "synth: synth was stopped at its time limit" not in why and "synth was stopped at its time limit" in why
    assert "after synth_design: does not fit the device: 876245 of 871680 CLB LUTs" in why
    assert [a["path"] for a in r["artifacts"] if "utilization" in a["path"]] and "timing_summary" not in json.dumps(r["artifacts"])


def test_a_vivado_step_that_times_out_leaves_no_process(tmp_path, monkeypatch):
    fake = tmp_path / "vivado"
    fake.write_text("#!/bin/bash\nsleep 300.25 &\necho $! > child\nwait\n")
    fake.chmod(0o755)
    monkeypatch.setattr(h.flow, "vivado_bin", lambda: str(fake))
    rc = h.flow.run_vivado("synth_soc.tcl", {}, tmp_path, "x.log", 1)[0]
    pid = int((tmp_path / "child").read_text())

    def running():
        try:
            return pathlib.Path("/proc/%d/stat" % pid).read_text().split(") ")[1][0] != "Z"
        except OSError:
            return False
    end = time.monotonic() + 10   # SIGKILL takes effect asynchronously
    while running() and time.monotonic() < end:
        time.sleep(0.05)
    assert rc == 124 and not running()


@pytest.mark.parametrize("step,gone,left", [
    ("synth", ["facts_synth.json", "facts_routed.json", "cdc_routed.rpt"], []),
    ("place", ["facts_routed.json", "timing_summary_routed.rpt", "routed.dcp"], ["facts_synth.json", "synth.dcp"]),
    ("report", ["facts_routed.json"], ["routed.dcp", "facts_synth.json"])])
def test_rerunning_a_step_drops_what_it_invalidates(tmp_path, monkeypatch, step, gone, left):
    wd, _ = _soc_work(tmp_path, monkeypatch)
    for f in ("synth.dcp", "placed.dcp", "routed.dcp"):
        (wd / f).write_text("checkpoint\n")
    run_u50_soc.drop_stale(wd, step)
    assert [f for f in gone if (wd / f).exists()] == [] and [f for f in left if not (wd / f).exists()] == []
    n = run_u50_soc.STEPS.index(step)
    assert [x["step"] for x in run_u50_soc.load_steps(wd)] == list(run_u50_soc.STEPS[:n])


@pytest.mark.parametrize("step,rc,want", [("synth", 0, {"BUILD-06": "PASS"}),
                                          ("route", 2, {"U50-P02": "PASS", "BUILD-07": "BLOCKED"})])
def test_build_gate_builds_the_soc_when_an_export_is_named(tmp_path, monkeypatch, step, rc, want):
    """run_u50_flow.py --build-gate with CF_U50_SOC_ROOT: BL then CF, real receipts instead of BLOCKED stand-ins"""
    flow = run_u50_soc.flow
    root = tmp_path / "root"
    for m in ("bl", "cf"):
        _export(root, m, 128)
    built = []

    def fake_build(a):
        built.append((a.mode, a.vlen, a.period, a.steps))
        wd, rec = _soc_work(tmp_path / a.mode, monkeypatch, a.mode, a.vlen, 3.333)
        for x in rec:
            x["period_ns"] = 3.333
        return 0
    monkeypatch.setenv("CF_U50_SOC_ROOT", str(root))
    monkeypatch.setenv("TMPDIR", str(tmp_path / "tmp"))
    monkeypatch.setattr(run_u50_soc, "build", fake_build)
    monkeypatch.setattr(run_u50_soc, "work_dir", lambda m, v: tmp_path / m / "wd")
    monkeypatch.setattr(flow, "cmd_synth", lambda a, r: 0)
    monkeypatch.setattr(flow, "cmd_route", lambda a, r: 0)
    monkeypatch.setattr(sys, "argv", ["run_u50_flow.py", step, "--vlen", "128", "--build-gate", "--run-id", "pytest",
                                      "--out-root", str(tmp_path / "out")])
    assert flow.main() == rc
    assert [b[:2] for b in built] == [("bl", 128), ("cf", 128)]
    got = [h.load(p) for p in sorted((tmp_path / "out").rglob("manifest.json"))]
    assert len(got) == 2 * len(want)
    assert all(r["status"] == want[r["test_id"]] and not h.flow.validate_file(h.flow.load_registry(), p)
               for p, r in ((p, h.load(p)) for p in (tmp_path / "out").rglob("manifest.json")))


# ---------------------------------------------------------------------------------------- Vitis kernel package
def test_kernel_package_adds_only_the_includes_a_source_lacks():
    headers = {"ops.h": "`define OPA 1\n", "all.h": '`include "ops.h"\n`define TOP 2\n', "other.vi": "`define X 3\n"}
    sources = {"has_it.sv": '`include "all.h"\nwire a = `OPA + `TOP;\n', "own.sv": "`define OPA 5\nwire a = `OPA;\n",
               "lacks.sv": "`ifdef FOO\n`endif\nwire a = `OPA + `TOP; // `X\n", "none.sv": "wire b;\n"}
    got = run_u50_soc.missing_includes(headers, sources)
    assert got == {"lacks.sv": ["ops.h", "all.h"]}
    with pytest.raises(SystemExit, match="OPA"):   # two possible definitions: refuse to guess
        run_u50_soc.missing_includes(dict(headers, **{"dup.h": "`define OPA 9\n"}), sources)


def test_kernel_registers_are_the_registry_map():
    regs = [x.split(":") for x in run_u50_soc.registers().split(";")]
    got = {n: (int(off, 16), int(bits)) for n, off, bits, _ in regs}
    hreg = {x["name"]: int(str(x["offset"]), 0) for x in h.flow.load_registry()["host_registers"]["registers"]}
    assert got["CONTROL"] == (hreg["CONTROL"], 32) and got["IMAGE_ADDR"] == (hreg["IMAGE_ADDR_LO"], 64)
    assert got["RESULT_ADDR"] == (hreg["RESULT_ADDR_LO"], 64) and "RESERVED" not in got
    assert len(got) == sum(not n.endswith("_HI") for n in hreg) - 1


def test_kernel_name_and_tie_offs_match_the_host_library():
    """the host opens this kernel by name; under Flow A the shell owns HBM calibration and the CATTRIP pin"""
    name = re.search(r'kernel = "(\w+)"', (h.REPO_ROOT / "host/src/u50_xrt_impl.cpp").read_text()).group(1)
    text = (h.U50 / "rtl" / (name + ".sv")).read_text()
    assert re.search(r"^module %s\b" % name, text, re.M)
    assert re.search(r"\.hbm_cal_done\s+\(1'b1\)", text) and re.search(r"\.hbm_cattrip_ls\s+\(\)", text)
    ports = text[:text.index("cf_u50_shell_top #(")]
    assert "cattrip" not in re.sub(r"//.*", "", ports) and "hbm_cal_done" not in re.sub(r"//.*", "", ports)


def test_link_is_blocked_without_the_platform(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("TMPDIR", str(tmp_path))
    xo = run_u50_soc.work_dir("bl", 128) / "xo" / "cacheflex_top.xo"
    argv = ["run_u50_soc.py", "link", "--mode", "bl", "--vlen", "128"]
    monkeypatch.setattr(sys, "argv", argv)
    assert run_u50_soc.main() == 1 and "run package first" in capsys.readouterr().out
    xo.parent.mkdir(parents=True)
    xo.write_text("kernel\n")
    assert run_u50_soc.main() == 2 and "BLOCKED" in capsys.readouterr().out
    monkeypatch.setattr(sys, "argv", argv + ["--platform", str(tmp_path / "absent.xpfm")])
    assert run_u50_soc.main() == 2 and "absent.xpfm" in capsys.readouterr().out


# ---------------------------------------------------------------------------------------- co-simulation record
def test_cosim_record_refuses_runs_of_other_sources(tmp_path, monkeypatch):
    import record_soc_sim as rec
    monkeypatch.setenv("TMPDIR", str(tmp_path))
    _export(tmp_path / "cache")
    sf.stage(tmp_path / "cache", "bl", 128, tmp_path / "soc")
    exe = rec.run_soc_sim.work_dir("bl", 128, (tmp_path / "soc").resolve(), 2, []) / "Vtb_soc"
    row = {"run": 0, "ok": True, "mailbox_state": 2, "mcause": 99, "mepc": "0x1"}
    elf, log, out = tmp_path / "a.elf", tmp_path / "run.out", tmp_path / "cosim.json"
    elf.write_text("elf")
    argv = ["record_soc_sim.py", "--mode", "bl", "--vlen", "128", "--soc", str(tmp_path / "soc"), "--case", "t",
            "--elf", str(elf), "--stdout", str(log), "-o", str(out)]
    monkeypatch.setattr(sys, "argv", argv)
    log.write_text("RESULT %s\nPASS\n%s\n" % (json.dumps(row), exe))
    assert rec.main() == 0
    (case,) = h.load(out)["cases"]
    assert case["pass"] and case["runs"][0]["mcause"] is None and case["elf_sha256"] == sf.sha256(elf)
    log.write_text("RESULT %s\nFAIL\n%s\n" % (json.dumps(dict(row, ok=False)), exe))
    assert rec.main() == 1 and len(h.load(out)["cases"]) == 1
    log.write_text("RESULT %s\nPASS\n%s\n" % (json.dumps(row), str(exe).replace("bl128-", "bl128-0")))
    with pytest.raises(SystemExit, match="present sources"):
        rec.main()
