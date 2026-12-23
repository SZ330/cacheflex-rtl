"""Directed O-01..O-12 programs (VERIFICATION_SPEC.md section 3) for the SIM-006 scoreboard.

Each directed program is a minimal older -> newer pattern from the O-table.  check(oid, vlen) runs the
correct dual-LSQ TLM over several latency / backpressure seeds and requires zero scoreboard violations
plus a final state equal to the SIM-003 program-order oracle; it then injects the matching TLM bugs and
requires the scoreboard to flag that O-id (sensitivity proof).  Random hazard-dense programs complete
the coverage.

O-09 also measures progress: 8 interleaved rounds of the bridge alone, unrelated loads alone and the bridge
followed by the loads, judged by the rule hardware receipts must meet (ordering.o09_errors: hidden time >= 50%
of the shorter phase, overlap count > 0).  O-10 also runs O10_PROGRAMS in both completion modes of the TLM
(retained records / visible by ROB retirement) and requires each run set to have exercised its scenario.

These checks qualify the scoreboard and the ordering rules against a transaction-level model.  They are
NOT a CACHEFLEX_MECHANISM_EQUIVALENT claim: that needs the RTL OoO dual-LSQ, which the RTL harness must
report BLOCKED until it exists (section 3: never substitute software-serial tests).
"""

import collections
from typing import Any, Dict, List

from . import lsqtlm, ordering
from .scoreboard import Scoreboard

A, B = 0x8010_0000, 0x8010_0040
OIDS = tuple("O-%02d" % i for i in range(1, 13))
BUGS_FOR = {"O-01": ("o01_stale_source",), "O-02": ("o02_no_hold",), "O-03": ("o03_waw",),
            "O-04": ("o04_early_install",), "O-05": ("o05_stale_capture",), "O-06": ("o06_placeholder",),
            "O-07": ("o07_waw",), "O-08": ("o08_late_capture",), "O-09": ("o09_global_stall",),
            "O-10": ("o10_fence_no_drain", "o10_fence_waits_younger", "o10_pending_busy_flag", "o10_pending_leak"),
            "O-11": ("o11_squash_leak",), "O-12": ("o12_double_install",)}
#: O-10 directed scenario -> Scoreboard.stats that its seeds must have reached (value > threshold)
O10_PROGRAMS = {"fence_younger_bridge": {"fences_with_younger_outstanding": 0, "drains_with_older_pending": 0},
                "deallocate_drain": {"drains_with_older_pending": 0},
                "preempt_in_flight": {"preempt_overlap": 0},
                "pending_multi": {"max_pending_read": 1, "quiesced_status_reads": 0},
                "squashed_bridge": {"quiesced_status_reads": 0}}


PREEMPT_DELAY_LOADS = 10        # two dispatch per cycle: the preemption request arrives >= 7 cycles after the first op


def _d(n: int, tag: int) -> str:
    return bytes(((tag * 37 + i * 11) & 0xFF) for i in range(n)).hex()


