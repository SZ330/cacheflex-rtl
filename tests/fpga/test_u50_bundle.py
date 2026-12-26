"""The on-card session of Gate G5: the test plan, its runner (fpga/u50/board) and the deployment bundle.

No card is needed: the runner is driven by stand-in tools that write the receipts a case asks for, and every planned
u50-* command line goes through the real host CLI on the mock device, which refuses to run RISC-V code but only after it
has accepted the command, the image, its manifest and the buffers.
"""
import json
import os
import re
import subprocess
import sys

import pytest

import fpga_harness as h
import link_standins as si

sys.path.insert(0, str(h.U50 / "board"))
sys.path.insert(0, str(h.SCRIPTS))
import board_plan as plan  # noqa: E402
import board_session as session  # noqa: E402
import cattrip_gate as gate  # noqa: E402
import make_bundle  # noqa: E402

GOOD_TELEMETRY = {"rc": "OK", "valid": True, "board_power_w": 21, "fpga_temp_c": 44, "hbm_temp_c": 41}


# ------------------------------------------------------------------------------------------------ the plan
def test_plan_covers_every_on_card_test():
    want = {f"U50-B{i:02d}" for i in range(1, 9)} | {f"U50-C{i:02d}" for i in range(5)}
    want |= {f"U50-V{i:02d}" for i in (2, 3, 4, 5, 6, 9)} | {"U50-V09b"} | {f"FPGA-HW-{i:02d}" for i in range(1, 13)}
    want |= {f"U50-S{i:02d}" for i in range(1, 16)} | {f"U50-LNX-{i:02d}" for i in range(1, 6)}
    want |= {f"U50-W{i:02d}" for i in range(1, 7)} | {f"U50-P{i:02d}" for i in (5, 6, 7)}
    want |= {f"HOST-T{i:02d}" for i in range(1, 13)}
    assert set(plan.T) == want
    for tid, t in plan.T.items():
        assert bool(t["steps"]) != bool(t["missing"]), tid      # commands, or the reason there are none


def test_plan_profiles_are_the_registry_profiles():
    reg = {(p["vlen_bits"], p["mode"].lower()): p["id"] for p in h.flow.profile_by_id(h.flow.load_registry()).values()}
    assert {(v, m): p for v, m, p in plan.order()} == reg
    assert [v for v, _, _ in plan.order()] == sorted(v for v, _, _ in plan.order())
    assert [m for _, m, _ in plan.order()] == ["bl", "cf"] * 5


def test_plan_numbers_match_the_guest_programs():
    src = (h.REPO_ROOT / "sw/apps/u50_accept.c").read_text()
    bits = dict(re.findall(r"#define T_(\w+) (0x[0-9A-Fa-f]+)u", src))
    assert {k: int(bits[n], 16) for k, n in (("scalar", "SCALAR"), ("fp16_fma", "FMA"), ("vector_registers", "REGS"),
            ("vector_ops", "VEC"), ("load_store_stream", "LSU"), ("vstart_store", "VSTART"), ("layer", "LAYER"),
            ("vstart_in_beat", "BEAT"))} == plan.ACCEPT
    faults = {n: int(v) for n, v in re.findall(r"FAULT_(\w+) = (\d)", src)}
    assert (faults["ILLEGAL"], faults["ACCESS"], faults["PRIV"], faults["HANG"], faults["EXIT"]) == (1, 2, 3, 4, 5)
    work = re.findall(r"X\((W\d),", (h.REPO_ROOT / "sw/kernels/cf_workloads.h").read_text())
    edges = re.findall(r'\{"(E-\w+)",', (h.REPO_ROOT / "sw/apps/gemm_bench.c").read_text())
    names = work + edges
    assert tuple(work) == plan.GEMM and {n: names.index(n) for n in edges} == plan.EDGE_BITS and set(edges) == set(plan.EDGES)


def test_numerical_tests_need_the_raw_result_oracle():
    """HOST-ORACLE-01: these never pass on guest log lines alone."""
    for tid in ("U50-C02", "U50-V04", "U50-V09", "U50-V09b", "U50-W01", "U50-W02", "U50-W03", "U50-W04", "U50-W05"):
        for s in plan.T[tid]["steps"]:
            assert s["expect"] == "pass" and "--oracle" in s["cmd"], tid
    for tid, t in plan.T.items():
        for s in t["steps"]:
            assert (s["expect"] == "pass") <= ("--oracle" in s["cmd"]), tid


def test_plan_never_touches_the_flash():
    for tid, t in plan.T.items():
        for s in t["steps"]:
            tool, sub = s["cmd"][:2]
            assert tool.startswith("u50-") or (tool, sub) == plan.REPLAY or sub in session.READ_ONLY[tool], tid
            assert not re.search(r"flash|golden|qspi|\.mcs|--base|--shell", " ".join(s["cmd"])), tid


