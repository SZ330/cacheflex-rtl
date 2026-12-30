"""On-card U50 receipts without a card, and the readiness matrix (board_receipts.py): every required on-card test
has a valid BLOCKED receipt that carries no measurement, and the aggregate refuses gaps and invalid receipts."""

import json
import re
import sys

import pytest

import fpga_harness as h

from cfcontracts.registry import load_registry, profile_by_id

sys.path.insert(0, str(h.SCRIPTS))
import board_receipts as br  # noqa: E402
import make_bundle  # noqa: E402

plan = br.plan

REG = load_registry()


def _run(monkeypatch, *argv):
    monkeypatch.setattr(sys, "argv", ["board_receipts.py", *map(str, argv)])
    return br.main()


@pytest.fixture()
def bundle(tmp_path):
    p = tmp_path / "INDEX.json"
    p.write_text(json.dumps({"bundle_id": "b", "source_revisions": {"chipyard": "a" * 40, "ocelot": "b" * 40},
                             "profiles": [{"id": i, "xclbin": None, "xclbin_sha256": None} for _, _, i in plan.order()],
                             "files": [], "linux_guest": None, "on_card_tests": make_bundle.on_card_tests()}))
    return p


@pytest.fixture()
def blocked(tmp_path, monkeypatch, bundle):
    assert _run(monkeypatch, "blocked", "--run-id", "t", "--out-root", tmp_path / "out", "--bundle", bundle) == 0
    return sorted((tmp_path / "out").rglob("manifest.json"))


def test_every_on_card_test_has_a_blocked_receipt(blocked, bundle):
    got = {r["test_id"]: r for r in map(h.load, blocked)}
    want = {"U50-C%02d" % i for i in range(5)} | {"U50-V%02d" % i for i in (2, 3, 4, 5, 6, 9)} | {"U50-V09b"} \
        | {"FPGA-HW-%02d" % i for i in range(1, 13)} | {"U50-S%02d" % i for i in range(1, 16)} \
        | {"U50-LNX-%02d" % i for i in range(1, 6)} | {"LNX-T13", "LNX-T14"} | {"U50-W%02d" % i for i in range(1, 7)} \
        | {"U50-P%02d" % i for i in (5, 6, 7)} | {"HOST-T%02d" % i for i in range(1, 13)}
    assert set(got) == want
    for tid, r in got.items():
        assert (r["status"], r["environment"], r["correctness"]["verdict"]) == ("BLOCKED", "u50_board", "NOT_RUN")
        assert (r["source_revisions"]["chipyard"], r["source_revisions"]["ocelot"]) == ("a" * 40, "b" * 40)     # of the bundle
        assert r["runtime_mode"] == "linux_guest" if "LNX" in tid else r["runtime_mode"] in ("bare_metal", "none")
        assert all(v is None for v in r["measurements"].values()), tid
        b = r["config"]["board"]
        assert b["profiles_not_run"] == [p for v, m, p in plan.order() if plan.applies(tid, v, m)]
        assert b["bundle"] == {"bundle_id": "b", "index_sha256": h.flow.sha256_file(bundle), "link_cattrip_sha256": None, "xclbin_sha256": {}}
        (art,) = r["artifacts"]
        assert art["sha256"] == b["bundle"]["index_sha256"] and art["kind"] == "deployment_bundle_index"
        assert len(b["commands"]) == len(plan.example(tid)) >= len(plan.steps(tid, "cf")) and tid in b["runner"]
        why = [x["reason"] for x in r["blockers"]]
        assert "no Alveo U50" in why[0] and all(x["next_action"] for x in r["blockers"])
        assert "J18" in why[1] and "--attest U50-B03=b03.json" in r["blockers"][1]["next_action"]      # a person's, whatever is linked
        assert "no profile has an .xclbin" in why[2]
        t = plan.T[tid]
        no_linux = [x for x in why if "no guest Linux images" in x]
        assert bool(no_linux) == ("LNX" in tid)
        erratum = any(s.get("user_rvv") for s in t["steps"])
        assert len(why) == 3 + bool(t["missing"]) + bool(t["needs"]) + len(no_linux) + erratum, (tid, why)      # a test without commands says so
        assert "scripts/xsd/k2f.xsl" in r["blockers"][2]["prerequisite"] and b["note"] == t["note"]


