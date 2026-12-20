#!/usr/bin/env python3
"""Oracle verdict for one Phase-2 RTL run.

ISA/safety/ordering images: every CacheFlex and CSR instruction the image executed was logged (tests/common/
cf_rt.h) with its operands, privilege, vector state and observed outcome.  The records are replayed in order on
the independent sequential architectural model tests/oracle/cforacle/archmodel.py (VERIFICATION_SPEC section 1
oracle 1) and every observable is compared: trap/no-trap, mcause/scause, the full 64-bit tval, trap target
privilege, the instruction at the trapping epc (precise epc), vstart at the trap, rd, the destination vector
register (zero effect on a trap), bridge destination lines and the memory the image observed (spill/writeback
images).  A case passes iff it has at least one compared observable and no mismatch; the run passes iff the
simulator verdict is PASS (exit 0, no RTL assertion), the image's own checks pass and every case passes.

GEMM/attention images are judged by the numerical oracle (scripts/p2numeric.py)."""
import os
import re
import struct
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import p2lib  # noqa: E402
sys.path.insert(0, os.path.join(p2lib.ROOT, "tests", "oracle"))
from cforacle import archmodel, isa  # noqa: E402

REC_OP, REC_POKE, REC_OBS, REC_PMP, REC_BUSFAULT, REC_CASE, REC_NOTE, REC_SFENCE, REC_SYNC = range(1, 10)
K_SCALAR, K_VEC, K_CP, K_WB = range(4)
LMUL_NAME = {0: "m1", 1: "m2", 2: "m4", 3: "m8", 5: "mf8", 6: "mf4", 7: "mf2"}
SENTINEL = 0x5A5AC0DEC0DE5A5A
CAUSE_ILLEGAL = 2
MSTATUS_SYNC_MASK = (3 << 9) | (1 << 18) | (1 << 19)   # VS, SUM, MXR
NOTE_DRAM_WATCH = 0x2101                                # tests/cf_bridge.c CF_NOTE_DRAM_WATCH (pa, reads, writes)
NOTE_O09 = 0x0109                                       # tests/cf_bridge.c O-09 round (cp, loads, cp + loads cycles)
DRAM_WATCH_RE = re.compile(r"\[p2\] dram_watch line=0x([0-9a-f]+) reads=(\d+) writes=(\d+)")
DRAM_JITTER_RE = re.compile(r"\[p2\] dram_jitter seed=0x([0-9a-f]+) permille=(\d+) stalls ar=(\d+) aw=(\d+) "
                            r"w=(\d+) r=(\d+) b=(\d+)")


def perms(mask):
    return "".join(c for b, c in ((1, "r"), (2, "w"), (4, "x")) if mask & b)