# ------------------------------------------------------------------------------------------------ the runner
STUB = r"""#!%s
import json, os, sys
a = sys.argv
tool, here = os.path.basename(a[0]), os.path.dirname(os.path.abspath(a[0]))
rules = json.load(open(os.path.join(here, "rules.json")))
opt = lambda k: a[a.index(k) + 1] if k in a else ""
with open(os.path.join(here, "calls"), "a") as f:
    f.write(tool + " " + " ".join(a[1:]) + "\n")
if not tool.startswith("u50-"):
    print("Platform : %%s" %% rules.get("shell", "xilinx_u50_gen3x16_xdma_5_202210_1"))
    sys.exit(0)
if "--receipt" not in a:
    sys.exit(0)
tid, params = opt("--test-id"), " ".join(a)
r = {"status": "PASS", "blockers": [], "measurements": {"counters": {"spm_reads": 9 if "CacheFlex" in params else 0, "spm_writes": 0}},
     "host": {"outcome": "OK", "error": None, "telemetry": %r,
              "run": {"launched": True, "timed_out": "no", "device_error_code": 0, "mailbox": {"exit_code": 0, "mcause": "0x0"}}}}
code, run = 0, r["host"]["run"]
if tool in ("u50-info", "u50-load", "u50-reset"):
    r["status"], code = "NOT_RUN", 2
elif "cf_selftest" in params or "--output" in a:
    r["status"], code = "BLOCKED", 2
    if "--output" in a:
        open(opt("--output"), "w").write("log of " + tid)
    open(opt("--console-out"), "w").write('CFRES {"kind":"summary","failed":0,"pass":1}\n')
elif "CF_ACCEPT_FAULT=5" in params:
    r["status"], code, run["mailbox"]["exit_code"] = "FAIL", 1, 7
elif "CF_ACCEPT_FAULT=4" in params and tid == "HOST-T09" or tid == "U50-S14":
    import signal, time
    def stop(*_):
        r["status"] = "FAIL"
        json.dump(r, open(opt("--receipt"), "w"))
        sys.exit(130)
    signal.signal(signal.SIGINT, stop)
    time.sleep(30)
elif "CF_ACCEPT_FAULT=4" in params:
    r["status"], code, run["timed_out"] = "FAIL", 1, "device_watchdog"
elif "CF_ACCEPT_FAULT=" in params:
    r["status"], code, run["device_error_code"] = "FAIL", 1, 4
    run["mailbox"]["mcause"] = "0x5" if "CF_ACCEPT_FAULT=2" in params else "0x2"
elif tid in ("HOST-T02", "HOST-T05", "HOST-T10"):
    r["status"], code, run["launched"], r["host"]["outcome"] = "FAIL", 1, False, "ABI_MISMATCH"
for key, change in rules.get("change", {}).items():
    if all(w in params for w in key.split()):
        for path, v in change.items():
            if path == "exit":
                code = v
                continue
            o = r
            *up, last = path.split(".")
            for k in up:
                o = o[k]
            o[last] = v
json.dump([r] * int(opt("--repeat") or 1), open(opt("--receipt"), "w"))
sys.exit(code)
""" % (sys.executable, GOOD_TELEMETRY)


# replay.py has its own tests (test_u50_directed.py); this one checks what the session hands it
REPLAY_STUB = """
import json, sys
opt = lambda k: sys.argv[sys.argv.index(k) + 1]
bad = json.load(open(%r)).get("replay")
assert open(opt("--ops")).read().startswith("log of U50-S") and "CFRES" in open(opt("--console")).read() and opt("--vlen") == "128"
json.dump({}, open(opt("--json"), "w"))
print(bad or "PASS stand-in")
sys.exit(1 if bad else 0)
"""


MASTER_XDC = """# Alveo U50 master XDC, the lines about the pin
set_property PACKAGE_PIN J18       [get_ports HBM_CATTRIP] ;# Bank  68 VCCO - VCC1V8   - IO_L6N_T0U_N11_AD6N_68
set_property IOSTANDARD  LVCMOS18  [get_ports HBM_CATTRIP] ;# Bank  68 VCCO - VCC1V8   - IO_L6N_T0U_N11_AD6N_68
set_property PULLDOWN TRUE [get_ports HBM_CATTRIP]
"""


def cattrip_audit(xclbins, **facts):
    """the record of audit_link_cattrip.py for {profile id: digest}"""
    f = {**si.CATTRIP_FACTS, **facts}
    return {"schema": gate.AUDIT_SCHEMA, "links": [
        {"profile": p, "xclbin_sha256": x, "pass": True, "facts": f, "checks": {**gate.judge(f), **dict.fromkeys(gate.FILE_CHECKS, True)}}
        for p, x in xclbins.items()]}


