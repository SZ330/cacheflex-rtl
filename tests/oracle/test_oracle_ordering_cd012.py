"""O-09 / O-10 (ISA-10) evidence rules and CD-012 workload scope rules of the receipt validator.

VERIFICATION_SPEC.md section 3 and BENCHMARK_PERF_SPEC.md section 2 (CD-012).  The receipts here are synthetic: they
test the validator and claim nothing about hardware."""

import copy
import json
import re

import pytest

from cforacle import cd012, ordering, receipts
from cforacle.registry import REPO_ROOT, VLENS, load_registry
from test_oracle_receipts import DEL, blocker, cf_validate, make, materialize

REG = load_registry()
SPECS = REPO_ROOT / "specs_cacheflex"


def _set(obj, dotted, value):
    keys = dotted.split("/")
    for k in keys[:-1]:
        obj = obj[int(k)] if isinstance(obj, list) else obj[k]
    k = int(keys[-1]) if isinstance(obj, list) else keys[-1]
    if value is DEL:
        del obj[k]
    else:
        obj[k] = value


# ------------------------------------------------------------------------------------------------ O-09 / O-10
# 8 rounds in the shape an RTL directed test measures (hidden time 519 of the 400-cycle shorter phase)
ROUNDS = [dict(zip(ordering.ROUND_KEYS, r)) for r in
          ((50, 198, 185), (50, 198, 206), (50, 178, 165), (50, 198, 144), (50, 198, 168), (50, 198, 185),
           (50, 198, 206), (50, 177, 165))]


def o09():
    return {"progress": {"rounds": copy.deepcopy(ROUNDS)},
            "hardware_evidence": {"counter": "cnt_bridge_overlap_loads", "value": 83}}


def o10(completion="by_retirement"):
    ev = {"completion": completion,
          "boundaries": {b: {"count": 4, "pending_at_request": 2, "undrained": 0} for b in ordering.BOUNDARIES},
          "pending_bridges": {"monitor": "spm_status CSR", "max_observed": 3, "quiesced_reads": 5, "quiesced_nonzero": 0}}
    if completion == "by_retirement":
        ev.update(
            commit_order={"monitor": "a_bridge_visible_by_commit", "bridges": 68, "visible_before_commit": 60,
                          "visible_on_commit": 8, "retired_pending": 0, "violations": 0},
            fence_younger_bridge={"case": "O-10/fence_younger_bridge", "fences_retired": 2, "younger_outstanding": 2,
                                  "deadlocks": 0},
            preemption_overlap={"case": "V-016/preempt_in_flight", "monitor": "c_irq_during_bridge", "requests": 6,
                                "overlapped_in_flight": 2, "torn_state": 0})
    return ev


def ordering_receipt(test_id, orderings, **kw):
    r = make(**kw)
    r.update(test_id=test_id, cell_id="rtl/vlen512", classification="PROJECT_EXTENSION")
    r["correctness"]["orderings"] = orderings
    return r


GOOD = {"O-09": lambda: {"O-09": o09()}, "O-10": lambda: {"O-09": o09(), "O-10": o10()},
        "ISA-10": lambda: {"O-09": o09(), "O-10": o10()}}


@pytest.mark.parametrize("test_id", sorted(GOOD))
def test_ordering_receipt_with_evidence_accepted(test_id):
    r = ordering_receipt(test_id, GOOD[test_id]())
    assert receipts.validate_receipt(r, REG) == [] and cf_validate(r, REG) == []


def test_retained_completion_accepted():
    assert receipts.validate_receipt(ordering_receipt("O-10", {"O-10": o10("retained")}), REG) == []


@pytest.mark.parametrize("test_id", sorted(GOOD))
@pytest.mark.parametrize("env", ("rtl_sim", "u50_board"))
def test_ordering_pass_without_evidence_rejected(test_id, env):
    r = ordering_receipt(test_id, None, env=env)
    for orderings in (DEL, None, {}, {"O-09": {"status": "PASS"}, "O-10": {"status": "PASS"}}):
        if orderings is DEL:
            r["correctness"].pop("orderings", None)
        else:
            r["correctness"]["orderings"] = orderings
        assert any(test_id in e for e in receipts.validate_receipt(r, REG)), orderings


def test_only_o09_o10_pass_receipts_need_the_evidence():
    for i in range(1, 13):
        oid = "O-%02d" % i
        if oid not in ordering.EVIDENCE_TEST_IDS:
            assert receipts.validate_receipt(ordering_receipt(oid, None), REG) == [], oid
    for status in ("FAIL", "BLOCKED", "NOT_RUN"):       # an honest non-PASS row needs no evidence
        r = ordering_receipt("O-10", None, status=status)
        assert receipts.validate_receipt(r, REG) == [], status


@pytest.mark.parametrize("oid", ["O-%02d" % i for i in range(1, 13)])
def test_isa_model_keeps_sim006_label(oid):
    """Evidence does not turn a model run into an RTL O-xx receipt; SIM-006 with cell O-xx/... stays the only label."""
    r = ordering_receipt(oid, {"O-09": o09(), "O-10": o10()}, env="isa_model")
    assert any("SIM-006" in e for e in receipts.validate_receipt(r, REG))
    r.update(test_id="SIM-006", cell_id="%s/tlm/vlen512" % oid)
    r["correctness"].pop("orderings")
    assert receipts.validate_receipt(r, REG) == []


def _scaled_rounds(bl):
    return [dict(bridge=100, loads=200, bridge_then_loads=bl)] * 8


@pytest.mark.parametrize("rounds,ok", [
    (_scaled_rounds(250), True),        # hidden 50 = exactly 50% of the shorter phase (100)
    (_scaled_rounds(251), False),       # one cycle less
    (_scaled_rounds(300), False),       # fully serialized
    (_scaled_rounds(250)[:7], False),   # 7 rounds
    # the rule is on the means: one slow round is averaged
    ([dict(bridge=100, loads=200, bridge_then_loads=320)] + _scaled_rounds(240)[:7], True),
])
def test_o09_inequality_is_recomputed_from_the_rounds(rounds, ok):
    ev = dict(o09(), progress={"rounds": rounds, "hidden_fraction": 0.99, "pass": True})   # summary flags are ignored
    assert (ordering.o09_errors(ev) == []) is ok
    n = len(rounds)
    b, l, bl = (sum(r[k] for r in rounds) / n for k in ordering.ROUND_KEYS)
    assert ok == (n >= 8 and bl <= b + l - 0.5 * min(b, l))                       # the formula as the spec writes it