class Replay(object):
    def __init__(self, vlen):
        self.m = archmodel.ArchModel(vlen=vlen)
        self.m.set_vs(3)              # crt.S: mstatus.VS = Dirty
        self.vlenb = vlen // 8
        self.case = "(prologue)"
        self.cases = {}
        self.ops = 0
        self.illegal_tval_zero = 0
        self.last_checks = None
        self.busfaults = []
        self.dram_watch = []          # (case, line, reads, writes) the image expects from the harness DRAM watch
        self.o09_timing = None        # O-09 progress measurement of cf_bridge (the image checks the overlap itself)

    def _case(self):
        return self.cases.setdefault(self.case, dict(ops=0, compared=0, mismatches=[], traps=0))

    def bad(self, msg):
        c = self._case()
        if len(c["mismatches"]) < 40:
            c["mismatches"].append(msg)

    def cmp(self, what, got, want):
        self._case()["compared"] += 1
        if got != want:
            self.bad("%s: rtl %s model %s" % (what, fmt(got), fmt(want)))

    def record(self, rid, meta, data):
        m = self.m
        if rid == REC_CASE:
            prev = self._case()
            chk, fails = meta[1], meta[2]
            if self.last_checks is not None:     # image self-checks (P1_CHECK) since the previous boundary
                prev["self_checks"] = prev.get("self_checks", 0) + chk - self.last_checks[0]
                prev["compared"] += chk - self.last_checks[0]
                if fails != self.last_checks[1]:
                    self.bad("%d image self-check failure(s)" % (fails - self.last_checks[1]))
            self.last_checks = (chk, fails)
            self.case = data.split(b"\0")[0].decode()
            if self.case != "(end)":
                self._case()
        elif rid == REC_PMP:
            n = meta[0]
            ents = []
            for i in range(n):
                b, ln, p = struct.unpack_from("<3Q", data, 24 * i)
                ents.append((b, ln if ln else 1 << 64, perms(p)))
            m.set_pmp(ents)
        elif rid == REC_POKE:
            m.phys_store(meta[0], bytes(data))
        elif rid == REC_BUSFAULT:
            self.busfaults.append((meta[0], meta[1], meta[2], meta[3]))
            ops = tuple(o for b, o in ((1, "get"), (2, "put"), (4, "probe")) if meta[2] & b)
            cnt = None if meta[3] == (1 << 64) - 1 else meta[3]
            m.inject_bus_fault(meta[0], "corrupt" if meta[1] else "denied", ops, cnt)
        elif rid == REC_SYNC:
            if m.satp != meta[1]:
                m.satp = meta[1]
                m.tlb.clear()
            m.medeleg = meta[2]
            m.mstatus = (m.mstatus & ~MSTATUS_SYNC_MASK) | (meta[3] & MSTATUS_SYNC_MASK)
        elif rid == REC_SFENCE:
            m.sfence(None, None)
        elif rid == REC_OBS:
            pa = meta[0]
            self.cmp("observed memory @%x" % pa, bytes(data), m.coherent_read(pa, len(data)))
        elif rid == REC_NOTE:
            if meta[0] == NOTE_DRAM_WATCH:
                self.dram_watch.append((self.case, meta[1] & ~63, meta[2], meta[3]))
            elif meta[0] == NOTE_O09:  # one note per measured round; the *_cycles are totals over the rounds
                t = self.o09_timing = self.o09_timing or dict(case=self.case, rounds=[])
                t["rounds"].append(dict(bridge=meta[1], loads=meta[2], bridge_then_loads=meta[3]))
                tb, tl, tbl = (sum(r[k] for r in t["rounds"]) for k in ("bridge", "loads", "bridge_then_loads"))
                t.update(bridge_cycles=tb, loads_cycles=tl, bridge_then_loads_cycles=tbl, hidden_cycles=tb + tl - tbl)
        elif rid == REC_OP:
            self.op(meta, data)
        else:
            self.bad("unknown record id %d" % rid)

    def op(self, meta, data):
        m, c = self.m, self._case()
        word = meta[0] & 0xFFFFFFFF
        priv = (meta[0] >> 32) & 3
        kind = (meta[0] >> 40) & 0xFF
        vreg = (meta[0] >> 48) & 0xFF
        line_valid = (meta[0] >> 56) & 1
        trapped = (meta[0] >> 57) & 1
        a0, a1, rd_before, rd_after, vtype, vlw = meta[1:7]
        vl, vs_before, vs_after = vlw & 0xFFFFF, (vlw >> 20) & 0xFFFFF, (vlw >> 40) & 0xFFFFF
        t_cause, t_tval, t_epc, t_vstart, t_to, t_count, t_insn = struct.unpack_from("<7Q", data, 0)
        c["ops"] += 1
        self.ops += 1
        d = isa.decode(word, m.c)
        name = d.op
        m.priv = priv
        m.x[10], m.x[11], m.x[12] = a0, a1, rd_before
        line = bytes(data[64:128]) if kind in (K_CP, K_WB) else None
        if kind == K_VEC:
            vb = self.vlenb
            v0, vbef, vaft = (bytes(data[64 + i * vb:64 + (i + 1) * vb]) for i in range(3))
            m.vill = (vtype >> 63) & 1
            if not m.vill:
                m.sew = 8 << ((vtype >> 3) & 7)
                m.lmul = LMUL_NAME[vtype & 7]
                m.vta, m.vma = (vtype >> 6) & 1, (vtype >> 7) & 1
            m.vl = vl
            m.vstart = vs_before
            m.v[0][:] = v0
            m.v[vreg][:] = vbef
        if kind == K_CP and line_valid:
            pa = m.translate(a0, "r", fill=False)
            if pa is not None and m.pma_ok(pa, 64):
                m.phys_store(pa, line)
        res = m.step(word)
        tr = res.trap
        self.cmp("%s trapped" % name, bool(trapped), tr is not None)
        if t_count > 1:
            self.bad("%s took %d traps" % (name, t_count))
        if trapped and tr is not None:
            c["traps"] += 1
            self.cmp("%s cause" % name, t_cause, tr.cause)
            if tr.cause == CAUSE_ILLEGAL and t_tval == 0 and tr.tval == word:
                # BOOM reports mtval = 0 for illegal instructions (permitted by the privileged spec, which
                # allows xtval = 0 or the faulting instruction bits); counted, not a mismatch.
                self.illegal_tval_zero += 1
                c["compared"] += 1
            else:
                self.cmp("%s tval" % name, t_tval, tr.tval)
            self.cmp("%s trap target priv" % name, t_to, tr.to_priv)
            self.cmp("%s insn at epc" % name, t_insn & 0xFFFFFFFF, word)
            if kind == K_VEC:
                self.cmp("%s vstart at trap" % name, t_vstart, m.vstart)
            self.cmp("%s rd unchanged on trap" % name, rd_after, rd_before)
            m.vstart = 0      # the test handler clears vstart before resuming
        elif not trapped and tr is None:
            self.cmp("%s rd" % name, rd_after, m.x[12])
            if kind == K_VEC:
                self.cmp("%s vstart after" % name, vs_after, m.vstart)
        if kind == K_VEC:
            self.cmp("%s v%d after" % (name, vreg), vaft, bytes(m.v[vreg]))
            if trapped:
                self.cmp("%s v%d zero effect" % (name, vreg), vaft, vbef)
        if kind == K_WB and line_valid and tr is None:
            pa = m.translate(a1, "w", fill=False)
            if pa is None:
                self.bad("spm_wb destination %x does not translate in the model" % a1)
            else:
                self.cmp("spm_wb destination line @%x" % pa, line, m.coherent_read(pa, 64))


