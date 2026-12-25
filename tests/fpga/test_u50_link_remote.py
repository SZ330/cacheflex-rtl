"""The scripts between a routed kernel and a result on the card: link_u50.py (v++ --link in order) with a stand-in v++, and
board_remote.py (copy, start, collect) with recorded commands.  Nothing here opens a connection."""
from __future__ import annotations

import json
import shlex
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

import fpga_harness as h
import link_standins

sys.path.insert(0, str(h.U50 / "scripts"))
import board_remote  # noqa: E402
import link_u50  # noqa: E402
import run_u50_flow as flow  # noqa: E402

ORDER = ["OcelotReference128", "U50CacheFlexVLEN128", "OcelotReference256", "U50CacheFlexVLEN256", "U50CacheBaselineVLEN512",
         "U50CacheFlexVLEN512"]


@pytest.fixture
def site(tmp_path, monkeypatch):
    """a platform, stand-in tools and the kernels of the six profiles that fit the card"""
    return link_standins.make(tmp_path, monkeypatch, ORDER)


def link(site, *extra) -> int:
    return link_u50.main(["--kernels", str(site / "kernels"), "--out", str(site / "link"), *extra])


def calls(site) -> list[list[str]]:
    f = site / "tools/Vitis/bin/calls"
    return [shlex.split(x) for x in f.read_text().splitlines()] if f.is_file() else []


def test_link_series_order_record_and_restart(site):
    assert link(site) == 0
    assert [c[-1].split("/")[-2] for c in calls(site)] == ORDER       # ascending VLEN, BL before CF
    rec = json.loads((site / "link/U50CacheFlexVLEN256.link/link.json").read_text())
    x = site / "link/U50CacheFlexVLEN256.xclbin"                      # the name make_bundle.py --xclbin looks for
    assert rec["ok"] and rec["xclbin_clocks_mhz"] == [["DATA_CLK", 50.0]] and rec["xclbin"]["sha256"] == flow.sha256_file(x)
    assert set(rec["inputs"]) == {"cacheflex_top.xo", "link.cfg", "xpfm", "hw.xsa"}
    signed = site / "tools/Vivado/bin/calls"
    assert len(signed.read_text().splitlines()) == 6                  # every finished link is signed off once
    assert link(site) == 0 and len(calls(site)) == 6                  # nothing changed: nothing is linked again
    assert len(signed.read_text().splitlines()) == 6
    (site / "kernels" / ORDER[1] / "link.cfg").write_text("# another\n" + link_standins.CONFIG)
    assert link(site) == 0 and [c[-1].split("/")[-2] for c in calls(site)[6:]] == [ORDER[1]]


def test_link_uses_the_platform_and_at_most_eight_threads(site):
    assert link(site, "--vlens", "128", "--modes", "bl", "--threads", "64") == 0
    c = calls(site)[0]
    assert c[c.index("--platform") + 1] == str(flow.u50_platform()) and "hw" in c
    jobs, params = int(c[c.index("--vivado.synth.jobs") + 1]), dict([c[c.index("--vivado.param") + 1].split("=")])
    assert jobs * int(params["general.maxThreads"]) <= 8 and c[c.index("--vivado.impl.jobs") + 1] == "1"


def test_link_implements_the_kernel_at_the_stated_clock(site, capsys):
    """[clock] freqHz alone leaves a scalable platform clock at its default, and the kernel is implemented at 300 MHz"""
    assert link(site) == 0
    assert {c[c.index("--kernel_frequency") + 1] for c in calls(site)} == {"50"}
    n = len(calls(site))
    for text in ("[connectivity]\nnk=cacheflex_top:1:cacheflex_top\n", link_standins.CONFIG.replace("50000000", "33333333")):
        (site / "kernels" / ORDER[0] / "link.cfg").write_text(text)
        assert link(site) == 1 and "whole number of MHz" in capsys.readouterr().out
    assert len(calls(site)) == n