@pytest.fixture
def card(tmp_path, monkeypatch):
    """An unpacked bundle with stand-in tools, all .xclbin files, the audit of J18, a filled-in U50-B03 form, and short waits."""
    root, tools = tmp_path / "bundle", tmp_path / "tools"
    (root / "xclbin").mkdir(parents=True)
    tools.mkdir()
    for n in ("u50-info", "u50-load", "u50-run", "u50-reset", "xbutil", "xbmgmt"):
        (tools / n).write_text(STUB)
        (tools / n).chmod(0o755)
    (tools / "rules.json").write_text("{}")
    files = []
    x = root / plan.REPLAY[1]
    x.parent.mkdir(parents=True)
    x.write_text(REPLAY_STUB % str(tools / "rules.json"))
    files.append({"path": plan.REPLAY[1], "sha256": session.sha256(x), "transfer": True})
    for _, _, p in plan.order():
        x = root / "xclbin" / f"{p}.xclbin"
        x.write_text(p)
        files.append({"path": f"xclbin/{p}.xclbin", "sha256": session.sha256(x), "transfer": True})
    files.append({"path": "kernels/x", "sha256": "0", "transfer": False})     # stays on the build host
    audit, xdc = root / gate.AUDIT_FILE, tmp_path / "u50_master.xdc"
    audit.parent.mkdir()
    xdc.write_text(MASTER_XDC)
    monkeypatch.setenv("PATH", f"{tools}:{os.environ['PATH']}")
    monkeypatch.setattr(plan, "T", {t: dict(v, steps=[dict(s, after_s=0.4) if "after_s" in s else s for s in v["steps"]])
                                    for t, v in plan.T.items()})

    class Card:
        def __init__(self):
            self.root, self.tools, self.out = root, tools, tmp_path / "out"

        def rules(self, **kw):
            (tools / "rules.json").write_text(json.dumps(kw))

        def audit(self, **facts):
            """write the audit record and the index of the bundle"""
            audit.write_text(json.dumps(cattrip_audit({f["path"][7:-7]: f["sha256"] for f in files if f["path"].endswith("xclbin")}, **facts)))
            (root / "INDEX.json").write_text(json.dumps({"bundle_id": "t", "files": files + [
                {"path": gate.AUDIT_FILE, "sha256": session.sha256(audit), "transfer": True}]}))

        def form(self):
            """the form that `attest` writes, as a person fills it in"""
            blank = tmp_path / "blank.json"
            blank.unlink(missing_ok=True)
            assert session.main(["attest", "--out", str(blank)], root) == 0
            f = json.loads(blank.read_text())
            f.update(attested_by="tester", attested_utc="2026-12-26T09:30:00Z", master_xdc={"path": str(xdc), "sha256": session.sha256(xdc)})
            for e in f["xclbins"]:
                e.update(package_pin="J18", bank="68", iostandard="LVCMOS18", pulltype="NONE", active_shell_only_drive=True,
                         agrees_with_master_xdc=True)
            return f

        def attest(self, form=None):
            (tmp_path / "b03.json").write_text(json.dumps(form or self.form()))

        def run(self, *args, attest=True, tests=None, vlens="128"):
            argv = ["run", "--device", "0000:3b:00.1", "--mgmt", "0000:3b:00.0", "--out", str(self.out), "--tools", str(tools),
                    "--vlens", vlens, *(["--attest", f"U50-B03={tmp_path / 'b03.json'}"] if attest else []),
                    *(["--tests", tests] if tests else []), *args]
            rc = session.main(argv, root)
            self.data = json.loads((self.out / "session.json").read_text()) if (self.out / "session.json").is_file() else None
            return rc

        def status(self, prof=None):
            return {t["test_id"]: t["status"] for t in self.data["tests"] if prof in (None, t["profile"])}

        def calls(self):
            return (tools / "calls").read_text().splitlines() if (tools / "calls").is_file() else []

    c = Card()
    c.xdc = xdc
    c.audit()
    c.attest()
    return c


def test_a_whole_width(card):
    assert card.run() == 2                                       # tests without a board program stay BLOCKED
    for prof, mode in (("OcelotReference128", "bl"), ("U50CacheFlexVLEN128", "cf")):
        st = card.status(prof)
        want = {t for t in plan.T if plan.applies(t, 128, mode) and (mode == "bl" or plan.T[t]["scope"] == plan.PER_WIDTH)}
        assert set(st) == want
        for t in want:
            assert st[t] == ("BLOCKED" if plan.T[t]["missing"] and t != "U50-B03" else "PASS"), t
    for late in (False, True):                                   # BL before CF, and U50-LNX-04 and 05 after the other tests of both
        order = [t["profile"] for t in card.data["tests"] if bool(plan.T[t["test_id"]]["needs"]) == late]
        assert set(order) == {"OcelotReference128", "U50CacheFlexVLEN128"}
        assert order == sorted(order, key=lambda p: p != "OcelotReference128")
    step = next(t for t in card.data["tests"] if t["test_id"] == "U50-V04")["steps"][0]
    assert session.sha256(card.out / step["receipt"]["path"]) == step["receipt"]["sha256"]
    assert all("--require-telemetry" in c for c in card.calls() if c.startswith("u50-run"))


def test_ascending_vlen_and_bl_first(card):
    card.run(tests="HOST-T04", vlens="256,128,512")
    got = [t["profile"] for t in card.data["tests"] if t["test_id"] == "HOST-T04"]
    assert got == [p for v, _, p in plan.order() if v in (128, 256, 512)]


@pytest.mark.parametrize("rules,attest", [({}, False), ({"shell": "xilinx_u50_gen3x4_xdma_2_202010_1"}, True),
                                          ({"change": {"U50-B07": {"status": "FAIL", "exit": 1}}}, True)])
def test_preflight_is_a_hard_gate(card, rules, attest):
    card.rules(**rules)
    assert card.run(attest=attest, tests="HOST-T04") in (1, 2)
    assert "HOST-T04" not in card.status() and "preflight" in card.data["stopped"]


def test_nothing_is_loaded_before_pin_j18_is_confirmed(card):
    """U50_FPGA_HOST_SPEC section 1: U50-B03 comes before any physical board load.  `xbutil validate` loads an image too"""
    assert card.run(attest=False) == 2
    assert card.calls() == [] and card.status() == {"U50-B03": "BLOCKED"} and "U50-B03" in card.data["stopped"]
    card.out = card.out.with_name("confirmed")
    assert card.run(tests="HOST-T04") == 0
    assert [t["test_id"] for t in card.data["tests"]][:3] == ["U50-B03", "U50-B01", "U50-B02"] and card.status()["U50-B08"] == "PASS"


B03_FORM = {                                   # what a person can get wrong, or see: {field: value}
    "nobody": {"attested_by": " "}, "no time": {"attested_utc": "today"}, "another host": {"host": "elsewhere"},
    "another audit": {"audit_sha256": "0" * 64}, "another schema": {"schema": "x"}, "no xdc": {"master_xdc": {"path": "", "sha256": ""}},
    "relative xdc": {"master_xdc": {"path": "INDEX.json", "sha256": "0" * 64}}, "no xclbin": {"xclbins": []}}