def test_a_bundle_with_linux_images_does_not_ask_for_them(tmp_path, monkeypatch, bundle):
    bundle.write_text(json.dumps(dict(json.loads(bundle.read_text()), linux_guest={"bundle": "guest/linux/linux_rvv_bundle.json"})))
    assert _run(monkeypatch, "blocked", "--run-id", "t", "--out-root", tmp_path / "out", "--bundle", bundle) == 0
    got = [h.load(p) for p in (tmp_path / "out").rglob("U50-LNX-*/manifest.json")]
    assert len(got) == 5 and all(r["status"] == "BLOCKED" for r in got)
    assert "no guest Linux images" not in json.dumps([r["blockers"] for r in got])


def test_blocked_receipts_name_the_profiles_without_a_bitstream(tmp_path, monkeypatch, bundle):
    """a partly linked bundle: the receipt says which profiles have an .xclbin, and does not say that no link was run"""
    j = json.loads(bundle.read_text())
    for p in j["profiles"][:6]:
        p["xclbin"], p["xclbin_sha256"] = "xclbin/%s.xclbin" % p["id"], "c" * 64
    j["files"] = [{"path": "evidence/link_cattrip.json", "sha256": "d" * 64}]
    bundle.write_text(json.dumps(j))
    assert _run(monkeypatch, "blocked", "--run-id", "t", "--out-root", tmp_path / "out", "--bundle", bundle) == 0
    r = h.load(next((tmp_path / "out").rglob("U50-C00/manifest.json")))
    board = r["config"]["board"]["bundle"]
    assert board["xclbin_sha256"] == {p["id"]: "c" * 64 for p in j["profiles"][:6]} and board["link_cattrip_sha256"] == "d" * 64
    (b,) = [b for b in r["blockers"] if "J18" in b["reason"]]
    assert "(6 in this bundle)" in b["reason"] and "d" * 64 in b["evidence"]
    (b,) = [b for b in r["blockers"] if "no .xclbin for" in b["reason"]]
    assert all(p["id"] in b["reason"] for p in j["profiles"][6:]) and not any(p["id"] in b["reason"] for p in j["profiles"][:6])
    assert "has not been run" not in b["reason"] and "BUILD-07b" in b["evidence"]


def test_the_store_buffer_hang_blocks_rvv_demand_paging_only(blocked):
    """tt_store_buffer.sv (HW-SAFE-01 item 3, V-022): a prerequisite of Linux tests that run RVV code, not of scalar Linux; and
    no test that runs vstart_store claims the restarts it leaves out"""
    got = {r["test_id"]: r for r in map(h.load, blocked)}
    hit = {t: [b for b in r["blockers"] if "tt_store_buffer.sv" in json.dumps(b)] for t, r in got.items()}
    assert {t for t, b in hit.items() if b} == {"U50-LNX-04", "U50-LNX-05"}
    for t in ("U50-LNX-04", "U50-LNX-05"):
        (b,) = hit[t]
        assert "demand paging" in b["reason"] and "LINUX_SCALAR_ONLY" in b["reason"]
        assert b["reason"].startswith("U50-V09b has to pass in the session that runs this test")
        run = {(x["profile"], x["status"]) for x in h.load(h.REPO_ROOT / b["evidence"].split(":")[0])["tests"] if x["test_id"] == "U50-V09b"}
        assert run == {(p, "PASS") for _, _, p in plan.order((128, 256))}
        for x in ("U50-V09b PASS on the card", "feb6947c or newer", "masked and unmasked", "at VLEN 128 and at VLEN 256", "vstart=32"):
            assert x in b["prerequisite"]
    (b,) = [b for b in got["U50-LNX-03"]["blockers"] if "has to pass in the session" in b["reason"] or "have to pass in the session" in b["reason"]]
    assert b["reason"].startswith("U50-LNX-01, U50-LNX-02 and U50-S01 have to pass in the session that runs this test")
    assert "U50-V09b" not in json.dumps(b) and "decision_log.md R14" in b["evidence"]
    assert got["U50-V09b"]["config"]["board"]["profiles_not_run"] == [p for _, _, p in plan.order((128, 256))]
    noted = {t for t, r in got.items() if "neither those restarts (U50-V09b does) nor RVV demand paging" in (r["config"]["board"]["note"] or "")}
    assert noted == {"FPGA-HW-06", "U50-C00", "U50-V05", "U50-V09", "HOST-T12"}