def program(oid: str, vlenb: int) -> List[Dict[str, Any]]:
    a, b = 0, max(64, vlenb) * 2          # SPM offsets: a and an unrelated slot b
    ops: List[Dict[str, Any]] = []

    def add(kind: str, **kw: Any) -> None:
        op = {"uid": len(ops), "kind": kind}
        op.update(kw)
        ops.append(op)

    if oid == "O-01":
        add("st", A=A, data=_d(64, 1)); add("cp", A=A, a=a); add("sld", a=a)
    elif oid == "O-02":
        add("st", A=A, data=_d(64, 2)); add("cp", A=A, a=a); add("sld", a=a); add("sld", a=a)
    elif oid == "O-03":
        add("cp", A=A, a=a); add("sst", a=a, data=_d(vlenb, 3)); add("sld", a=a)
    elif oid == "O-04":
        add("ld", A=B); add("br", mispredict=True)
        add("cp", A=A, a=a, wrong_path=True)
        add("ld", A=A); add("cp", A=A, a=a); add("sld", a=a)
    elif oid == "O-05":
        add("sst", a=a, data=_d(vlenb, 5)); add("wb", a=a, A=A); add("ld", A=A)
    elif oid == "O-06":
        add("sst", a=a, data=_d(vlenb, 6)); add("wb", a=a, A=A); add("ld", A=A); add("ld", A=A)
    elif oid == "O-07":
        add("sst", a=a, data=_d(vlenb, 7)); add("wb", a=a, A=A); add("st", A=A, data=_d(64, 70)); add("ld", A=A)
    elif oid == "O-08":
        add("sst", a=a, data=_d(vlenb, 8)); add("wb", a=a, A=A); add("sst", a=a, data=_d(vlenb, 80))
        add("ld", A=A); add("sld", a=a)
    elif oid == "O-09":
        add("st", A=A, data=_d(64, 9)); add("cp", A=A, a=a)
        add("st", A=B, data=_d(64, 90)); add("ld", A=B); add("sst", a=b, data=_d(vlenb, 91)); add("sld", a=b)
        add("sld", a=a)
    elif oid == "O-10":
        add("st", A=A, data=_d(64, 10)); add("cp", A=A, a=a); add("sst", a=b, data=_d(vlenb, 100))
        add("wb", a=b, A=B); add("fence"); add("ld", A=B); add("ctxsw"); add("sld", a=a)
    elif oid == "O-11":
        add("st", A=A, data=_d(64, 11)); add("sst", a=b, data=_d(vlenb, 110))
        add("cp", A=A, a=a, fault=True, fault_beat=2); add("sld", a=a, wrong_path=True)
        add("wb", a=b, A=B, fault=True, fault_beat=1); add("ld", A=B, wrong_path=True)
        add("br", mispredict=True); add("cp", A=A, a=a, wrong_path=True); add("wb", a=b, A=B, wrong_path=True)
        add("sld", a=a); add("ld", A=B)
    elif oid == "O-12":
        add("st", A=A, data=_d(64, 12)); add("st", A=B, data=_d(64, 120))
        add("cp", A=A, a=a); add("cp", A=B, a=b); add("cp", A=B, a=a); add("cp", A=A, a=b)
        add("wb", a=a, A=A); add("wb", a=b, A=B); add("sld", a=a); add("sld", a=b); add("ld", A=A); add("ld", A=B)
    else:
        raise KeyError(oid)
    return ops


def o10_program(name: str, vlenb: int) -> List[Dict[str, Any]]:
    """Directed O-10 scenarios beyond program("O-10") (V-016 pattern, younger bridge behind a fence, live count)."""
    step = max(64, vlenb)
    a, b, c = 0, 2 * step, 4 * step
    ops: List[Dict[str, Any]] = []

    def add(kind: str, **kw: Any) -> None:
        ops.append(dict(kw, uid=len(ops), kind=kind))

    if name == "fence_younger_bridge":        # the fence retires while the younger spm_cp is outstanding
        add("st", A=A, data=_d(64, 20)); add("sst", a=b, data=_d(vlenb, 21)); add("cp", A=A, a=a); add("wb", a=b, A=B)
        add("fence"); add("cp", A=B, a=c); add("sld", a=c); add("fence"); add("stat")
    elif name == "deallocate_drain":
        add("st", A=A, data=_d(64, 22)); add("cp", A=A, a=a); add("wb", a=a, A=B); add("dealloc"); add("ld", A=B)
        add("sld", a=a); add("stat")
    elif name == "preempt_in_flight":         # unrelated loads delay the request until the bridges are in flight
        add("st", A=A, data=_d(64, 23)); add("sst", a=b, data=_d(vlenb, 24)); add("cp", A=A, a=a); add("wb", a=b, A=B)
        for i in range(PREEMPT_DELAY_LOADS):
            add("ld", A=B + 64 * (1 + i))
        add("ctxsw"); add("sst", a=a, data=_d(vlenb, 27)); add("ld", A=B); add("fence"); add("stat")
    elif name == "pending_multi":
        add("st", A=A, data=_d(64, 25)); add("cp", A=A, a=a); add("cp", A=A, a=b); add("cp", A=B, a=c); add("stat")
        add("wb", a=a, A=B); add("cp", A=A, a=c); add("stat"); add("fence"); add("stat")
    elif name == "squashed_bridge":           # squashed and faulting bridges release their entries
        add("st", A=A, data=_d(64, 26)); add("br", mispredict=True); add("cp", A=A, a=a, wrong_path=True)
        add("wb", a=b, A=B, wrong_path=True); add("cp", A=A, a=b); add("wb", a=b, A=B, fault=True, fault_beat=1)
        add("ld", A=B, wrong_path=True); add("fence"); add("stat")
    else:
        raise KeyError(name)
    return ops


