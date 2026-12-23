"""O-09 / O-10 (ISA-10) evidence rules of VERIFICATION_SPEC.md section 3, shared by both users:

  * the SIM-006 self-qualification (osuite.py, environment isa_model) applies them to TLM measurements;
  * the receipt validator (receipts.py) applies them to hardware PASS receipts of test_id O-09 / O-10 / ISA-10 and to
    composite hardware receipts of any status that credit one of these as PASS.

Every verdict is recomputed from raw samples and counts; a summary flag in the evidence is never trusted.

Evidence lives in ``correctness.orderings["O-09"]`` / ``correctness.orderings["O-10"]``, the normative layout of the
section 3 receipt evidence contract (counts are JSON integers, never booleans)::

    "O-09": {"progress": {"rounds": [{"bridge": cyc, "loads": cyc, "bridge_then_loads": cyc}, ...]},
             "hardware_evidence": {"counter": name, "value": n}}

  rounds: >= 8 interleaved rounds, each measuring the bridge alone, the unrelated loads alone and the bridge
  followed by the loads.  hardware_evidence: the live counter of younger unrelated loads that completed while a
  bridge was in flight.

    "O-10": {"completion": "by_retirement" | "retained",
             "boundaries": {"fence" | "spm_deallocate" | "context_switch":
                            {"count": n, "pending_at_request": n, "undrained": 0}},
             "pending_bridges": {"monitor": name, "max_observed": n, "quiesced_reads": n, "quiesced_nonzero": 0},
             # completion == "by_retirement" only:
             "commit_order": {"monitor": name, "bridges": n, "visible_before_commit": n, "visible_on_commit": n,
                              "retired_pending": 0, "violations": 0},
             "fence_younger_bridge": {"case": name, "fences_retired": n, "younger_outstanding": n, "deadlocks": 0},
             "preemption_overlap": {"case": name, "monitor": name, "requests": n, "overlapped_in_flight": n,
                                    "torn_state": 0}}

  boundaries: the operation waited for older in-flight bridges and applicable retained records (undrained = times it
  completed with one still pending; younger bridges never count).  completion "retained": bridges may retire before
  their data is installed, so each of the three boundaries must have met a pending record (pending_at_request > 0).
  completion "by_retirement": every successful bridge is coherently visible before or atomically on its commit event
  (visible_on_commit = same-event commits); the three proofs of the O-10 row and the O-09 evidence are then required.
  pending_bridges.max_observed: largest spm_status.PENDING_BRIDGES seen with several bridges outstanding (> 1: a
  1-bit busy flag fails); quiesced_reads: CSR reads at quiesced retired boundaries, all of which must return 0.
"""

import datetime
import re
from typing import Any, Dict, List, Optional, Sequence

O09_MIN_ROUNDS = 8
ROUND_KEYS = ("bridge", "loads", "bridge_then_loads")
BY_RETIREMENT, RETAINED = COMPLETIONS = ("by_retirement", "retained")
BOUNDARIES = ("fence", "spm_deallocate", "context_switch")
#: hardware test_ids whose PASS needs this evidence -> the rule that judges it
EVIDENCE_TEST_IDS = {"O-09": "O-09", "O-10": "O-10", "ISA-10": "O-10"}
#: the O-09 overlap counter as named in receipts older than the hardware_evidence object
LEGACY_OVERLAP_COUNTER = "cnt_bridge_overlap_loads"
#: schema freeze: only receipts with an earlier timestamp_utc may use the legacy layout
LEGACY_CUTOFF_UTC = "2026-12-23T00:00:00Z"
_UTC = re.compile(r"(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d)(\.\d+)?Z", re.ASCII)


def _utc_second(v: Any) -> Optional[datetime.datetime]:
    """The whole UTC second a timestamp_utc lies in, or None if it is not one."""
    m = _UTC.fullmatch(v) if isinstance(v, str) else None
    try:
        return datetime.datetime.strptime(m.group(1), "%Y-%m-%dT%H:%M:%S") if m else None
    except ValueError:
        return None


def pre_freeze(timestamp_utc: Any) -> bool:
    """Whether the instant lies before LEGACY_CUTOFF_UTC; False for anything unreadable.  The cutoff is a whole second,
    so comparing whole seconds is exact for any number of fractional digits (as text, ".1Z" would sort before "Z")."""
    second = _utc_second(timestamp_utc)
    return second is not None and second < _utc_second(LEGACY_CUTOFF_UTC)


def _count(v: Any, minimum: int = 0) -> bool:
    return isinstance(v, int) and not isinstance(v, bool) and v >= minimum


def _name(v: Any) -> bool:
    return isinstance(v, str) and bool(v.strip())


def _object(parent: Any, key: str, where: str, errors: List[str]) -> Dict[str, Any]:
    """Non-empty evidence object, or {} after reporting it: an empty object is missing evidence, not a pass."""
    v = parent.get(key) if isinstance(parent, dict) else None
    if not isinstance(v, dict) or not v:
        errors.append("%s.%s must be a non-empty object" % (where, key))
        return {}
    return v


