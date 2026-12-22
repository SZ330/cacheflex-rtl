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


def test_composite_ordering_claim_judged_on_request():
    """A per-width ordering cell that lists O-xx in `gates` / orderings: composite_claim_errors applies the same rules."""
    r = ordering_receipt("TT-08", {"O-09": dict(o09(), status="PASS"), "O-10": {"status": "PASS", "functional": "PASS"}})
    r["gates"] = ["TT-08", "O-09", "O-10"]
    errs = ordering.composite_claim_errors(r)
    assert errs and all("O-10" in e for e in errs)               # O-09 is proven, one passing fence case is not O-10
    r["correctness"]["orderings"]["O-10"] = dict(o10(), status="PASS")
    assert ordering.composite_claim_errors(r) == []
    r["correctness"].pop("orderings")
    assert ordering.composite_claim_errors(r)
    assert ordering.composite_claim_errors(dict(r, status="FAIL")) == []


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
                      spm_ways=4):
    r = make(profile="U50CacheFlexVLEN%d" % vlen if variant != "BL" else "U50CacheBaselineVLEN%d" % vlen,
             variant=variant)
    T, H, d = cd012.ATTENTION[wid]
    if variant == "BL":
        pinned = spm_ways = 0
    kv = T // 64
    full = qblocks * br >= T
    cell = cd012.canonical_cell(wid, "BL" if variant == "BL" else "CF", vlen)
    r.update(test_id="IT-114", cell_id=cell if full else "%s/qb%dx%d" % (cell, qblocks, br),
             classification="PROJECT_EXTENSION")
    r["workload"]["shape"] = {"op": "attention", "dims": {"tokens": T, "heads": H, "head_dim": d}}
    r["config"]["spm_ways"] = spm_ways
    r["measurements"]["roi"] = {
        "workload": wid, "scope": "full" if full else "sampled", "algorithm": algorithm, "br": br, "bc": 64,
        "qblocks": qblocks, "rows_computed": min(T, qblocks * br), "kv_blocks": kv, "pinned_blocks": pinned,
        "pinned_block_uses": qblocks * pinned * H, "streamed_block_uses": qblocks * (kv - pinned) * H,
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


@pytest.mark.parametrize("make_receipt", (gemm_receipt, attention_receipt))
def test_no_roi_field_is_optional(make_receipt):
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


def test_unfused_attention_earns_no_pinning_credit():
    r = attention_receipt(algorithm="UNFUSED_ATTN", pinned=0)
    assert _ok(r) and cd012.credit(r, REG) is None
    full = attention_receipt(algorithm="UNFUSED_ATTN", pinned=0, br=64, qblocks=32)
    assert any("canonical row" in e for e in receipts.validate_receipt(full, REG))
    assert receipts.validate_receipt(dict(full, cell_id=full["cell_id"] + "/unfused"), REG) == []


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
    assert len(still_open) == len(rows) - 1 == 19 and "W4/CF/vlen512" not in still_open
    assert {"A2048/CF/vlen512", "A4096/BL/vlen512", "A256H2/CF/vlen512", "W3/CF/vlen512"} <= set(still_open)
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
    assert cd012.open_rows({"entries": [dict(e, test_id="P2-CF-gemm") for e in entries]}, (512,)) == everything
    assert cd012.open_rows({"entries": [dict(e, status="NOT_RUN") for e in entries]}, (512,)) == everything


def test_cd012_tables_match_the_spec():
    text = (SPECS / "BENCHMARK_PERF_SPEC.md").read_text()
    rows = re.findall(r"^\|\s*`(W\d)`\s*\|[^|]*\|\s*(\d+)\s*\|\s*(\d+)\s*\|\s*(\d+)\s*\|", text, re.M)
    assert {w: (int(m), int(k), int(n)) for w, m, k, n in rows} == cd012.WORKLOADS
    rule = text[text.index("`CD-012`"):text.index("`CD-T01..T10`")]
    assert "`>= %d` query blocks of `br >= CF_UKR_MR`" % cd012.MIN_QUERY_BLOCKS in rule
    assert "canonical `T >= %d` attention (`A2048`" % cd012.SAMPLED_MIN_TOKENS in rule
    assert "`classification = PROJECT_EXTENSION` for RVV" in rule
    assert "(full-`T` `A2048`, `A4096`, `A256H2`, unscaled `W1`–`W7`) MUST remain `NOT_RUN`" in rule
    assert len(cd012.canonical_scope()) == len(VLENS) * 2 * (7 + 3)


def test_blocked_workload_rows_need_no_roi():
    r = gemm_receipt()
    r.update(status="BLOCKED", blockers=[blocker()])
    r["measurements"]["roi"] = None
    assert receipts.validate_receipt(r, REG) == []
