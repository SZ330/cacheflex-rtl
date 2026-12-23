"""Out-of-order dual-LSQ transaction-level model (TLM) that produces SIM-006 scoreboard traces.

It stands in for the RTL until the Ocelot dual-LSQ exists: ops dispatch in order into a ROB window,
execute out of order with seeded random latencies / bus backpressure, retire in order, and bridges
(spm_cp / spm_wb) allocate paired regular-LSQ + SPM-LSQ entries whose destination install may complete
after retirement (retained records, ISA_ABI_SPEC.md section 3).  Every architecturally relevant step is
logged as an event with a global sequence number:

  dispatch / wait(blocked_by) / read(data) / src_read(data) / beat / write(data) / commit /
  install(data) / complete (fence, ctxsw, dealloc) / csr_read(value) (stat) / squash / fault

completion selects how a bridge completes (O-10): "retained" (default) retires first and installs from a
retained record; "by_retirement" installs before or in the same cycle as its commit event, so no
retired-but-pending record ever exists.  A bridge is outstanding from dispatch (its paired LSQ entries are
allocated) until it installs, faults or is squashed; spm_status.PENDING_BRIDGES counts all outstanding
bridges, younger ones and retained records included.

The model keeps its own flat state (it never calls the SIM-003 oracle) and enforces the HW-009..010
hazard table; `bugs` disables individual rules so the tests can prove the scoreboard catches each
O-01..O-12 violation.

Program op dicts: {uid, kind, A?, a?, data?, wrong_path?, fault?, fault_beat?}
  kind  st(A,data)  ld(A)  sst(a,data)  sld(a)  cp(A->a)  wb(a->A)  fence  ctxsw  dealloc  stat  br
        (ctxsw: preemption, its request arrives at dispatch; dealloc: spm_deallocate of a way the program
        does not use, i.e. only its drain; stat: spm_status CSR read at retirement)
  A is a 64 B-aligned physical line address, a an SPM byte offset (64 B aligned for bridges, vlenb
  aligned for sld/sst whose span is vlenb bytes).  wrong_path ops are squashed by the nearest older
  mispredicted br (or by a faulting bridge) and must have zero architectural effect.
"""

import random
from typing import Any, Dict, List, Optional, Set

from .ordering import BY_RETIREMENT, COMPLETIONS, RETAINED

BUGS = ("o01_stale_source", "o02_no_hold", "o03_waw", "o04_early_install", "o05_stale_capture",
        "o06_placeholder", "o07_waw", "o08_late_capture", "o09_global_stall", "o10_fence_no_drain",
        "o10_fence_waits_younger", "o10_pending_busy_flag", "o10_pending_leak", "o11_squash_leak",
        "o12_double_install")
MEM_KINDS = ("st", "ld", "sst", "sld", "cp", "wb")
DRAIN_KINDS = ("fence", "ctxsw", "dealloc")     # boundaries that wait for every older bridge (O-10)
LATE = object()    # o08_late_capture placeholder for a deferred source capture