def _need(obj: Dict[str, Any], where: str, errors: List[str], names: Sequence[str] = (), positive: Sequence[str] = (),
          counts: Sequence[str] = (), zero: Sequence[str] = ()) -> bool:
    """Typed fields of an evidence object; {} means _object already reported it as absent or empty."""
    if not obj:
        return False
    n = len(errors)
    errors += ["%s.%s must be a non-empty string" % (where, k) for k in names if not _name(obj.get(k))]
    errors += ["%s.%s must be an integer > 0 (got %r)" % (where, k, obj.get(k))
               for k in positive if not _count(obj.get(k), 1)]
    errors += ["%s.%s must be an integer >= 0 (got %r)" % (where, k, obj.get(k))
               for k in counts if not _count(obj.get(k))]
    errors += ["%s.%s must be 0 (got %r)" % (where, k, obj.get(k))
               for k in zero if not (_count(obj.get(k)) and obj[k] == 0)]
    return len(errors) == n


def overlap(rounds: Sequence[Dict[str, int]]) -> Dict[str, float]:
    """Means of the rounds plus hidden time = mean(bridge) + mean(loads) - mean(bridge_then_loads)."""
    n = float(len(rounds))
    b, l, bl = (sum(r[k] for r in rounds) for k in ROUND_KEYS)
    return {"rounds": len(rounds), "bridge": b / n, "loads": l / n, "bridge_then_loads": bl / n,
            "hidden": (b + l - bl) / n, "hidden_fraction_of_shorter": (b + l - bl) / float(min(b, l))}


def o09_errors(ev: Any, where: str = "O-09") -> List[str]:
    """O-09: mean(bridge then loads) <= mean(bridge) + mean(loads) - 0.5 * min(mean(bridge), mean(loads)) over >= 8
    interleaved rounds, and a live overlap counter > 0."""
    if not isinstance(ev, dict):
        return ["%s evidence must be an object {progress, hardware_evidence}" % where]
    errors = []  # type: List[str]
    rounds = _object(ev, "progress", where, errors).get("rounds")
    if not isinstance(rounds, list):
        errors.append("%s.progress.rounds must be an array of {%s}" % (where, ", ".join(ROUND_KEYS)))
    else:
        bad = [i for i, r in enumerate(rounds)
               if not (isinstance(r, dict) and all(_count(r.get(k), 1) for k in ROUND_KEYS))]
        if len(rounds) < O09_MIN_ROUNDS:
            errors.append("%s needs >= %d interleaved rounds (got %d)" % (where, O09_MIN_ROUNDS, len(rounds)))
        if bad:
            errors.append("%s.progress.rounds%s must each hold positive integer cycles {%s}"
                          % (where, bad, ", ".join(ROUND_KEYS)))
        elif rounds:
            # the inequality of the means times 2 * len(rounds): exact in integers
            b, l, bl = (sum(r[k] for r in rounds) for k in ROUND_KEYS)
            if 2 * (b + l - bl) < min(b, l):
                errors.append("%s unrelated loads are stalled by the bridge: hidden time is %.1f%% of the shorter phase, "
                              "need >= 50%%" % (where, 100.0 * (b + l - bl) / min(b, l)))
    _need(_object(ev, "hardware_evidence", where, errors), where + ".hardware_evidence", errors, names=("counter",),
          positive=("value",))
    return errors


def o10_errors(ev: Any, o09: Any = None, where: str = "O-10") -> List[str]:
    """O-10 / ISA-10: boundaries wait for older in-flight bridges and retained records, PENDING_BRIDGES is a live
    multi-entry count, and by-retirement implementations prove it (module docstring).  o09: the O-09 evidence, which
    by-retirement completion also needs (non-serializing in-flight overlap)."""
    if not isinstance(ev, dict):
        return ["%s evidence must be an object (cforacle/ordering.py)" % where]
    errors = []  # type: List[str]
    mode = ev.get("completion")
    if mode not in COMPLETIONS:
        errors.append("%s.completion must be one of %s (got %r)" % (where, list(COMPLETIONS), mode))
    bounds = _object(ev, "boundaries", where, errors)
    for b in BOUNDARIES if bounds else ():
        w = "%s.boundaries.%s" % (where, b)
        obj = _object(bounds, b, where + ".boundaries", errors)
        if _need(obj, w, errors, positive=("count",), counts=("pending_at_request",), zero=("undrained",)):
            if obj["pending_at_request"] > obj["count"]:
                errors.append("%s.pending_at_request exceeds count" % w)
            if mode == RETAINED and obj["pending_at_request"] == 0:
                errors.append("%s never met a retained bridge record: its drain is not exercised" % w)
    w = where + ".pending_bridges"
    pend = _object(ev, "pending_bridges", where, errors)
    if _need(pend, w, errors, names=("monitor",), counts=("max_observed",), positive=("quiesced_reads",),
             zero=("quiesced_nonzero",)) and pend["max_observed"] <= 1:
        errors.append("%s.max_observed is %d: PENDING_BRIDGES must count > 1 with several bridges outstanding (a 1-bit "
                      "busy flag is not a count)" % (w, pend["max_observed"]))
    if mode != BY_RETIREMENT:
        return errors
    w = where + ".commit_order"
    co = _object(ev, "commit_order", where, errors)
    if _need(co, w, errors, names=("monitor",), positive=("bridges",),
             counts=("visible_before_commit", "visible_on_commit"), zero=("retired_pending", "violations")) and \
            co["visible_before_commit"] + co["visible_on_commit"] != co["bridges"]:
        errors.append("%s: visible_before_commit + visible_on_commit = %d must cover every successful bridge (%d)"
                      % (w, co["visible_before_commit"] + co["visible_on_commit"], co["bridges"]))
    w = where + ".fence_younger_bridge"
    fy = _object(ev, "fence_younger_bridge", where, errors)
    if _need(fy, w, errors, names=("case",), positive=("fences_retired", "younger_outstanding"), zero=("deadlocks",)) \
            and fy["younger_outstanding"] > fy["fences_retired"]:
        errors.append("%s.younger_outstanding exceeds fences_retired" % w)
    w = where + ".preemption_overlap"
    po = _object(ev, "preemption_overlap", where, errors)
    if _need(po, w, errors, names=("case", "monitor"), positive=("requests", "overlapped_in_flight"),
             zero=("torn_state",)) and po["overlapped_in_flight"] > po["requests"]:
        errors.append("%s.overlapped_in_flight exceeds requests" % w)
    errors += ["%s by-retirement completion needs the O-09 overlap evidence: %s" % (where, e) for e in o09_errors(o09)]
    return errors