def fmt(v):
    if isinstance(v, int):
        return "0x%x" % v
    if isinstance(v, (bytes, bytearray)):
        return v.hex()[:64] + ("..." if len(v) > 32 else "")
    return repr(v)


def check_isa(run, vlen, test=None):
    out = dict(kind="archmodel_replay", oracle="tests/oracle/cforacle/archmodel.py (sequential ISA model)")
    if not run.get("dump"):
        out.update(verdict="FAIL", failures=["no result buffer dumped (sim verdict %s)" % run["verdict"]], cases={})
        return out
    hdr, recs = p2lib.parse_outbuf(run["dump"])
    rp = Replay(vlen)
    for rid, meta, data in recs:
        rp.record(rid, meta, data)
    failures = []
    # the faults the image declared to the oracle must be exactly the ones the harness injected
    inj = set()
    for a in run.get("argv", []):
        if a.startswith("+cf_bus_fault="):
            f = a.split("=", 1)[1].split(":")
            ops = f[2] if len(f) > 2 and f[2] else "get+put+probe"
            inj.add((int(f[0], 16), int(f[1] == "corrupt") if len(f) > 1 else 0,
                     sum(b for b, o in ((1, "get"), (2, "put"), (4, "probe")) if o in ops),
                     int(f[3], 0) if len(f) > 3 and f[3] else (1 << 64) - 1))
    if inj != set(rp.busfaults):
        failures.append("bus faults declared %s != injected %s" % (sorted(rp.busfaults), sorted(inj)))
    # outer-memory (AXI) transaction counts of the watched DRAM lines: final logged totals vs the image's expectation
    watched = {int(a.split("=", 1)[1], 16) & ~63 for a in run.get("argv", []) if a.startswith("+cf_dram_watch=")}
    if watched != {w[1] for w in rp.dram_watch}:
        failures.append("DRAM watch lines declared %s != armed %s" % (sorted(hex(w[1]) for w in rp.dram_watch),
                                                                     sorted(hex(w) for w in watched)))
    if rp.dram_watch:
        final = {}
        for m in DRAM_WATCH_RE.finditer(open(run["log"], errors="replace").read()):
            final[int(m.group(1), 16)] = (int(m.group(2)), int(m.group(3)))
        for case, line, reads, writes in rp.dram_watch:
            c = rp.cases.setdefault(case, dict(ops=0, compared=0, mismatches=[], traps=0))
            c["compared"] += 1
            got = final.get(line, (0, 0))
            c.setdefault("dram_watch", []).append(dict(line=hex(line), reads=got[0], writes=got[1],
                                                       expect_reads=reads, expect_writes=writes))
            if got != (reads, writes):
                c["mismatches"].append("DRAM line %x: reads/writes %d/%d, expected %d/%d" %
                                       (line, got[0], got[1], reads, writes))
    if hdr["vlenb"] != vlen // 8:
        failures.append("vlenb %d != VLEN/8" % hdr["vlenb"])
    # randomized AXI backpressure (+cf_dram_jitter): the harness must report that it actually stalled the bus
    if any(a.startswith("+cf_dram_jitter=") for a in run.get("argv", [])):
        m = DRAM_JITTER_RE.search(open(run["log"], errors="replace").read())
        stalls = [int(x) for x in m.groups()[2:]] if m else []
        out["dram_jitter"] = dict(zip(("ar", "aw", "w", "r", "b"), stalls)) if m else None
        if not m or not all(stalls):
            failures.append("+cf_dram_jitter armed but the harness reports %s backpressure stalls" % (
                out["dram_jitter"] or "no"))
    # counter expectations of the catalog (e.g. V-015: the SPM port lost BankedStore arbitration cycles)
    for name, rule in sorted(((test or {}).get("expect_counters") or {}).items()):
        tot = sum(v for k, v in (run.get("counters") or {}).items() if k.endswith("." + name))
        out.setdefault("counter_expectations", {})[name] = dict(rule=rule, value=tot)
        if rule == "nonzero" and not tot:
            failures.append("counter %s = 0: expected nonzero" % name)
        elif rule == "zero" and tot:
            failures.append("counter %s = %d: expected zero" % (name, tot))
    for name, c in rp.cases.items():
        if name in ("(prologue)", "(end)") and not c["ops"] and not c["mismatches"]:
            continue
        c["verdict"] = "PASS" if c["compared"] and not c["mismatches"] else "FAIL"
        if c["verdict"] != "PASS":
            failures.append("%s: %s" % (name, (c["mismatches"] or ["nothing compared"])[0]))
    out.update(records=len(recs), ops=rp.ops, cases=rp.cases, header=hdr, model_counters=dict(rp.m.counters),
               illegal_tval_zero=rp.illegal_tval_zero)
    if rp.o09_timing:
        out["o09_timing"] = rp.o09_timing
    return finish(out, run, failures)


def finish(out, run, failures):
    if run["verdict"] != "PASS":
        failures.insert(0, "simulator verdict %s (exit %s, rtl_errors %s)" % (run["verdict"], run["exit_code"],
                                                                             run["rtl_errors"]))
    if run.get("self_failures"):
        failures.append("image self-checks: %d failures (%s)" % (run["self_failures"],
                                                                 "; ".join(run["check_fail_lines"][:3])))
    out["failures"] = failures
    out["verdict"] = "PASS" if not failures else "FAIL"
    return out


def check(run, test, vlen, variant):
    if test.get("kind") in ("gemm", "attention"):
        import p2numeric
        return p2numeric.check(run, test, vlen, variant)
    return check_isa(run, vlen, test)