O09_BAD = [("progress/rounds", None), ("progress/rounds/3/loads", 0), ("progress/rounds/3/bridge", True),
           ("progress/rounds/3/bridge_then_loads", DEL), ("progress/rounds/0/bridge", 50.0), ("progress", DEL),
           ("hardware_evidence", DEL), ("hardware_evidence/value", 0), ("hardware_evidence/value", True),
           ("hardware_evidence/counter", "")]


@pytest.mark.parametrize("path,value", O09_BAD, ids=["%s=%r" % (p, "DEL" if v is DEL else v) for p, v in O09_BAD])
def test_o09_bad_evidence_rejected(path, value):
    r = ordering_receipt("O-09", {"O-09": o09()})
    _set(r["correctness"]["orderings"]["O-09"], path, value)
    assert receipts.validate_receipt(r, REG)


O10_BAD = [
    ("completion", "software_serial"), ("completion", DEL),
    # (1) RTL commit-order monitor: visible before or atomically on commit, no retired-but-pending record
    ("commit_order", DEL), ("commit_order/monitor", ""), ("commit_order/bridges", 0), ("commit_order/retired_pending", 1),
    ("commit_order/violations", 1), ("commit_order/visible_on_commit", 7),
    # (2) boundaries, younger bridge behind a fence, preemption over an in-flight install
    ("boundaries", DEL), ("boundaries/fence", DEL), ("boundaries/spm_deallocate/count", 0),
    ("boundaries/context_switch/undrained", 1), ("boundaries/fence/pending_at_request", 5),
    ("fence_younger_bridge", DEL), ("fence_younger_bridge/younger_outstanding", 0), ("fence_younger_bridge/deadlocks", 1),
    ("preemption_overlap", DEL), ("preemption_overlap/overlapped_in_flight", 0), ("preemption_overlap/torn_state", 1),
    ("preemption_overlap/requests", 1),
    # (3) live multi-entry PENDING_BRIDGES, zero at every quiesced read
    ("pending_bridges", DEL), ("pending_bridges/max_observed", 1), ("pending_bridges/quiesced_reads", 0),
    ("pending_bridges/quiesced_nonzero", 1),
]


@pytest.mark.parametrize("path,value", O10_BAD, ids=["%s=%s" % (p, "DEL" if v is DEL else v) for p, v in O10_BAD])
@pytest.mark.parametrize("test_id", ("O-10", "ISA-10"))
def test_o10_bad_evidence_rejected(test_id, path, value):
    r = ordering_receipt(test_id, {"O-09": o09(), "O-10": o10()})
    _set(r["correctness"]["orderings"]["O-10"], path, value)
    assert receipts.validate_receipt(r, REG)


def _paths(node, prefix=""):
    """Every key / index path below a JSON node."""
    items = node.items() if isinstance(node, dict) else enumerate(node) if isinstance(node, list) else ()
    for k, v in items:
        yield "%s%s" % (prefix, k)
        for sub in _paths(v, "%s%s/" % (prefix, k)):
            yield sub


@pytest.mark.parametrize("name,make_ev,judge", [
    ("O-09", o09, ordering.o09_errors),
    ("O-10/by_retirement", o10, lambda ev: ordering.o10_errors(ev, o09())),
    ("O-10/retained", lambda: o10("retained"), ordering.o10_errors)], ids=lambda v: v if isinstance(v, str) else "")
def test_no_evidence_field_is_optional(name, make_ev, judge):
    """Deleting, emptying or nulling any part of accepted evidence rejects it (an empty object is missing evidence)."""
    assert judge(make_ev()) == []
    for value in ({}, [], None):
        assert judge(value), value
    for path in _paths(make_ev()):
        for value in (DEL, {}, [], None):
            ev = make_ev()
            _set(ev, path, value)
            assert judge(ev), "%s: %s=%r accepted" % (name, path, "DEL" if value is DEL else value)


def test_o10_same_event_commit_counts_as_visible():
    ev = o10()
    ev["commit_order"].update(visible_before_commit=0, visible_on_commit=68)
    assert ordering.o10_errors(ev, o09()) == []


def test_o10_by_retirement_needs_o09_overlap():
    assert ordering.o10_errors(o10(), None)
    assert ordering.o10_errors(o10(), dict(o09(), hardware_evidence={"counter": "c", "value": 0}))


def test_o10_retained_needs_every_boundary_to_meet_a_record():
    for b in ordering.BOUNDARIES:
        ev = o10("retained")
        ev["boundaries"][b]["pending_at_request"] = 0
        assert any(b in e for e in ordering.o10_errors(ev)), b
    ev = o10("retained")
    ev["pending_bridges"]["max_observed"] = 1
    assert ordering.o10_errors(ev)


STATUSES = ("PASS", "FAIL", "BLOCKED", "NOT_RUN", "UNSUPPORTED")


def composite(status="BLOCKED", gates=None, **correctness):
    """A per-width ordering cell (test_id TT-08) crediting O-xx subgates under its own overall status."""
    r = ordering_receipt("TT-08", None, status=status)
    r["correctness"].pop("orderings")
    r["correctness"].update(correctness)
    if gates is not None:
        r["gates"] = gates
    return r


def legacy_o09(value=82, counter="cnt_bridge_overlap_loads", **kw):
    """The pre-freeze layout: counters in an rtl_evidence list, summary flags beside the raw rounds."""
    return dict({"status": "PASS", "functional": "PASS",
                 "rtl_evidence": [{"image": "cf_bridge", "counter": counter, "value": value, "minimum": 1, "state": "met"}],
                 "progress": {"rounds": copy.deepcopy(ROUNDS), "hidden_cycles": 410, "met": True}}, **kw)