def evidence_errors(rule: str, orderings: Any) -> List[str]:
    """Judge one rule ("O-09" or "O-10") of a ``correctness.orderings`` object."""
    if not isinstance(orderings, dict):
        return ["correctness.orderings must be an object holding the %s evidence" % rule]
    base = "correctness.orderings."
    if rule == "O-09":
        return o09_errors(orderings.get("O-09"), base + "O-09")
    return o10_errors(orderings.get("O-10"), orderings.get("O-09"), base + "O-10")


def _credited(gates: Any) -> List[str]:
    """Names a gate container credits as PASS: a list of names, or a map name -> "PASS" | {"status": "PASS", ...}."""
    if isinstance(gates, dict):
        return [g for g, v in gates.items() if (v.get("status") if isinstance(v, dict) else v) == "PASS"]
    return [g for g in gates if isinstance(g, str)] if isinstance(gates, list) else []


def _from_legacy(ev: Any) -> Any:
    """Legacy O-09 object -> the frozen layout: the overlap counter of its ``rtl_evidence`` list becomes
    ``hardware_evidence``.  Only the raw count is taken; its "state" and the summary fields of ``progress`` are not."""
    if not isinstance(ev, dict) or "hardware_evidence" in ev or not isinstance(ev.get("rtl_evidence"), list):
        return ev
    hits = [e for e in ev["rtl_evidence"] if isinstance(e, dict) and e.get("counter") == LEGACY_OVERLAP_COUNTER]
    return dict(ev, hardware_evidence={"counter": LEGACY_OVERLAP_COUNTER, "value": hits[0].get("value")}
                if len(hits) == 1 else None)


def composite_claim_errors(receipt: Dict[str, Any], newly_emitted: bool = False) -> List[str]:
    """O-09 / O-10 / ISA-10 evidence behind a composite receipt (e.g. a TT-08 per-width ordering cell) that credits
    them as PASS under another test_id, through ``gates``, ``correctness.gates`` or ``correctness.orderings``.

    The overall status is irrelevant: a BLOCKED or FAIL composite may credit single subgates, and each credit needs
    its evidence; a receipt that credits none of them needs none.  Immutable receipts with a timestamp_utc before
    LEGACY_CUTOFF_UTC may hold it in ``correctness.gates`` and give the O-09 overlap counter in an ``rtl_evidence``
    list; the same raw rounds and count are then judged by the same checks.  A legacy O-10 object lacks most of the
    evidence and is never enough.  Later receipts, and any with newly_emitted=True (producers, in-place reruns), must
    use ``correctness.orderings`` in the normative layout."""
    correctness = receipt.get("correctness") if isinstance(receipt.get("correctness"), dict) else {}
    orderings, gates = correctness.get("orderings"), correctness.get("gates")
    names = _credited(receipt.get("gates")) + _credited(gates) + _credited(orderings)
    claimed = {EVIDENCE_TEST_IDS[g] for g in names if g in EVIDENCE_TEST_IDS}
    evidence = dict(orderings) if isinstance(orderings, dict) else {}
    if not newly_emitted and pre_freeze(receipt.get("timestamp_utc")):
        for rule in ("O-09", "O-10"):
            if rule not in evidence and isinstance(gates, dict) and isinstance(gates.get(rule), dict):
                evidence[rule] = gates[rule]
        evidence["O-09"] = _from_legacy(evidence.get("O-09"))
    return [e for rule in sorted(claimed) for e in evidence_errors(rule, evidence)]