def test_the_documented_linux_session_has_every_test_it_needs():
    """results/phase4/README.md: a session runs a test only after what it needs has passed in that session"""
    text = (h.REPO_ROOT / "results/phase4/README.md").read_text()
    lists = [m.split(",") for m in re.findall(r"--tests (\S+)", text)]
    assert lists
    for tests in lists:
        assert set(tests) <= set(plan.T) | set(plan.PREFLIGHT)
        assert {t for t in plan.T if t.startswith("U50-LNX-") or t == "LNX-T14"} <= set(tests)
        assert {n for t in tests if t in plan.T for n in plan.T[t]["needs"]} | set(plan.PREFLIGHT) <= set(tests)


def test_the_reserved_vector_word_erratum_is_in_the_receipts_and_the_matrix(tmp_path, monkeypatch, blocked):
    """contracts/decision_log.md R14 item 6 and R15 item 3: every receipt says that its bitstreams have it and how the test is exposed;
    it is a blocker of the guest Linux tests with vector code in user mode"""
    exposed = {"U50-LNX-03", "U50-LNX-04", "U50-LNX-05"}
    said = {}
    for r in map(h.load, blocked):
        tid, board = r["test_id"], r["config"]["board"]
        assert board["errata"] == [dict(plan.ERRATUM, this_test=plan.exposure(tid))], tid
        said.setdefault(plan.exposure(tid), set()).add(tid)
        hit = [b for b in r["blockers"] if plan.ERRATUM["id"] in b["reason"]]
        assert len(hit) == (tid in exposed), tid
        for b in hit:
            assert "every current U50 bitstream" in b["reason"] and "Phase2-Ocelot-OPV-Fix" in b["prerequisite"]
            assert "new bitstreams" in b["prerequisite"] and set(b["evidence"].split(", ")) == set(plan.ERRATUM["evidence"])
    assert "Phase2-Ocelot-OPV-Fix" in plan.ERRATUM["fix"] and "every current U50 bitstream" in plan.ERRATUM["bitstreams"]
    by = {t: k.split(":")[0] for k, v in said.items() for t in v}
    assert {t for t in by if by[t] == "exposed, a stop is likely"} == exposed
    assert {t for t in by if by[t] == "not exposed"} == {"U50-LNX-01", "U50-LNX-02", "LNX-T13", "LNX-T14"}
    assert {by[t] for t in ("U50-V04", "U50-W02", "U50-S01", "FPGA-HW-06", "U50-P05", "HOST-T08")} == {"exposed"}
    assert {by[t] for t in ("U50-P07", "HOST-T01")} == {"no guest code"}
    for path in plan.ERRATUM["evidence"]:                            # FAIL runs of the same Ocelot revision as the bitstreams
        r = h.load(h.REPO_ROOT / path)
        assert r["status"] == "FAIL" and r["environment"] == "rtl_sim" and plan.ERRATUM["ocelot"] == r["source_revisions"]["ocelot"]
    _run(monkeypatch, "matrix", tmp_path / "out", "--out", tmp_path / "m.json")
    assert h.load(tmp_path / "m.json")["errata"] == [dict(plan.ERRATUM, linux_tests=sorted(exposed))]


