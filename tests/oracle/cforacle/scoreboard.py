"""SIM-006: cross-domain dual-LSQ memory-order scoreboard (VERIFICATION_SPEC.md section 3, O-01..O-12).

Input: the program (ops in program order, see lsqtlm.py for the op format), the event trace of a device
(TLM today, RTL monitors later) and the device's final regular-memory / SPM state.  The scoreboard keeps
an address-keyed transaction history (regular LSU, SPM LSQ, ROB, L2 X tags, bus/TileLink, ...) and
checks:

  * program-order reference values from the SIM-003 oracle (archmodel.ArchModel) for every load, bridge
    source capture and the final state (faulting bridges really trap in the oracle via injected
    TileLink denied responses; wrong-path ops are never executed there);
  * pairwise ordering between every older / younger architectural op sharing an address key:
      RAW  older write/install  -> younger read/capture       (O-01, O-02, O-05, O-06, O-12)
      WAW  older write/install  -> younger write/install      (O-03, O-07, O-12)
      WAR  older read/capture   -> younger write/install      (O-01, O-04, O-08, O-12)
  * O-04 commit gating (no bridge installs before it retires), O-09 no false stalls (every wait names
    a genuinely conflicting older op or a fence), O-10 fences / context switches / spm_deallocate complete
    only after every older bridge installed (in flight or retained) and never wait for a younger one, every
    spm_status read returns the live number of outstanding bridges (0 when quiesced), O-11 squashed / faulting
    bridges have zero destination events, O-12 exactly-once install, in-order commit and liveness (no deadlock).

completion = "by_retirement" judges a device that completes bridges by ROB retirement: each bridge must be
visible before or atomically on its commit event (same cycle = same event, in either log order; later is an
O-10 violation: a retired-but-pending record), and O-04 then means that no install precedes the retirement of
an older op.  check() also fills `stats` (what the run exercised): see STATS.
"""

import collections
from typing import Any, Dict, List, NamedTuple, Optional, Tuple

from . import isa
from .archmodel import ArchModel, S
from .lsqtlm import DRAIN_KINDS, keys_of
from .ordering import BY_RETIREMENT, COMPLETIONS, RETAINED

READ_EV = {"ld": "read", "sld": "read", "cp": "src_read", "wb": "src_read"}
WRITE_EV = {"st": "write", "sst": "write", "cp": "install", "wb": "install"}

RAW_RULE = {("st", "cp"): "O-01", ("cp", "sld"): "O-02", ("sst", "wb"): "O-05", ("wb", "ld"): "O-06",
            ("wb", "cp"): "O-12", ("cp", "wb"): "O-12", ("st", "ld"): "LSU", ("sst", "sld"): "SPM-LSQ"}
WAW_RULE = {("cp", "sst"): "O-03", ("sst", "cp"): "O-03", ("wb", "st"): "O-07", ("st", "wb"): "O-07",
            ("cp", "cp"): "O-12", ("wb", "wb"): "O-12", ("st", "st"): "LSU", ("sst", "sst"): "SPM-LSQ"}
WAR_RULE = {("wb", "sst"): "O-08", ("wb", "cp"): "O-08", ("cp", "st"): "O-01", ("cp", "wb"): "O-01",
            ("ld", "wb"): "O-04", ("sld", "cp"): "O-04", ("ld", "st"): "LSU", ("sld", "sst"): "SPM-LSQ"}


#: coverage counters of Scoreboard.stats, so that a clean run can be told from a vacuous one
STATS = ("overlap_loads",               # unrelated younger loads that read while a bridge was in flight (O-09)
         "bridges_visible_before_commit", "bridges_visible_on_commit", "bridges_visible_after_commit",
         "drains_with_older_pending",   # fence / ctxsw / dealloc requested with an older bridge pending
         "fences_with_younger_outstanding",   # fence completed while a younger bridge was outstanding
         "preempt_overlap",             # preemption requested while an older bridge install was in flight (V-016)
         "status_reads", "quiesced_status_reads", "max_pending_read")


class Violation(NamedTuple):
    rule: str
    uid: int
    msg: str