B03_ENTRY = {
    "PULLUP": {"pulltype": "PULLUP"}, "KEEPER": {"pulltype": "KEEPER"}, "pull not looked at": {"pulltype": ""},
    "pull is not the audit's": {"pulltype": "PULLDOWN"}, "wrong pin": {"package_pin": "K18"}, "wrong bank": {"bank": "67"},
    "wrong IOSTANDARD": {"iostandard": "LVCMOS12"}, "floating": {"active_shell_only_drive": False},
    "drive not looked at": {"active_shell_only_drive": None}, "a word for yes": {"active_shell_only_drive": "true"},
    "XDC differs": {"agrees_with_master_xdc": False}, "digest without an audit": {"sha256": "0" * 64},
    "digest of another profile": {"profile": "U50CacheFlexVLEN128"}}


def _refused(card, *reasons):
    """the session ends at U50-B03, before the first command"""
    assert card.run(tests="HOST-T04") == 1
    assert card.calls() == [] and card.status() == {"U50-B03": "FAIL"} and card.data["u50_b03"]["covers"] == {}
    said = " ".join(card.data["tests"][0]["reasons"])
    assert all(r in said for r in reasons), said


def test_the_form_as_it_is_written_is_rejected(card):
    """a program writes digests into it, never an observation"""
    blank = card.root.parent / "untouched.json"
    assert session.main(["attest", "--out", str(blank)], card.root) == 0
    form = json.loads(blank.read_text())
    assert [e["sha256"] for e in form["xclbins"]] == [session.sha256(card.root / "xclbin" / f"{p}.xclbin") for _, _, p in plan.order()]
    assert {k: v for e in form["xclbins"] for k, v in e.items() if v}.keys() == {"profile", "sha256"}
    with pytest.raises(SystemExit):
        session.main(["attest", "--out", str(blank)], card.root)              # never over a form that somebody may have filled in
    card.attest(form)
    _refused(card, "attested_by is empty", "master_xdc.path", "pulltype is ''", "active_shell_only_drive is not confirmed")


@pytest.mark.parametrize("change", B03_FORM.values(), ids=list(B03_FORM))
def test_an_attestation_with_a_wrong_field_is_rejected(card, change):
    card.attest({**card.form(), **change})
    if "schema" in change:
        assert card.run(tests="HOST-T04") == 1 and card.calls() == []
    else:
        _refused(card)


@pytest.mark.parametrize("change", B03_ENTRY.values(), ids=list(B03_ENTRY))
def test_one_wrong_observation_voids_the_attestation(card, change):
    form = card.form()
    form["xclbins"][0].update(change)
    card.attest(form)
    _refused(card)


@pytest.mark.parametrize("old,new,reason", [
    ("PACKAGE_PIN J18", "PACKAGE_PIN K18", "0 ports on J18"), ("LVCMOS18", "LVCMOS12", "IOSTANDARD"), ("Bank  68", "Bank  67", "names bank 67"),
    ("PULLDOWN", "PULLUP", "its pull is PULLUP"), ("PULLDOWN", "KEEPER", "its pull is KEEPER"), ("HBM_CATTRIP", "QSFP_LED", "the port on J18 is"),
    ("set_property PACKAGE_PIN J18 ", "place_cell J18 ", "cannot read the line")])
def test_the_installed_master_xdc_is_read(card, old, new, reason):
    card.xdc.write_text(MASTER_XDC.replace(old, new))
    card.attest()                                                            # with the digest of that file
    _refused(card, reason)


def test_the_installed_master_xdc_is_the_attested_one(card):
    card.xdc.write_text(MASTER_XDC + "# newer\n")
    _refused(card, "master_xdc.sha256")


def test_a_master_xdc_without_a_pull_agrees_with_an_unset_pull(card):
    """BOARD-007..010 takes PULLDOWN and unset: the two files need not have the same one"""
    card.xdc.write_text(MASTER_XDC.replace("set_property PULLDOWN TRUE", "# set_property PULLDOWN TRUE"))
    card.attest()
    assert card.run(tests="HOST-T04") == 0
    b03 = card.data["u50_b03"]
    assert len(b03["covers"]) == 10 and session.sha256(card.out / b03["attestation"]) == b03["sha256"]


@pytest.mark.parametrize("facts", [{"pulltype": "PULLUP"}, {"pad_drivers": []}, {"cells_in_kernel": ["x"]}], ids=str)
def test_an_audit_with_a_bad_fact_covers_nothing(card, facts):
    form = card.form()
    card.audit(**facts)
    form["audit_sha256"] = session.sha256(card.root / gate.AUDIT_FILE)
    card.attest(form)
    _refused(card, "no passing audit of this digest")
    assert session.main(["attest", "--out", str(card.root.parent / "none.json")], card.root) == 2


def test_only_covered_digests_are_loaded(card):
    """the attestation names BL 128 only: nothing of CF 128 is started, and U50-B01 (it loads an image) comes after U50-B03"""
    form = card.form()
    form["xclbins"] = form["xclbins"][:1]
    card.attest(form)
    assert card.run(tests="HOST-T04") == 2
    assert card.status("OcelotReference128")["HOST-T04"] == "PASS"
    assert card.status("U50CacheFlexVLEN128") == {"HOST-T04": "BLOCKED"} and "not covered" in card.data["tests"][-1]["reasons"][0]
    assert not [c for c in card.calls() if "U50CacheFlexVLEN128.xclbin" in c]