def test_bitstreams_of_the_fixed_rtl_do_not_carry_the_erratum(tmp_path, monkeypatch, bundle):
    """an index with an empty list says so (make_bundle.py --staged); one without the key does not"""
    index = json.loads(bundle.read_text())
    assert plan.has_erratum(index) and plan.has_erratum(dict(index, errata=[plan.ERRATUM])) and not plan.has_erratum(dict(index, errata=[]))
    bundle.write_text(json.dumps(dict(index, errata=[])))
    assert _run(monkeypatch, "blocked", "--run-id", "t", "--out-root", tmp_path / "out", "--bundle", bundle) == 0
    for r in map(h.load, (tmp_path / "out").rglob("manifest.json")):
        assert r["config"]["board"]["errata"] == [] and not [b for b in r["blockers"] if plan.ERRATUM["id"] in b["reason"]]
    _run(monkeypatch, "matrix", tmp_path / "out", "--out", tmp_path / "m.json")
    assert h.load(tmp_path / "m.json")["errata"] == []


def test_the_committed_index_says_truly_whether_its_bitstreams_have_the_erratum():
    """without it only when every .xclbin was traced to a revision with the fix, and its receipts then name no erratum either"""
    index = h.load(h.REPO_ROOT / "fpga/u50/bundle/INDEX.json")
    rtl = index.get("xclbin_ocelot") or index["source_revisions"]["ocelot"]
    assert (rtl in plan.FIXED_IN) != (rtl == plan.ERRATUM["ocelot"]) and plan.has_erratum(index) == (rtl == plan.ERRATUM["ocelot"])
    for p in h.newest_run("u50-board-r").rglob("manifest.json"):
        r = h.load(p)
        assert bool(r["config"]["board"]["errata"]) == plan.has_erratum(index), p
        assert r["source_revisions"]["ocelot"] == index["source_revisions"]["ocelot"], p


def test_fpga_hw_pass_is_never_credited_to_another_gate(tmp_path, monkeypatch, blocked):
    """a PASS of all of FPGA-HW-01..12 leaves the preflight (U50-B) and the SPM gates (U50-S) as their own receipts say"""
    monkeypatch.setattr(br.flow, "validate_file", lambda *_: [])      # the edited receipts only have to reach the matrix
    for p in blocked:
        r = h.load(p)
        if r["test_id"].startswith("FPGA-HW-"):
            p.write_text(json.dumps(dict(r, status="PASS", blockers=[])))
    out = tmp_path / "matrix.json"
    _run(monkeypatch, "matrix", tmp_path / "out", h.newest_run("u50-board-r"), "--out", out)
    m = json.loads(out.read_text())
    status = {t: (e or {}).get("status") for t, e in m["board"].items()}
    assert {t for t, s in status.items() if s == "PASS"} == {"FPGA-HW-%02d" % i for i in range(1, 13)}
    assert all(status["U50-S%02d" % i] == "BLOCKED" for i in range(1, 16))
    assert {status["U50-B%02d" % i] for i in range(1, 9)} <= {"BLOCKED", None}
    assert not [s for s, _ in br.PER_WIDTH.values() if s.startswith("FPGA-HW")] and "not counted for U50-B or U50-S" in m["scope"]


@pytest.mark.parametrize("passed,unmet", [
    ({"U50-LNX-04", "U50-LNX-05"}, {"U50-LNX-04", "U50-LNX-05"}), ({"U50-LNX-04", "U50-V09b"}, set()),
    ({"FPGA-HW-%02d" % i for i in range(1, 13)} | {"U50-LNX-01", "U50-LNX-02"}, set()),
    ({"U50-LNX-01", "U50-LNX-03", "U50-V09b"}, {"U50-LNX-03"}),
    ({"U50-LNX-01", "U50-LNX-02", "U50-LNX-03", "U50-S01"}, set())],
    ids=["rvv linux", "with V09b", "G5, scalar linux", "driver checks", "driver checks with 01, 02 and S01"])
def test_the_matrix_wants_what_a_linux_test_needs(tmp_path, monkeypatch, blocked, passed, unmet):
    """VERIFICATION_SPEC section 5: U50-V09b is a prerequisite of U50-LNX-04 and 05, not of FPGA-HW-01..12 or
    U50-LNX-01..03; U50-LNX-03 needs U50-LNX-01, U50-LNX-02 and U50-S01 (contracts/decision_log.md R14)"""
    monkeypatch.setattr(br.flow, "validate_file", lambda *_: [])
    for p in blocked:
        r = h.load(p)
        if r["test_id"] in passed:
            p.write_text(json.dumps(dict(r, status="PASS", blockers=[])))
    out = tmp_path / "matrix.json"
    rc = _run(monkeypatch, "matrix", tmp_path / "out", "--out", out)
    m = json.loads(out.read_text())
    assert {x.split()[0] for x in m["unmet"]} == unmet and not (unmet and (rc == 0 or m["complete"]))
    assert sorted(m["unmet"]) == sorted(f"{t} is PASS and {n}, which it needs, is BLOCKED" for t in unmet for n in plan.T[t]["needs"] if n not in passed)