@pytest.mark.parametrize("status", STATUSES)
@pytest.mark.parametrize("rule", ("O-09", "O-10", "ISA-10"))
def test_composite_credit_needs_evidence_under_any_overall_status(status, rule):
    """A subgate credited as PASS is judged even when the composite itself is BLOCKED or FAIL."""
    claims = {
        "gates list": dict(gates=["TT-08", rule]), "gates map": dict(gates={rule: "PASS"}),
        "gates object": dict(gates={rule: {"status": "PASS"}}), "orderings": dict(orderings={rule: {"status": "PASS"}}),
        "correctness.gates": dict(gates=None, **{"correctness_gates": {rule: {"status": "PASS"}}}),
        "correctness.gates flag": dict(gates=None, **{"correctness_gates": {rule: "PASS"}}),
        "correctness.gates list": dict(gates=None, **{"correctness_gates": [rule]})}
    good = {"O-09": o09(), "O-10": o10()}
    for name, kw in claims.items():
        cg = kw.pop("correctness_gates", None)
        r = composite(status, **kw)
        if cg is not None:
            r["correctness"]["gates"] = cg
        want = ordering.EVIDENCE_TEST_IDS[rule]
        for newly_emitted in (False, True):
            errs = ordering.composite_claim_errors(r, newly_emitted)
            assert errs and all(want in e for e in errs), name
        r["correctness"]["orderings"] = dict(copy.deepcopy(good), **{want: dict(good[want], status="PASS")})
        for newly_emitted in (False, True):
            assert ordering.composite_claim_errors(r, newly_emitted) == [], name


@pytest.mark.parametrize("status", STATUSES)
def test_composite_without_credit_is_not_judged(status):
    for sub in ("BLOCKED", "FAIL", "NOT_RUN"):
        cells = {"O-09": {"status": sub}, "O-10": {"status": sub}, "ISA-10": sub}
        assert ordering.composite_claim_errors(composite(status, gates=["TT-08", "O-01"], orderings=cells)) == []
        assert ordering.composite_claim_errors(composite(status, **{"orderings": {}, "gates": None})) == []


@pytest.mark.parametrize("env", ("rtl_sim", "u50_board"))
@pytest.mark.parametrize("status", ("PASS", "FAIL", "BLOCKED"))
def test_validate_receipt_judges_composite_credits(status, env):
    """Section 3 (b): the validator itself rejects a composite hardware receipt that credits a subgate unproven."""
    def errs(gates, orderings):
        r = ordering_receipt("TT-08", orderings, status=status, env=env)
        r["gates"] = gates
        return receipts.validate_receipt(r, REG)
    assert errs(["O-01", "O-09"], {"O-09": dict(o09(), status="PASS"), "O-10": {"status": "BLOCKED"}}) == []
    assert errs(["O-09"], {"O-09": legacy_o09()}) == []
    assert any("credited subgate" in e and "O-09" in e for e in errs(["O-09"], None))
    for rule in ("O-10", "ISA-10"):
        assert any("credited subgate" in e and "O-10" in e for e in errs([], {"O-09": o09(), rule: {"status": "PASS"}}))


def test_model_receipts_are_not_judged_as_hardware_composites():
    r = ordering_receipt("SIM-006", {"O-09": {"status": "PASS"}}, env="isa_model")
    r.update(cell_id="O-09/tlm/vlen512", gates=["O-09"])
    assert receipts.validate_receipt(r, REG) == []


def test_composite_judges_only_the_credited_subgates():
    """The published TT-08 shape: BLOCKED overall, O-09 credited with evidence, O-10 honestly BLOCKED."""
    r = composite("BLOCKED", gates=["O-01", "O-09"], orderings={"O-09": dict(o09(), status="PASS"),
                                                                "O-10": {"status": "BLOCKED", "functional": "PASS"}})
    assert ordering.composite_claim_errors(r) == []
    r["gates"].append("O-10")                                    # one passing fence case is not O-10 evidence
    errs = ordering.composite_claim_errors(r)
    assert errs and all("O-10" in e for e in errs)


@pytest.mark.parametrize("place", ("orderings", "gates"))
def test_legacy_layout_is_judged_by_the_same_raw_checks(place):
    def errs(cell, **kw):
        r = composite("BLOCKED")
        r["correctness"][place] = {"O-09": cell}
        return ordering.composite_claim_errors(r, **kw)
    assert errs(legacy_o09()) == []
    assert errs(legacy_o09(), newly_emitted=True)                # new receipts use the frozen layout only
    serial = [dict(bridge=50, loads=198, bridge_then_loads=248)] * 8
    bad = {
        "no overlap": legacy_o09(0), "absent counter": legacy_o09(None), "flag for a count": legacy_o09(True),
        "another counter": legacy_o09(counter="cnt_l2_hit_reads"), "no counters": legacy_o09(rtl_evidence=[]),
        "no evidence": {k: v for k, v in legacy_o09().items() if k != "rtl_evidence"},
        "ambiguous counter": legacy_o09(rtl_evidence=legacy_o09()["rtl_evidence"] + legacy_o09(0)["rtl_evidence"]),
        "serialized, summary says met": legacy_o09(progress={"rounds": serial, "hidden_cycles": 410, "met": True}),
        "7 rounds": legacy_o09(progress={"rounds": ROUNDS[:7], "met": True}),
        "summary only": legacy_o09(progress={"hidden_cycles": 410, "met": True}),
        "frozen field wins": legacy_o09(hardware_evidence={"counter": "cnt_bridge_overlap_loads", "value": 0})}
    for name, cell in bad.items():
        assert errs(cell), name


# (timestamp_utc, legacy layout accepted): the freeze is an instant; ".1Z" sorts before "Z" as text but is later
CUTOFF_CASES = [("2026-12-21T08:00:00Z", True), ("2026-12-22T23:59:59Z", True), ("2026-12-22T23:59:59.999Z", True),
                ("2026-12-22T23:59:59.9999999Z", True), ("2026-12-23T00:00:00Z", False),
                ("2026-12-23T00:00:00.0Z", False), ("2026-12-23T00:00:00.1Z", False),
                ("2026-12-23T00:00:00.0000001Z", False), ("2026-12-23T00:00:01Z", False), ("2027-01-01T00:00:00Z", False)]