def test_an_xclbin_changed_during_the_session_is_not_loaded(card, monkeypatch):
    x, real = card.root / "xclbin" / "U50CacheFlexVLEN128.xclbin", session.Session.run_test

    def run_test(self, tid, vlen, mode, prof):
        if prof == "U50CacheFlexVLEN128":
            x.write_text("another design")
        return real(self, tid, vlen, mode, prof)
    monkeypatch.setattr(session.Session, "run_test", run_test)
    assert card.run(tests="HOST-T04") == 2 and card.status("U50CacheFlexVLEN128") == {"HOST-T04": "BLOCKED"}
    assert not [c for c in card.calls() if x.name in c]


def test_attest_takes_a_file(card, capsys):
    for words in (["U50-B03=J18 compared, tester, today"], ["U50-B03=b.json", "--attest", "U50-B03=c.json"], ["U50-B02=b.json"]):
        with pytest.raises(SystemExit):
            card.run("--attest", *words, attest=False)
        assert "--attest takes one U50-B03=FILE" in capsys.readouterr().err
    assert card.calls() == []


def test_linux_with_rvv_needs_the_restarts_within_a_beat(card, monkeypatch):
    """VERIFICATION_SPEC section 5: U50-V09b comes before U50-LNX-04 and 05; Gate G5 and scalar Linux do not need it"""
    assert {t for t, v in plan.T.items() if v["needs"]} == {"U50-LNX-04", "U50-LNX-05"}
    assert all(plan.T[t]["needs"] == ("U50-V09b",) for t in ("U50-LNX-04", "U50-LNX-05"))
    assert {(v, m) for v, m, _ in plan.order() if plan.applies("U50-V09b", v, m)} == {(v, m) for v in (128, 256) for m in ("bl", "cf")}
    for t in ("U50-LNX-01", "U50-LNX-04"):               # stand-ins for the commands that the Linux images will bring
        monkeypatch.setitem(plan.T, t, dict(plan.T[t], missing=None, steps=plan.T["U50-W01"]["steps"]))
    assert card.run(tests="U50-LNX-01,U50-LNX-04") == 2
    assert card.status() == {**card.status(), "U50-LNX-01": "PASS", "U50-LNX-04": "BLOCKED"}
    assert "U50-V09b has not passed on OcelotReference128" in card.data["tests"][-1]["reasons"][0]
    card.out = card.out.with_name("with")
    assert card.run(tests="U50-V09b,U50-LNX-04") == 0
    card.out = card.out.with_name("bl_only")
    assert card.run("--modes", "bl", tests="U50-V09b,U50-LNX-04") == 2
    assert card.data["tests"][-1]["reasons"] == ["U50-V09b has not passed on U50CacheFlexVLEN128 in this session"]
    for i, bad in enumerate(("OcelotReference128", "U50CacheFlexVLEN128")):   # one variant that fails holds back both, and every wider one
        card.rules(change={f"U50-V09b {bad}": {"status": "FAIL", "exit": 1}})
        card.out = card.out.with_name("failed_%d" % i)          # the stand-ins also match words of the paths
        assert card.run("--continue-after-fail", tests="U50-V09b,U50-LNX-04", vlens="128,256") == 1
        got = [t for t in card.data["tests"] if t["test_id"] == "U50-LNX-04"]
        assert len(got) == 4 and {t["status"] for t in got} == {"BLOCKED"}
        assert all(t["reasons"] == [f"U50-V09b has not passed on {bad} in this session"] for t in got)


def test_the_restarts_are_needed_on_both_variants_of_every_width_up_to_the_own(monkeypatch):
    """the owner's answer to TASK-24: U50-LNX-04 and 05 at a VLEN need U50-V09b PASS on BL and CF at every U50-V09b width up to it.
    CF runs after BL, so within a width the tests that need others come after the other tests of both variants"""
    for tid in ("U50-LNX-04", "U50-LNX-05"):
        for v, _, _ in plan.order():
            assert plan.needed(tid, v) == [("U50-V09b", p) for w, _, p in plan.order((128, 256)) if w <= v]
    assert plan.needed("U50-LNX-02", 256) == [] == plan.needed("FPGA-HW-06", 256)
    todo = [j for j in session.jobs(list(plan.T), plan.order()) if j[0] not in plan.PREFLIGHT]
    assert [v for _, v, _, _ in todo] == sorted(v for _, v, _, _ in todo)
    for i, (t, v, m, p) in enumerate(todo):
        assert {(n, q) for n, q in plan.needed(t, v)} <= {(j[0], j[3]) for j in todo[:i]}, (t, p)
    for v in plan.VLENS:
        for late in (False, True):
            modes = [m for t, w, m, _ in todo if w == v and bool(plan.T[t]["needs"]) == late]
            assert modes == sorted(modes) and set(modes) == {"bl", "cf"}


def test_a_session_never_writes_over_an_earlier_one(card, capsys):
    assert card.run(tests="HOST-T04") == 0
    before, n = {p: p.read_bytes() for p in card.out.rglob("*") if p.is_file()}, len(card.calls())
    with pytest.raises(SystemExit):
        card.run(tests="HOST-T04")
    assert "new --out" in capsys.readouterr().err and len(card.calls()) == n
    assert {p: p.read_bytes() for p in card.out.rglob("*") if p.is_file()} == before


@pytest.mark.parametrize("change", [
    {"host.telemetry.rc": "THERMAL", "host.outcome": "THERMAL", "status": "FAIL", "exit": 1},
    {"host.telemetry.rc": "TELEMETRY", "status": "BLOCKED", "exit": 2}])