def o09_progress(vlen: int, completion: str = ordering.RETAINED, bugs=(), rounds: int = ordering.O09_MIN_ROUNDS,
                 loads: int = 12) -> Dict[str, Any]:
    """O-09 progress measurement on the TLM, in the evidence format of ordering.o09_errors: interleaved rounds of
    [spm_cp], [unrelated loads] and [spm_cp, unrelated loads]; the count is Scoreboard.stats["overlap_loads"]."""
    bridge = [{"uid": 0, "kind": "cp", "A": A, "a": 0}]
    other = [{"uid": 1 + i, "kind": "ld", "A": B + 64 * i} for i in range(loads)]
    progs = dict(zip(ordering.ROUND_KEYS, (bridge, other, bridge + other)))
    sbs = {k: Scoreboard(p, vlen, completion=completion) for k, p in progs.items()}
    out, overlapped = [], 0
    for r in range(rounds):
        cycles = {}
        for k in ordering.ROUND_KEYS:
            res = lsqtlm.TLM(progs[k], vlenb=vlen // 8, seed=r, bugs=bugs, completion=completion,
                             fixed_lat={"cp": 24, "ld": 8}).run()
            viols = sbs[k].check(res)
            if viols and not bugs:
                raise AssertionError("O-09 round %d %s: %s" % (r, k, viols[0]))
            cycles[k] = res["cycles"]
        overlapped += sbs["bridge_then_loads"].stats["overlap_loads"]
        out.append(cycles)
    return {"progress": {"rounds": out},
            "hardware_evidence": {"counter": "Scoreboard.stats.overlap_loads (TLM, isa_model)", "value": overlapped}}


class _Log(object):
    """Every check is one PASS / FAIL line of the assertion log."""

    def __init__(self) -> None:
        self.lines: List[str] = []
        self.failures: List[str] = []

    def add(self, ok: bool, text: str, failures: Any = ()) -> None:
        self.lines.append("%s %s" % ("PASS" if ok else "FAIL", text))
        if not ok:
            self.failures += [str(f) for f in failures] or [text]


