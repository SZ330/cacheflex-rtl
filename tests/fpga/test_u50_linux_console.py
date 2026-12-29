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
    # what one CacheFlex boot shows is never the whole of LINUX_CF_SINGLE_TASK: contracts/decision_log.md R14
    ("linux_cf_enabled", "context", ["LINUX_RVV"]), ("linux_cf_enabled", "kernels", ["LINUX_RVV"])])
def test_categories_of_a_good_boot(mode, tests, cats):
    text = made.console(mode, tests, 256)
    f = lc.parse(text)
    assert got(text) == ["kernel_banner", "PID1"] + cats
    assert list(f["programs"]) == made.programs(mode, tests)
    assert lc.problems(f, mode, 256, made.programs(mode, tests), cats) == []
    assert got(text.replace("\n", "\r\n")) == got(text)
    assert list(lc.categories(f)) == ["kernel_banner", "PID1", "LINUX_SCALAR_ONLY", "LINUX_RVV"]


@pytest.mark.parametrize("program, lost", [
    ("rvv_ctx", ["LINUX_RVV"]), ("kern_bl", ["LINUX_RVV"]), ("spm_ctx", []), ("dev", []), ("kern_cf", [])])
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


# ---- LNX-T04: the scalar workloads ------------------------------------------------------------------------------------
CELLS = ["gemm_16x16x64"] + ["gemm_W%d_s64" % i for i in range(1, 8)] + ["attention", "attention_fused", "l2bench"]
PHASE3 = sorted(h.REPO_ROOT.glob("results/phase3/vlen_*/run/console.log"))


def cells(f):
    return {c: v for p in lc.WORKLOADS for c, v in f["outputs"].items() if c in lc.WORKLOADS[p]}


def test_the_scalar_workloads_are_the_eleven_cells_of_the_spec():
    row = next(x for x in (h.REPO_ROOT / "specs_cacheflex/OS_LINUX_SPEC.md").read_text().splitlines() if x.startswith("| `LNX-T04`"))
    assert "(11 cells: `gemm_16x16x64`, `gemm_W1_s64..W7_s64`, `attention`, `attention_fused`, `l2bench`)" in row
    assert [c for p in lc.WORKLOADS.values() for c in p] == CELLS


@pytest.mark.parametrize("path", RUNS + PHASE3, ids=lambda p: "-".join(p.parts[-3:-1]))
def test_recorded_scalar_outputs_are_the_expected_ones(path):
    f = lc.read(path)
    assert sorted(f["outputs"]) == sorted(CELLS)
    assert [lc.program_problem(f, p) for p in lc.WORKLOADS] == [None] * 5


def test_the_expected_gemm_outputs_are_those_of_the_oracle():
    sys.path.insert(0, str(h.REPO_ROOT / "tests/oracle"))
    from cforacle import numerics as n
    want = {c: d for p in lc.WORKLOADS.values() for c, d in p.items()}
    for x in lc.read(RUNS[0])["lines"]["GEMM"]:
        M, N, K, seed = (int(x[k]) for k in ("M", "N", "K", "seed"))
        ref = n.sha256_fp16([n.float_to_fp16(v) for v in n.gemm_ref_fp32(*n.gemm_inputs(seed, M, N, K), M, N, K)])
        assert ref == x["sha256"] == want["gemm_16x16x64" if x["name"] == "custom" else "gemm_%s_s64" % x["name"]]


@pytest.mark.parametrize("change, problem", [
    (("sha256=1b0ff175", "sha256=2b0ff175"), "gemm_w_scaled: gemm_W3_s64 gave 2b0ff175df"),
    (("checksum=67384384", "checksum=67384385"), "l2bench: l2bench gave 4177920,67384385,279570368"),
    (("@@CF GEMM name=W7 ", "@@CF GEMMX name=W7 "), "gemm_w_scaled: no output of gemm_W7_s64"),
    (("@@CF EXIT attn_t04 rc=0", "@@CF EXIT attn_t04 rc=1"), "attn_t04 failed: exit code 1")])
def test_a_wrong_scalar_output_is_found(change, problem):
    text = made.console("linux_bl", "scalar", 128)
    assert change[0] in text
    bad = lc.problems(lc.parse(text.replace(*change)), "linux_bl", 128, list(lc.WORKLOADS), ())
    assert len(bad) == 1 and bad[0].startswith(problem)


# ---- the categories of one VLEN, from all its boots (contracts/decision_log.md R14) -------------------------------------
BOOTS = [(m, t) for m in lc.MODES for t in ("scalar", "context", "kernels", "handoff")
         if (m, t) not in (("linux_cf_enabled", "scalar"), ("linux_cf_disabled", "kernels"))]
LNX = ["U50-LNX-0%d" % i for i in range(1, 6)] + ["LNX-T13", "LNX-T14"]


def qualify(vlen=128, passed=LNX, drop=(), **kw):
    boots = [lc.parse(made.console(m, t, vlen, **kw)) for m, t in BOOTS if (m, t) not in drop]
    q = lc.qualify(boots, vlen, passed)
    return [c for c, v in q["categories"].items() if v], q["missing"]


def test_everything_together_reaches_all_but_none_for_another():
    reached, missing = qualify()
    assert reached == list(lc.CATEGORIES) and missing == {}