def test_telemetry_ends_the_session_at_once(card, change):
    card.rules(change={"HOST-T04": change})
    assert card.run("--continue-after-fail", tests="U50-V04,HOST-T04,U50-W01") == 3
    assert card.data["stopped"].startswith("telemetry") and "U50-W01" not in card.status()
    assert card.calls()[-1].startswith("u50-reset") and "--mode halt" in card.calls()[-1]


@pytest.mark.parametrize("tid,change", [
    ("U50-V04", {"status": "BLOCKED", "exit": 2}),                       # ran, but the oracle gave no verdict
    ("U50-V04", {"exit": 1}),
    ("U50-C04", {"host.run.mailbox.mcause": "0x7"}),
    ("U50-C04", {"status": "PASS", "exit": 0}),                          # a trap must never pass
    ("U50-S15", {"measurements.counters.spm_reads": 0}),
    ("HOST-T05", {"host.run.launched": True}),
    ("HOST-T05", {"host.outcome": "NODEV"}),                             # refused for another reason
    ("HOST-T08", {"host.run.timed_out": "no"}),
    ("HOST-T11", {"host.telemetry.board_power_w": None}),
])
def test_a_result_that_is_not_the_expected_one_fails(card, tid, change):
    card.rules(change={tid: change})
    mode = "cf" if plan.T[tid]["variant"] == "cf" or tid == "U50-S15" else "bl"
    assert card.run("--modes", mode, tests=tid) == 1 and card.status()[tid] == "FAIL"


def test_directed_program_needs_its_replay(card):
    assert card.run("--modes", "cf", tests="U50-S06") == 0 and card.status()["U50-S06"] == "PASS"
    steps = card.data["tests"][-1]["steps"]
    assert [s["expect"] for s in steps] == ["control", "replay"] and steps[0]["receipt"]["status"] == ["BLOCKED"]
    card.rules(replay="FAIL cf_bridge")
    card.out = card.out.with_name("again")
    assert card.run("--modes", "cf", tests="U50-S06") == 1
    assert card.status()["U50-S06"] == "FAIL" and "FAIL cf_bridge" in card.data["tests"][-1]["reasons"][0]


def test_interrupt_must_not_pass(card):
    card.rules(change={})
    assert card.run("--modes", "bl", tests="HOST-T09") == 0
    assert [s["exit_code"] for s in card.data["tests"][-1]["steps"]][0] == 130


def test_failed_width_stops_before_the_next(card):
    card.rules(change={"HOST-T04 OcelotReference128": {"status": "FAIL", "exit": 1}})
    assert card.run(tests="HOST-T04", vlens="128,256") == 1
    assert "U50CacheFlexVLEN128" in [t["profile"] for t in card.data["tests"]]
    assert "OcelotReference256" not in [t["profile"] for t in card.data["tests"]] and "before VLEN 256" in card.data["stopped"]
    card.out = card.out.with_name("again")
    assert card.run("--continue-after-fail", tests="HOST-T04", vlens="128,256") == 1
    assert "OcelotReference256" in [t["profile"] for t in card.data["tests"]]


def test_no_xclbin_is_blocked_not_skipped(card):
    x = card.root / "xclbin" / "U50CacheFlexVLEN128.xclbin"
    index = json.loads((card.root / "INDEX.json").read_text())
    index["files"] = [f for f in index["files"] if not f["path"].endswith(x.name)]
    (card.root / "INDEX.json").write_text(json.dumps(index))
    x.unlink()                                                   # the audit still names it; the form is about files that are there
    assert "U50CacheFlexVLEN128" not in [e["profile"] for e in card.form()["xclbins"]]
    assert card.run(tests="HOST-T04") == 2
    assert card.status("U50CacheFlexVLEN128") == {"HOST-T04": "BLOCKED"} and card.status("OcelotReference128")["HOST-T04"] == "PASS"


@pytest.mark.parametrize("damage", ["edit", "remove", "unlisted"])
def test_nothing_runs_from_a_damaged_bundle(card, damage, capsys):
    x = card.root / "xclbin" / "OcelotReference128.xclbin"
    {"edit": lambda: x.write_text("other"), "remove": x.unlink,
     "unlisted": lambda: (card.root / "xclbin" / "new.xclbin").write_text("x")}[damage]()
    assert card.run() == 1 and card.calls() == [] and card.data is None
    assert re.search("mismatch|missing|not in INDEX", capsys.readouterr().out)


def test_board_tools_are_read_only(card, monkeypatch):
    monkeypatch.setitem(plan.T, "U50-P07", dict(plan.T["U50-P07"], steps=[plan.tool("xbmgmt", "program", "--device", "x")]))
    with pytest.raises(RuntimeError, match="not a read-only"):
        card.run(tests="U50-P07")
    assert not [c for c in card.calls() if "program --device" in c and c.startswith("xb")]


# ------------------------------------------------------------------------------------------------ the bundle
def _programs(mode):
    return [("O3", p) for p in make_bundle.PROGRAMS] + [("directed", p) for p in make_bundle.DIRECTED if mode == "cf"]


def _images(root, sha):
    (root).mkdir()
    (root / "build_manifest.json").write_text(json.dumps({"environment": "u50_board"}))
    for vlen, mode, pid in plan.order():
        for sub, prog in _programs(mode):
            d = root / "elf" / f"{mode}-{vlen}" / sub
            d.mkdir(parents=True, exist_ok=True)
            (d / f"{prog}.elf").write_text(pid + prog)
            (d / f"{prog}.manifest.json").write_text(json.dumps({"hardware_profile_id": pid, "vlen_bits": vlen, "source_sha": sha}))