@pytest.mark.parametrize("place", ("orderings", "gates"))
@pytest.mark.parametrize("stamp,legacy_ok", CUTOFF_CASES)
def test_legacy_layout_only_before_the_freeze(stamp, legacy_ok, place):
    r = composite("BLOCKED", gates=["O-09"])
    r["timestamp_utc"] = stamp
    r["correctness"][place] = {"O-09": legacy_o09()}
    assert (ordering.composite_claim_errors(r) == []) is legacy_ok
    assert (receipts.validate_receipt(r, REG) == []) is legacy_ok
    assert ordering.composite_claim_errors(r, newly_emitted=True)                       # whatever the timestamp says
    r["correctness"]["orderings"] = {"O-09": dict(o09(), status="PASS")}
    assert receipts.validate_receipt(r, REG) == []                                      # normative: always accepted


def test_the_cutoff_is_not_a_text_comparison():
    stamp = "2026-12-23T00:00:00.1Z"
    assert stamp < ordering.LEGACY_CUTOFF_UTC and receipts.is_iso_utc(stamp)             # text order would accept it
    assert not ordering.pre_freeze(stamp)


@pytest.mark.parametrize("stamp", (None, "", 0, True, [], "2026-12-21", "2026-12-21T08:00:00", "2026-12-21T08:00:00+00:00",
                                   "2026-02-30T00:00:00Z", "2026-12-21T08:00:00Z\n", " 2026-12-21T08:00:00Z", DEL))
def test_unreadable_timestamp_does_not_unlock_the_legacy_layout(stamp):
    r = composite("BLOCKED", orderings={"O-09": legacy_o09()})
    if stamp is DEL:
        del r["timestamp_utc"]
    else:
        r["timestamp_utc"] = stamp
    assert ordering.composite_claim_errors(r)


@pytest.mark.parametrize("stamp", ("2026-12-21T08:00:00Z", "2026-12-23T00:00:00.1Z"))
@pytest.mark.parametrize("status", ("BLOCKED", "FAIL"))
def test_composite_with_no_credited_subgate_needs_no_evidence(status, stamp):
    """A fully BLOCKED TT-08 makes no O-09 / O-10 / ISA-10 claim, before or after the freeze."""
    r = composite(status, gates=[], orderings={"O-09": {"status": "BLOCKED"}, "O-10": {"status": "BLOCKED"}})
    r["timestamp_utc"] = stamp
    assert receipts.validate_receipt(r, REG) == []


def test_legacy_o10_counters_never_credit_o10():
    """A legacy counter list has no boundary, quiesced-read or torn-state evidence, so an O-10 credit on it fails."""
    ev = [{"counter": c, "value": 9, "minimum": 1, "state": "met"} for c in
          ("cnt_bridge_commit_checks", "cnt_fence_younger_bridge", "cnt_bridge_irq_overlap", "cnt_bridge_max_outstanding")]
    r = composite("PASS", orderings={"O-09": legacy_o09(), "O-10": {"status": "PASS", "rtl_evidence": ev}})
    assert any("O-10" in e for e in ordering.composite_claim_errors(r))


def test_new_receipts_may_not_move_evidence_to_correctness_gates():
    r = composite("PASS")
    r["correctness"]["gates"] = {"O-09": dict(o09(), status="PASS")}
    assert ordering.composite_claim_errors(r) == []
    assert ordering.composite_claim_errors(r, newly_emitted=True)


def test_reserved_test_id_receipts_accept_only_the_frozen_layout():
    r = ordering_receipt("O-09", {"O-09": legacy_o09()})
    assert any("hardware_evidence" in e for e in receipts.validate_receipt(r, REG))


def test_ordering_constants_match_the_spec():
    rows = {m.group(1): m.group(0) for m in
            re.finditer(r"^\| `(O-\d\d)` \|.*$", (SPECS / "VERIFICATION_SPEC.md").read_text(), re.M)}
    assert sorted(rows) == list(receipts.O_RULE_TEST_IDS)
    assert "over >= %d interleaved rounds" % ordering.O09_MIN_ROUNDS in rows["O-09"]
    assert "- 0.5 * min(mean(bridge), mean(loads))" in rows["O-09"] and "overlap counter confirms > 0" in rows["O-09"]
    for text in ("before or atomically on commit, with zero retired-but-pending records", "`V-016`",
                 "while a younger bridge is outstanding", "count > 1 when multiple bridges are outstanding",
                 "reads `0` at every quiesced retired boundary CSR read"):
        assert text in rows["O-10"], text


def test_evidence_layout_matches_the_spec():
    text = (SPECS / "VERIFICATION_SPEC.md").read_text()
    layout = text[text.index("*Normative layout (`correctness.orderings`"):text.index("## 4. Simulation")]
    lines = {rule: next(x for x in layout.splitlines() if x.lstrip().startswith("- `%s`:" % rule)) for rule in ("O-09", "O-10")}
    for rule, ev in (("O-09", o09()), ("O-10", o10())):
        for path in _paths(ev):
            key = path.split("/")[-1]
            assert key.isdigit() or '"%s"' % key in lines[rule], (rule, key)
    assert ">= %d rounds, 2*(sum(bridge)+sum(loads)-sum(bridge_then_loads)) >= min(sum(bridge), sum(loads))" \
        % ordering.O09_MIN_ROUNDS in lines["O-09"]
    for op in ("<", ">="):
        assert "`timestamp_utc %s %s`" % (op, ordering.LEGACY_CUTOFF_UTC) in text