def test_the_ruled_checks_are_the_ones_behind_the_categories():
    t = lambda *n: ["LNX-T%02d" % i for i in n]  # noqa: E731
    assert sorted(lc.SINGLE_NEEDS) == sorted(LNX[:4] + t(1, 2, 3, 4, 5, 6, 7, 10, 11, 12, 13, 15, 16))
    assert sorted(lc.PREEMPTIVE_NEEDS) == sorted(LNX[4:5] + ["LNX-T07b"] + t(8, 9, 14))
    both = lc.SINGLE_NEEDS + lc.PREEMPTIVE_NEEDS
    assert {x for x in both if x.startswith("LNX")} == set(t(*range(1, 17))) | {"LNX-T07b"} and len(both) == len(set(both))
    assert set(lc.EVIDENCE) == set(both) - set(LNX)


@pytest.mark.parametrize("kw, lost, why", [
    # W6 and W7 do not stand in for W1..W7
    ({"without": ["gemm_W1"]}, 2, {"LNX-T11": "kern_bl in linux_bl: gemm_W1/RVV_BL/cold and 2 more not passed"}),
    ({"without": ["attn_A256H2"]}, 2, {"LNX-T12": "kern_bl in linux_bl: attn_A256H2/RVV_BL/cold and 2 more not passed"}),
    ({"without": ["gemm_w_scaled"]}, 2, {"LNX-T04": "gemm_w_scaled did not run in linux_bl"}),
    ({"without": ["rvv_ops"]}, 2, {"LNX-T10": "rvv_ops did not run in linux_bl"}),
    ({"without": ["quota"]}, 2, {"LNX-T07": "dev in linux_cf_enabled: quota not passed"}),
    ({"without": ["precise_faults"]}, 1, {"LNX-T07b": "dev in linux_cf_enabled: precise_faults not passed"}),
    ({"without": ["sigkill_in_spm_cp"]}, 1, {"LNX-T09": "spm_ctx in linux_cf_enabled: sigkill_in_spm_cp not passed"}),
    ({"passed": [x for x in LNX if x != "LNX-T13"]}, 2, {"LNX-T13": "has not passed in this session"}),
    ({"passed": [x for x in LNX if x != "LNX-T14"]}, 1, {"LNX-T14": "has not passed in this session"}),
    ({"passed": [x for x in LNX if x != "U50-LNX-05"]}, 1, {"U50-LNX-05": "has not passed in this session"}),
    ({"passed": [x for x in LNX if x != "U50-LNX-02"]}, 2, {"U50-LNX-02": "has not passed in this session"}),
    ({"drop": [("linux_cf_disabled", "scalar")]}, 2, {"LNX-T15": "hello did not run in linux_cf_disabled"})])
def test_one_missing_check_costs_the_category(kw, lost, why):
    reached, missing = qualify(**kw)
    assert reached == list(lc.CATEGORIES)[:6 - lost]
    for tid, text in why.items():
        assert any(x.startswith(tid) and text in x for v in missing.values() for x in v), missing
    assert list(missing) == ["LINUX_CF_SINGLE_TASK", "LINUX_CF_PREEMPTIVE"][2 - lost:]


def test_a_category_needs_every_boot_of_its_kind():
    good = [lc.parse(made.console(m, t, 128)) for m, t in BOOTS]
    q = lc.qualify(good + [lc.parse(made.console("linux_bl", "context", 128, fail="rvv_ctx"))], 128, LNX)
    assert not q["categories"]["LINUX_RVV"] and not q["categories"]["LINUX_CF_SINGLE_TASK"] and q["categories"]["LINUX_SCALAR_ONLY"]
    assert not any(lc.qualify([], 128, LNX)["categories"].values())


def test_boots_of_another_width_and_spm_traffic_where_none_belongs_do_not_count():
    assert qualify(256)[0] == list(lc.CATEGORIES)
    boots = [lc.parse(made.console(m, t, 256)) for m, t in BOOTS]
    assert not lc.qualify(boots, 128, LNX)["categories"]["LINUX_CF_SINGLE_TASK"]
    boots = [lc.parse(made.console(m, t, 128).replace("spm_ops=0", "spm_ops=3")) for m, t in BOOTS]
    missing = lc.qualify(boots, 128, LNX)["missing"]["LINUX_CF_SINGLE_TASK"]
    assert any(x.startswith("LNX-T15") and "3 SPM operations" in x for x in missing)


@pytest.mark.parametrize("python", [sys.executable, "/usr/bin/python3.6"])
def test_command_line(tmp_path, python):
    if not shutil.which(python):
        pytest.skip("no " + python)
    p = tmp_path / "console.txt"
    p.write_text(made.console("linux_cf_enabled", "context", 512))
    cmd = [python, str(h.U50 / "board/linux_console.py"), "--mode", "linux_cf_enabled", "--vlen", "512", str(p)]
    r = subprocess.run(cmd, stdout=subprocess.PIPE, check=True)
    out = json.loads(r.stdout.decode())
    assert out["categories"] == {"kernel_banner": True, "PID1": True, "LINUX_SCALAR_ONLY": False, "LINUX_RVV": True}
    assert out["problems"] == []
    p.write_text(made.console("linux_cf_enabled", "context", 512, fail="dev"))
    r = subprocess.run(cmd, stdout=subprocess.PIPE)
    assert r.returncode == 1 and json.loads(r.stdout.decode())["programs"]["dev"].startswith("dev failed")
