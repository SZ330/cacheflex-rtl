"""LNX-T13, the host's half: `u50-run --handoff N` exchanges data with a running guest through HOST_SHARED.

The mock guest plays the guest's half, right or with one fault; the host has to notice each fault.  This says
nothing about caches: linux/rvv/hostshm and experiments/phase4_u50_linux test the guest's half."""

import re
import sys

import pytest

import u50_harness as h

SHARED = h.MM["HOST_SHARED_BASE"]
SHA = re.compile(r"[0-9a-f]{64}$")
STALE, UNCLEAN, GUARD, WRONG, ORDER, COLD, EARLY, GIVES_UP, TORN = range(1, 10)


def run(tmp_path, rounds=4, fault=0, expect=None, extra=(), sel="mock"):
    g = h.make_guest(tmp_path, text=h.cfmg("HANDOFF", arg=fault, work=1 << 62))
    args = ["--device", sel] + g.args() + ["--handoff", str(rounds), "--timeout-ms", "20000"] + list(extra)
    return h.run("run", *args, tmp_path=tmp_path, expect=expect).r


def test_every_round_is_checked_in_both_directions(tmp_path):
    r = run(tmp_path, rounds=6)
    ho = r["host"]["handoff"]
    assert ho["verdict"] == "PASS", ho
    assert (ho["rounds_requested"], ho["rounds_done"], ho["guards_intact"], ho["guest_said_bye"]) == (6, 6, True, True)
    assert [(x["round"], x["bytes"], x["warm"]) for x in ho["rounds"]] == [
        (1, 0x10000, False), (2, 0x10000, True), (3, 0x100000, True), (4, 0x1000, True), (5, 0x10000, False),
        (6, 0x10000, True)]
    hashes = set()
    for x in ho["rounds"]:
        assert x["h2g_sha256"] == x["guest_h2g_sha256"] and x["g2h_sha256"] == x["guest_g2h_sha256"]
        assert SHA.match(x["h2g_sha256"]) and SHA.match(x["g2h_sha256"]) and x["reply_matches"] is True
        hashes |= {x["h2g_sha256"], x["g2h_sha256"]}
    assert len(hashes) == 12
    # the exchange proves the data path, not the whole guest program: it never makes the run a PASS by itself
    assert r["status"] != "PASS" and r["correctness"]["verdict"] == "NOT_RUN"


def test_the_host_stays_inside_host_shared_and_logs_the_transfers(tmp_path):
    log = run(tmp_path)["host"]["dma_log"]
    ho = [e for e in log if e["reason"].startswith("handoff")]
    assert {e["dir"] for e in ho} == {"to_device", "from_device"}
    for e in ho:
        assert SHARED + 0x1000 <= int(e["gpa"], 16) and int(e["gpa"], 16) + e["size"] <= SHARED + 0xEFF000


def test_two_runs_send_different_data(tmp_path):
    """HBM keeps its contents over a reset: equal data could pass without any DMA."""
    a, b = (run(tmp_path / n, rounds=1)["host"]["handoff"] for n in "ab")
    assert a["seed"] != b["seed"] and a["rounds"][0]["h2g_sha256"] != b["rounds"][0]["h2g_sha256"]


@pytest.mark.parametrize("fault,done,why", [
    (STALE, 1, "round 2: the guest hashed other data than the host wrote"),
    (UNCLEAN, 1, "round 2: the host read other data than the guest hashed"),
    (GUARD, 4, "guard page"),
    (WRONG, 1, "round 2: the reply is not the one of this round's data"),
    (ORDER, 1, "expected OFFER of round 2"),
    (COLD, 4, "no line of a warm round still read as the old data"),
    (EARLY, 1, "the guest stopped after 1 of 4 rounds"),
    (GIVES_UP, 1, "the guest gave up in round 2"),
])
def test_faults_of_the_guest_are_noticed(tmp_path, fault, done, why):
    r = run(tmp_path, fault=fault)
    ho = r["host"]["handoff"]
    assert ho["verdict"] == "FAIL" and why in ho["detail"], ho
    assert ho["rounds_done"] == done
    assert r["status"] == "FAIL" and r["correctness"]["verdict"] == "FAIL"


def test_a_half_written_control_block_is_read_again(tmp_path):
    assert run(tmp_path, fault=TORN)["host"]["handoff"]["verdict"] == "PASS"


def test_a_run_without_the_option_has_no_exchange(tmp_path):
    g = h.make_guest(tmp_path)
    r = h.run("run", *(["--device", "mock"] + g.args()), tmp_path=tmp_path).r
    assert "handoff" not in r["host"]


@pytest.mark.parametrize("extra", [["--handoff", "0"], ["--handoff", "17"], ["--handoff", "2", "--expect-sha256", "0" * 64],
                                   ["--handoff", "2", "--oracle", "gemm"]])
def test_bad_options_are_usage_errors(tmp_path, extra):
    g = h.make_guest(tmp_path)
    h.run("run", *(["--device", "mock"] + g.args() + extra), tmp_path=tmp_path, expect=64)


@pytest.mark.parametrize("fault,rounds,why", [
    (0, 8, None),
    (0, 7, "the host's side of the exchange: PASS, 7 of 8 rounds"),
    (STALE, 8, "the host's side of the exchange: FAIL, 1 of 8 rounds: round 2: the guest hashed other data than the host wrote"),
    (EARLY, 8, "the host's side of the exchange: FAIL, 1 of 8 rounds: the guest stopped after 1 of 8 rounds"),
])
def test_the_board_session_judges_the_receipt_of_this_tool(tmp_path, fault, rounds, why):
    """tests/fpga gives the judge a stand-in's receipts; here u50-run itself writes them"""
    for d in ("fpga/u50/board", "tests/fpga"):
        if str(h.REPO_ROOT / d) not in sys.path:
            sys.path.append(str(h.REPO_ROOT / d))
    import board_plan as plan
    import board_session
    import linux_boot_console

    step = plan.T["LNX-T13"]["steps"][0]
    mode = step["boot_mode"]
    receipt = run(tmp_path, rounds=rounds, fault=fault)
    (tmp_path / "stdout.txt").write_text("")
    (tmp_path / "console.txt").write_text(linux_boot_console.console(mode, "handoff", 128))
    session = object.__new__(board_session.Session)                 # judge() needs no bundle and no device
    code = h.EXIT[receipt["status"]]
    bad = session.judge(step, step["only"], 128, code, False, [receipt], tmp_path)
    assert bad == [] if why is None else any(why in b for b in bad), bad
    assert session.judge(step, step["only"], 128, code, False, [dict(receipt, host=dict(receipt["host"], handoff=None))], tmp_path)
