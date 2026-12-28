"""fpga/u50/board/linux_console.py: completion categories and program verdicts of a guest Linux console."""
import json
import shutil
import subprocess
import sys

import pytest

import fpga_harness as h
import linux_boot_console as made

sys.path.insert(0, str(h.U50 / "board"))
import linux_console as lc  # noqa: E402

ARCHIVE = h.REPO_ROOT / "results/phase4/u50-g5-oncard-all6/20261227T101800Z-u50-linux-all6"
RUNS = sorted(p for p in ARCHIVE.glob("*/*/console.txt"))


def got(text):
    return [k for k, v in lc.categories(lc.parse(text)).items() if v]


def test_the_archived_card_consoles_are_there():
    assert len(RUNS) == 9


@pytest.mark.parametrize("path", RUNS, ids=lambda p: "-".join(p.parts[-3:-1]))
def test_consoles_of_the_card(path):
    """Scalar boots of 2026-12-27 on the card.  Their UAPI program found faults with the hardware switched on."""
    f = lc.read(path)
    mode, vlen = path.parts[-2], int("".join(c for c in path.parts[-3].replace("U50", "") if c.isdigit()))
    assert [k for k, v in lc.categories(f).items() if v] == ["kernel_banner", "PID1", "LINUX_SCALAR_ONLY"]
    assert lc.problems(f, mode, vlen, lc.SYSTEM, ("LINUX_SCALAR_ONLY",)) == []
    assert f["counters"]["vstate_first_use"] == 0                     # no user RVV was tried
    uapi = lc.program_problem(f, "uapi")
    assert (uapi or "").startswith("uapi failed: exit code 1; T16 ") if mode == "linux_cf_enabled" else uapi is None


@pytest.mark.parametrize("mode, tests, cats", [
    ("linux_bl", "scalar", ["LINUX_SCALAR_ONLY"]), ("linux_cf_disabled", "scalar", ["LINUX_SCALAR_ONLY"]),
    ("linux_bl", "context", ["LINUX_RVV"]), ("linux_cf_disabled", "context", ["LINUX_RVV"]), ("linux_bl", "kernels", ["LINUX_RVV"]),
    ("linux_cf_enabled", "context", ["LINUX_RVV", "LINUX_CF_SINGLE_TASK", "LINUX_CF_PREEMPTIVE"]),
    ("linux_cf_enabled", "kernels", ["LINUX_RVV", "LINUX_CF_SINGLE_TASK", "LINUX_CF_PREEMPTIVE"])])
def test_categories_of_a_good_boot(mode, tests, cats):
    text = made.console(mode, tests, 256)
    f = lc.parse(text)
    assert got(text) == ["kernel_banner", "PID1"] + cats
    assert list(f["programs"]) == made.programs(mode, tests)
    assert lc.problems(f, mode, 256, made.programs(mode, tests), cats) == []
    assert got(text.replace("\n", "\r\n")) == got(text)


@pytest.mark.parametrize("program, lost", [
    ("rvv_ctx", ["LINUX_RVV", "LINUX_CF_PREEMPTIVE"]), ("kern_bl", ["LINUX_RVV"]), ("spm_ctx", ["LINUX_CF_PREEMPTIVE"]),
    ("dev", ["LINUX_CF_SINGLE_TASK", "LINUX_CF_PREEMPTIVE"]), ("kern_cf", ["LINUX_CF_SINGLE_TASK", "LINUX_CF_PREEMPTIVE"])])
def test_a_failed_program_costs_its_own_categories(program, lost):
    good = made.console("linux_cf_enabled", "context", 128)
    bad = made.console("linux_cf_enabled", "context", 128, fail=program)
    assert [c for c in got(good) if c not in got(bad)] == lost
    f = lc.parse(bad)
    assert lc.problems(f, "linux_cf_enabled", 128, [program], ()) == [lc.program_problem(f, program)] != [None]
    others = [p for p in f["programs"] if p != program]
    assert lc.problems(f, "linux_cf_enabled", 128, others, ()) == []


