"""SIM-006 cross-domain memory-order scoreboard (VERIFICATION_SPEC.md section 3, O-01..O-12).

The scoreboard is qualified three ways: correct out-of-order dual-LSQ TLM runs must produce zero violations
and the SIM-003 program-order final state at every width; each O-rule's injected TLM bug must be flagged with
that O-id; and hand-tampered event logs (dropped / duplicated installs, wrong data, bogus blocked_by sets) must
be rejected.  These are scoreboard self-qualification results, not mechanism-equivalence claims."""

import copy

import pytest

from cforacle import lsqtlm, ordering, osuite
from cforacle.registry import VLENS
from cforacle.scoreboard import Scoreboard

CASES = [(vlen, oid) for vlen in VLENS for oid in osuite.OIDS]


@pytest.mark.parametrize("vlen,oid", CASES, ids=["%s@%d" % (o, v) for v, o in CASES])
def test_directed_o_rule(vlen, oid):
    r = osuite.check(oid, vlen)
    assert r["passed"], "\n".join(r["failures"])
    assert r["events"] > 0 and r["counters"]["spm_lsq_ops"] > 0


@pytest.mark.parametrize("vlen", VLENS)
def test_random_hazard_dense_programs_clean(vlen):
    r = osuite.random_campaign(vlen, seeds=25, n=40)
    assert r["passed"], "\n".join(r["failures"])


@pytest.mark.parametrize("completion", ordering.COMPLETIONS)
@pytest.mark.parametrize("vlen", VLENS)
def test_random_programs_with_status_reads_clean(vlen, completion):
    """spm_status reads and spm_deallocate drains between hazards, in both bridge completion modes."""
    r = osuite.random_campaign(vlen, seeds=25, n=40, completion=completion, status_reads=True)
    assert r["passed"], "\n".join(r["failures"])