def test_link_constrains_and_checks_the_kernel_clock_before_optimization(site):
    """--kernel_frequency of Vitis 2025.1 leaves a U50 kernel constrained at the MMCM input clock, 100 MHz: a hook corrects it"""
    assert link(site) == 0
    for pid, c in zip(ORDER, calls(site)):
        prop, hook = c[c.index("--vivado.prop") + 1].split("=", 1)
        assert prop == "run.impl_1.STEPS.OPT_DESIGN.TCL.PRE" and Path(hook).is_absolute()
        script = h.U50 / "tcl/link_kernel_clock.tcl"
        assert Path(hook).read_text().split() == ["source", f"{{{script}}}", "cf_link_kernel_clock", "50"]
        rec = json.loads((site / f"link/{pid}.link/link.json").read_text())
        assert rec["kernel_clock_tcl"] == {"sha256": flow.sha256_file(script), "mhz": 50}


# the Vivado commands of link_kernel_clock.tcl on one MMCM: a 100 MHz input, and a kernel clock that v++ constrained at $now ns
VIVADO_CLOCKS = r"""
proc get_cells args { return k }
proc get_pins args { return pins_of_[lindex $args end] }
proc get_clocks args {
  global clocks
  if {[lindex $args 0] ne "-of_objects"} { return [lindex $args end] }
  return [expr {[string match *clkin1* $args] ? "clk_in" : $clocks}]
}
proc get_property {p o} {
  global now
  return [dict get [dict create NAME $o SOURCE mmcm/clkin1 SOURCE_PINS mmcm/clkout0 PERIOD [expr {$o eq "clk_in" ? "10.000" : $now}]] $p]
}
proc create_generated_clock args {
  global now applied
  puts "create_generated_clock $args"
  set o [lrange $args 0 end-1]
  if {$applied} { set now [expr {10.0 * [dict get $o -divide_by] / [dict get $o -multiply_by]}] }
}
"""


@pytest.mark.skipif(not shutil.which("tclsh"), reason="no tclsh")
@pytest.mark.parametrize("mhz,now,clocks,applied,ratio,error", [
    (50, "10.000", "clk_kernel_00", 1, "-divide_by 2 -multiply_by 1", None),
    (40, "3.333", "clk_kernel_00", 1, "-divide_by 5 -multiply_by 2", None),
    (50, "20.000", "clk_kernel_00", 1, None, None),                                    # a v++ that does it right
    (50, "10.000", "clk_kernel_00", 0, "-divide_by 2 -multiply_by 1", "a period of 10.0"),    # the constraint did not take
    (50, "20.000", "clk_kernel_00 clk_kernel_01", 1, None, "one clock"),
])
def test_kernel_clock_hook(tmp_path, mhz, now, clocks, applied, ratio, error):
    t = tmp_path / "t.tcl"
    t.write_text(f"{VIVADO_CLOCKS}\nset now {now}\nset clocks {{{clocks}}}\nset applied {applied}\n"
                 f"source {{{h.U50 / 'tcl/link_kernel_clock.tcl'}}}\ncf_link_kernel_clock {mhz}\n")
    r = subprocess.run(["tclsh", str(t)], capture_output=True, text=True)
    assert (r.returncode != 0) == bool(error) and (error or "") in r.stderr, r.stdout + r.stderr
    assert ("create_generated_clock" in r.stdout) == bool(ratio) and (ratio or "") in r.stdout


def test_link_stops_at_the_first_failure_and_never_keeps_an_old_xclbin(site):
    assert link(site) == 0
    (site / "kernels" / ORDER[2] / "cacheflex_top.xo").write_text("BROKEN")
    before = len(calls(site))
    assert link(site) == 1 and len(calls(site)) == before + 1         # the widths after it are not started
    assert not (site / "link" / f"{ORDER[2]}.xclbin").exists()
    assert not json.loads((site / f"link/{ORDER[2]}.link/link.json").read_text())["ok"]


def test_link_in_two_parts(site):
    one = ("--vlens", "128", "--modes", "bl")
    assert link(site, *one, "--to-step", "vpl.synth") == 0
    rec = site / f"link/{ORDER[0]}.link/link.json"
    assert not json.loads(rec.read_text())["ok"] and not (site / f"link/{ORDER[0]}.xclbin").exists()    # stopped, not linked
    assert link(site, *one, "--from-step", "vpl.impl") == 0 and json.loads(rec.read_text())["ok"]
    assert "--from_step" in calls(site)[1]