def test_bundle_is_complete_and_indexed(tmp_path, monkeypatch):
    monkeypatch.setattr(make_bundle, "stale_images", lambda built: "")   # has its own test
    _images(tmp_path / "img", "1" * 40)
    wd = tmp_path / "soc" / "bl128"
    (wd / "xo").mkdir(parents=True)
    for f in ("xo/cacheflex_top.xo", "xo/link.cfg", "routed.dcp", *make_bundle.REPORTS):
        (wd / f).write_text(f)
    out, idx = tmp_path / "b", tmp_path / "INDEX.json"
    argv = ["make", "--images", str(tmp_path / "img"), "--soc-work", str(tmp_path / "soc"), "--out", str(out),
            "--bundle-id", "t", "--index", str(idx)]
    refused = [str(tmp_path / "refused") if w == str(out) else w for w in argv]
    (wd / "soc_manifest.json").write_text(json.dumps({"ocelot": "0" * 40}))
    with pytest.raises(SystemExit, match="the kernel of OcelotReference128 .* was not built from the pinned Ocelot commit"):
        make_bundle.main(refused)
    assert not idx.exists()
    (wd / "soc_manifest.json").write_text(json.dumps({"ocelot": make_bundle.soc_filelist.ocelot_pin()}))
    assert make_bundle.main(argv) == 0
    j = json.loads(idx.read_text())
    assert idx.read_bytes() == (out / "INDEX.json").read_bytes() and set(j["on_card_tests"]) == set(plan.T)
    assert [bool(p["kernel"]) for p in j["profiles"]] == [True] + [False] * 9
    assert all(p["id"] in j["blocked"][0] for p in j["profiles"]) and "BUILD-07b" in j["blocked"][0]
    assert {f["path"] for f in j["files"] if not f["transfer"]} == {f"kernels/OcelotReference128/{n}" for n in
                                                                   ("cacheflex_top.xo", "link.cfg", "routed.dcp", *make_bundle.REPORTS)}
    have = {f["path"] for f in j["files"]}
    links = tmp_path / "links"                    # a bundle with the bitstream of one profile names the other nine
    links.mkdir()
    (links / "OcelotReference128.xclbin").write_text("x")
    more = [str(tmp_path / "b2") if w == str(out) else str(tmp_path / "INDEX2.json") if w == str(idx) else w for w in argv]
    with pytest.raises(SystemExit, match="OcelotReference128.xclbin is not signed off: "):      # it would go to a card
        make_bundle.main([*more, "--xclbin", str(links)])
    judged, sha, record = [], session.sha256(links / "OcelotReference128.xclbin"), tmp_path / "link_cattrip.json"
    monkeypatch.setattr(make_bundle.link_signoff, "judge", lambda d: judged.append(d) or {"reasons": []})
    for n, audit in enumerate((None, {"OcelotReference128": "0" * 64}, {"U50CacheFlexVLEN128": sha})):     # nor without the audit of J18
        record.write_text(json.dumps(cattrip_audit(audit or {})))
        more[more.index("--out") + 1] = str(tmp_path / f"refused{n}")
        with pytest.raises(SystemExit, match="has no passing audit of pin J18"):
            make_bundle.main([*more, "--xclbin", str(links), *(["--cattrip", str(record)] if audit else [])])
    assert not (tmp_path / "INDEX2.json").exists()
    record.write_text(json.dumps(cattrip_audit({"OcelotReference128": sha})))
    more[more.index("--out") + 1], judged = str(tmp_path / "b3"), []
    assert make_bundle.main([*more, "--xclbin", str(links), "--cattrip", str(record)]) == 0 and judged == [links / "OcelotReference128.link"]
    assert (tmp_path / "b3" / gate.AUDIT_FILE).read_bytes() == record.read_bytes()
    j2 = json.loads((tmp_path / "INDEX2.json").read_text())
    assert j2["profiles"][0]["xclbin_sha256"] == sha and {p["xclbin_sha256"] for p in j2["profiles"][1:]} == {None}
    assert [p["id"] for p in j2["profiles"] if p["xclbin"]] == ["OcelotReference128"]
    assert "OcelotReference128" not in j2["blocked"][0] and all(p["id"] in j2["blocked"][0] for p in j2["profiles"][1:])
    for tid, t in plan.T.items():                 # every image and script a planned command names is in the bundle
        for vlen, mode, pid in plan.order():
            for s in t["steps"] if plan.applies(tid, vlen, mode) else []:
                need = [w for w in plan.fill(s["cmd"], guest="guest/" + pid) if w.startswith(("guest/", "src/"))]
                assert set(need) <= have, (tid, pid)
    assert make_bundle.main(["check", str(out), "--all"]) == 0 and session.main(["check"], out) == 0
    with pytest.raises(SystemExit, match="never changed in place"):
        make_bundle.main(argv)
    (out / "guest" / "OcelotReference128" / "u50_accept.elf").write_text("x")
    assert make_bundle.main(["check", str(out)]) == 1 and session.main(["check"], out) == 1