@pytest.mark.parametrize("vlen,oid", CASES, ids=["%s@%d" % (o, v) for v, o in CASES])
def test_directed_o_rule_visible_by_retirement(vlen, oid):
    """Every O-rule also holds for a device that completes bridges by ROB retirement, with no retired-but-pending
    record; installs both before the commit and in the same event as the commit occur."""
    prog = osuite.program(oid, vlen // 8)
    sb = Scoreboard(prog, vlen, completion=ordering.BY_RETIREMENT)
    before = on = 0
    for seed in range(12):
        res = lsqtlm.TLM(prog, vlenb=vlen // 8, seed=seed, completion=ordering.BY_RETIREMENT).run()
        assert sb.check(res) == [], seed
        assert sb.stats["bridges_visible_after_commit"] == 0
        before += sb.stats["bridges_visible_before_commit"]
        on += sb.stats["bridges_visible_on_commit"]
    if oid != "O-11":                     # both O-11 bridges fault or are squashed
        assert before > 0 and on > 0


def test_every_tlm_bug_has_a_directed_detector():
    assert sorted(b for bugs in osuite.BUGS_FOR.values() for b in bugs) == sorted(lsqtlm.BUGS)
    assert sorted(osuite.BUGS_FOR) == list(osuite.OIDS)


@pytest.mark.parametrize("bug", lsqtlm.BUGS)
def test_random_programs_expose_each_bug(bug):
    oid = [o for o, bugs in osuite.BUGS_FOR.items() if bug in bugs][0]
    for seed in range(120):
        prog = lsqtlm.random_program(seed, n=40, vlenb=64)
        if bug.startswith("o10_pending"):                 # only a status read can expose the count
            prog = lsqtlm.with_status_reads(prog, seed)
        res = lsqtlm.TLM(prog, vlenb=64, seed=seed, bugs=(bug,), max_cycles=2000).run()
        if any(v.rule == oid for v in Scoreboard(prog, 512).check(res)):
            return
    pytest.fail("%s never flagged as %s on 120 random programs" % (bug, oid))


# ---- tampered event logs -------------------------------------------------------------------------------
@pytest.fixture(scope="module")
def o05_run():
    prog = osuite.program("O-05", 64)        # sst S:0 ; wb S:0 -> A ; ld A
    res = lsqtlm.TLM(prog, vlenb=64, seed=1).run()
    sb = Scoreboard(prog, 512)
    assert sb.check(res) == []
    return sb, res


def _rules(sb, res):
    return sorted({v.rule for v in sb.check(res)})


def test_dropped_install_rejected(o05_run):
    sb, res = o05_run
    r = copy.deepcopy(res)
    r["events"] = [e for e in r["events"] if not (e["ev"] == "install" and e["uid"] == 1)]
    assert "O-12" in _rules(sb, r)


def test_duplicated_install_rejected(o05_run):
    sb, res = o05_run
    r = copy.deepcopy(res)
    inst = [e for e in r["events"] if e["ev"] == "install" and e["uid"] == 1][0]
    r["events"].append(dict(inst, seq=max(e["seq"] for e in r["events"]) + 1))
    assert "O-12" in _rules(sb, r)


def test_wrong_read_data_rejected(o05_run):
    sb, res = o05_run
    r = copy.deepcopy(res)
    for e in r["events"]:
        if e["ev"] == "read" and e["uid"] == 2:
            e["data"] = "00" * (len(e["data"]) // 2)
    assert _rules(sb, r) != []


def test_read_before_install_rejected(o05_run):
    sb, res = o05_run
    r = copy.deepcopy(res)
    inst = [e for e in r["events"] if e["ev"] == "install" and e["uid"] == 1][0]
    read = [e for e in r["events"] if e["ev"] == "read" and e["uid"] == 2][0]
    inst["seq"], read["seq"] = read["seq"], inst["seq"]
    r["events"].sort(key=lambda e: e["seq"])
    assert "O-05" in _rules(sb, r) or "O-06" in _rules(sb, r)


def test_unrelated_blocked_by_rejected(o05_run):
    sb, res = o05_run
    r = copy.deepcopy(res)
    waits = [e for e in r["events"] if e["ev"] == "wait"]
    assert waits
    waits[0]["blocked_by"] = [0]                # an older, already-completed, unrelated SPM store
    assert "O-09" in _rules(sb, r)


def test_deadlock_is_a_liveness_violation():
    prog = osuite.program("O-01", 64)
    res = lsqtlm.TLM(prog, vlenb=64, seed=0, max_cycles=3).run()
    assert res["deadlock"]
    assert "LIVENESS" in _rules(Scoreboard(prog, 512), res)


# ---- O-09 progress and O-10 completion rules ---------------------------------------------------------------
@pytest.mark.parametrize("completion", ordering.COMPLETIONS)
def test_o09_progress_measured_and_sensitive(completion):
    good = osuite.o09_progress(512, completion)
    assert len(good["progress"]["rounds"]) >= 8 and ordering.o09_errors(good) == []
    stalled = osuite.o09_progress(512, completion, bugs=("o09_global_stall",))
    errs = ordering.o09_errors(stalled)
    assert stalled["hardware_evidence"]["value"] == 0
    assert any("stalled" in e for e in errs) and any("hardware_evidence.value" in e for e in errs)


def _run(name, completion, seed=0, bugs=()):
    prog = osuite.o10_program(name, 64)
    res = lsqtlm.TLM(prog, vlenb=64, seed=seed, bugs=bugs, completion=completion, max_cycles=2000).run()
    return Scoreboard(prog, 512, completion=completion), res


@pytest.mark.parametrize("completion", ordering.COMPLETIONS)
def test_fence_retires_with_a_younger_bridge_outstanding(completion):
    for seed in range(12):
        sb, res = _run("fence_younger_bridge", completion, seed)
        assert not res["deadlock"] and sb.check(res) == []
        assert sb.stats["fences_with_younger_outstanding"] >= 1
    sb, res = _run("fence_younger_bridge", completion, bugs=("o10_fence_waits_younger",))
    assert res["deadlock"] and {"O-10", "LIVENESS"} <= set(_rules(sb, res))


def test_same_event_commit_accepted_later_visibility_rejected():
    sb, res = _run("deallocate_drain", ordering.BY_RETIREMENT)
    commit = [e for e in res["events"] if e["ev"] == "commit" and e["uid"] == 1][0]
    inst = [e for e in res["events"] if e["ev"] == "install" and e["uid"] == 1][0]
    for order in (-0.5, 0.5):                            # same cycle, logged before or after the commit record
        r = copy.deepcopy(res)
        e = [x for x in r["events"] if x["ev"] == "install" and x["uid"] == 1][0]
        e.update(t=commit["t"], seq=commit["seq"] + order)
        r["events"].sort(key=lambda x: x["seq"])
        assert "O-10" not in _rules(sb, r) and sb.stats["bridges_visible_on_commit"] >= 1
    r = copy.deepcopy(res)
    e = [x for x in r["events"] if x["ev"] == "install" and x["uid"] == 1][0]
    e.update(t=commit["t"] + 1, seq=commit["seq"] + 0.5)
    r["events"].sort(key=lambda x: x["seq"])
    assert inst["t"] <= commit["t"] and "O-10" in _rules(sb, r)


@pytest.mark.parametrize("completion", ordering.COMPLETIONS)
def test_pending_bridges_is_a_live_count(completion):
    peak = 0
    for seed in range(12):
        sb, res = _run("pending_multi", completion, seed)
        assert sb.check(res) == []
        peak = max(peak, sb.stats["max_pending_read"])
        assert [e["value"] for e in res["events"] if e["ev"] == "csr_read"][-1] == 0      # quiesced
    assert peak > 1
    sb, res = _run("pending_multi", completion)
    for e in res["events"]:
        if e["ev"] == "csr_read":
            e["value"] += 1                              # tampered: never 0, never the live count
    assert "O-10" in _rules(sb, res)


def test_early_install_flagged_in_by_retirement_mode():
    """by_retirement permits a visible bridge before its own commit, never before an older op retired (O-04)."""
    prog = osuite.program("O-04", 64)
    sb = Scoreboard(prog, 512, completion=ordering.BY_RETIREMENT)
    assert any("O-04" in _rules(sb, lsqtlm.TLM(prog, vlenb=64, seed=s, bugs=("o04_early_install",),
                                               completion=ordering.BY_RETIREMENT).run()) for s in range(40))