class Scoreboard(object):
    def __init__(self, program: List[Dict[str, Any]], vlen: int = 512,
                 init_mem: Optional[Dict[int, bytes]] = None, completion: str = RETAINED):
        if completion not in COMPLETIONS:
            raise ValueError("completion must be one of %s" % (COMPLETIONS,))
        self.completion = completion
        self.stats = dict.fromkeys(STATS, 0)
        self.p = program
        self.vlen, self.vlenb = vlen, vlen // 8
        self.pos = {op["uid"]: i for i, op in enumerate(program)}
        self.op = {op["uid"]: op for op in program}
        self.keys = {op["uid"]: keys_of(op, self.vlenb) for op in program}
        self.init_mem = dict(init_mem or {})
        self.expected, self.final_mem, self.final_spm = self._reference()

    # ------------------------------------------------------------------ SIM-003 program-order reference
    def _reference(self) -> Tuple[Dict[int, str], Dict[int, bytes], Dict[int, bytes]]:
        m = ArchModel(self.vlen)
        m.priv = S
        max_off = max([op.get("a", 0) for op in self.p] + [0]) + max(self.vlenb, 64)
        ways = (max_off + m.c.way_bytes - 1) // m.c.way_bytes
        self.spm_ways = ways
        m.x[5] = (1 << ways) - 1
        if m.step(isa.spm_allocate(6, 5)).trap is not None:
            raise ValueError("scoreboard reference cannot allocate %d ways" % ways)
        m.csr_set("spm_base", 0)
        m.csr_set("spm_bound", ways * m.c.way_bytes)
        m.csr_set("spm_ctl", 1 | (1 << 16))
        m.set_vtype(8, "m1")
        for A, data in self.init_mem.items():
            m.dram_poke(A, data)
        exp = {}
        lines, slots = set(), set()
        for op in self.p:
            if op.get("wrong_path"):
                continue
            k, uid = op["kind"], op["uid"]
            if "A" in op:
                lines.add(op["A"])
            if "a" in op:
                slots.update(range(op["a"] // 64, (op["a"] + max(self.vlenb, 1) - 1) // 64 + 1))
            if k == "st":
                m.phys_store(op["A"], bytes.fromhex(op["data"]))
            elif k == "ld":
                exp[uid] = m.phys_load(op["A"], 64).hex()
            elif k == "sst":
                m.v[1][:] = bytes.fromhex(op["data"])
                m.x[10] = op["a"]
                r = m.step(isa.spm_st(1, 10))
                assert r.retired, r
            elif k == "sld":
                m.x[10] = op["a"]
                m.v[2][:] = bytes(self.vlenb)
                r = m.step(isa.spm_ld(2, 10))
                assert r.retired, r
                exp[uid] = bytes(m.v[2]).hex()
            elif k in ("cp", "wb"):
                exp[uid] = (m.coherent_line(op["A"]) if k == "cp" else m.spm_read(op["a"], 64)).hex()
                if op.get("fault"):
                    m.inject_bus_fault(op["A"], "denied", ("get",) if k == "cp" else ("put",), count=1)
                m.x[10], m.x[11] = op["a"], op["A"]
                r = m.step(isa.spm_cp(11, 10) if k == "cp" else isa.spm_wb(10, 11))
                if op.get("fault"):
                    assert r.trap is not None and r.trap.subcode == "BUS_DENIED_CORRUPT", r
                    m.priv = S
                else:
                    assert r.retired, r
        final_mem = {A: m.coherent_line(A) for A in lines}
        final_spm = {s: m.spm_read(s * 64, 64) for s in slots}
        return exp, final_mem, final_spm

    # ------------------------------------------------------------------ checks
    def check(self, result: Dict[str, Any]) -> List[Violation]:
        events = result["events"]
        v: List[Violation] = []
        by_uid = collections.defaultdict(lambda: collections.defaultdict(list))
        self.history = collections.defaultdict(list)    # address-keyed transaction history
        for e in events:
            by_uid[e["uid"]][e["ev"]].append(e)
            if "key" in e:
                self.history[e["key"]].append(e)
        if result.get("deadlock"):
            v.append(Violation("LIVENESS", -1, "watchdog expired: deadlock / livelock"))

        def last(uid: int, ev: str) -> Optional[Dict[str, Any]]:
            lst = by_uid[uid].get(ev)
            return lst[-1] if lst else None

        def first(uid: int, ev: str) -> Optional[Dict[str, Any]]:
            lst = by_uid[uid].get(ev)
            return lst[0] if lst else None

        arch = [op for op in self.p if not op.get("wrong_path")]
        # exactly-once retirement in program order; squash / fault discipline (O-11, O-12)
        prev, prev_t = 0, 0
        self.stats = dict.fromkeys(STATS, 0)
        for op in self.p:
            uid, k = op["uid"], op["kind"]
            commits, traps = by_uid[uid].get("commit", []), by_uid[uid].get("trap", [])
            dest = by_uid[uid].get("write", []) + by_uid[uid].get("install", [])
            if op.get("wrong_path"):
                if commits or traps:
                    v.append(Violation("O-11", uid, "squashed op retired"))
                if dest:
                    v.append(Violation("O-11", uid, "squashed op changed architectural destination"))
                continue
            if op.get("fault"):
                if len(traps) != 1 or commits:
                    v.append(Violation("O-11", uid, "faulting bridge must trap exactly once (traps=%d commits=%d)"
                                       % (len(traps), len(commits))))
                if dest:
                    v.append(Violation("O-11", uid, "faulting bridge mid-multibeat changed its destination"))
                if not by_uid[uid].get("fault"):
                    v.append(Violation("O-11", uid, "trap without a bus fault beat"))
                retire = traps[0] if traps else None
            else:
                if len(commits) != 1:
                    v.append(Violation("O-12", uid, "op committed %d times" % len(commits)))
                retire = commits[0] if commits else None
                if k in ("cp", "wb"):
                    n = len(by_uid[uid].get("install", []))
                    if n != 1:
                        v.append(Violation("O-12", uid, "bridge installed %d times (exactly once required)" % n))
                    inst = first(uid, "install")
                    if inst and commits:
                        self._completion(v, uid, inst, commits[0], prev_t)
            if retire is not None:
                if retire["seq"] < prev:
                    v.append(Violation("O-12", uid, "out-of-order retirement"))
                prev, prev_t = retire["seq"], retire["t"]

        # pairwise ordering on shared address keys
        for yi, y in enumerate(arch):
            ky = y["kind"]
            if ky not in READ_EV and ky not in WRITE_EV and ky not in DRAIN_KINDS:
                continue
            for x in arch[:yi]:
                kx = x["kind"]
                if ky in DRAIN_KINDS:
                    if kx in ("cp", "wb") and not x.get("fault"):
                        inst, comp = first(x["uid"], "install"), first(y["uid"], "complete")
                        if inst is None or comp is None or comp["seq"] < inst["seq"]:
                            v.append(Violation("O-10", y["uid"], "%s completed before older bridge %d installed"
                                               % (ky, x["uid"])))
                    continue
                if x.get("fault") or y.get("fault"):
                    continue
                kxk, kyk = self.keys[x["uid"]], self.keys[y["uid"]]
                if kxk["w"] & kyk["r"] and ky in READ_EV:            # RAW
                    self._order(v, RAW_RULE.get((kx, ky), "ORDER"), x, WRITE_EV[kx], y, READ_EV[ky], last, first)
                if kxk["w"] & kyk["w"] and ky in WRITE_EV:           # WAW
                    self._order(v, WAW_RULE.get((kx, ky), "ORDER"), x, WRITE_EV[kx], y, WRITE_EV[ky], last, first)
                if kxk["r"] & kyk["w"] and kx in READ_EV and ky in WRITE_EV:   # WAR
                    self._order(v, WAR_RULE.get((kx, ky), "ORDER"), x, READ_EV[kx], y, WRITE_EV[ky], last, first)

        # O-09: every stall names a genuinely conflicting older op (or a fence / context switch)
        for e in events:
            if e["ev"] != "wait":
                continue
            y = self.op[e["uid"]]
            for b in e.get("blocked_by", []):
                x = self.op.get(b)
                if x is None or self.pos[b] >= self.pos[e["uid"]]:
                    v.append(Violation("O-10" if y["kind"] in DRAIN_KINDS else "O-09", e["uid"],
                                       "%s blocked by unknown or younger op %r" % (y["kind"], b)))
                    continue
                if x["kind"] in DRAIN_KINDS or y["kind"] in DRAIN_KINDS:
                    continue
                kx, ky = self.keys[b], self.keys[e["uid"]]
                if not (kx["w"] & (ky["r"] | ky["w"]) or kx["r"] & ky["w"]):
                    v.append(Violation("O-09", e["uid"], "false stall on unrelated op %d" % b))

        self._bridge_windows(v, events, by_uid)

        # values against the SIM-003 program-order reference
        for op in arch:
            uid, k = op["uid"], op["kind"]
            if k in ("ld", "sld", "cp", "wb") and not op.get("fault"):
                got = last(uid, READ_EV[k])
                if got is None or got.get("data") != self.expected[uid]:
                    v.append(Violation(self._value_rule(op), uid, "%s observed %s expected %s"
                                       % (k, None if got is None else got.get("data", "")[:16],
                                          self.expected[uid][:16])))
        for A, data in self.final_mem.items():
            if result["mem"].get(A, bytes(64)) != data:
                v.append(Violation("FINAL", -1, "memory line 0x%x differs from oracle" % A))
        for s, data in self.final_spm.items():
            if result["spm"].get(s, bytes(64)) != data:
                v.append(Violation("FINAL", -1, "SPM slot %d differs from oracle" % s))
        return v

    def _completion(self, v, uid, inst, commit, prev_t) -> None:
        """Install against the bridge's own commit and the retirement (cycle prev_t) of the op before it."""
        same = inst["t"] == commit["t"]
        self.stats["bridges_visible_%s_commit" % ("on" if same else "before" if inst["seq"] < commit["seq"]
                                                  else "after")] += 1
        if self.completion == BY_RETIREMENT:
            if inst["t"] < prev_t:
                v.append(Violation("O-04", uid, "bridge destination installed before an older op retired"))
            if not same and inst["seq"] > commit["seq"]:
                v.append(Violation("O-10", uid, "retired-but-pending bridge: visible %d cycles after its commit"
                                   % (inst["t"] - commit["t"])))
        elif inst["seq"] < commit["seq"]:
            v.append(Violation("O-04", uid, "bridge destination installed before retirement"))

    def _bridge_windows(self, v, events, by_uid) -> None:
        """Replay the outstanding-bridge set (dispatch .. install / trap / squash) against drains, loads and
        spm_status reads: the live PENDING_BRIDGES value (O-10) and what the run really overlapped."""
        live, copying, gone = set(), set(), set()    # outstanding / source captured, install pending / finished
        for e in events:
            uid, ev = e["uid"], e["ev"]
            op = self.op[uid]
            k = op["kind"]
            if k in ("cp", "wb"):
                if ev == "dispatch" and uid not in gone:
                    live.add(uid)
                elif ev == "src_read" and uid in live:
                    copying.add(uid)
                elif ev in ("install", "trap", "squash"):
                    gone.add(uid)
                    live.discard(uid)
                    copying.discard(uid)
            older = [b for b in live if self.pos[b] < self.pos[uid]]
            if k in DRAIN_KINDS and ev == "dispatch":
                self.stats["drains_with_older_pending"] += bool(older)
                self.stats["preempt_overlap"] += k == "ctxsw" and any(b in copying for b in older)
            elif k == "fence" and ev == "complete":
                self.stats["fences_with_younger_outstanding"] += len(live) > len(older)
            elif k == "ld" and ev == "read" and not op.get("wrong_path"):
                self.stats["overlap_loads"] += any(b in copying and not self._related(b, uid) for b in older)
            elif ev == "csr_read":
                want = min(len(live), 255)
                self.stats["status_reads"] += 1
                self.stats["quiesced_status_reads"] += want == 0
                self.stats["max_pending_read"] = max(self.stats["max_pending_read"], e["value"])
                if e["value"] != want:
                    v.append(Violation("O-10", uid, "PENDING_BRIDGES read %d with %d bridges outstanding"
                                       % (e["value"], want)))
        for op in self.p:
            if op["kind"] == "stat" and len(by_uid[op["uid"]].get("csr_read", [])) != 1:
                v.append(Violation("O-10", op["uid"], "spm_status read produced no value"))

    def _related(self, x: int, y: int) -> bool:
        kx, ky = self.keys[x], self.keys[y]
        return bool((kx["r"] | kx["w"]) & (ky["r"] | ky["w"]))

    def _order(self, v, rule, x, xev, y, yev, last, first) -> None:
        ex = first(x["uid"], xev) if xev in ("write", "install") else last(x["uid"], xev)
        ey = first(y["uid"], yev) if yev in ("write", "install") else last(y["uid"], yev)
        if ex is None or ey is None:
            return  # missing events are reported by the exactly-once / value checks
        if not ex["seq"] < ey["seq"]:
            v.append(Violation(rule, y["uid"], "%s %s of op %d ordered before older %s %s of op %d"
                               % (y["kind"], yev, y["uid"], x["kind"], xev, x["uid"])))

    def _value_rule(self, op: Dict[str, Any]) -> str:
        """Attribute a wrong value to the hazard class of the newest older conflicting writer."""
        k = op["kind"]
        reads = self.keys[op["uid"]]["r"]
        for x in reversed(self.p[:self.pos[op["uid"]]]):
            if x.get("wrong_path") or x.get("fault"):
                continue
            if self.keys[x["uid"]]["w"] & reads:
                return RAW_RULE.get((x["kind"], k), "VALUE")
        return "VALUE"


def run_check(program: List[Dict[str, Any]], vlen: int = 512, seed: int = 0, bugs=(), **tlm_kw) -> List[Violation]:
    from .lsqtlm import TLM
    sb = Scoreboard(program, vlen, completion=tlm_kw.get("completion", RETAINED))
    res = TLM(program, vlenb=vlen // 8, seed=seed, bugs=bugs, **tlm_kw).run()
    return sb.check(res)