@pytest.mark.parametrize("change, problem", [
    (("[    0.000000] Linux version 6.2.0-cacheflex", "[    0.000000] Booting"), "no kernel version line"),
    (("@@CF PID1 pid=1", "@@CF PID1 pid=7"), "/init did not run as process 1"),
    (("@@CF BOOTMODE linux_cf_enabled", "@@CF BOOTMODE linux_bl"), "the guest booted as linux_bl, not linux_cf_enabled"),
    (("hw_vlenb=16", "hw_vlenb=32"), "the guest measured vlenb=32, VLEN 128 has 16"),
    (("hw_present=1", "hw_present=0"), "the kernel reports hw_present=0 in linux_cf_enabled"),
    (("@@CF DONE", "@@CF"), "the test list did not run to its end"),
    (("@@CF POWEROFF", ""), "no orderly power-off"),
    (("@@CF STAGE spm_ctx", "[    2.0] Unable to handle kernel paging request\n@@CF STAGE spm_ctx"),
     "kernel: [    2.0] Unable to handle kernel paging request"),
    (("@@CF EXIT dev rc=0", "@@CF EXIT dev rc=139"), "dev failed: exit code 139"),
    (("@@CF EXIT dev rc=0\n", ""), "dev did not end"),
    (("@@CF RESULT U50-LNX-03/cf PASS checks=13 failed=0\n", ""), "dev reported no result"),
    (("U50-LNX-03/cf PASS checks=13 failed=0", "U50-LNX-03/cf PASS checks=0 failed=0"), "dev failed: exit code 0; U50-LNX-03/cf PASS"),
    (("@@CF STAGE dev", "@@CF CHECK U50-LNX-03/cf caps FAIL got=0\n@@CF STAGE dev"), None)])
def test_what_makes_a_boot_unfit(change, problem):
    text = made.console("linux_cf_enabled", "context", 128)
    assert change[0] in text
    f = lc.parse(text.replace(*change))
    assert lc.problems(f, "linux_cf_enabled", 128, ["dev"], ()) == ([problem] if problem else [])


def test_a_boot_that_hangs_names_the_program():
    text = made.console("linux_cf_enabled", "context", 128)
    f = lc.parse(text[:text.index("@@CF CHECK U50-LNX-05/cf")])
    assert lc.problems(f, "linux_cf_enabled", 128, ["spm_ctx"], ("PID1", "LINUX_RVV"))[-2:] == ["spm_ctx did not end", "LINUX_RVV not reached"]
    f = lc.parse(text[:text.index("@@CF PID1")])
    assert f["programs"] == {} and [k for k, v in lc.categories(f).items() if v] == ["kernel_banner"]


@pytest.mark.parametrize("change", [
    ("@@CF EXIT kern_bl_negative rc=1", "@@CF EXIT kern_bl_negative rc=0"),
    ("U50-LNX-04/bl gemm_16x80x64/RVV_BL/oracle FAIL", "U50-LNX-04/bl gemm_16x80x64/RVV_BL/canary FAIL")])
def test_the_negative_run_must_fail_in_the_oracle_only(change):
    text = made.console("linux_bl", "kernels", 128)
    assert lc.program_problem(lc.parse(text), "kern_bl_negative") is None
    assert change[0] in text
    assert "the numeric oracle alone" in lc.program_problem(lc.parse(text.replace(*change)), "kern_bl_negative")
    # the negative run does not count against the good one, although both report U50-LNX-04/bl
    assert lc.program_problem(lc.parse(text), "kern_bl") is None


@pytest.mark.parametrize("python", [sys.executable, "/usr/bin/python3.6"])
def test_command_line(tmp_path, python):
    if not shutil.which(python):
        pytest.skip("no " + python)
    p = tmp_path / "console.txt"
    p.write_text(made.console("linux_cf_enabled", "context", 512))
    cmd = [python, str(h.U50 / "board/linux_console.py"), "--mode", "linux_cf_enabled", "--vlen", "512", str(p)]
    r = subprocess.run(cmd, stdout=subprocess.PIPE, check=True)
    out = json.loads(r.stdout.decode())
    assert all(v for k, v in out["categories"].items() if k != "LINUX_SCALAR_ONLY") and out["problems"] == []
    p.write_text(made.console("linux_cf_enabled", "context", 512, fail="dev"))
    r = subprocess.run(cmd, stdout=subprocess.PIPE)
    assert r.returncode == 1 and json.loads(r.stdout.decode())["programs"]["dev"].startswith("dev failed")