def test_link_takes_the_readable_copy_of_a_platform_ip(site):
    """hw.xsa has clk_metadata_adapter twice: Vivado 2025.1 cannot read the encrypted one of 2019 and prefers it (Synth 8-5809)"""
    link_standins.xsa(site / "platforms" / flow.SHELL / "hw/hw.xsa")
    assert link(site, "--vlens", "128") == 0
    for pid, c in zip(ORDER, calls(site)):
        repo = Path(c[c.index("--user_ip_repo_paths") + 1])           # v++ puts it ahead of the repositories of the platform
        got = {str(f.relative_to(repo)): f.read_text() for f in repo.rglob("*") if f.is_file()}
        assert got == {"clk_metadata_adapter_v1_0/component.xml": "<new/>",
                       "clk_metadata_adapter_v1_0/hdl/a.v": "assign clk_out=clk_in;"}
        rec = json.loads((site / f"link/{pid}.link/link.json").read_text())
        assert rec["platform_ip"] == {n: flow.sha256_file(repo / n) for n in got}


def test_links_share_one_ip_cache(site):
    """the platform's ~110 IP blocks are the same in every link: the first link synthesizes them, the others reuse them"""
    assert link(site) == 0
    assert {c[c.index("--remote_ip_cache") + 1] for c in calls(site)} == {str(site / "link/ip_cache")}


def test_a_link_never_takes_the_kernel_of_another_link(site):
    """all kernels have the same IP name: only the blocks of the platform stay in the shared cache"""
    cache = site / "link/ip_cache"
    for d, name in (("7/a/7a53", "ulp_cacheflex_top_0"), ("1/b/1b77", "ulp_ulp_ucs_0")):
        (cache / d).mkdir(parents=True)
        (cache / d / f"{name}.dcp").write_text("netlist")
        (cache / d / "stats.txt").write_text("NumberHits:0")
    one = ("--vlens", "128", "--modes", "cf")
    assert link(site, *one, "--from-step", "vpl.impl") == 0 and (cache / "7/a/7a53").is_dir()     # its own, from vpl.synth
    (site / "kernels" / ORDER[1] / "link.cfg").write_text("# another\n" + link_standins.CONFIG)
    assert link(site, *one) == 0
    assert not (cache / "7/a/7a53").exists() and (cache / "1/b/1b77/ulp_ulp_ucs_0.dcp").is_file()


def test_link_is_blocked_without_a_kernel_or_a_platform(site, monkeypatch, capsys):
    assert link(site, "--vlens", "1024") == 2 and "run package first" in capsys.readouterr().out
    monkeypatch.setenv("PLATFORM_REPO_PATHS", str(site / "nowhere"))
    monkeypatch.setattr(flow, "u50_platforms", lambda: [])
    assert link(site) == 2 and flow.SHELL in capsys.readouterr().out and not calls(site)


def test_a_link_that_is_not_signed_off_stops_the_series(site, capsys):
    """v++ exits 0 after it lowered a clock; the series ends there and says why"""
    (site / "tools/Vitis/bin/clocks").write_text(link_standins.CLOCKS.replace("50 MHz", "44 MHz"))
    assert link(site) == 1 and len(calls(site)) == 1
    assert "DATA_CLK of the .xclbin runs at 44 MHz, below the stated 50 MHz" in capsys.readouterr().out


def test_link_needs_the_hardware_of_the_platform(site, capsys):
    (site / "platforms" / flow.SHELL / "hw/hw.xsa").unlink()
    assert link(site) == 2 and "hw.xsa missing" in capsys.readouterr().out and not calls(site)


def test_the_recorded_complete_vitis_is_used(site, monkeypatch):
    assert link_u50.vitis_root() == site / "tools/Vitis"
    tools = dict(flow.host_tools(), vitis_rtl_link={"ok": False, "installation": "/somewhere/else"})
    monkeypatch.setattr(flow, "host_tools", lambda: tools)
    assert link_u50.vitis_root() == site / "tools/Vitis"              # the one beside Vivado, to say what it lacks


def test_vitis_for_hls_cannot_link(site, capsys):
    """the v++ of a Vivado installation has no k2f.xsl and fails after it unpacked the kernel: said before anything is started"""
    (site / "tools/Vitis/scripts/xsd/k2f.xsl").unlink()
    assert link(site) == 2 and "k2f.xsl missing" in capsys.readouterr().out and not calls(site)
    assert link(site, "--vitis", str(site / "other/Vitis")) == 2 and "other/Vitis" in capsys.readouterr().out


