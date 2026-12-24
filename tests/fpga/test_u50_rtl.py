"""U50 platform shell RTL (fpga/u50/rtl) under Verilator 5.026 (BUILD-05 / U50_FPGA_HOST_SPEC.md sections 1-3):

* every Verilator unit test of every build configuration passes - HREG-MAP-1 (HREG-01..13, illegal CONTROL
  combinations, START alignment / wrap / overlap -> 0x02, first-fault ERROR_CODE preservation, atomic
  _LO/_HI counters, watchdog 0x05, HALT / SOFT_RESET quiesce), the HBM range / 4 KiB guard and AXI
  isolation (0x03), CATTRIP safety with HAS_HBM_IP = 0 and 1, and the integrated shell running the CFMG
  scripted guests across VLEN_BITS 128 / 256 / 512 / 1024 / 2048 (plus DW512, HOST_REG_BASE 0x100);
* the RTL is lint-clean (verilator --lint-only -Wall) over every parameter set, including all VLEN /
  CF_ENABLE / HAS_HBM_IP synthesis configurations, and uses no DPI / simulation-only constructs;
* the generated package matches contracts/interface_registry.json and the CFMG guest stub's constants
  match host/include/u50_mock_guest.h.
"""

import os
import re
import shutil
import subprocess

import pytest

import fpga_harness as h


@pytest.mark.parametrize("build,test", h.unit_cases())
def test_verilator_unit(build, test):
    line = h.unit_result(build, test)
    assert line.startswith("PASS "), line


def test_vlen_sweep_and_modes_are_built():
    shells = {c["params"]["VLEN_BITS"] for n, c in h.run_tb.BUILDS.items() if c["top"] == "cf_u50_shell_top"}
    assert shells == {128, 256, 512, 1024, 2048}
    assert {c["params"]["HAS_HBM_IP"] for c in h.run_tb.BUILDS.values() if c["top"] == "cf_u50_cattrip_safe"} == \
        {"1'b0", "1'b1"}
    assert any(c["params"].get("HOST_REG_BASE") == 0x100 for c in h.run_tb.BUILDS.values())


def test_verilator_lint_all_parameter_sets():
    r = h.run_py([h.SCRIPTS / "run_tb.py", "lint"], timeout=1800)
    assert r.returncode == 0, r.stdout[-4000:] + r.stderr[-2000:]
    passes = [ln for ln in r.stdout.splitlines() if ln.startswith("PASS lint")]
    assert len(passes) >= 20 and "FAIL" not in r.stdout


def test_rtl_is_synthesizable_style():
    banned = re.compile(r"\bimport\s+\"DPI|\$display|\$fwrite|\$finish|\$stop|\$random|\binitial\b|#\s*\d|"
                        r"\bforce\b|\brelease\b|\bfork\b|\$readmem|\$time\b")
    for f in sorted((h.U50 / "rtl").rglob("*.sv")):
        text = re.sub(r"/\*.*?\*/", "", f.read_text(), flags=re.S)
        code = "\n".join(ln.split("//", 1)[0] for ln in text.splitlines())
        bad = banned.findall(code)
        assert not bad, "%s uses %s" % (f.name, bad)


def test_generated_package_matches_registry():
    r = h.run_py([h.SCRIPTS / "gen_hreg_pkg.py", "--check"])
    assert r.returncode == 0, r.stdout + r.stderr


PENDING = h.U50 / "pending" / "0001-start-rejects-run-param-page.patch"


