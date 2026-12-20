"""SIM-006 cross-domain memory-order scoreboard (VERIFICATION_SPEC.md section 3, O-01..O-12).

The scoreboard is qualified three ways: correct out-of-order dual-LSQ TLM runs must produce zero violations
and the SIM-003 program-order final state at every width; each O-rule's injected TLM bug must be flagged with
that O-id; and hand-tampered event logs (dropped / duplicated installs, wrong data, bogus blocked_by sets) must
be rejected.  These are scoreboard self-qualification results, not mechanism-equivalence claims."""

import copy

import pytest

from cforacle import lsqtlm, osuite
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


def test_every_tlm_bug_has_a_directed_detector():
    assert sorted(osuite.BUG_FOR.values()) == sorted(lsqtlm.BUGS)
    assert sorted(osuite.BUG_FOR) == list(osuite.OIDS)


@pytest.mark.parametrize("bug", lsqtlm.BUGS)
def test_random_programs_expose_each_bug(bug):
    oid = [o for o, b in osuite.BUG_FOR.items() if b == bug][0]
    for seed in range(120):
        prog = lsqtlm.random_program(seed, n=40, vlenb=64)
        res = lsqtlm.TLM(prog, vlenb=64, seed=seed, bugs=(bug,)).run()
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