# ------------------------------------------------------------------------------------------------ the board host
ADDR = ("--device", "0000:01:00.1", "--mgmt", "0000:01:00.0")


@pytest.fixture
def bundle(tmp_path):
    d = tmp_path / "bundle"
    d.mkdir()
    (d / "INDEX.json").write_text(json.dumps({"bundle_id": "u50-test-1"}))
    return d


def remote(bundle, action, *extra, seen=None, rc=0, stdout=""):
    def call(cmd, **kw):
        seen.append(cmd)
        return subprocess.CompletedProcess(cmd, rc, stdout=stdout)

    def refuse(cmd, **kw):
        raise AssertionError(f"ran {cmd} without --execute")
    return board_remote.main([action, "--bundle", str(bundle), "--results", str(bundle.parent / "results"), *extra],
                             call=refuse if seen is None else call)


def test_remote_only_prints_unless_somebody_authorized_it(bundle, capsys):
    for args in (("push",), ("build",), ("run", "--session", "s1", *ADDR), ("collect", "--session", "s1")):
        assert remote(bundle, *args) == 0 and "+ " in capsys.readouterr().out
    assert not (bundle.parent / "results").exists()
    with pytest.raises(SystemExit):
        remote(bundle, "push", "--execute", seen=[])
    assert "--authorized-by" in capsys.readouterr().err


def test_push_leaves_the_kernels_here_and_checks_the_copy(bundle):
    seen = []
    assert remote(bundle, "push", "--execute", "--authorized-by", "x", seen=seen) == 0
    assert seen[1][0] == "rsync" and seen[1][seen[1].index("--exclude") + 1] == "/kernels" and "--delete" not in seen[1]
    assert seen[1][-1].endswith(":cacheflex_u50_runs/u50-test-1/") and "board_session.py check" in seen[2][-1]


def test_run_passes_the_selection_to_the_board_session(bundle):
    seen = []
    assert remote(bundle, "run", "--session", "s1", *ADDR, "--execute", "--authorized-by", "x", "--", "--vlens", "128",
                  "--attest", "U50-B03=me, J18, today", seen=seen) == 0
    script = shlex.split(seen[0][-1])[-1]                             # ssh HOST "bash -c '...'"
    subprocess.run(["bash", "-n", "-c", script], check=True)
    assert "source /opt/xilinx/xrt/setup.sh" in script and "'U50-B03=me, J18, today'" in script
    assert "--device 0000:01:00.1 --mgmt 0000:01:00.0 --out results/s1 --vlens 128" in script
    # a name that was used is refused before the shell truncates the log of that session
    home = bundle.parent / "home"
    home.mkdir()
    start = script[script.index("mkdir"):script.index(" && source")]
    assert [subprocess.run(["bash", "-c", start], cwd=home, capture_output=True).returncode for _ in range(2)] == [0, 1]
    for bad in (("--session", "../x", *ADDR), ("--session", "s1"), ("--session", "s1", "--device", "0;reboot", "--mgmt", "0")):
        with pytest.raises(SystemExit):
            remote(bundle, "run", *bad)


def test_collect_brings_everything_back_and_indexes_it(bundle):
    seen, there = [], bundle.parent / "results/u50-test-1/s1"
    step = there / "OcelotReference128/U50-C02/01"
    step.mkdir(parents=True)
    (step / "receipt.json").write_text("{}")
    ok = ("collect", "--session", "s1", "--execute", "--authorized-by", "the owner")
    assert remote(bundle, *ok, seen=seen) == 0
    assert seen[0][-2:] == ["user@u50-board-host.local:cacheflex_u50_runs/u50-test-1/results/s1/", f"{there}/"]
    idx = json.loads((there / "COLLECTED.json").read_text())
    assert [f["path"] for f in idx["files"]] == ["OcelotReference128/U50-C02/01/receipt.json"] and idx["authorized_by"] == "the owner"
    (there / "COLLECTED.json").unlink()
    assert remote(bundle, *ok, seen=[], stdout=">fcst...... session.json\n") == 1      # the copy differs: no index
    assert not (there / "COLLECTED.json").exists()