# ------------------------------------------------------------------------------------------------ CD-012
def gemm_receipt(wid="W3", divisor=16, vlen=512, variant="CF-ON", scope="scaled"):
    r = make(profile="U50CacheFlexVLEN%d" % vlen if variant != "BL" else "U50CacheBaselineVLEN%d" % vlen,
             variant=variant)
    M, K, N = (x // divisor for x in cd012.WORKLOADS[wid])
    cell = cd012.canonical_cell(wid, "BL" if variant == "BL" else "CF", vlen)
    r.update(test_id="IT-113", cell_id=cell if scope == "full" else "%s/roi-d%d" % (cell, divisor),
             classification="PROJECT_EXTENSION")
    r["workload"]["shape"] = {"op": "gemm", "dims": {"M": M, "N": N, "K": K}}
    r["measurements"]["roi"] = {"workload": wid, "scope": scope, "M": M, "N": N, "K": K, "divisor": divisor}
    return r


def attention_receipt(wid="A2048", variant="CF-ON", br=8, qblocks=2, vlen=512, algorithm="FUSED_FLASH_ATTN", pinned=16,
                      spm_ways=4, bc=64):
    r = make(profile="U50CacheFlexVLEN%d" % vlen if variant != "BL" else "U50CacheBaselineVLEN%d" % vlen,
             variant=variant)
    T, H, d = cd012.ATTENTION[wid]
    if variant == "BL":
        pinned = spm_ways = 0
    kv = -(-T // bc)
    full = qblocks * br >= T
    cell = cd012.canonical_cell(wid, "BL" if variant == "BL" else "CF", vlen)
    r.update(test_id="IT-114", cell_id=cell if full else "%s/qb%dx%d" % (cell, qblocks, br),
             classification="PROJECT_EXTENSION")
    r["workload"]["shape"] = {"op": "attention", "dims": {"tokens": T, "heads": H, "head_dim": d}}
    r["config"]["spm_ways"] = spm_ways
    r["measurements"]["roi"] = {
        "workload": wid, "scope": "full" if full else "sampled", "algorithm": algorithm, "br": br, "bc": bc,
        "qblocks": qblocks, "rows_computed": min(T, qblocks * br), "kv_blocks": kv, "pinned_blocks": pinned,
        "pinned_block_uses": qblocks * pinned * H, "streamed_block_uses": qblocks * max(0, kv - pinned) * H,
        "spm_ways": spm_ways}
    return r


def _ok(r):
    return receipts.validate_receipt(r, REG) == [] and cf_validate(r, REG) == []


@pytest.mark.parametrize("wid", sorted(cd012.WORKLOADS))
@pytest.mark.parametrize("variant", ("BL", "CF-ON"))
def test_scaled_gemm_roi_earns_scoped_credit(wid, variant):
    r = gemm_receipt(wid, variant=variant)
    assert _ok(r), receipts.validate_receipt(r, REG)
    assert cd012.credit(r, REG) == "scoped"


@pytest.mark.parametrize("variant", ("BL", "CF-ON"))
def test_sampled_a2048_earns_scoped_credit(variant):
    r = attention_receipt(variant=variant)
    assert _ok(r), receipts.validate_receipt(r, REG)
    assert cd012.credit(r, REG) == "scoped"


def test_full_workloads_earn_canonical_credit():
    for r in (gemm_receipt("W4", divisor=1, scope="full"), attention_receipt(br=64, qblocks=32),
              attention_receipt("A256H2", br=64, qblocks=4, pinned=4, spm_ways=4)):
        assert _ok(r), receipts.validate_receipt(r, REG)
        assert cd012.credit(r, REG) == "canonical"


ROI_CASES = {"scaled": gemm_receipt, "sampled": attention_receipt,
             "full GEMM": lambda: gemm_receipt("W4", divisor=1, scope="full"),
             "full attention": lambda: attention_receipt(br=64, qblocks=32)}


@pytest.mark.parametrize("make_receipt", [ROI_CASES[k] for k in sorted(ROI_CASES)], ids=sorted(ROI_CASES))
def test_no_roi_field_is_optional(make_receipt):
    assert cd012.receipt_errors(make_receipt(), REG) == []
    for path in _paths(make_receipt()["measurements"]["roi"], "measurements/roi/"):
        for value in (DEL, {}, [], None):
            r = make_receipt()
            _set(r, path, value)
            assert cd012.receipt_errors(r, REG), "%s=%r accepted" % (path, "DEL" if value is DEL else value)
            assert cd012.credit(r, REG) is None


CD012_BAD = {
    # classification and scope metadata
    "functional_subset_label": (gemm_receipt, "classification", "FUNCTIONAL_SUBSET"),
    "attention_functional_subset_label": (attention_receipt, "classification", "FUNCTIONAL_SUBSET"),
    "roi_is_prose": (gemm_receipt, "measurements/roi", "sampled ROI of W3"),
    "roi_missing_divisor": (gemm_receipt, "measurements/roi/divisor", DEL),
    "roi_unknown_workload": (gemm_receipt, "measurements/roi/workload", "W8"),
    "roi_unknown_scope": (gemm_receipt, "measurements/roi/scope", "representative"),
    # a subset in a canonical row, or relabelled as full
    "subset_in_canonical_row": (gemm_receipt, "cell_id", "W3/CF/vlen512"),
    "subset_in_another_canonical_row": (attention_receipt, "cell_id", "A4096/CF/vlen512"),
    "scaled_called_full": (gemm_receipt, "measurements/roi/scope", "full"),
    "sampled_called_full": (attention_receipt, "measurements/roi/scope", "full"),
    # degenerate shapes: M clamped so that W5 turns into another trace; shape differs from the ROI
    "clamped_m": (lambda: gemm_receipt("W5"), "measurements/roi/M", 16),
    "shape_not_the_roi": (gemm_receipt, "workload/shape/dims/M", 256),
    "shape_with_extra_dims": (gemm_receipt, "workload/shape/dims/batch", 2),
    "attention_without_heads": (attention_receipt, "workload/shape/dims/heads", DEL),
    "attention_other_heads": (attention_receipt, "workload/shape/dims/heads", 2),
    # attention sampling
    "one_query_block": (lambda: attention_receipt(qblocks=1), None, None),
    "br_below_mr": (lambda: attention_receipt(br=4), None, None),
    "br_not_multiple_of_mr": (lambda: attention_receipt(br=12), None, None),
    "short_t_sampled": (lambda: attention_receipt("A256H2", qblocks=2, pinned=2), None, None),
    "kv_not_full_t": (attention_receipt, "measurements/roi/kv_blocks", 8),
    "skipped_kv_uses": (attention_receipt, "measurements/roi/streamed_block_uses", 16),
    "rows_mismatch": (attention_receipt, "measurements/roi/rows_computed", 64),
    # K/V pinning
    "cf_pins_nothing": (lambda: attention_receipt(pinned=0), None, None),
    "cf_pins_everything": (lambda: attention_receipt(pinned=32, spm_ways=7), None, None),
    "pinned_beyond_spm": (lambda: attention_receipt(pinned=17), None, None),
    "eight_spm_ways": (lambda: attention_receipt(spm_ways=8), None, None),
    "ways_disagree_with_config": (attention_receipt, "config/spm_ways", 2),
    "bl_pins": (lambda: attention_receipt(variant="BL"), "measurements/roi/pinned_blocks", 4),
    "unknown_algorithm": (attention_receipt, "measurements/roi/algorithm", "FAST"),
}


@pytest.mark.parametrize("name", sorted(CD012_BAD))
def test_cd012_violation_rejected(name):
    base, path, value = CD012_BAD[name]
    r = base()
    if path:
        _set(r, path, value)
    assert any("CD-012" in e for e in receipts.validate_receipt(r, REG)), name
    assert cd012.credit(r, REG) is None


def test_diagnostic_widths_may_keep_the_bringup_label():
    for vlen in (128, 256):
        r = attention_receipt(vlen=vlen)
        for cls in ("PROJECT_EXTENSION", "DIAGNOSTIC_BRINGUP"):
            assert receipts.validate_receipt(dict(r, classification=cls), REG) == []
    assert receipts.validate_receipt(dict(attention_receipt(), classification="DIAGNOSTIC_BRINGUP"), REG)


@pytest.mark.parametrize("vlen", (128, 256, 512, 1024, 2048))
def test_full_runs_follow_the_sys23_classification(vlen):
    """SPEC.md SYS-23: RVV runs at 512 / 1024 / 2048 are PROJECT_EXTENSION; 128 / 256 may also be DIAGNOSTIC_BRINGUP.
    A canonical row takes no other label, whatever the workload."""
    sys23 = next(x for x in (SPECS / "SPEC.md").read_text().splitlines() if x.startswith("- `SYS-23`"))
    assert "`512/1024/2048` RVV/U50 runs as `PROJECT_EXTENSION`" in sys23
    allowed = {"PROJECT_EXTENSION"} | ({"DIAGNOSTIC_BRINGUP"} if vlen in (128, 256) else set())
    full = [gemm_receipt("W4", divisor=1, scope="full", vlen=vlen),
            attention_receipt("A256H2", br=64, qblocks=4, pinned=1, bc=128, vlen=vlen),
            unfused_receipt(wid="A256H2", br=64, qblocks=4, bc=128, vlen=vlen)]
    for r in full:
        for cls in ("PROJECT_EXTENSION", "DIAGNOSTIC_BRINGUP", "FUNCTIONAL_SUBSET"):
            c = dict(r, classification=cls)
            errs = receipts.validate_receipt(c, REG)
            assert (errs == []) is (cls in allowed), (r["cell_id"], cls, errs)
            assert (cd012.credit(c, REG) or "").startswith("canonical") is (cls in allowed), (r["cell_id"], cls)


def unfused_receipt(**kw):
    """As the kernel reports it: UNFUSED_ATTN pins no K/V block; its SPM ways stage GEMM operand panels."""
    r = attention_receipt(algorithm="UNFUSED_ATTN", pinned=0, **kw)
    r["measurements"]["roi"]["streamed_block_uses"] = 0
    r["cell_id"] = r["cell_id"].replace("/", "-unfused/", 1)
    return r


@pytest.mark.parametrize("wid", sorted(cd012.ATTENTION))
@pytest.mark.parametrize("variant", ("BL", "CF-ON"))
def test_full_unfused_attention_fills_only_its_own_row(wid, variant):
    r = unfused_receipt(wid=wid, variant=variant, br=64, qblocks=cd012.ATTENTION[wid][0] // 64)
    mode = "BL" if variant == "BL" else "CF"
    assert r["cell_id"] == "%s-unfused/%s/vlen512" % (wid, mode)
    assert _ok(r), receipts.validate_receipt(r, REG)
    assert cd012.credit(r, REG) == "canonical_unfused"                       # a G3 row, but no K/V-pinning credit
    for cell in ("%s/%s/vlen512" % (wid, mode), "%s-unfused/%s/vlen1024" % (wid, mode), "%s/unfused" % r["cell_id"]):
        bad = dict(r, cell_id=cell)
        assert any("canonical cell" in e for e in receipts.validate_receipt(bad, REG)), cell
        assert cd012.credit(bad, REG) is None


def test_fused_run_cannot_fill_an_unfused_row():
    r = attention_receipt(br=64, qblocks=32)
    r["cell_id"] = "A2048-unfused/CF/vlen512"
    assert any("canonical cell" in e for e in receipts.validate_receipt(r, REG))


def test_sampled_unfused_attention_is_checked_but_earns_no_credit():
    r = unfused_receipt()
    assert _ok(r) and cd012.credit(r, REG) is None
    for cell in ("A2048-unfused/CF/vlen512", "A2048/CF/vlen512"):
        assert any("canonical row" in e for e in receipts.validate_receipt(dict(r, cell_id=cell), REG)), cell


@pytest.mark.parametrize("variant", ("BL", "CF-ON"))
@pytest.mark.parametrize("scope", (dict(br=64, qblocks=32), dict(br=8, qblocks=2)), ids=("full", "sampled"))
@pytest.mark.parametrize("field", ("pinned_blocks", "pinned_block_uses"))
def test_unfused_attention_pins_nothing(field, scope, variant):
    r = unfused_receipt(variant=variant, **scope)
    assert receipts.validate_receipt(r, REG) == []
    r["measurements"]["roi"][field] = 1
    assert any("UNFUSED_ATTN pins no K/V block" in e for e in receipts.validate_receipt(r, REG))
    assert cd012.credit(r, REG) is None


def test_full_fused_attention_must_reuse_kv_across_query_blocks():
    """br = T is one query block: every K/V block is used once and pinning prevents nothing."""
    for wid in ("A2048", "A4096"):
        T = cd012.ATTENTION[wid][0]
        for variant in ("BL", "CF-ON"):
            single = attention_receipt(wid, variant=variant, br=T, qblocks=1)
            assert single["measurements"]["roi"]["scope"] == "full"
            assert any("query blocks to reuse K/V" in e for e in receipts.validate_receipt(single, REG))
            assert cd012.credit(single, REG) is None
            assert cd012.credit(attention_receipt(wid, variant=variant, br=T // 2, qblocks=2), REG) == "canonical"
    # not a K/V-reuse claim: the short canonical workload, and the unfused algorithm
    assert cd012.credit(attention_receipt("A256H2", br=256, qblocks=1, pinned=4), REG) == "canonical"
    assert cd012.credit(unfused_receipt(br=2048, qblocks=1), REG) == "canonical_unfused"


# (VLEN, bc, head_dim) -> packed bytes of one K/V block; geometry(): kt_blk = bc/nr * d * vlenb, v_blk = ceil(d/nr) * bc * vlenb
@pytest.mark.parametrize("vlen,bc,d,want", [(128, 64, 64, 16384), (512, 64, 64, 16384), (1024, 64, 64, 16384),
                                            (2048, 128, 64, 16384 + 32768), (2048, 128, 128, 65536), (2048, 256, 64, 98304)])
def test_packed_kv_block_footprint(vlen, bc, d, want):
    assert cd012.packed_block_bytes(bc, d, vlen) == want
    assert (want > 4 * bc * d) == (d % (vlen // 16) != 0)                  # padded only when nr does not divide head_dim


def test_pinned_blocks_must_fit_the_spm_ways_as_packed():
    """VLEN 2048, bc=128, d=64: two blocks are 96 KiB packed (64 KiB unpadded) and do not fit one 64 KiB way."""
    def errs(**kw):
        r = attention_receipt(vlen=2048, bc=128, **kw)
        return receipts.validate_receipt(r, REG), cd012.credit(r, REG)
    bad, credit = errs(pinned=2, spm_ways=1)
    assert any("98304 B packed, more than 1 SPM ways (65536 B)" in e for e in bad) and credit is None
    assert errs(pinned=1, spm_ways=1) == ([], "scoped") and errs(pinned=2, spm_ways=2) == ([], "scoped")
    # the bound holds for every CF fused run, also below T = 2048
    r = attention_receipt("A256H2", br=64, qblocks=4, pinned=4, spm_ways=1)
    assert any("packed" in e for e in receipts.validate_receipt(r, REG))


@pytest.mark.parametrize("pinned,ok", [(0, False), (1, True), (3, True), (4, True), (5, False)])
def test_cf_a256h2_pins_between_one_and_all_kv_blocks(pinned, ok):
    """T = 256, bc = 64: 4 K/V blocks per head, which may all fit; pinning none (an oversized tile) is not a CF run."""
    r = attention_receipt("A256H2", br=64, qblocks=4, pinned=pinned)
    errs = receipts.validate_receipt(r, REG)
    assert (errs == []) is ok and cd012.credit(r, REG) == ("canonical" if ok else None)
    assert ok or any("pins 1..4 K/V blocks (got %d)" % pinned in e for e in errs)


def test_cf_long_t_pins_a_proper_subset():
    for pinned, text in ((0, "pins 1..32 K/V blocks"), (32, "stream the rest"), (33, "pins 1..32 K/V blocks")):
        errs = receipts.validate_receipt(attention_receipt(pinned=pinned, spm_ways=7), REG)
        assert any(text in e for e in errs), pinned
    assert receipts.validate_receipt(attention_receipt(pinned=28, spm_ways=7), REG) == []       # all that 7 ways hold


@pytest.mark.parametrize("variant", ("BL", "CF-ON"))
@pytest.mark.parametrize("algorithm", cd012.ALGORITHMS)
def test_bc_must_be_whole_panels(variant, algorithm):
    kw = dict(variant=variant, vlen=2048, algorithm=algorithm, pinned=1 if algorithm == cd012.FUSED else 0)
    assert any("multiple of nr=128" in e for e in receipts.validate_receipt(attention_receipt(bc=64, **kw), REG))
    assert receipts.validate_receipt(attention_receipt(bc=128, **kw), REG) == []


def test_linux_guest_run_never_fills_a_canonical_row(tmp_path):
    rows = cd012.canonical_scope((512,))
    for r in (gemm_receipt("W4", divisor=1, scope="full"), attention_receipt(br=64, qblocks=32),
              unfused_receipt(br=64, qblocks=32)):
        assert cd012.applies(r) and cd012.receipt_errors(r, REG) == [] and cd012.credit(r, REG)
        guest = dict(r, runtime_mode="linux_guest")
        assert not cd012.applies(guest) and cd012.credit(guest, REG) is None
        (tmp_path / "receipt.json").write_text(json.dumps(guest))
        with pytest.raises(ValueError, match="matches no item"):
            receipts.build_aggregate(["receipt.json"], rows, str(tmp_path), reg=REG, validate_receipts=False)


def test_canonical_scope_has_130_distinct_rows():
    rows = cd012.canonical_scope()
    ids = [(r["test_id"], r["cell_id"]) for r in rows]
    unfused = [c for t, c in ids if "-unfused/" in c]
    assert len(ids) == len(set(ids)) == 130 and {r["environment"] for r in rows} == {"rtl_sim"}
    assert {r["runtime_mode"] for r in rows} == {"bare_metal"}
    assert sum(t == "IT-113" for t, _ in ids) == 70 and sum(t == "IT-114" for t, _ in ids) == 60 and len(unfused) == 30
    assert {(c.split("/")[0], c.split("/")[1]) for c in unfused} == \
        {(w + "-unfused", m) for w in cd012.ATTENTION for m in ("BL", "CF")}


def test_exact_scaling_never_collapses_two_workloads():
    """No pair of canonical shapes is proportional, so exactly scaled ROIs of different workloads always differ."""
    seen = {}
    for w, shape in cd012.WORKLOADS.items():
        for d in range(1, max(shape) + 1):
            if all(x % d == 0 for x in shape):
                assert seen.setdefault(tuple(x // d for x in shape), w) == w


def test_canonical_rows_stay_not_run_beside_scoped_receipts(tmp_path):
    """Scoped A2048 / W1-W7 receipts leave every canonical G3 row NOT_RUN; only a full run closes its own row."""
    vlens = (512,)
    scoped = [gemm_receipt(w) for w in sorted(cd012.WORKLOADS)] + [attention_receipt(), attention_receipt(variant="BL")]
    full = gemm_receipt("W4", divisor=1, scope="full")
    paths, extra = [], []
    for i, r in enumerate(scoped + [full]):
        d = tmp_path / ("r%d" % i)
        d.mkdir()
        (d / "receipt.json").write_text(json.dumps(materialize(r, d)))
        paths.append("r%d/receipt.json" % i)
        if r is not full:
            extra.append({"test_id": r["test_id"], "cell_id": r["cell_id"], "environment": "rtl_sim", "vlen_bits": 512})
    rows = cd012.canonical_scope(vlens)
    agg = receipts.build_aggregate(paths, rows + extra, str(tmp_path), description="G3 workloads", reg=REG)
    assert receipts.validate_aggregate(agg, str(tmp_path), required_scope=rows, reg=REG) == []
    assert agg["totals"]["PASS"] == len(scoped) + 1 and agg["totals"]["NOT_RUN"] == len(rows) - 1
    still_open = cd012.open_rows(agg, vlens)
    assert len(still_open) == len(rows) - 1 == 25 and "W4/CF/vlen512" not in still_open
    assert {"A2048/CF/vlen512", "A4096/BL/vlen512", "A256H2/CF/vlen512", "W3/CF/vlen512", "A2048-unfused/BL/vlen512",
            "A4096-unfused/CF/vlen512"} <= set(still_open)
    # dropping the open rows from the aggregate is rejected, and a sampled receipt cannot be forced into one
    short = receipts.build_aggregate(paths, rows[:4] + [r for r in rows if r["cell_id"] == "W4/CF/vlen512"] + extra,
                                     str(tmp_path), reg=REG)
    assert any("not accounted for" in e
               for e in receipts.validate_aggregate(short, str(tmp_path), required_scope=rows, reg=REG))
    forged = dict(scoped[2], cell_id="W3/CF/vlen512")
    (tmp_path / "r2" / "receipt.json").write_text(json.dumps(forged))
    with pytest.raises(ValueError, match="canonical row"):
        receipts.build_aggregate(["r2/receipt.json"], rows, str(tmp_path), reg=REG)


def test_only_rtl_sim_it113_it114_entries_fill_canonical_rows():
    """The same cell under another environment (model, board) or test_id (e.g. P2-CF-*) leaves the G3 row open."""
    rows = cd012.canonical_scope((512,))
    entries = [dict(r, status="PASS") for r in rows]
    assert cd012.open_rows({"entries": entries}, (512,)) == []
    everything = [r["cell_id"] for r in rows]
    for env in ("isa_model", "u50_board", "fpga_hardware_emulation", None):
        assert cd012.open_rows({"entries": [dict(e, environment=env) for e in entries]}, (512,)) == everything, env
    for mode in ("linux_guest", "none", None):
        assert cd012.open_rows({"entries": [dict(e, runtime_mode=mode) for e in entries]}, (512,)) == everything, mode
    assert cd012.open_rows({"entries": [dict(e, test_id="P2-CF-gemm") for e in entries]}, (512,)) == everything
    assert cd012.open_rows({"entries": [dict(e, status="NOT_RUN") for e in entries]}, (512,)) == everything


def test_cd012_tables_match_the_spec():
    text = (SPECS / "BENCHMARK_PERF_SPEC.md").read_text()
    rows = re.findall(r"^\|\s*`(W\d)`\s*\|[^|]*\|\s*(\d+)\s*\|\s*(\d+)\s*\|\s*(\d+)\s*\|", text, re.M)
    assert {w: (int(m), int(k), int(n)) for w, m, k, n in rows} == cd012.WORKLOADS
    rule = text[text.index("`CD-012`"):text.index("`CD-T01..T10`")]
    for wid, dims in cd012.ATTENTION.items():
        assert "`%s` (`T=%d, H=%d, d=%d`)" % ((wid,) + dims) in rule
    assert "`br >= CF_UKR_MR` (`%d`), `br %% CF_UKR_MR == 0`, `bc %% nr == 0`" % cd012.UKR_MR in rule
    assert "`\"sampled\"` is permitted ONLY for `T >= %d` and MUST satisfy `%d <= qblocks < all_blocks`" \
        % (cd012.SAMPLED_MIN_TOKENS, cd012.MIN_QUERY_BLOCKS) in rule
    assert "`kt_blk = (bc / nr) * d * vlenb`, `v_blk = ceil(d / nr) * bc * vlenb`" in rule
    assert '`algorithm == "UNFUSED_ATTN"`, `pinned_blocks == 0` and `pinned_block_uses == 0`' in rule
    geo = REG["spm"]["geometry"]
    assert "`N_ways = %d`, `way_bytes = %d`" % (geo["l2_ways"], geo["way_bytes"]) in rule
    assert '`environment = "%s"` and `runtime_mode = "%s"`' % (cd012.ENVIRONMENT, cd012.RUNTIME) in rule
    for n, what in ((70, "GEMM"), (30, "fused attention"), (30, "unfused attention")):
        assert "**%d %s rows (`test_id = " % (n, what) in rule
    assert "(130 rows total" in rule and len(cd012.canonical_scope()) == len(VLENS) * 2 * (7 + 3 + 3) == 130


def test_blocked_workload_rows_need_no_roi():
    r = gemm_receipt()
    r.update(status="BLOCKED", blockers=[blocker()])
    r["measurements"]["roi"] = None
    assert receipts.validate_receipt(r, REG) == []