def keys_of(op: Dict[str, Any], vlenb: int) -> Dict[str, Set[str]]:
    """Address keys read ("r") and written ("w") by an op: M:<line> regular memory, S:<slot> SPM slot."""
    k = op["kind"]
    if k in ("st", "ld"):
        key = {"M:%x" % op["A"]}
        return {"r": key if k == "ld" else set(), "w": key if k == "st" else set()}
    if k in ("sst", "sld"):
        slots = {"S:%d" % (s // 64) for s in range(op["a"], op["a"] + vlenb, 64)} if vlenb >= 64 else \
            {"S:%d" % (op["a"] // 64)}
        return {"r": slots if k == "sld" else set(), "w": slots if k == "sst" else set()}
    if k == "cp":
        return {"r": {"M:%x" % op["A"]}, "w": {"S:%d" % (op["a"] // 64)}}
    if k == "wb":
        return {"r": {"S:%d" % (op["a"] // 64)}, "w": {"M:%x" % op["A"]}}
    return {"r": set(), "w": set()}


class TLM(object):
    def __init__(self, program: List[Dict[str, Any]], vlenb: int = 64, seed: int = 0, bugs=(),
                 rob: int = 16, width: int = 2, beat_bytes: int = 16, init_mem=None, init_spm=None,
                 max_cycles: int = 20000, completion: str = RETAINED, fixed_lat: Optional[Dict[str, int]] = None):
        self.p = program
        self.vlenb = vlenb
        self.rng = random.Random(seed)
        self.bugs = set(bugs)
        unknown = self.bugs - set(BUGS)
        if unknown:
            raise ValueError("unknown bugs %s" % sorted(unknown))
        if completion not in COMPLETIONS:
            raise ValueError("completion must be one of %s" % (COMPLETIONS,))
        self.completion = completion
        self.fixed_lat = dict(fixed_lat or {})      # kind -> latency; other kinds stay random
        self.rob, self.width, self.beat_bytes, self.max_cycles = rob, width, beat_bytes, max_cycles
        self.mem = {a: bytes(d) for a, d in (init_mem or {}).items()}      # line -> 64 B
        self.spm = {s: bytes(d) for s, d in (init_spm or {}).items()}      # slot index -> 64 B
        self.events: List[Dict[str, Any]] = []
        self.seq = 0
        self.cycle = 0
        self.deadlock = False
        n = len(program)
        self.st = [dict(disp=None, ready=None, done_at=None, executed=False, committed=False,
                        squashed=False, trapped=False, installed=0, write_done=False, src=None, beats=0,
                        waiting=None, commit_at=None) for _ in range(n)]
        self.keys = [keys_of(op, vlenb) for op in program]

    # ------------------------------------------------------------- state access
    def _mem(self, A: int) -> bytes:
        return self.mem.get(A, bytes(64))

    def _spm_bytes(self, a: int, n: int) -> bytes:
        out = bytearray()
        for b in range(a, a + n):
            out.append(self.spm.get(b // 64, bytes(64))[b % 64])
        return bytes(out)

    def _spm_write(self, a: int, data: bytes) -> None:
        for i, byte in enumerate(data):
            s, o = (a + i) // 64, (a + i) % 64
            line = bytearray(self.spm.get(s, bytes(64)))
            line[o] = byte
            self.spm[s] = bytes(line)

    def _ev(self, i: int, ev: str, dom: str, **kw: Any) -> None:
        self.seq += 1
        e = {"seq": self.seq, "t": self.cycle, "uid": self.p[i]["uid"], "ev": ev, "dom": dom}
        e.update(kw)
        self.events.append(e)

    # ------------------------------------------------------------- hazards
    def _older_active(self, i: int):
        for j in range(i):
            if not self.st[j]["squashed"]:
                yield j

    def _conflict(self, j: int, i: int, mine: str, theirs: str) -> bool:
        return bool(self.keys[i][mine] & self.keys[j][theirs])

    def _blockers_exec(self, i: int) -> List[int]:
        """Older ops that must have progressed before op i may perform its read / capture."""
        op, k = self.p[i], self.p[i]["kind"]
        out = []
        for j in self._older_active(i):
            o, s = self.p[j], self.st[j]
            ok = o["kind"]
            if ok in DRAIN_KINDS and not s["committed"] and k in MEM_KINDS:
                out.append(j)
                continue
            if "o09_global_stall" in self.bugs and ok in ("cp", "wb") and s["installed"] == 0 \
                    and not o.get("wrong_path") and not o.get("fault"):
                out.append(j)
                continue
            if not self._conflict(j, i, "r", "w"):
                continue
            # RAW: an older writer of something this op reads
            if ok in ("st", "sst") and not s["write_done"]:
                if (k == "cp" and ok == "st" and "o01_stale_source" in self.bugs) or \
                        (k == "wb" and ok == "sst" and "o05_stale_capture" in self.bugs):
                    continue
                out.append(j)
            elif ok in ("cp", "wb") and s["installed"] == 0 and not o.get("wrong_path") and not o.get("fault"):
                if (k == "sld" and ok == "cp" and "o02_no_hold" in self.bugs) or \
                        (k == "ld" and ok == "wb" and "o06_placeholder" in self.bugs):
                    continue
                out.append(j)
        return out

    def _blockers_write(self, i: int) -> List[int]:
        """Older ops that must have progressed before op i writes / installs its destination."""
        k = self.p[i]["kind"]
        out = []
        for j in self._older_active(i):
            o, s = self.p[j], self.st[j]
            ok = o["kind"]
            if ok in DRAIN_KINDS and not s["committed"]:
                out.append(j)
                continue
            if self._conflict(j, i, "w", "w"):       # WAW: in program order
                if ok in ("st", "sst") and not s["write_done"]:
                    out.append(j)
                elif ok in ("cp", "wb") and s["installed"] == 0 and not o.get("wrong_path") \
                        and not o.get("fault"):
                    if (k == "sst" and ok == "cp" and "o03_waw" in self.bugs) or \
                            (k == "st" and ok == "wb" and "o07_waw" in self.bugs):
                        continue
                    out.append(j)
            if self._conflict(j, i, "w", "r"):       # WAR: older reader must have read
                if ok in ("ld", "sld") and not s["executed"]:
                    out.append(j)
                elif ok in ("cp", "wb") and s["src"] is None and not o.get("wrong_path"):
                    out.append(j)
        return out

    def _outstanding(self, i: int) -> bool:
        """Dispatched bridge whose destination is still pending (in flight, or retired with a retained record)."""
        s = self.st[i]
        return self.p[i]["kind"] in ("cp", "wb") and s["disp"] is not None and s["installed"] == 0 and \
            not s["squashed"] and not s["trapped"]

    def pending_bridges(self) -> int:
        """Live spm_status.PENDING_BRIDGES (registry: saturating at 255)."""
        n = sum(1 for i in range(len(self.p)) if self._outstanding(i))
        if "o10_pending_leak" in self.bugs:            # bug: a squashed bridge never releases its entry
            n += sum(1 for i, s in enumerate(self.st) if s["squashed"] and s["disp"] is not None
                     and self.p[i]["kind"] in ("cp", "wb"))
        if "o10_pending_busy_flag" in self.bugs:       # bug: a 1-bit busy flag instead of a count
            n = min(n, 1)
        return min(n, 255)

    # ------------------------------------------------------------- per-op actions
    def _lat(self, kind: str) -> int:
        r = self.rng
        if kind in self.fixed_lat:
            return self.fixed_lat[kind]
        if kind in ("cp",):
            return r.choice((2, 3, 5, 8, 13, 21, 34))      # out-of-order source latency (O-12)
        if kind in ("ld", "wb"):
            return r.randrange(1, 9)
        return r.randrange(1, 4)

    def _try_exec(self, i: int) -> None:
        op, s = self.p[i], self.st[i]
        k = op["kind"]
        if k in DRAIN_KINDS or k in ("br", "stat"):
            if s["done_at"] is None:
                s["done_at"] = self.cycle + 1
                s["executed"] = True
            return
        blockers = self._blockers_exec(i)
        if blockers:
            if s["waiting"] != blockers:
                s["waiting"] = list(blockers)
                self._ev(i, "wait", "rob", blocked_by=[self.p[j]["uid"] for j in blockers], phase="exec")
            return
        s["waiting"] = None
        if k == "ld":
            self._ev(i, "read", "lsu", key="M:%x" % op["A"], data=self._mem(op["A"]).hex())
        elif k == "sld":
            self._ev(i, "read", "spm_lsq", key="S:%d" % (op["a"] // 64),
                     data=self._spm_bytes(op["a"], self.vlenb).hex())
        elif k == "cp":
            s["src"] = self._mem(op["A"])
            self._ev(i, "src_read", "lsu", key="M:%x" % op["A"], data=s["src"].hex())
        elif k == "wb":
            if "o08_late_capture" in self.bugs:
                s["src"] = LATE          # bug: source captured only when the record installs
            else:
                s["src"] = self._spm_bytes(op["a"], 64)
                self._ev(i, "src_read", "spm_lsq", key="S:%d" % (op["a"] // 64), data=s["src"].hex())
        s["executed"] = True
        s["done_at"] = self.cycle + self._lat(k)

    def _beats(self, i: int) -> bool:
        """Emit bus beats of a bridge transfer; returns False when the transfer faults."""
        op, s = self.p[i], self.st[i]
        n = 64 // self.beat_bytes
        while s["beats"] < n and self.rng.random() < 0.7:     # random backpressure per beat
            if op.get("fault") and s["beats"] == min(op.get("fault_beat", n // 2), n - 1):
                self._ev(i, "fault", "bus", beat=s["beats"])
                return False
            self._ev(i, "beat", "bus", beat=s["beats"])
            s["beats"] += 1
        return True

    def _squash_younger(self, i: int) -> None:
        for j in range(i + 1, len(self.p)):
            if self.p[j].get("wrong_path") and not self.st[j]["committed"] and not self.st[j]["squashed"]:
                self.st[j]["squashed"] = True
                self._ev(j, "squash", "rob")
            elif not self.p[j].get("wrong_path"):
                break

    def _commit(self, i: int) -> bool:
        op, s = self.p[i], self.st[i]
        k = op["kind"]
        if s["done_at"] is None or self.cycle < s["done_at"]:
            return False
        if k in ("cp", "wb"):
            if not self._beats(i):     # denied/corrupt mid-multibeat: precise trap, zero destination effect
                if "o11_squash_leak" in self.bugs and s["installed"] == 0:
                    self._install(i, leak=True)
                s["committed"] = s["trapped"] = True
                self._ev(i, "trap", "rob")
                self._squash_younger(i)
                return True
            if s["beats"] < 64 // self.beat_bytes:
                return False
            if self.completion == BY_RETIREMENT and not self._visible_by_commit(i):
                return False
        if k in ("st", "sst"):
            blockers = self._blockers_write(i)
            if blockers:
                if s["waiting"] != blockers:
                    s["waiting"] = list(blockers)
                    self._ev(i, "wait", "rob", blocked_by=[self.p[j]["uid"] for j in blockers], phase="write")
                return False
            data = bytes.fromhex(op["data"])
            if k == "st":
                self.mem[op["A"]] = data
                self._ev(i, "write", "lsu", key="M:%x" % op["A"], data=data.hex())
            else:
                self._spm_write(op["a"], data)
                self._ev(i, "write", "spm_lsq", key="S:%d" % (op["a"] // 64), data=data.hex())
            s["write_done"] = True
        if k == "stat":
            self._ev(i, "csr_read", "rob", value=self.pending_bridges())
        if k in DRAIN_KINDS:
            pending = [j for j in self._older_active(i) if self.p[j]["kind"] in ("cp", "wb")
                       and self.st[j]["installed"] == 0 and not self.p[j].get("fault")]
            if "o10_fence_waits_younger" in self.bugs:   # bug: waits for PENDING_BRIDGES == 0, younger ones included
                pending += [j for j in range(i + 1, len(self.p)) if self._outstanding(j)]
            if pending and "o10_fence_no_drain" not in self.bugs:
                if s["waiting"] != pending:
                    s["waiting"] = list(pending)
                    self._ev(i, "wait", "rob", blocked_by=[self.p[j]["uid"] for j in pending], phase="drain")
                return False
            self._ev(i, "complete", "rob")
        s["committed"] = True
        s["waiting"] = None
        self._ev(i, "commit", "rob")
        if k == "br" and op.get("mispredict"):
            self._squash_younger(i)
        if k in ("cp", "wb"):
            if self.completion == BY_RETIREMENT:
                if s["installed"] == 0:                  # same event, logged after the commit record
                    self._install(i)
            else:
                s["install_at"] = self.cycle + self.rng.randrange(1, 12)
        return True

    def _visible_by_commit(self, i: int) -> bool:
        """by_retirement: the bridge is the oldest op and all its beats arrived.  Install some cycles before the
        commit, or in the commit cycle (either record order: a monitor sees one event); True = commit now."""
        s = self.st[i]
        if s["commit_at"] is None:
            lead = self.rng.randrange(0, 4)
            s["commit_at"] = self.cycle + lead
            if s["installed"] == 0 and (lead or self.rng.random() < 0.5):
                self._install(i)
        return self.cycle >= s["commit_at"]

    def _install(self, i: int, leak: bool = False) -> None:
        op, s = self.p[i], self.st[i]
        if s["src"] is LATE:
            s["src"] = self._spm_bytes(op["a"], 64)
            self._ev(i, "src_read", "spm_lsq", key="S:%d" % (op["a"] // 64), data=s["src"].hex())
        data = s["src"] if s["src"] is not None else bytes(64)
        if op["kind"] == "cp":
            self.spm[op["a"] // 64] = data
            self._ev(i, "install", "l2", key="S:%d" % (op["a"] // 64), data=data.hex(), owner_tag="X")
        else:
            self.mem[op["A"]] = data
            self._ev(i, "install", "bus", key="M:%x" % op["A"], data=data.hex())
        s["installed"] += 1

    def _try_install(self, i: int) -> None:
        op, s = self.p[i], self.st[i]
        if s["installed"] and not ("o12_double_install" in self.bugs and s["installed"] == 1
                                   and self.rng.random() < 0.5):
            return
        early = "o04_early_install" in self.bugs and op["kind"] == "cp" and s["src"] is not None \
            and not s["committed"] and not op.get("wrong_path")
        if not early and (not s["committed"] or self.cycle < s.get("install_at", 0)):
            return
        if self.completion == BY_RETIREMENT and s["installed"] == 0 and not early:
            return                                       # installs only through _visible_by_commit / its commit
        if s["installed"] == 0:
            blockers = self._blockers_write(i)
            if blockers:
                if s["waiting"] != blockers:
                    s["waiting"] = list(blockers)
                    self._ev(i, "wait", "rob", blocked_by=[self.p[j]["uid"] for j in blockers], phase="install")
                return
        s["waiting"] = None
        self._install(i)

    # ------------------------------------------------------------- main loop
    def run(self) -> Dict[str, Any]:
        n = len(self.p)
        head = 0          # oldest non-committed, non-squashed op
        disp = 0
        while True:
            # dispatch in order into the ROB window
            for _ in range(self.width):
                if disp < n and disp - head < self.rob:
                    self.st[disp]["disp"] = self.cycle
                    self.st[disp]["ready"] = self.cycle + self.rng.randrange(0, 3)
                    self._ev(disp, "dispatch", "rob", kind=self.p[disp]["kind"])
                    disp += 1
            # execute out of order
            for i in range(head, disp):
                s = self.st[i]
                if s["squashed"] or s["executed"] or self.cycle < s["ready"]:
                    continue
                self._try_exec(i)
            # retire in order
            retired = 0
            while head < disp and retired < self.width:
                if self.st[head]["squashed"]:
                    head += 1
                    continue
                if not self._commit(head):
                    break
                head += 1
                retired += 1
            while head < disp and self.st[head]["squashed"]:
                head += 1
            # retained bridge records install (possibly after retirement)
            for i in range(0, disp):
                if self.p[i]["kind"] in ("cp", "wb") and not self.st[i]["squashed"] \
                        and not self.p[i].get("fault") and (self.st[i]["src"] is not None):
                    self._try_install(i)
            if "o11_squash_leak" in self.bugs:
                for i in range(0, disp):
                    if self.st[i]["squashed"] and self.p[i]["kind"] in ("cp", "wb") and \
                            self.st[i]["src"] is not None and self.st[i]["installed"] == 0:
                        self._install(i, leak=True)
            pending = [i for i in range(n) if self.p[i]["kind"] in ("cp", "wb") and not self.st[i]["squashed"]
                       and not self.p[i].get("fault") and self.st[i]["committed"] and self.st[i]["installed"] == 0]
            if head >= n and disp >= n and not pending:
                break
            self.cycle += 1
            if self.cycle > self.max_cycles:
                self.deadlock = True
                break
        return {"events": self.events, "mem": dict(self.mem), "spm": dict(self.spm), "cycles": self.cycle,
                "deadlock": self.deadlock}


def committed_counters(program: List[Dict[str, Any]], result: Dict[str, Any]) -> Dict[str, int]:
    """SPM / LSQ activity of one TLM run, counted from its commit events (squashed / faulting ops excluded)."""
    kinds = {op["uid"]: op["kind"] for op in program}
    c = {"spm_lsq_ops": 0, "spm_bridge_ops": 0, "spm_reads": 0, "spm_writes": 0}
    for e in result["events"]:
        if e["ev"] != "commit":
            continue
        kind = kinds.get(e["uid"])
        if kind in ("sld", "sst", "cp", "wb"):
            c["spm_lsq_ops"] += 1
        if kind in ("cp", "wb"):
            c["spm_bridge_ops"] += 1
        c["spm_reads"] += kind == "sld"
        c["spm_writes"] += kind == "sst"
    return c


def with_status_reads(program: List[Dict[str, Any]], seed: int, p: float = 0.2) -> List[Dict[str, Any]]:
    """Copy of program with spm_status reads and spm_deallocate drains sprinkled between its architectural ops, plus
    a final fence and a quiesced read (own random stream: the ops of `program` are unchanged)."""
    r = random.Random("stat-%d" % seed)
    uid = max([op["uid"] for op in program] + [-1]) + 1
    out = []
    for op in program:
        if not op.get("wrong_path") and r.random() < p:
            out.append({"uid": uid, "kind": r.choice(("stat", "stat", "stat", "dealloc"))})
            uid += 1
        out.append(op)
    return out + [{"uid": uid, "kind": "fence"}, {"uid": uid + 1, "kind": "stat"}]


def random_program(seed: int, n: int = 40, vlenb: int = 64, lines: int = 3, slots: int = 3,
                   p_wrong: float = 0.08, p_fault: float = 0.05) -> List[Dict[str, Any]]:
    """Hazard-dense random program over a few lines / slots (O-01..O-12 patterns arise naturally)."""
    r = random.Random(seed)
    base_A = 0x8010_0000
    span_slots = max(1, vlenb // 64)
    slot_step = 64 * span_slots if vlenb >= 64 else vlenb
    prog = []
    uid = 0
    i = 0
    while i < n:
        kind = r.choice(("st", "ld", "sst", "sld", "cp", "wb", "cp", "wb", "fence", "ctxsw", "br"))
        op = {"uid": uid, "kind": kind}
        A = base_A + r.randrange(lines) * 64
        if kind in ("st", "ld", "cp", "wb"):
            op["A"] = A
        if kind in ("cp", "wb"):
            op["a"] = r.randrange(slots * span_slots) * 64
        if kind in ("sst", "sld"):
            op["a"] = r.randrange(slots) * slot_step
        if kind == "st":
            op["data"] = bytes(r.randrange(256) for _ in range(64)).hex()
        if kind == "sst":
            op["data"] = bytes(r.randrange(256) for _ in range(vlenb)).hex()
        if kind in ("cp", "wb") and r.random() < p_fault:
            op["fault"] = True
            op["fault_beat"] = r.randrange(0, 4)
        prog.append(op)
        uid += 1
        i += 1
        if kind == "br" and r.random() < 0.5:
            op["mispredict"] = True
        if (kind == "br" and op.get("mispredict")) or op.get("fault"):
            for _ in range(r.randrange(1, 4)):            # wrong-path / squashed younger ops
                wk = r.choice(("st", "sst", "cp", "wb", "ld", "sld"))
                w = {"uid": uid, "kind": wk, "wrong_path": True}
                if wk in ("st", "ld", "cp", "wb"):
                    w["A"] = base_A + r.randrange(lines) * 64
                if wk in ("cp", "wb"):
                    w["a"] = r.randrange(slots * span_slots) * 64
                if wk in ("sst", "sld"):
                    w["a"] = r.randrange(slots) * slot_step
                if wk == "st":
                    w["data"] = bytes(r.randrange(256) for _ in range(64)).hex()
                if wk == "sst":
                    w["data"] = bytes(r.randrange(256) for _ in range(vlenb)).hex()
                prog.append(w)
                uid += 1
    return prog