def test_images_of_an_earlier_commit_need_unchanged_sources(tmp_path, monkeypatch):
    def commit(path, text):
        (tmp_path / path).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / path).write_text(text)
        make_bundle.git("add", "-A")
        make_bundle.git("-c", "user.name=t", "-c", "user.email=t@localhost", "commit", "-qm", text)
        return make_bundle.git("rev-parse", "HEAD")
    monkeypatch.setattr(make_bundle.flow, "ROOT", tmp_path)
    make_bundle.git("init", "-q")
    for d in make_bundle.GUEST_INPUTS:
        first = commit(d + "/a", "1")
    assert make_bundle.stale_images({first}) == ""
    commit("fpga/u50/README.md", "2")       # evidence and documents do not change an image
    assert make_bundle.stale_images({first}) == ""
    assert "several commits" in make_bundle.stale_images({first, "0" * 40})
    (tmp_path / "sw" / "a").write_text("edited")
    assert "sw/a" in make_bundle.stale_images({first})
    commit("sw/a", "3")
    assert "sw/a" in make_bundle.stale_images({first})


def test_bundle_refuses_images_of_another_commit(tmp_path):
    _images(tmp_path / "img", "0" * 40)
    with pytest.raises(SystemExit, match="built from"):
        make_bundle.main(["make", "--images", str(tmp_path / "img"), "--out", str(tmp_path / "b"), "--bundle-id", "t"])


@pytest.fixture(scope="module")
def real(tmp_path_factory):
    """The host tools built from the bundled sources alone, and real board images of three profiles."""
    d = tmp_path_factory.mktemp("bundle")
    env = dict(os.environ, TMPDIR=str(d))
    for base, globs in (("host", make_bundle.HOST), ("contracts", make_bundle.CONTRACTS)):
        for g in globs:
            for p in sorted((h.REPO_ROOT / base).glob(g)):
                if p.is_file():
                    make_bundle.put(p, d / "src" / base / p.relative_to(h.REPO_ROOT / base))
    rev = dict(parent="1" * 40, chipyard="2" * 40, ocelot="3" * 40, specs_sha256="4" * 64)
    (d / "src" / "SOURCE_REVISIONS.json").write_text(json.dumps(rev))
    elfs = [f"{d}/sw/elf/{m}/O3/{p}.manifest.json" for m in ("bl-128", "cf-128", "bl-256", "cf-256") for p in make_bundle.PROGRAMS]
    directed = ["make", "-s", "-C", str(h.REPO_ROOT / "experiments/u50_rvv"), "-j4", f"B={d}/sw", "VLENS=128 256"]
    jobs = [subprocess.Popen(cmd, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True) for cmd in (
        ["make", "-C", str(d / "src" / "host"), "-j3", f"BUILD_DIR={d}/build", "tools"],
        ["make", "-C", str(h.REPO_ROOT / "sw"), "-j4", "ENV=u50_board", f"B={d}/sw", *elfs])]
    for j in jobs:
        out, _ = j.communicate(timeout=600)
        assert j.returncode == 0, out[-3000:]
    p = subprocess.run(directed, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, timeout=600)
    assert p.returncode == 0, p.stdout[-3000:]
    for m, v, pid in (("bl", 128, "OcelotReference128"), ("cf", 128, "U50CacheFlexVLEN128"), ("bl", 256, "OcelotReference256"),
                      ("cf", 256, "U50CacheFlexVLEN256")):
        for sub, p in _programs(m):
            for ext in ("elf", "manifest.json"):
                make_bundle.put(d / "sw" / "elf" / f"{m}-{v}" / sub / f"{p}.{ext}", d / "guest" / pid / f"{p}.{ext}")
    return d, rev


@pytest.mark.parametrize("vlen,mode,pid", plan.order((128,)))
def test_every_planned_command_is_accepted_by_the_host_tools(real, tmp_path, vlen, mode, pid):
    """The mock refuses to execute RISC-V code (UNSUPPORTED), after the command line, image, manifest and buffers passed."""
    d, rev = real
    other = dict(plan.PROFILES[256])[mode]
    env = {k: v for k, v in os.environ.items() if k != "CF_ROOT"}
    n = 0
    for tid in plan.T:
        for i, s in enumerate(plan.T[tid]["steps"] if plan.applies(tid, vlen, mode) else []):
            if not s["cmd"][0].startswith("u50-"):
                continue
            words = dict(dev=f"mock:vlen={vlen},mode={mode},dram=0x10000000", guest=d / "guest" / pid, other=d / "guest" / other,
                         out=tmp_path)
            cmd = plan.fill(s["cmd"], **words)
            if "--program" in cmd:                    # the mock card is already programmed
                k = cmd.index("--program")
                del cmd[k:k + 2]
            rec = tmp_path / "r.json"
            p = subprocess.run([str(d / "build" / "bin" / cmd[0]), *cmd[1:], "--test-id", tid, "--receipt", str(rec), "--quiet"],
                               capture_output=True, text=True, timeout=60, env=env)
            r = json.loads(rec.read_text())
            r = r[0] if isinstance(r, list) else r
            got = r["host"]["outcome"]
            if s["expect"] == "reject" and tid != "HOST-T02":
                assert p.returncode == 1 and got in ("ABI_MISMATCH", "RANGE", "OVERLAP"), (tid, got, r["host"]["error"])
            elif cmd[0] == "u50-run":
                assert p.returncode == 2 and got == "UNSUPPORTED", (tid, got, r["host"]["error"], p.stderr)
            else:
                assert p.returncode == 2 and got == "OK", (tid, got, r["host"]["error"], p.stderr)
            assert {k: r["source_revisions"][k] for k in ("parent", "chipyard", "ocelot")} == {
                k: rev[k] for k in ("parent", "chipyard", "ocelot")}
            assert r["spec_revisions"]["specs_sha256"] == rev["specs_sha256"]
            n += 1
    assert n > 60