def _clean_runs(log: _Log, what: str, prog: List[Dict[str, Any]], vlen: int, completion: str, seeds: int,
                counters: collections.Counter) -> Any:
    """Correct TLM over seeds x beat widths: zero violations.  Returns (events, reached stats)."""
    sb = Scoreboard(prog, vlen, completion=completion)
    events, reached = 0, collections.Counter()
    for seed in range(seeds):
        for beat in (8, 16, 64):
            res = lsqtlm.TLM(prog, vlenb=vlen // 8, seed=seed, beat_bytes=beat, completion=completion).run()
            events += len(res["events"])
            counters.update(lsqtlm.committed_counters(prog, res))
            viols = sb.check(res)
            for k, n in sb.stats.items():
                reached[k] = max(reached[k], n)
            log.add(not viols, "%s seed %d beat %d: %d events, %d violations, final state %s" % (
                what, seed, beat, len(res["events"]), len(viols),
                "differs" if any(v.rule == "FINAL" for v in viols) else "== SIM-003 program order"),
                ["%s seed %d beat %d: %s" % (what, seed, beat, viol) for viol in viols])
    return events, reached


def _detect(log: _Log, oid: str, bug: str, progs: List[Any], vlen: int, bug_seeds: int) -> None:
    """The injected bug must be flagged with this O-id on one of the directed programs."""
    for prog in progs:
        sb = Scoreboard(prog, vlen)
        for seed in range(bug_seeds):
            res = lsqtlm.TLM(prog, vlenb=vlen // 8, seed=seed, bugs=(bug,), max_cycles=2000).run()
            if any(viol.rule == oid for viol in sb.check(res)):
                log.add(True, "injected %s flagged as %s (seed %d)" % (bug, oid, seed))
                return
    log.add(False, "scoreboard did not flag injected %s" % bug)


def _check_o09(log: _Log, vlen: int) -> None:
    for mode in ordering.COMPLETIONS:
        ev = o09_progress(vlen, mode)
        errs = ordering.o09_errors(ev)
        o = ordering.overlap(ev["progress"]["rounds"])
        log.add(not errs, "O-09 progress (%s): %d rounds, mean bridge %.1f, loads %.1f, bridge then loads %.1f cycles, "
                "hidden %.0f%% of the shorter phase, %d overlapping loads" % (
                    mode, o["rounds"], o["bridge"], o["loads"], o["bridge_then_loads"],
                    100 * o["hidden_fraction_of_shorter"], ev["hardware_evidence"]["value"]), errs)
        bad = o09_progress(vlen, mode, bugs=("o09_global_stall",))
        log.add(len(ordering.o09_errors(bad)) == 2 and bad["hardware_evidence"]["value"] == 0,
                "O-09 progress (%s): injected o09_global_stall fails the hidden-time rule and the overlap count" % mode)


def _check_o10(log: _Log, vlen: int, seeds: int, counters: collections.Counter) -> int:
    events = 0
    for name, need in O10_PROGRAMS.items():
        prog = o10_program(name, vlen // 8)
        for mode in ordering.COMPLETIONS:
            what = "O-10/%s (%s)" % (name, mode)
            n, reached = _clean_runs(log, what, prog, vlen, mode, seeds, counters)
            events += n
            missed = {k: reached[k] for k, least in need.items() if not reached[k] > least}
            log.add(not missed, "%s exercised: %s" % (what, ", ".join("%s=%d" % (k, reached[k]) for k in need)))
    # a device that claims by-retirement completion but retires bridges early is flagged
    prog = o10_program("preempt_in_flight", vlen // 8)
    res = lsqtlm.TLM(prog, vlenb=vlen // 8, seed=0).run()
    viols = Scoreboard(prog, vlen, completion=ordering.BY_RETIREMENT).check(res)
    log.add(any(v.rule == "O-10" for v in viols), "retired-but-pending bridges flagged as O-10 under by_retirement")
    return events


def check(oid: str, vlen: int, seeds: int = 12, bug_seeds: int = 40) -> Dict[str, Any]:
    log = _Log()
    counters: collections.Counter = collections.Counter()
    progs = [program(oid, vlen // 8)]
    events, _ = _clean_runs(log, oid, progs[0], vlen, ordering.RETAINED, seeds, counters)
    if oid == "O-09":
        _check_o09(log, vlen)
    elif oid == "O-10":
        events += _check_o10(log, vlen, max(1, seeds // 3), counters)
        progs += [o10_program(name, vlen // 8) for name in O10_PROGRAMS]
    for bug in BUGS_FOR[oid]:
        _detect(log, oid, bug, progs, vlen, bug_seeds)
    return {"id": oid, "vlen": vlen, "passed": not log.failures, "failed": len(log.failures),
            "failures": log.failures[:20], "checks": len(log.lines), "events": events, "counters": dict(counters),
            "log": log.lines}


def random_campaign(vlen: int, seeds: int = 30, n: int = 40, completion: str = ordering.RETAINED,
                    status_reads: bool = False) -> Dict[str, Any]:
    failures = []
    for seed in range(seeds):
        prog = lsqtlm.random_program(seed, n=n, vlenb=vlen // 8)
        if status_reads:
            prog = lsqtlm.with_status_reads(prog, seed)
        res = lsqtlm.TLM(prog, vlenb=vlen // 8, seed=seed, completion=completion).run()
        for viol in Scoreboard(prog, vlen, completion=completion).check(res):
            failures.append("seed %d: %s" % (seed, viol))
    return {"vlen": vlen, "passed": not failures, "failures": failures[:20], "programs": seeds}