def test_receipts_of_a_run_are_never_replaced(tmp_path, monkeypatch, blocked, bundle):
    before = {p: p.read_bytes() for p in blocked}
    with pytest.raises(SystemExit, match="new --run-id"):
        _run(monkeypatch, "blocked", "--run-id", "t", "--out-root", tmp_path / "out", "--bundle", bundle)
    assert {p: p.read_bytes() for p in (tmp_path / "out").rglob("manifest.json")} == before


def test_blocked_receipts_need_the_current_plan(tmp_path, monkeypatch, bundle):
    j = json.loads(bundle.read_text())
    del j["on_card_tests"]["HOST-T04"]
    bundle.write_text(json.dumps(j))
    with pytest.raises(SystemExit, match="another test plan"):
        _run(monkeypatch, "blocked", "--run-id", "t", "--out-root", tmp_path / "out", "--bundle", bundle)


def test_matrix_is_complete_only_with_every_receipt(tmp_path, monkeypatch, blocked):
    root = tmp_path / "out"
    assert h.run_py([h.SCRIPTS / "run_u50_flow.py", "preflight", "--run-id", "p", "--out-root", root], timeout=600).returncode == 0
    out = tmp_path / "matrix.json"
    assert _run(monkeypatch, "matrix", root, "--out", out) == 1   # no build receipts yet
    assert len({x for x in json.loads(out.read_text())["missing"] if x.split()[0] in br.BUILD_TESTS}) == 3 * len(profile_by_id(REG))
    assert h.run_py([h.SCRIPTS / "run_u50_flow.py", "soc-blocked", "--all", "--run-id", "s", "--out-root", root],
                    timeout=600).returncode == 0
    assert _run(monkeypatch, "matrix", root, "--out", out) == 1   # U50-P04 also needs the shell receipts with the audit
    m = json.loads(out.read_text())
    assert {x.split()[0] for x in m["missing"]} == {"U50-P04"}
    assert _run(monkeypatch, "matrix", root, next(h.EVIDENCE.glob("*/*-u50-stub")), "--out", out) == 0
    m = json.loads(out.read_text())
    for prof, row in m["per_width_gates"].items():
        assert list(row) == list(br.PER_WIDTH)
        assert {t: e["status"] for t, e in row.items()} == dict.fromkeys(row, "BLOCKED") | {"U50-P04": "PASS"}, prof
    assert m["complete"] and list(m["builds"]) == sorted(m["builds"], key=lambda p: (
        profile_by_id(REG)[p]["vlen_bits"], profile_by_id(REG)[p]["mode"]))
    for e in list(m["board"].values()) + [x for row in m["builds"].values() for x in row.values()]:
        assert e["status"] == "BLOCKED" and re.fullmatch("[0-9a-f]{64}", e["sha256"])
        assert h.flow.sha256_file(tmp_path / e["receipt"]) == e["sha256"]
    for e in [x for part in ("builds", "per_width_gates") for row in m[part].values() for x in row.values()] + list(m["board"].values()):
        assert ("blockers" in e) == (e["status"] == "BLOCKED")     # what is missing and what to do next, without opening the receipt
        assert all(b[k] for b in e.get("blockers", []) for k in ("reason", "prerequisite", "next_action"))
    r = h.load(blocked[0])
    r["status"] = "PASS"
    blocked[0].write_text(json.dumps(r))
    assert _run(monkeypatch, "matrix", root, "--out", out) == 1   # an invalid receipt is refused
    assert not out.exists()                                       # and the matrix that cites its earlier content is gone
