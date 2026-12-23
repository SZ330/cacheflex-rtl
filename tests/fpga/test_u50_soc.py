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
