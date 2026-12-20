"""Directed O-01..O-12 programs (VERIFICATION_SPEC.md section 3) for the SIM-006 scoreboard.

Each directed program is a minimal older -> newer pattern from the O-table.  check(oid, vlen) runs the
correct dual-LSQ TLM over several latency / backpressure seeds and requires zero scoreboard violations
plus a final state equal to the SIM-003 program-order oracle; it then injects the matching TLM bug and
requires the scoreboard to flag that O-id (sensitivity proof).  Random hazard-dense programs complete
the coverage.

These checks qualify the scoreboard and the ordering rules against a transaction-level model.  They are
NOT a CACHEFLEX_MECHANISM_EQUIVALENT claim: that needs the RTL OoO dual-LSQ, which the RTL harness must
report BLOCKED until it exists (section 3: never substitute software-serial tests).
"""

import collections
from typing import Any, Dict, List

from . import lsqtlm
from .scoreboard import Scoreboard

A, B = 0x8010_0000, 0x8010_0040
OIDS = tuple("O-%02d" % i for i in range(1, 13))
BUG_FOR = {"O-01": "o01_stale_source", "O-02": "o02_no_hold", "O-03": "o03_waw", "O-04": "o04_early_install",
           "O-05": "o05_stale_capture", "O-06": "o06_placeholder", "O-07": "o07_waw", "O-08": "o08_late_capture",
           "O-09": "o09_global_stall", "O-10": "o10_fence_no_drain", "O-11": "o11_squash_leak",
           "O-12": "o12_double_install"}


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


def check(oid: str, vlen: int, seeds: int = 12, bug_seeds: int = 40) -> Dict[str, Any]:
    vlenb = vlen // 8
    prog = program(oid, vlenb)
    sb = Scoreboard(prog, vlen)
    failures: List[str] = []
    log: List[str] = []
    events = 0
    counters: collections.Counter = collections.Counter()
    for seed in range(seeds):
        for beat in (8, 16, 64):
            res = lsqtlm.TLM(prog, vlenb=vlenb, seed=seed, beat_bytes=beat).run()
            events += len(res["events"])
            counters.update(lsqtlm.committed_counters(prog, res))
            viols = sb.check(res)
            for viol in viols:
                failures.append("seed %d beat %d: %s" % (seed, beat, viol))
            log.append("%s %s seed %d beat %d: %d events, %d violations, final state %s" % (
                "FAIL" if viols else "PASS", oid, seed, beat, len(res["events"]), len(viols),
                "differs" if any(v.rule == "FINAL" for v in viols) else "== SIM-003 program order"))
    detected = False
    for seed in range(bug_seeds):
        res = lsqtlm.TLM(prog, vlenb=vlenb, seed=seed, bugs=(BUG_FOR[oid],)).run()
        if any(viol.rule == oid for viol in sb.check(res)):
            detected = True
            log.append("PASS injected %s flagged as %s (seed %d)" % (BUG_FOR[oid], oid, seed))
            break
    if not detected:
        failures.append("scoreboard did not flag injected %s" % BUG_FOR[oid])
        log.append("FAIL %s" % failures[-1])
    return {"id": oid, "vlen": vlen, "passed": not failures, "failed": len(failures), "failures": failures[:20],
            "checks": seeds * 3 + 1, "events": events, "counters": dict(counters), "log": log}


def random_campaign(vlen: int, seeds: int = 30, n: int = 40) -> Dict[str, Any]:
    failures = []
    for seed in range(seeds):
        prog = lsqtlm.random_program(seed, n=n, vlenb=vlen // 8)
        res = lsqtlm.TLM(prog, vlenb=vlen // 8, seed=seed).run()
        for viol in Scoreboard(prog, vlen).check(res):
            failures.append("seed %d: %s" % (seed, viol))
    return {"vlen": vlen, "passed": not failures, "failures": failures[:20], "programs": seeds}