def test_pending_start_check(tmp_path):
    """The START check of the run-parameter page waits for the next rebuild (fpga/u50/pending): it applies to the
    current shell, gives the package the registry asks for, and passes the register tests."""
    (tmp_path / "contracts").mkdir()
    for f in ("interface_registry.json", "host_tools.json"):
        shutil.copy(h.REPO_ROOT / "contracts" / f, tmp_path / "contracts")
    for d in ("rtl", "tb", "scripts"):
        shutil.copytree(h.U50 / d, tmp_path / "fpga/u50" / d, ignore=shutil.ignore_patterns("__pycache__"))
    ctrl = tmp_path / "fpga/u50/rtl/cf_u50_hreg_ctrl.sv"
    assert "RUN_PARAMS" not in ctrl.read_text(), "the check is in the shell now: remove the patch and this test"
    r = subprocess.run(["patch", "-p1", "--batch", "--fuzz=0", "-i", str(PENDING)], cwd=tmp_path, capture_output=True, text=True)
    assert r.returncode == 0, r.stdout + r.stderr
    scripts = tmp_path / "fpga/u50/scripts"
    r = h.run_py([scripts / "gen_hreg_pkg.py", "--check"])
    assert r.returncode == 0, r.stdout + r.stderr
    r = subprocess.run([h.sys.executable, str(scripts / "run_tb.py"), "run", "hreg_cf512"], capture_output=True, text=True,
                       timeout=900, env=dict(os.environ, TMPDIR=str(tmp_path)))
    assert r.returncode == 0 and "FAIL" not in r.stdout, r.stdout[-3000:] + r.stderr[-3000:]
    for t in ("start_looks_at_the_state_first", "start_bounds_rejections", "start_bounds_acceptances"):
        assert "PASS %s" % t in r.stdout


def _c_defines(path):
    out = {}
    for m in re.finditer(r"^#define\s+(U50_MG_\w+)\s+(.+?)\s*(?:/\*.*)?$", path.read_text(), re.M):
        v = m.group(2).strip()
        sh = re.fullmatch(r"\(1u\s*<<\s*(\d+)\)", v)
        if sh:
            out[m.group(1)] = 1 << int(sh.group(1))
        else:
            n = re.fullmatch(r"(0x[0-9A-Fa-f]+|\d+)u?", v)
            if n:
                out[m.group(1)] = int(n.group(1), 0)
    return out


def test_guest_stub_matches_cfmg_header():
    hdr = _c_defines(h.REPO_ROOT / "host" / "include" / "u50_mock_guest.h")
    sv = (h.U50 / "rtl" / "cf_u50_guest_stub.sv").read_text()
    params = {m.group(1): int(m.group(3).replace("_", ""), 16 if m.group(2) == "h" else 10)
              for m in re.finditer(r"localparam\s+logic\s*\[[^\]]+\]\s+(MG_\w+)\s*=\s*\d+'([hd])([0-9A-Fa-f_]+)", sv)}
    want = {
        "MG_MAGIC": hdr["U50_MG_MAGIC"], "MG_VERSION": hdr["U50_MG_VERSION"],
        "MG_HEADER_BYTES": hdr["U50_MG_HEADER_BYTES"],
        "MG_OP_NOP": hdr["U50_MG_OP_NOP"], "MG_OP_XOR_COPY": hdr["U50_MG_OP_XOR_COPY"],
        "MG_OP_TRAP": hdr["U50_MG_OP_TRAP"], "MG_OP_HANG": hdr["U50_MG_OP_HANG"],
        "MG_OP_AXI_ERROR": hdr["U50_MG_OP_AXI_ERROR"], "MG_OP_SPM_FAULT": hdr["U50_MG_OP_SPM_FAULT"],
        "MG_OP_SELFCHECK_FAIL": hdr["U50_MG_OP_SELFCHECK_FAIL"],
        "MG_F_SPM_MASK": hdr["U50_MG_F_USE_SPM"] | hdr["U50_MG_F_ENABLE_SPM"],
    }
    for k, v in want.items():
        assert params.get(k) == v, "%s = %r, u50_mock_guest.h says %r" % (k, params.get(k), v)
    # the CONSOLE op is not implemented by the stub and must fall into the trapping default branch
    assert "MG_OP_CONSOLE" not in sv.split("unique case (h_op)")[1].split("endcase")[0]
