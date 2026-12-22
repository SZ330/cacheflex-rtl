"""Directed V-001..V-025 suite (VERIFICATION_SPEC.md section 2) against the SIM-003 oracle.

Every check builds explicit stimulus and compares the oracle against hand-derived expectations (byte
patterns, slot positions, compacted backing addresses, 64-bit tval words written out from the frozen
layout (SUBCODE << 56) | (OP_ID << 52) | operand[47:0], counter deltas).  Microarchitectural items are
covered where an architectural model can observe them: V-012 / V-014 / V-016 / V-024 also run the
out-of-order dual-LSQ TLM under the SIM-006 scoreboard, and V-015 checks observable data integrity under
interleaved normal-cache and SPM traffic on the same L2 sets (sequential oracle).  V-025 runs the
cf_fuzz differential campaign against the flat second model.

run(vid, vlen) -> {"id", "vlen", "passed", "checks", "failures", "counters"}; the pytest suite and the
receipt runner call the same functions in ascending VLEN order.
"""

import collections
import random
from typing import Any, Callable, Dict, List, Optional, Tuple

from . import fuzz, isa, lsqtlm, ordering
from .archmodel import M, S, U, ArchModel
from .flatmodel import FlatModel
from .registry import constants
from .scoreboard import Scoreboard

C = constants()
WAY = C.way_bytes
DRAM = 0x8000_0000
CAUSE_SPM = C.spm_fault_cause
SUB = C.fault_codes
OPID = C.op_ids
CTL_FAULTS_SHIFT = C.field("spm_ctl", "FAULTS")[1]


def tval(sub: str, op: str, operand: int) -> int:
    """Frozen 64-bit tval layout written out independently of the model."""
    return (SUB[sub] << 56) | (OPID[op] << 52) | (operand & 0xFFFF_FFFF_FFFF)


class Checker(object):
    def __init__(self, vid: str, vlen: int):
        self.vid, self.vlen = vid, vlen
        self.n = 0
        self.failures: List[str] = []
        self.log: List[str] = []           # one line per check, in order (receipt assertion_log)
        self.counters = collections.Counter()

    def eq(self, got: Any, exp: Any, what: str) -> bool:
        self.n += 1
        if got != exp:
            g, e = repr(got), repr(exp)
            self.failures.append("%s: got %s expected %s" % (what, g[:160], e[:160]))
            self.log.append("FAIL %s" % self.failures[-1])
            return False
        self.log.append("PASS %s" % what)
        return True

    def true(self, cond: bool, what: str) -> bool:
        return self.eq(bool(cond), True, what)

    def atomic(self, m: Any, snap: List[Any], what: str, micro: bool = True) -> bool:
        """State captured immediately before the faulting step equals the state after it."""
        got = (m.arch_snapshot(), m.micro_snapshot() if micro else None)
        return self.eq(got, (snap[0], snap[1] if micro else None), what)

    def ok(self, res, what: str) -> bool:
        return self.eq((res.retired, res.trap), (True, None), what + " retires")

    def spm_trap(self, res, sub: str, op: str, operand: int, what: str) -> bool:
        exp = (False, CAUSE_SPM, sub, tval(sub, op, operand))
        got = (res.retired, res.trap and res.trap.cause, res.trap and res.trap.subcode, res.trap and res.trap.tval)
        return self.eq(got, exp, what)

    def illegal(self, res, word: int, what: str) -> bool:
        got = (res.retired, res.trap and res.trap.cause, res.trap and res.trap.tval)
        return self.eq(got, (False, 2, word & 0xFFFFFFFF), what)

    def absorb(self, m: Any) -> None:
        if hasattr(m, "counters"):
            self.counters.update(m.counters)
        note_ways(m)

    def result(self, extra: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        r = {"id": self.vid, "vlen": self.vlen, "passed": not self.failures and self.n > 0, "checks": self.n,
             "failed": len(self.failures), "failures": self.failures[:30], "counters": dict(self.counters),
             "log": self.log}
        if extra:
            r.update(extra)
        return r


_WAYS_SEEN = [0]   # most SPM ways simultaneously active in the current check (receipt config.spm_ways)


def note_ways(m: Any) -> None:
    if isinstance(m, Scoreboard):      # TLM runs: ways its SIM-003 reference allocates
        _WAYS_SEEN[0] = max(_WAYS_SEEN[0], m.spm_ways)
        return
    active = getattr(m, "active_ways", getattr(m, "ways", 0))
    _WAYS_SEEN[0] = max(_WAYS_SEEN[0], bin(active).count("1"))


def fresh(vlen: int, ways: int = 0b0110, owner: int = 0x1234, window: Optional[Tuple[int, int]] = None,
          deleg: bool = True, l1_lines: int = 512, dram: Optional[Tuple[int, int]] = None) -> ArchModel:
    if dram is None:
        m = ArchModel(vlen, l1_lines=l1_lines)
    else:                                            # relocated DRAM PMA window (base, size)
        m = ArchModel(vlen, dram_base=dram[0], dram_size=dram[1], l1_lines=l1_lines)
    if deleg:
        m.csr_set("medeleg", (1 << CAUSE_SPM) | (1 << 2))
    m.priv = S
    if ways:
        m.x[5] = ways
        r = m.step(isa.spm_allocate(6, 5))
        assert r.retired, r
        note_ways(m)
    if window is None and ways:
        lo = min(w for w in range(8) if ways >> w & 1)
        hi = max(w for w in range(8) if ways >> w & 1)
        window = (lo * WAY, (hi + 1) * WAY)
    if window:
        m.csr_set("spm_base", window[0])
        m.csr_set("spm_bound", window[1])
    m.csr_set("spm_ctl", 1 | (owner << 16))
    m.set_vtype(8, "m1")
    return m


def _go(m: ArchModel, word: int, snap: Optional[List[Any]]):
    """Step one instruction; snap (if given) receives the arch + micro state right before the step."""
    if snap is not None:
        snap[:] = [m.arch_snapshot(), m.micro_snapshot()]
    return m.step(word)


def st(m: ArchModel, off: int, data: bytes, vm: int = 1, reg: int = 1, snap: Optional[List[Any]] = None):
    m.v[reg][:] = data
    m.x[10] = off
    return _go(m, isa.spm_st(reg, 10, vm), snap)


def ld(m: ArchModel, off: int, reg: int = 2, vm: int = 1, clear: bool = True, snap: Optional[List[Any]] = None):
    if clear:
        m.v[reg][:] = bytes(len(m.v[reg]))
    m.x[10] = off
    return _go(m, isa.spm_ld(reg, 10, vm), snap)


def cp(m: ArchModel, va: int, off: int, snap: Optional[List[Any]] = None):
    m.x[11], m.x[10] = va, off
    return _go(m, isa.spm_cp(11, 10), snap)


def wb(m: ArchModel, off: int, va: int, snap: Optional[List[Any]] = None):
    m.x[10], m.x[11] = off, va
    return _go(m, isa.spm_wb(10, 11), snap)


def mgmt(m: ArchModel, op: str, val: int, rd: int = 6, snap: Optional[List[Any]] = None):
    m.x[5] = val
    r = _go(m, isa.encode(op, rd=rd, rs1=5), snap)
    note_ways(m)
    return r


def put64(m: ArchModel, off: int, data64: bytes) -> None:
    """Fill the 64 B slot at off (256-aligned so every width can address it) with data64 via spm_st."""
    vb = m.vlenb
    if vb <= 64:
        for sub in range(0, 64, vb):
            r = st(m, off + sub, data64[sub:sub + vb])
            assert r.retired, r
    else:
        r = st(m, off, data64 + bytes(vb - 64))
        assert r.retired, r


def pat(n: int, seed: int) -> bytes:
    return bytes(((seed * 41 + i * 13 + (i >> 3)) & 0xFF) for i in range(n))


def same_set_lines(set_idx: int, n: int, base: int = DRAM + 0x0100_0000) -> List[int]:
    """n distinct physical lines that index L2 set set_idx (set = (PA / 64) % 1024)."""
    return [base + j * WAY + set_idx * 64 for j in range(n)]


def sv39_map(m: ArchModel, pt_base: int, pages: List[Tuple[int, int, int]], asid: int = 1, write_satp: bool = True):
    """Build a Sv39 table (root, one level-1, level-0 tables as needed) with 4 KiB leaves (va, pa, flags)."""
    nxt = [pt_base + 4096]
    tables = {}

    def table(key):
        if key not in tables:
            tables[key] = nxt[0]
            nxt[0] += 4096
        return tables[key]

    def wr(pa, val):
        m.phys_store(pa, val.to_bytes(8, "little"))

    for va, pa, flags in pages:
        v2, v1, v0 = (va >> 30) & 511, (va >> 21) & 511, (va >> 12) & 511
        l1 = table(("l1", v2))
        l0 = table(("l0", v2, v1))
        wr(pt_base + v2 * 8, ((l1 >> 12) << 10) | 1)
        wr(l1 + v1 * 8, ((l0 >> 12) << 10) | 1)
        wr(l0 + v0 * 8, ((pa >> 12) << 10) | flags)
    if write_satp:
        m.csr_set("satp", (8 << 60) | (asid << 44) | (pt_base >> 12))
    return tables


URWX = 0x1 | 0x2 | 0x4 | 0x10 | 0x40 | 0x80     # V R W U A D
SRW = 0x1 | 0x2 | 0x4 | 0x40 | 0x80             # V R W A D (S-only)


# ---------------------------------------------------------------------------------------------- V-001
def v001(vlen: int) -> Dict[str, Any]:
    k = Checker("V-001", vlen)
    m = fresh(vlen, ways=0)
    r = mgmt(m, "spm_allocate", 0b0000_0110)
    k.ok(r, "allocate 0x06")
    k.eq(m.x[6], 0x06, "rd = active bitmap")
    k.eq((m.spm_ctl_value() >> 1) & 0xFF, 0x06, "spm_ctl.ACTIVE_WAYS")
    k.eq((m.spm_status_value() >> 24) & 0xFF, 0x06, "spm_status.ACTIVE_WAYS")
    vb = vlen // 8                                   # the allocated ways are usable at once
    m.csr_set("spm_base", 1 * WAY)
    m.csr_set("spm_bound", 3 * WAY)
    for off in (1 * WAY, 3 * WAY - vb):
        k.ok(st(m, off, pat(vb, off >> 6)), "spm_st in allocated way at %#x" % off)
        k.ok(ld(m, off), "spm_ld in allocated way at %#x" % off)
        k.eq(bytes(m.v[2]), pat(vb, off >> 6), "allocated way round trip at %#x" % off)
    m.priv = S
    for val, sub, what in ((0x04, "CAPACITY_BUSY", "already active"), (0x00, "ILLEGAL_BITMAP_SELECTOR", "empty"),
                           (0x100, "ILLEGAL_BITMAP_SELECTOR", "rs1[8] reserved for allocate"),
                           (1 << 63, "ILLEGAL_BITMAP_SELECTOR", "rs1[63]"),
                           (0xF9, "CAPACITY_BUSY", "would leave zero normal ways")):
        m.x[6] = 0xDEAD
        snap: List[Any] = []
        k.spm_trap(mgmt(m, "spm_allocate", val, snap=snap), sub, "spm_allocate", val, "allocate %s" % what)
        k.atomic(m, snap, "allocate %s atomic (zero state / cache change, rd kept)" % what)
        k.eq(m.x[6], 0xDEAD, "allocate %s rd unwritten" % what)
        m.priv = S
    r = mgmt(m, "spm_allocate", 0xF8)
    k.ok(r, "allocate 0xF8 leaving way 0")
    k.eq(m.x[6], 0xFE, "rd after 0xF8")
    m.priv = S
    for val, what in ((0x01, "inactive way"), (0x200, "rs1[9] reserved"), (0x00, "empty"), (0x181, "inactive + preserve")):
        m.x[6] = 0xBEEF
        snap = []
        k.spm_trap(mgmt(m, "spm_deallocate", val, snap=snap), "ILLEGAL_BITMAP_SELECTOR", "spm_deallocate", val,
                   "deallocate %s" % what)
        k.atomic(m, snap, "deallocate %s atomic" % what)
        m.priv = S
    r = mgmt(m, "spm_deallocate", 0x80)
    k.ok(r, "deallocate way 7")
    k.eq(m.x[6], 0x7E, "only way 7 returned")
    k.eq(m.faults, (1 << (SUB["CAPACITY_BUSY"] - 1)) | (1 << (SUB["ILLEGAL_BITMAP_SELECTOR"] - 1)),
         "FAULTS latched exactly the raised subcodes")
    k.absorb(m)
    return k.result()


# ---------------------------------------------------------------------------------------------- V-002
def v002(vlen: int) -> Dict[str, Any]:
    k = Checker("V-002", vlen)
    vb = vlen // 8
    for masked in (False, True):
        m = fresh(vlen, ways=0b10)
        slot = 1 * WAY + 8 * 64                                # VLENB-aligned at every width
        m.dram_poke(DRAM + 0x20_0000, b"\xEE" * 64)
        k.ok(cp(m, DRAM + 0x20_0000, slot), "prefill slot with 0xEE")
        sub = (64 // vb - 1) if vb < 64 else 0                 # last sub-slot at 128/256
        off = slot + sub * vb
        data = pat(vb, 2)
        # regular translation is enabled with an empty page table: pure SPM ops must not use it
        m.csr_set("satp", (8 << 60) | (5 << 44) | ((DRAM + 0x30_0000) >> 12))
        normal = {kk: v for kk, v in m.micro_snapshot()["l2"].items() if v[0] != "X"}
        fills, ptw = m.counters["tlb_fills"], m.counters["ptw_reads"]
        if masked:
            m.v[0][:] = bytes([0x55] * vb)                     # even elements active (SEW = 8)
        k.ok(st(m, off, data, vm=0 if masked else 1), "spm_st %dB%s" % (vb, " masked" if masked else ""))
        expect = bytes(d if (not masked or i % 2 == 0) else (0xEE if vb < 64 or i < 64 else 0x00)
                       for i, d in enumerate(data))
        k.eq(m.spm_read(off, vb), expect, "exact bytes written")
        k.ok(ld(m, off, vm=1), "spm_ld back")
        k.eq(bytes(m.v[2]), expect, "spm_ld returns exact %d bytes" % vb)
        if vb < 64:
            whole = m.spm_read(slot, 64)
            k.eq(whole[:sub * vb] + whole[(sub + 1) * vb:], b"\xEE" * (64 - vb),
                 "unaffected sub-slot bytes preserved")
        k.eq((m.counters["tlb_fills"], m.counters["ptw_reads"]), (fills, ptw), "no TLB / PTW use")
        k.eq({kk: v for kk, v in m.micro_snapshot()["l2"].items() if v[0] != "X"}, normal,
             "no normal tag / line change")
        k.absorb(m)
    return k.result()


# ---------------------------------------------------------------------------------------------- V-003
def v003(vlen: int) -> Dict[str, Any]:
    k = Checker("V-003", vlen)
    vb = vlen // 8
    base = 1 * WAY
    bound = base + 4 * 64 if vb <= 64 else base + 2 * vb - 64
    m = fresh(vlen, ways=0b10, window=(base, bound))
    last = bound - vb if vb <= 64 else base
    k.ok(st(m, last, pat(vb, 3)), "last legal span [%#x, %#x)" % (last, last + vb))
    k.eq(m.spm_read(last, vb), pat(vb, 3), "last slot data")
    crossing = bound if vb <= 64 else base + vb                 # first aligned span past / across bound
    snap: List[Any] = []
    k.spm_trap(st(m, crossing, pat(vb, 4), snap=snap), "BOUNDS", "spm_st", crossing, "upper-bound crossing")
    m.priv = S
    k.atomic(m, snap, "crossing: zero partial write / zero conversion")
    if vb > 64:
        k.eq(m.spm_read(base + vb, bound - base - vb), bytes(bound - base - vb), "in-window part untouched")
    top = (1 << 64) - vb
    k.spm_trap(st(m, top, pat(vb, 5)), "BOUNDS", "spm_st", top, "64-bit overflow span")
    m.priv = S
    below = base - vb
    k.spm_trap(ld(m, below), "BOUNDS", "spm_ld", below, "below spm_base")
    m.priv = S
    # window that reaches into an unallocated way
    m.csr_set("spm_bound", 3 * WAY)
    k.spm_trap(st(m, 2 * WAY, pat(vb, 6)), "BOUNDS", "spm_st", 2 * WAY, "slot in unallocated way")
    m.priv = S
    k.ok(st(m, 2 * WAY - vb, pat(vb, 7)), "last slot of the allocated way")
    k.absorb(m)
    return k.result()


# ---------------------------------------------------------------------------------------------- V-004
def v004(vlen: int) -> Dict[str, Any]:
    k = Checker("V-004", vlen)
    vb = vlen // 8
    m = fresh(vlen, ways=0b0110)
    nslots = max(1, vb // 64)
    k.eq(nslots, {128: 1, 256: 1, 512: 1, 1024: 2, 2048: 4}[vlen], "slots per vector (sub-slot at 128/256)")
    for off in (2 * WAY - vb, 2 * WAY):                          # last span of way 1, first of way 2
        data = pat(vb, off >> 6)
        k.ok(st(m, off, data), "spm_st at %#x" % off)
        for j in range(nslots):
            w, s = m.slot_of(off + 64 * j)
            owner, sdata = m.spm_slots().get((w, s), (None, b""))
            lo = (off % 64) if vb < 64 else 0
            k.eq(sdata[lo:lo + min(64, vb)], data[64 * j:64 * j + min(64, vb)],
                 "slot (%d,%d) holds bytes [%d,%d)" % (w, s, 64 * j, 64 * j + min(64, vb)))
        k.ok(ld(m, off), "spm_ld at %#x" % off)
        k.eq(bytes(m.v[2]), data, "exact concatenation, no truncation")
    # element byte order: SEW=32 little-endian
    m.set_vtype(32, "m1")
    elems = [0x01020304 + 0x11111111 * i & 0xFFFFFFFF for i in range(vb // 4)]
    raw = b"".join(e.to_bytes(4, "little") for e in elems)
    k.ok(st(m, 1 * WAY, raw), "SEW=32 store")
    k.eq(m.spm_read(1 * WAY, 4), bytes([0x04, 0x03, 0x02, 0x01]), "element 0 little-endian in SPM")
    if vb < 64:   # all sub-slots of one slot written back-to-back concatenate in order
        m.set_vtype(8, "m1")
        for i in range(64 // vb):
            k.ok(st(m, 1 * WAY + 64 + i * vb, bytes([0x10 + i]) * vb), "sub-slot %d" % i)
        k.eq(m.spm_read(1 * WAY + 64, 64), b"".join(bytes([0x10 + i]) * vb for i in range(64 // vb)),
             "sub-slots concatenate in order")
    k.absorb(m)
    return k.result()


# ---------------------------------------------------------------------------------------------- V-005 / V-006
def _place(m: ArchModel, set_idx: int, way: int, dirty: Optional[bytes] = None) -> int:
    """Make a line resident in L2 (set_idx, way) by filling the lower normal ways first."""
    lines = same_set_lines(set_idx, way + 1)
    for j, la in enumerate(lines):
        m.dram_poke(la, bytes([0x5A ^ j]) * 64)
    for la in lines:
        m.phys_load(la, 8)
    target = lines[-1]
    if dirty is not None:
        m.phys_store(target, dirty)
    return target


def v005(vlen: int) -> Dict[str, Any]:
    k = Checker("V-005", vlen)
    vb = vlen // 8
    m = fresh(vlen, ways=0)
    s = 36                                                   # VLENB-aligned slot index at every width
    line = _place(m, s, 2)
    k.eq(m.l2.get((s, 2)).tag if m.l2.get((s, 2)) else None, line, "clean victim resident in way 2")
    k.ok(mgmt(m, "spm_allocate", 0b100), "allocate way 2 (lazy: no flush)")
    k.eq(m.l2[(s, 2)].state, "C", "victim still resident after allocate")
    m.csr_set("spm_base", 2 * WAY)
    m.csr_set("spm_bound", 3 * WAY)
    dw = m.counters["dram_writes"]
    off = 2 * WAY + s * 64
    k.ok(st(m, off, pat(vb, 9)), "first SPM touch")
    e = m.l2[(s, 2)]
    k.eq((e.state, e.owner), ("X", 0x1234), "slot acquires X state + owner")
    k.eq(m.counters["conversion_clean_invalidations"], 1, "clean victim invalidated")
    k.eq(m.counters["dram_writes"], dw, "clean victim not written back")
    k.eq(m._l2_find(line), None, "victim no longer cached")
    k.eq(m.coherent_line(line), bytes([0x5A ^ 2]) * 64, "victim value preserved in memory")
    k.eq(line in m.l1, False, "L1 copy back-invalidated")
    if vb < 64:
        k.eq(m.spm_read(off + vb, 64 - vb), bytes(64 - vb), "untouched bytes of the new slot zeroed")
    k.absorb(m)
    return k.result()


def v006(vlen: int) -> Dict[str, Any]:
    k = Checker("V-006", vlen)
    vb = vlen // 8
    for case in ("l1_dirty", "l2_dirty"):
        m = fresh(vlen, ways=0, l1_lines=512 if case == "l1_dirty" else 2)
        s = 40
        newest = pat(64, 6)
        line = _place(m, s, 3, dirty=newest)
        if case == "l2_dirty":
            for la in same_set_lines(s + 1, 3):
                m.phys_load(la, 8)                       # push the dirty L1 copy down into L2
            k.eq((line in m.l1, m.l2[(s, 3)].state), (False, "D"), "dirty only in L2")
        else:
            k.eq(m.l1[line][1], True, "dirty in L1")
        k.ok(mgmt(m, "spm_allocate", 0b1000), "allocate way 3")
        m.csr_set("spm_base", 3 * WAY)
        m.csr_set("spm_bound", 4 * WAY)
        dw = m.counters["dram_writes"]
        k.ok(st(m, 3 * WAY + s * 64, pat(vb, 10)), "first SPM touch (%s)" % case)
        k.eq(m.counters["conversion_writebacks"], 1, "dirty victim written back once (%s)" % case)
        k.eq(m.counters["dram_writes"] - dw, 1, "exactly one DRAM write (%s)" % case)
        k.eq(bytes(m.dram[line]), newest, "newest dirty data reached memory (%s)" % case)
        k.eq(m.l2[(s, 3)].state, "X", "slot in X state")
        k.ok(st(m, 3 * WAY + s * 64, pat(vb, 11)), "second touch")
        k.eq(m.counters["conversion_writebacks"], 1, "no second writeback")
        k.absorb(m)
    return k.result()


# ---------------------------------------------------------------------------------------------- V-007
def v007(vlen: int) -> Dict[str, Any]:
    k = Checker("V-007", vlen)
    vb = vlen // 8
    m = fresh(vlen, ways=0b0111_1110, window=(1 * WAY, 7 * WAY))
    s = 100
    for w in range(1, 7):
        k.ok(st(m, w * WAY + s * 64, bytes([w]) * vb), "X slot in way %d" % w)
    xs = {kk: v for kk, v in m.spm_slots().items()}
    l0, l1_, l2_, l3_ = same_set_lines(s, 4, base=DRAM + 0x0200_0000)
    m.dram_poke(l0, b"\x44" * 64)
    m.phys_load(l0, 8)
    m.phys_store(l1_, b"\x77" * 8)
    k.eq((m.l2[(s, 0)].tag, m.l2[(s, 7)].tag), (l0, l1_), "normal fills use only ways 0 and 7")
    wbk = m.counters["l2_writebacks"]
    m.phys_load(l2_, 8)                                  # l0 is the least-recently filled normal way
    k.eq((m.l2[(s, 0)].tag, m.l2[(s, 7)].tag), (l2_, l1_), "LRU normal way 0 replaced (clean)")
    k.eq(m.counters["l2_writebacks"] - wbk, 0, "clean LRU victim not written back")
    m.phys_load(l3_, 8)                                  # now l1_ (dirty) is LRU
    k.eq((m.l2[(s, 0)].tag, m.l2[(s, 7)].tag), (l2_, l3_), "LRU normal way 7 replaced (dirty)")
    k.eq(m.counters["l2_writebacks"] - wbk, 1, "dirty LRU victim written back once")
    k.eq((m.coherent_read(l0, 8), m.coherent_read(l1_, 8)), (b"\x44" * 8, b"\x77" * 8), "evicted data coherent")
    k.eq(m.spm_slots(), xs, "SPM slots untouched by normal replacement")
    for i in range(40):                                  # sustained traffic on the same set
        la = same_set_lines(s, 1, base=DRAM + 0x0300_0000 + i * 1024 * 64)[0]
        m.phys_store(la, bytes([i]) * 8)
    k.eq(m.spm_slots(), xs, "SPM slots untouched by sustained traffic")
    k.true(all(e.state != "X" for (ss, w), e in m.l2.items() if w in (0, 7)), "no X in normal ways")
    k.eq(m.coherent_read(DRAM + 0x0300_0000 + 5 * 1024 * 64 + s * 64, 8), bytes([5]) * 8, "normal data coherent")
    k.absorb(m)
    return k.result()


# ---------------------------------------------------------------------------------------------- V-008
def v008(vlen: int) -> Dict[str, Any]:
    k = Checker("V-008", vlen)
    m = fresh(vlen, ways=0b10, l1_lines=4)
    p_l1, p_l2, p_dram = DRAM + 0x40_0000, DRAM + 0x40_1000, DRAM + 0x40_2000
    for p in (p_l1, p_l2, p_dram):
        m.dram_poke(p, b"\x11" * 64)
    m.phys_store(p_l2, pat(64, 21))
    for j in range(4):
        m.phys_load(DRAM + 0x41_0000 + j * 4096, 8)      # evict p_l2 from L1 -> dirty in L2 only
    m.phys_store(p_l1, pat(64, 20))                      # newest only in L1 (L2 / DRAM stale)
    k.eq((p_l1 in m.l1, p_l2 in m.l1, m.l2[m._l2_find(p_l2)].state, m._l2_find(p_dram)),
         (True, False, "D", None), "L1 hit / L2 hit / DRAM miss setup")
    slots = [1 * WAY + i * 256 for i in range(3)]
    for off in slots:                                    # pre-convert destinations (no conversion victims)
        put64(m, off, bytes(64))
    micro = m.micro_snapshot()
    alloc, evict = m.counters["l2_allocations"], m.counters["l2_evictions"]
    for p, off, exp, what in ((p_l1, slots[0], pat(64, 20), "L1 hit"), (p_l2, slots[1], pat(64, 21), "L2 hit"),
                              (p_dram, slots[2], b"\x11" * 64, "DRAM miss")):
        k.ok(cp(m, p, off), "spm_cp from %s" % what)
        k.eq(m.spm_read(off, 64), exp, "newest coherent value copied (%s)" % what)
    after = m.micro_snapshot()
    k.eq({kk: v for kk, v in after["l2"].items() if v[0] != "X"},
         {kk: v for kk, v in micro["l2"].items() if v[0] != "X"}, "source non-allocating / non-destructive in L2")
    k.eq((after["l1"], after["dram"]), (micro["l1"], micro["dram"]), "L1 and DRAM untouched")
    k.eq((m.counters["l2_allocations"], m.counters["l2_evictions"]), (alloc, evict), "zero L2 allocations")
    k.absorb(m)
    return k.result()


# ---------------------------------------------------------------------------------------------- V-009
def v009(vlen: int) -> Dict[str, Any]:
    k = Checker("V-009", vlen)
    vb = vlen // 8
    m = fresh(vlen, ways=0b10, l1_lines=4)
    d_l1, d_l2, d_miss = DRAM + 0x50_0000, DRAM + 0x50_1000, DRAM + 0x50_2000
    m.phys_store(d_l2, b"\x22" * 64)
    for j in range(4):
        m.phys_load(DRAM + 0x51_0000 + j * 4096, 8)
    m.phys_store(d_l1, b"\x21" * 64)
    alloc = m.counters["l2_allocations"]
    for i, d in enumerate((d_l1, d_l2, d_miss)):
        off = 1 * WAY + i * 256
        data = pat(64, 30 + i)
        put64(m, off, data)
        k.ok(wb(m, off, d), "spm_wb %d" % i)
        k.eq(m.coherent_line(d), data, "coherent write visible (dest %d)" % i)
        k.eq(bytes(m.dram.get(d, b"")), data, "memory updated on ack (dest %d)" % i)
        k.eq((d in m.l1, m._l2_find(d)), (False, None), "cached copies invalidated (dest %d)" % i)
        k.eq(m.phys_load(d, 64), data, "later core load sees SPM source (dest %d)" % i)
    k.eq(m.counters["l2_allocations"] - alloc, 3, "only the three later core loads allocate")
    k.absorb(m)
    return k.result()


# ---------------------------------------------------------------------------------------------- V-010
def v010(vlen: int) -> Dict[str, Any]:
    k = Checker("V-010", vlen)
    for deleg in (True, False):
        m = fresh(vlen, ways=0b10, deleg=deleg)
        m.priv = U
        words = [isa.spm_config(5, 6), isa.spm_allocate(6, 5), isa.spm_deallocate(6, 5),
                 isa.csr_op("csrrw", 6, C.csr_addr["spm_ctl"], 5), isa.csr_op("csrrs", 6, C.csr_addr["spm_status"], 0)]
        for w in words:
            m.x[5], m.x[6] = 0b10, 0x77
            before = m.arch_snapshot()
            m.pc = 0x1000
            r = m.step(w)
            k.illegal(r, w, "U-mode %s" % isa.decode(w).op)
            k.eq(r.trap.to_priv if r.trap else None, S if deleg else M, "delegation of illegal_instruction")
            k.eq(r.trap.epc if r.trap else None, 0x1000, "precise epc")
            k.eq(m.arch_snapshot(), before, "zero management state change")
            m.priv = U
        k.eq(m.faults, 0, "illegal_instruction latches no SPM fault")
        vb = vlen // 8                                 # the four user ops stay legal in U-mode
        k.ok(st(m, 1 * WAY, pat(vb, 7)), "U-mode spm_st")
        k.ok(ld(m, 1 * WAY), "U-mode spm_ld")
        k.eq(bytes(m.v[2]), pat(vb, 7), "U-mode round trip")
        k.ok(wb(m, 1 * WAY, DRAM + 0x10_0000), "U-mode spm_wb")
        k.ok(cp(m, DRAM + 0x10_0000, 1 * WAY + 256), "U-mode spm_cp")
        k.eq(m.spm_read(1 * WAY + 256, min(vb, 64)), pat(vb, 7)[:min(vb, 64)], "U-mode bridge round trip")
        k.absorb(m)
    return k.result()


# ---------------------------------------------------------------------------------------------- V-011
def v011(vlen: int) -> Dict[str, Any]:
    k = Checker("V-011", vlen)
    m = fresh(vlen, ways=0b10)
    pt = DRAM + 0x80_0000
    va_rw, va_ro, va_s, va_mmio = 0x4000_0000, 0x4000_1000, 0x4000_2000, 0x4000_3000
    pa = DRAM + 0x90_0000
    sv39_map(m, pt, [(va_rw, pa, URWX), (va_ro, pa + 4096, URWX & ~0x4), (va_s, pa + 8192, SRW),
                     (va_mmio, 0x0200_0000, URWX)])
    m.dram_poke(pa, pat(64, 40))
    off = 1 * WAY + 256
    k.ok(st(m, off, bytes(vlen // 8)), "destination slot converted")
    m.priv = U
    neg = 0xFFFF_FFC0_0000_0000
    cases = [
        ("spm_cp", 0x4000_9000, "BRIDGE_XLATE", 0x4000_9000, "unmapped VA"),
        ("spm_cp", neg, "BRIDGE_XLATE", neg, "unmapped negative VA (bit 47 sign)"),
        ("spm_cp", 1 << 40, "BRIDGE_XLATE", 1 << 40, "non-canonical VA"),
        ("spm_cp", va_s, "BRIDGE_XLATE", va_s, "S-only page from U-mode"),
        ("spm_wb", va_ro, "BRIDGE_XLATE", va_ro, "read-only page"),
        ("spm_cp", va_rw + 8, "ALIGN", va_rw + 8, "misaligned VA"),
        ("spm_cp", va_mmio, "BACKING_PMP_WRAP", 0x0200_0000, "PMA (MMIO) target"),
    ]
    for op, va, sub, operand, what in cases:
        snap: List[Any] = []
        m.pc = 0x2000
        r = cp(m, va, off, snap=snap) if op == "spm_cp" else wb(m, off, va, snap=snap)
        k.spm_trap(r, sub, op, operand, what)
        k.eq(r.trap.epc if r.trap else None, 0x2000, "precise sepc (%s)" % what)
        k.atomic(m, snap, "zero destination / memory effect (%s)" % what, micro=False)
        k.true(m.faults >> (SUB[sub] - 1) & 1, "FAULTS bit latched (%s)" % what)
        m.priv = U
    k.eq(m.stval >> 47 & 1, 0, "stval of last fault is the PA operand")
    m.set_pmp([(DRAM, 0x90_0000, "rw"), (pa, 4096, "r")])         # PMP denies writes to the page
    k.spm_trap(wb(m, off, va_rw, snap=snap), "BACKING_PMP_WRAP", "spm_wb", pa, "PMP write deny")
    k.atomic(m, snap, "zero memory effect (PMP)", micro=False)
    m.priv = U
    k.ok(cp(m, va_rw, off), "PMP read allowed")
    k.eq(m.spm_read(off, 64), pat(64, 40), "translated copy")
    k.absorb(m)
    return k.result()


# ---------------------------------------------------------------------------------------------- V-012
def v012(vlen: int) -> Dict[str, Any]:
    k = Checker("V-012", vlen)
    vb = vlen // 8
    A, B = 0x8010_0000, 0x8010_0040
    prog = [{"uid": 0, "kind": "st", "A": A, "data": pat(64, 50).hex()},
            {"uid": 1, "kind": "sst", "a": 0, "data": pat(vb, 51).hex()},
            {"uid": 2, "kind": "br", "mispredict": True},
            {"uid": 3, "kind": "cp", "A": A, "a": 0, "wrong_path": True},
            {"uid": 4, "kind": "wb", "a": 0, "A": B, "wrong_path": True},
            {"uid": 5, "kind": "cp", "A": A, "a": 128 * 2, "fault": True, "fault_beat": 3},
            {"uid": 6, "kind": "sst", "a": 128 * 2, "data": pat(vb, 52).hex(), "wrong_path": True},
            {"uid": 7, "kind": "sld", "a": 0}, {"uid": 8, "kind": "ld", "A": B}]
    sb = Scoreboard(prog, vlen)
    note_ways(sb)
    for seed in range(8):
        res = lsqtlm.TLM(prog, vlenb=vb, seed=seed, beat_bytes=8).run()
        k.counters.update(lsqtlm.committed_counters(prog, res))
        k.eq([str(x) for x in sb.check(res)], [], "squashed / faulting bridges leave no effect (seed %d)" % seed)
        k.eq(res["mem"].get(B, bytes(64)), bytes(64), "wrong-path wb destination unchanged (seed %d)" % seed)
    res = lsqtlm.TLM(prog, vlenb=vb, seed=1, bugs=("o11_squash_leak",)).run()
    k.true(any(v.rule == "O-11" for v in sb.check(res)), "leaking squash detected")
    # exception case in the sequential oracle: TileLink denied mid-transfer -> zero effect
    m = fresh(vlen, ways=0b10)
    off = 1 * WAY
    k.ok(st(m, off, pat(vb, 53)), "slot data")
    m.inject_bus_fault(DRAM + 0x60_0000, "corrupt", ("get",), count=1)
    snap: List[Any] = []
    k.spm_trap(cp(m, DRAM + 0x60_0000, off, snap=snap), "BUS_DENIED_CORRUPT", "spm_cp", DRAM + 0x60_0000,
               "corrupt beat")
    k.atomic(m, snap, "faulting bridge zero destination effect", micro=False)
    k.absorb(m)
    return k.result()


# ---------------------------------------------------------------------------------------------- V-013
def v013(vlen: int) -> Dict[str, Any]:
    k = Checker("V-013", vlen)
    vb = vlen // 8
    m = fresh(vlen, ways=0)
    s = 12
    for gen in range(4):
        owner = 0x100 + gen
        k.ok(mgmt(m, "spm_allocate", 0b1000), "gen %d allocate way 3" % gen)
        m.csr_set("spm_base", 3 * WAY)
        m.csr_set("spm_bound", 4 * WAY)
        m.csr_set("spm_ctl", 1 | (owner << 16))
        k.ok(ld(m, 3 * WAY + s * 64), "gen %d first load" % gen)
        k.eq(bytes(m.v[2]), bytes(vb), "gen %d reads zeros (no stale owner data)" % gen)
        k.ok(st(m, 3 * WAY + s * 64, bytes([0xA0 + gen]) * vb), "gen %d write" % gen)
        k.ok(mgmt(m, "spm_deallocate", 0b1000), "gen %d discard" % gen)
        k.eq([kk for kk, e in m.l2.items() if kk[1] == 3 and e.state == "X"], [], "no residual X after dealloc")
        for j, la in enumerate(same_set_lines(s, 9, base=DRAM + 0x0400_0000 + gen * 0x40_0000)):
            m.dram_poke(la, bytes([0xC0 | j]) * 64)       # way 3 is a normal cache way again and now
            m.phys_load(la, 8)                            # holds non-zero data the next owner must not see
        k.true(m.l2.get((s, 3)) is not None and m.l2[(s, 3)].state in ("C", "D"), "way 3 caches normal lines")
    k.absorb(m)
    return k.result()


# ---------------------------------------------------------------------------------------------- V-014
def v014(vlen: int) -> Dict[str, Any]:
    k = Checker("V-014", vlen)
    vb = vlen // 8
    for seed in range(10):
        prog = lsqtlm.random_program(1000 + seed, n=48, vlenb=vb)
        sb = Scoreboard(prog, vlen)
        note_ways(sb)
        for beat in (8, 32):
            res = lsqtlm.TLM(prog, vlenb=vb, seed=seed, beat_bytes=beat, rob=24).run()
            k.counters.update(lsqtlm.committed_counters(prog, res))
            k.eq(res["deadlock"], False, "no deadlock (seed %d beat %d)" % (seed, beat))
            k.eq([str(v) for v in sb.check(res)], [], "no drop / duplication / premature ack (seed %d)" % seed)
    return k.result()


# ---------------------------------------------------------------------------------------------- V-015
def v015(vlen: int) -> Dict[str, Any]:
    k = Checker("V-015", vlen)
    vb = vlen // 8
    m = fresh(vlen, ways=0b1110, window=(1 * WAY, 4 * WAY))
    sets = (4, 8, 516)                                       # VLENB-aligned slot indices
    expect_spm, expect_mem = {}, {}
    for it in range(6):
        for s in sets:
            for w in (1, 2, 3):
                off = w * WAY + s * 64
                data = bytes([(it * 16 + w + s) & 0xFF]) * vb
                k.ok(st(m, off, data), "spm_st it%d (%d,%d)" % (it, w, s))
                expect_spm[off] = data
            for j in range(6):                           # normal traffic hammering the same sets
                la = same_set_lines(s, 6, base=DRAM + 0x0500_0000)[j]
                m.phys_store(la, bytes([it, j, s & 0xFF]) * 2 + b"\x00\x00")
                expect_mem[la] = bytes([it, j, s & 0xFF]) * 2 + b"\x00\x00"
            for w in (1, 2, 3):
                off = w * WAY + s * 64
                k.ok(ld(m, off), "spm_ld it%d (%d,%d)" % (it, w, s))
                k.eq(bytes(m.v[2]), expect_spm[off], "SPM read data integrity")
            for la, d in expect_mem.items():
                k.eq(m.phys_load(la, 8), d, "normal read data integrity")
    k.true(all(e.state != "X" for (s, w), e in m.l2.items() if w not in (1, 2, 3)), "normal ways never X")
    k.absorb(m)
    return k.result()


# ---------------------------------------------------------------------------------------------- V-016
def v016(vlen: int) -> Dict[str, Any]:
    k = Checker("V-016", vlen)
    vb = vlen // 8
    A = 0x8010_0000
    prog = [{"uid": 0, "kind": "st", "A": A, "data": pat(64, 60).hex()},
            {"uid": 1, "kind": "cp", "A": A, "a": 0},
            {"uid": 2, "kind": "wb", "a": 0, "A": A + 64}]
    # unrelated loads delay the preemption request until a bridge install is in flight
    prog += [{"uid": 3 + i, "kind": "ld", "A": A + 128 + 64 * i} for i in range(10)]
    prog += [{"uid": 13, "kind": "ctxsw"},
             {"uid": 14, "kind": "sst", "a": 0, "data": pat(vb, 61).hex()},
             {"uid": 15, "kind": "ld", "A": A + 64}]
    for mode in ordering.COMPLETIONS:                        # retained records / visible by ROB retirement
        sb = Scoreboard(prog, vlen, completion=mode)
        note_ways(sb)
        overlapped = 0
        for seed in range(8):
            res = lsqtlm.TLM(prog, vlenb=vb, seed=seed, completion=mode).run()
            k.counters.update(lsqtlm.committed_counters(prog, res))
            k.eq([str(v) for v in sb.check(res)], [], "context switch drains older bridges (%s, seed %d)" % (mode, seed))
            overlapped += sb.stats["preempt_overlap"]
        k.true(overlapped > 0, "preemption requests overlapped an in-flight bridge install (%s)" % mode)
    sb = Scoreboard(prog, vlen)
    undrained = [lsqtlm.TLM(prog, vlenb=vb, seed=seed, bugs=("o10_fence_no_drain",)).run() for seed in range(8)]
    k.true(any(v.rule == "O-10" for res in undrained for v in sb.check(res)), "undrained context switch detected")
    # OSK-012 in the sequential oracle: owner A spilled, owner B runs, A restored and refilled
    m = fresh(vlen, ways=0b0110, owner=0xA, window=(1 * WAY, 1 * WAY + 512))
    for off in range(1 * WAY, 1 * WAY + 512, vb if vb >= 64 else 64):
        k.ok(st(m, off, pat(vb, off >> 6)), "A data")
    saved = m.spm_read(1 * WAY, 512)
    m.csr_set("spm_backing_ptr", DRAM + 0x70_0000)
    for i in range(8):                                       # zero-fill in-window backing lines
        m.phys_store(DRAM + 0x70_0000 + i * 64, bytes(64))
    k.ok(mgmt(m, "spm_deallocate", 0b0010 | 0x100), "spill A")
    m.csr_set("spm_base", 2 * WAY)
    m.csr_set("spm_bound", 2 * WAY + 512)
    m.csr_set("spm_ctl", 1 | (0xB << 16))
    k.ok(st(m, 2 * WAY, pat(vb, 99)), "B runs")
    k.spm_trap(ld(m, 1 * WAY), "BOUNDS", "spm_ld", 1 * WAY, "B cannot reach A's spilled way")
    m.priv = S
    m.csr_set("spm_base", 1 * WAY)
    m.csr_set("spm_bound", 1 * WAY + 512)
    k.ok(mgmt(m, "spm_allocate", 0b0010), "restore A ways")
    m.csr_set("spm_ctl", 1 | (0xA << 16))
    for i in range(8):
        k.ok(cp(m, DRAM + 0x70_0000 + i * 64, 1 * WAY + i * 64), "refill slot %d" % i)
    k.eq(m.spm_read(1 * WAY, 512), saved, "A's data preserved exactly across preemption")
    m.csr_set("spm_ctl", 1 | (0xC << 16))
    k.spm_trap(ld(m, 1 * WAY), "OWNER_DISABLED", "spm_ld", 1 * WAY, "new owner isolated from A's slots")
    k.absorb(m)
    return k.result()


# ---------------------------------------------------------------------------------------------- V-017
def v017(vlen: int) -> Dict[str, Any]:
    k = Checker("V-017", vlen)
    vb = vlen // 8
    ptr = DRAM + 0x0100_0000
    for preserve in (1, 0):
        m = fresh(vlen, ways=0b1100, owner=0xA)
        for i in range(0, 2 * WAY, 4096):
            m.dram_poke(ptr + i, b"\xCC" * 4096)            # poisoned backing buffer
        m.csr_set("spm_backing_ptr", ptr)
        a_slots = {(2, 4): pat(vb, 1), (2, 8): pat(vb, 2), (3, 900): pat(vb, 3)}
        for (w, s), d in a_slots.items():
            k.ok(st(m, w * WAY + s * 64, d), "A writes (%d,%d)" % (w, s))
        m.csr_set("spm_ctl", 1 | (0xB << 16))
        k.ok(st(m, 2 * WAY + 12 * 64, b"\xBB" * vb), "B writes (2,12)")
        m.csr_set("spm_ctl", 1 | (0xA << 16))
        dram_before = {kk: bytes(v) for kk, v in m.dram.items()}
        k.ok(mgmt(m, "spm_deallocate", 0b1100 | (preserve << 8)), "deallocate preserve=%d" % preserve)
        k.eq(m.x[6], 0, "rd = remaining active ways")
        k.eq(m.spm_slots(), {}, "every X slot invalidated (preserve=%d)" % preserve)
        if preserve:
            for (w, s), d in a_slots.items():
                kk = w - 2                                   # compacted rank of the way
                bpa = ptr + kk * WAY + s * 64
                k.eq(m.coherent_read(bpa, 64)[:min(vb, 64)], d[:min(vb, 64)],
                     "spilled to PA %#x = ptr + %d*64K + %d*64" % (bpa, kk, s))
            k.eq(m.coherent_read(ptr + 12 * 64, 64), b"\xCC" * 64, "other owner's slot never spilled")
            k.eq(m.coherent_read(ptr + 16 * 64, 64), b"\xCC" * 64, "unconverted slot's line not written")
            k.eq(m.counters["spill_lines"], 3 * max(1, vb // 64), "exactly the owner's live X slots spilled")
            k.ok(mgmt(m, "spm_allocate", 0b1100), "re-allocate")
            for (w, s) in a_slots:
                k.ok(cp(m, ptr + (w - 2) * WAY + s * 64, w * WAY + s * 64), "refill (%d,%d)" % (w, s))
                k.eq(m.spm_read(w * WAY + s * 64, min(vb, 64)), a_slots[(w, s)][:min(vb, 64)], "exact preservation")
        else:
            k.eq({kk: bytes(v) for kk, v in m.dram.items()}, dram_before, "discard writes no backing line")
            k.ok(mgmt(m, "spm_allocate", 0b1100), "re-allocate")
            k.ok(ld(m, 2 * WAY + 4 * 64), "load after discard")
            k.eq(bytes(m.v[2]), bytes(vb), "wiped: reads zeros (no cross-owner leak)")
        k.absorb(m)
    return k.result()


# ---------------------------------------------------------------------------------------------- V-018
def v018(vlen: int) -> Dict[str, Any]:
    k = Checker("V-018", vlen)
    m, f = ArchModel(vlen, l1_lines=8), FlatModel(vlen)
    r = random.Random(vlen)
    for i in range(400):
        pa = DRAM + r.randrange(64) * 4096 + r.randrange(64) * 64 + r.choice((0, 8, 16))
        if r.random() < 0.5:
            d = bytes(r.randrange(256) for _ in range(8))
            m.phys_store(pa, d)
            f.phys_store(pa, d)
        else:
            k.eq(m.phys_load(pa, 8), f.phys_load(pa, 8), "identical scalar result %d" % i)
    k.eq(m.memory_image(), f.memory_image(), "identical memory image")
    k.eq({c: m.counters[c] for c in ("spm_reads", "spm_writes", "spm_bridge_ops", "spm_lsq_ops", "conversions",
                                     "spm_faults")}, dict.fromkeys(("spm_reads", "spm_writes", "spm_bridge_ops",
                                                                    "spm_lsq_ops", "conversions", "spm_faults"), 0),
         "zero spurious SPM counters")
    k.counters.update({c: m.counters[c] for c in ("core_loads", "core_stores")})
    return k.result({"variant": "CF-OFF"})


# ---------------------------------------------------------------------------------------------- V-019
def v019(vlen: int) -> Dict[str, Any]:
    k = Checker("V-019", vlen)
    m = fresh(vlen, ways=0b10)
    pt, va = DRAM + 0x80_0000, 0x4000_0000
    pa1, pa2, pa3 = DRAM + 0x90_0000, DRAM + 0x91_0000, DRAM + 0x92_0000
    for p, t in ((pa1, 1), (pa2, 2), (pa3, 3)):
        m.dram_poke(p, bytes([t]) * 64)
    tables = sv39_map(m, pt, [(va, pa1, URWX)], asid=7)
    l0 = tables[("l0", 1, 0)]
    m.priv = U
    off = 1 * WAY
    k.ok(cp(m, va, off), "first spm_cp")
    k.eq(m.spm_read(off, 64), bytes([1]) * 64, "reads PA1")
    m.priv = S
    m.phys_store(l0, (((pa2 >> 12) << 10) | URWX).to_bytes(8, "little"))   # remap VA -> PA2
    m.x[11] = va
    k.ok(m.step(isa.sfence_vma(11, 0)), "sfence.vma va")
    m.priv = U
    k.ok(cp(m, va, off), "second spm_cp")
    k.eq(m.spm_read(off, 64), bytes([2]) * 64, "observes new PA (no stale PTE)")
    k.ok(st(m, off, bytes([9]) * (vlen // 8)), "slot update")
    k.ok(wb(m, off, va), "spm_wb after remap")
    k.eq((m.coherent_read(pa2, 1), m.coherent_read(pa1, 1)), (m.spm_read(off, 1), b"\x01"), "write lands on new PA only")
    m.priv = S
    m.phys_store(l0, (((pa2 >> 12) << 10) | (URWX & ~0x4)).to_bytes(8, "little"))   # revoke write
    k.ok(m.step(isa.sfence_vma(0, 0)), "sfence.vma all")
    m.priv = U
    snap: List[Any] = []
    k.spm_trap(wb(m, off, va, snap=snap), "BRIDGE_XLATE", "spm_wb", va, "revoked write permission faults")
    k.atomic(m, snap, "revoked: zero effect", micro=False)
    m.priv = S
    sv39_map(m, DRAM + 0x88_0000, [(va, pa3, URWX)], asid=8)                 # new satp root + ASID
    m.priv = U
    k.ok(cp(m, va, off), "spm_cp after satp switch")
    k.eq(m.spm_read(off, 64), bytes([3]) * 64, "satp change invalidates bridge translations")
    k.absorb(m)
    return k.result()


# ---------------------------------------------------------------------------------------------- V-020
def v020(vlen: int) -> Dict[str, Any]:
    k = Checker("V-020", vlen)
    vb = vlen // 8
    ptr = DRAM + 0x0200_0000

    def setup(dram: Optional[Tuple[int, int]] = None, backing: int = ptr):
        m = fresh(vlen, ways=0b1110, owner=0xA, window=(1 * WAY, 4 * WAY), dram=dram)
        m.csr_set("spm_backing_ptr", backing)
        for w, s in LIVE:
            r = st(m, w * WAY + s * 64, pat(vb, w * 10 + s))
            assert r.retired, r
        return m

    LIVE = ((1, 4), (2, 8), (3, 12))                     # VLENB-aligned slots; vb > 64 also makes the next ones live
    first = lambda w, s: pat(vb, w * 10 + s)[:min(vb, 64)]

    # intermediate-page PMP fault inside the 2-way spill range (ways 1, 3): page 17 of 32
    m = setup()
    bad = ptr + 17 * 4096
    m.set_pmp([(DRAM, bad - DRAM, "rwx"), (bad, 4096, "r"), (bad + 4096, 0x1000_0000, "rwx")])
    snap: List[Any] = []
    k.spm_trap(mgmt(m, "spm_deallocate", 0b1010 | 0x100, snap=snap), "BACKING_PMP_WRAP", "spm_deallocate", bad,
               "intermediate page PMP fault")
    k.atomic(m, snap, "PMP fault atomic (zero writes, ways kept)")
    m.priv = S
    # same PMP hole lies beyond m * 64K for a 1-way deallocation: only deallocated ways are checked
    k.ok(mgmt(m, "spm_deallocate", 0b0010 | 0x100), "1-way spill ignores pages beyond its range")
    k.eq(m.coherent_read(ptr + 4 * 64, min(vb, 64)), first(1, 4), "way 1 spilled at k=0")
    # 64-bit wrap and misaligned pointer
    for p, what in (((1 << 64) - WAY, "64-bit wrap"), (ptr + 64, "misaligned backing")):
        m = setup()
        m.csr_set("spm_backing_ptr", p)
        k.spm_trap(mgmt(m, "spm_deallocate", 0b0110 | 0x100, snap=snap), "BACKING_PMP_WRAP", "spm_deallocate", p,
                   what)
        k.atomic(m, snap, "%s atomic" % what)
    # PMA: a range outside DRAM faults at its first page; a range running off the end of DRAM faults at the
    # first non-DRAM page (operand != ptr), so the per-page PMA walk is observable
    m = setup()
    dram_end = m.dram_base + m.dram_size
    for p, bad_page, what in ((0x1000_0000, 0x1000_0000, "PMA: backing outside DRAM"),
                              (dram_end - WAY, dram_end, "PMA: intermediate page past DRAM end")):
        m = setup(backing=p)
        k.spm_trap(mgmt(m, "spm_deallocate", 0b0110 | 0x100, snap=snap), "BACKING_PMP_WRAP", "spm_deallocate",
                   bad_page, what)
        k.atomic(m, snap, "%s atomic" % what)
    # 64-bit wrap boundary (SPE-156): with DRAM relocated to the top 1 MiB, a range whose exclusive end is
    # exactly 2^64 passes the wrap check and spills; one 64 KiB further wraps and faults with operand = ptr
    top = ((1 << 64) - (1 << 20), 1 << 20)
    m = setup(dram=top, backing=(1 << 64) - 2 * WAY)
    k.ok(mgmt(m, "spm_deallocate", 0b0110 | 0x100), "ptr + 2*64 KiB == 2^64 does not wrap")
    k.eq(m.x[6], 0b1000, "rd after the top-of-memory spill")
    k.eq(m.coherent_read((1 << 64) - 2 * WAY + 4 * 64, min(vb, 64)), first(1, 4), "way 1 spilled at k=0")
    k.eq(m.coherent_read((1 << 64) - WAY + 8 * 64, min(vb, 64)), first(2, 8), "way 2 spilled at k=1 (last 64 KiB)")
    m = setup(dram=top, backing=(1 << 64) - WAY)
    k.ok(mgmt(m, "spm_deallocate", 0b0010 | 0x100), "1 way at ptr = 2^64 - 64 KiB ends exactly at 2^64")
    m = setup(dram=top, backing=(1 << 64) - WAY)
    k.spm_trap(mgmt(m, "spm_deallocate", 0b0110 | 0x100, snap=snap), "BACKING_PMP_WRAP", "spm_deallocate",
               (1 << 64) - WAY, "ptr + 2*64 KiB > 2^64 wraps")
    k.atomic(m, snap, "wrap fault atomic")
    # phase-1 zero-mask probe denied: zero writes
    m = setup()
    m.inject_bus_fault(ptr + WAY + 4096 + 64, "denied", ("probe",))
    k.spm_trap(mgmt(m, "spm_deallocate", 0b0110 | 0x100, snap=snap), "BUS_DENIED_CORRUPT", "spm_deallocate",
               ptr + WAY + 4096 + 64, "probe denied")
    k.atomic(m, snap, "probe fault: zero writes / state change")
    # phase-2 transient corrupt on the first way-2 line (k = 1, set 8): committed prefix = every way-1 line
    m = setup()
    fail_pa = ptr + 1 * WAY + 8 * 64
    m.phys_load(fail_pa, 8)                              # failing line has a normal-L2 hit
    m.phys_store(fail_pa, b"\x5E" * 8)
    hit_before = m.coherent_line(fail_pa)
    m.inject_bus_fault(fail_pa, "corrupt", ("put",), count=1)
    slots_before, active_before = m.spm_slots(), m.active_ways
    m.x[6] = 0x1234
    k.spm_trap(mgmt(m, "spm_deallocate", 0b1110 | 0x100), "BUS_DENIED_CORRUPT", "spm_deallocate", fail_pa,
               "transient mid-spill corrupt")
    k.eq(m.coherent_read(ptr + 4 * 64, min(vb, 64)), first(1, 4), "way-1 lines committed (prefix)")
    k.eq(m.coherent_line(fail_pa), hit_before, "failing line's normal-L2 hit unmodified")
    k.eq(m.coherent_read(ptr + 2 * WAY + 12 * 64, 8), bytes(8), "lines after the failure not written")
    k.eq((m.spm_slots(), m.active_ways, m.x[6]), (slots_before, active_before, 0x1234),
         "X slots, ACTIVE_WAYS and rd unmodified")
    k.eq(m.stval, tval("BUS_DENIED_CORRUPT", "spm_deallocate", fail_pa), "64-bit stval carries PA(w, set)")
    m.priv = S
    k.ok(mgmt(m, "spm_deallocate", 0b1110 | 0x100), "retry succeeds")
    for kk, (w, s) in enumerate(LIVE):
        k.eq(m.coherent_read(ptr + kk * WAY + s * 64, min(vb, 64)), first(w, s), "retry spills (%d,%d)" % (w, s))
    # bridge TileLink denied / corrupt
    for op, kind in (("spm_cp", "denied"), ("spm_wb", "corrupt")):
        m = setup()
        tgt = DRAM + 0x63_0000
        m.inject_bus_fault(tgt, kind, ("get", "put"))
        r = cp(m, tgt, 1 * WAY + 4 * 64, snap=snap) if op == "spm_cp" else wb(m, 1 * WAY + 4 * 64, tgt, snap=snap)
        k.spm_trap(r, "BUS_DENIED_CORRUPT", op, tgt, "%s %s" % (op, kind))
        k.atomic(m, snap, "%s %s zero effect" % (op, kind), micro=False)
        k.absorb(m)
    return k.result()


# ---------------------------------------------------------------------------------------------- V-021
def v021(vlen: int) -> Dict[str, Any]:
    k = Checker("V-021", vlen)
    vb = vlen // 8
    m = fresh(vlen, ways=0b1000_0000, window=(7 * WAY, 8 * WAY))
    s = 200
    for la in same_set_lines(s, 7, base=DRAM + 0x0600_0000):
        m.phys_store(la, b"\x01" * 8)                    # every normal way of set s is occupied
    src = same_set_lines(s, 1, base=DRAM + 0x0700_0000)[0]   # a miss mapping to the same full set
    m.dram_poke(src, pat(64, 70))
    k.ok(st(m, 7 * WAY + 8 * 64, bytes(vb)), "destination pre-converted")
    micro = m.micro_snapshot()
    ev = (m.counters["l2_evictions"], m.counters["l2_allocations"])
    k.ok(cp(m, src, 7 * WAY + 8 * 64), "spm_cp miss")
    k.eq((m.counters["l2_evictions"], m.counters["l2_allocations"]), ev, "zero normal-L2 evictions / allocations")
    k.eq({kk: v for kk, v in m.micro_snapshot()["l2"].items() if v[0] != "X"},
         {kk: v for kk, v in micro["l2"].items() if v[0] != "X"}, "normal L2 contents unchanged")
    k.eq(m.spm_read(7 * WAY + 8 * 64, 64), pat(64, 70), "copied value")
    # preserve spill coherence with a cached (stale, dirty) copy of the backing line
    ptr = DRAM + 0x0300_0000
    m.csr_set("spm_backing_ptr", ptr)
    bline = ptr + 8 * 64
    m.phys_store(bline, b"\x99" * 64)                    # dirty stale copy in L1 + L2
    k.ok(mgmt(m, "spm_deallocate", 0b1000_0000 | 0x100), "preserve spill")
    k.eq(m._l2_find(bline), None, "normal-L2 hit invalidated after ack")
    k.eq(m.phys_load(bline, 64), pat(64, 70), "normal read after spill sees newest spilled data")
    k.absorb(m)
    return k.result()


# ---------------------------------------------------------------------------------------------- V-022
def v022(vlen: int) -> Dict[str, Any]:
    k = Checker("V-022", vlen)
    vb = vlen // 8
    for sew in (8, 16, 32, 64):
        esz = sew // 8
        for masked in (False, True):
            m = fresh(vlen, ways=0b10)
            vl = m.set_vtype(sew, "m1")
            starts = sorted({1, vl // 2, vl - 1} | ({32 // esz} if 32 // esz < vl else set()))
            for vstart in [x for x in starts if 0 < x < vl]:
                off = 1 * WAY + 8 * 256
                m.set_vtype(sew, "m1")
                m.v[0][:] = bytes([0b1011_0110] * vb)
                data = pat(vb, vstart + sew)
                k.ok(st(m, off, bytes([0xEE]) * vb), "background")
                conv = m.counters["conversions"]
                m.vstart = vstart
                k.ok(st(m, off, data, vm=0 if masked else 1), "spm_st vstart=%d sew=%d%s" % (vstart, sew, " m" if masked else ""))
                k.eq(m.vstart, 0, "vstart reset on retire")
                exp = bytearray(b"\xEE" * vb)
                for i in range(vstart, vl):
                    if not masked or (m.v[0][i // 8] >> (i % 8)) & 1:
                        exp[i * esz:(i + 1) * esz] = data[i * esz:(i + 1) * esz]
                k.eq(m.spm_read(off, vb), bytes(exp), "exact resume (st, vstart=%d, sew=%d, masked=%s)" % (vstart, sew, masked))
                k.eq(m.counters["conversions"], conv, "no extra conversion")
                m.v[3][:] = bytes([0x33]) * vb
                m.vstart = vstart
                k.ok(ld(m, off, reg=3, vm=0 if masked else 1, clear=False), "spm_ld vstart=%d" % vstart)
                expl = bytearray(b"\x33" * vb)
                for i in range(vstart, vl):
                    if not masked or (m.v[0][i // 8] >> (i % 8)) & 1:
                        expl[i * esz:(i + 1) * esz] = exp[i * esz:(i + 1) * esz]
                k.eq(bytes(m.v[3]), bytes(expl), "exact resume (ld): prestart / masked / tail undisturbed")
            k.absorb(m)
    # active-slot lazy conversion: vstart past the first slot(s) converts only touched slots
    if vb >= 128:
        m = fresh(vlen, ways=0b10)
        m.set_vtype(8, "m1")
        m.vstart = vb - 10
        k.ok(st(m, 1 * WAY, pat(vb, 1)), "spm_st touching only the last slot")
        k.eq(sorted(m.spm_slots()), [(1, vb // 64 - 1)], "only the active slot converted")
    # vl == 0 and vstart >= vl parity
    for mode in ("vl0", "vstart_ge_vl"):
        m = fresh(vlen, ways=0b10, window=(1 * WAY, 1 * WAY + 1024))
        m.set_vtype(8, "m1", avl=0 if mode == "vl0" else 3)
        conv = m.counters["conversions"]
        for off, sub, what in ((1 * WAY + 1, "ALIGN", "misaligned"), (1 * WAY + 1024, "BOUNDS", "out of window")):
            if mode == "vstart_ge_vl":
                m.vstart = 5
            k.spm_trap(st(m, off, pat(vb, 1)), sub, "spm_st", off, "%s %s" % (mode, what))
            k.eq(m.vstart, 5 if mode == "vstart_ge_vl" else 0, "trap leaves vstart (%s)" % mode)
            m.priv = S
        m.csr_set("spm_ctl", 1 | (0x77 << 16))
        m.vstart = 0
        m.set_vtype(8, "m1")
        k.ok(st(m, 1 * WAY + 256, pat(vb, 2)), "slot owned by 0x77")
        m.set_vtype(8, "m1", avl=0 if mode == "vl0" else 3)
        m.csr_set("spm_ctl", 1 | (0x1234 << 16))
        if mode == "vstart_ge_vl":
            m.vstart = 7
        k.spm_trap(ld(m, 1 * WAY + 256), "OWNER_DISABLED", "spm_ld", 1 * WAY + 256, "%s owner check" % mode)
        m.priv = S
        m.csr_set("spm_ctl", 0 | (0x1234 << 16))
        k.spm_trap(ld(m, 1 * WAY + 512), "OWNER_DISABLED", "spm_ld", 1 * WAY + 512, "%s ENABLE == 0" % mode)
        m.priv = S
        m.csr_set("spm_ctl", 1 | (0x1234 << 16))
        conv = m.counters["conversions"]
        before = m.arch_snapshot()
        if mode == "vstart_ge_vl":
            m.vstart = 7
        k.ok(st(m, 1 * WAY + 512, pat(vb, 3)), "%s legal access retires as no-op" % mode)
        snap = m.arch_snapshot()
        k.eq((m.vstart, m.counters["conversions"]), (0, conv), "%s: vstart := 0, zero conversions" % mode)
        k.eq(snap["spm_slots"], before["spm_slots"], "%s: zero slot side effects" % mode)
        m.v[0][0] = 0
        m.set_vtype(8, "m1", avl=1)
        k.ok(st(m, 1 * WAY + 768, pat(vb, 4), vm=0), "all-masked access")
        k.eq((1, 12) in m.spm_slots(), False, "masked-off span not converted")
        k.absorb(m)
    return k.result()


# ---------------------------------------------------------------------------------------------- V-023
def v023(vlen: int) -> Dict[str, Any]:
    k = Checker("V-023", vlen)
    ctl, status = C.csr_addr["spm_ctl"], C.csr_addr["spm_status"]
    m = fresh(vlen, ways=0b10, owner=0x00AB)
    fb = lambda sub: 1 << (CTL_FAULTS_SHIFT + SUB[sub] - 1)
    # software cannot forge a fault bit
    for op in ("csrrw", "csrrs"):
        m.x[5] = 1 | (0xAB << 16) | (0xFF << 32)
        k.ok(m.step(isa.csr_op(op, 0, ctl, 5)), "%s spm_ctl with FAULTS ones" % op)
        k.eq((m.spm_ctl_value() >> 32) & 0xFF, 0, "%s cannot set FAULTS" % op)
    # hardware sets: ALIGN and BOUNDS faults
    k.spm_trap(ld(m, 1 * WAY + 1), "ALIGN", "spm_ld", 1 * WAY + 1, "align fault")
    m.priv = S
    k.spm_trap(ld(m, 3 * WAY), "BOUNDS", "spm_ld", 3 * WAY, "bounds fault")
    m.priv = S
    k.eq(m.spm_ctl_value() & (0xFF << 32), fb("ALIGN") | fb("BOUNDS"), "hardware-set sticky FAULTS")
    m.x[5] = 1   # csrrs ENABLE must not clear pending faults (W1C applies to the explicit mask only)
    m.step(isa.csr_op("csrrs", 7, ctl, 5))
    k.eq(m.x[7] & (0xFF << 32), fb("ALIGN") | fb("BOUNDS"), "csrrs reads live FAULTS")
    k.eq(m.spm_ctl_value() & (0xFF << 32), fb("ALIGN") | fb("BOUNDS"), "csrrs ENABLE keeps FAULTS")
    m.x[5] = 1 | (0xAB << 16)                                       # csrrw with FAULTS = 0 preserves
    m.step(isa.csr_op("csrrw", 0, ctl, 5))
    k.eq(m.spm_ctl_value() & (0xFF << 32), fb("ALIGN") | fb("BOUNDS"), "csrrw writing 0 preserves FAULTS")
    m.x[5] = fb("ALIGN") | 1 | (0xAB << 16)                         # csrrw writing 1 clears
    m.step(isa.csr_op("csrrw", 0, ctl, 5))
    k.eq(m.spm_ctl_value() & (0xFF << 32), fb("BOUNDS"), "csrrw W1C clears the written bit")
    m.x[5] = fb("BOUNDS")
    m.step(isa.csr_op("csrrc", 0, ctl, 5))
    k.eq(m.spm_ctl_value() & (0xFF << 32), 0, "csrrc clears")
    # exact live RMW values
    m.x[5] = 1 << 9
    k.ok(m.step(isa.csr_op("csrrs", 8, ctl, 5)), "csrrs PRESERVE_DEFAULT")
    k.eq(m.x[8], 1 | (0x02 << 1) | (0xAB << 16), "csrrs returns old live value incl. ACTIVE_WAYS")
    k.eq(m.spm_ctl_value(), 1 | (0x02 << 1) | (1 << 9) | (0xAB << 16), "csrrs sets PRESERVE_DEFAULT only")
    m.x[5] = 0xFFFF_FF00_0000_FC00 | (0xFF << 1)                    # RO / WARL bits ignored
    m.step(isa.csr_op("csrrs", 0, ctl, 5))
    k.eq(m.spm_ctl_value(), 1 | (0x02 << 1) | (1 << 9) | (0xAB << 16), "RO ACTIVE_WAYS / WARL reserved ignored")
    k.ok(m.step(isa.csr_op("csrrci", 8, ctl, 1)), "csrrci ENABLE")
    k.eq(m.spm_ctl_value() & 1, 0, "csrrci clears ENABLE")
    m.step(isa.csr_op("csrrsi", 0, ctl, 1))
    m.x[5] = 0x1_0000_0047
    m.step(isa.csr_op("csrrw", 0, C.csr_addr["spm_base"], 5))
    k.eq(m.spm_base, 0x1_0000_0040, "spm_base bits [5:0] WARL 0")
    m.csr_set("spm_base", 1 * WAY)
    vb = vlen // 8                                   # the RMW sequence leaves a working configuration
    k.ok(st(m, 1 * WAY, pat(vb, 23)), "spm_st after CSR RMW sequence")
    k.ok(ld(m, 1 * WAY), "spm_ld after CSR RMW sequence")
    k.eq(bytes(m.v[2]), pat(vb, 23), "round trip after CSR RMW sequence")
    # spm_status: writes trap, read forms read
    for w, what in ((isa.csr_op("csrrw", 0, status, 5), "csrrw"), (isa.csr_op("csrrs", 0, status, 5), "csrrs rs1!=0"),
                    (isa.csr_op("csrrci", 0, status, 1), "csrrci uimm!=0"), (isa.csr_op("csrrwi", 0, status, 0), "csrrwi 0")):
        m.x[5] = 1
        before = m.arch_snapshot()
        k.illegal(m.step(w), w, "spm_status %s" % what)
        k.eq(m.arch_snapshot(), before, "spm_status %s zero effect" % what)
        m.priv = S
    k.ok(m.step(isa.csr_op("csrrs", 9, status, 0)), "spm_status read form")
    k.eq(m.x[9], (vlen // 8) | (8 << 16) | (0x02 << 24) | (0x0100 << 40) | (10 << 56), "spm_status value")
    m.x[5] = 7
    m.x[6] = 0
    k.spm_trap(m.step(isa.spm_config(5, 6)), "ILLEGAL_BITMAP_SELECTOR", "spm_config", 7, "spm_config selector 7")
    m.priv = S
    m.x[5], m.x[6] = 2, 1 * WAY + 4096 + 5
    k.ok(m.step(isa.spm_config(5, 6)), "spm_config selector 2 (bound)")
    k.eq(m.spm_bound, 1 * WAY + 4096, "spm_config == csrrw (WARL bound)")
    # strict decode: unused rd / rs2, funct7 / inst[31:26], reserved funct3, masked spm_ld vd=v0
    words = [isa.encode("spm_ld", rd=1, rs1=10, rs2=3), isa.encode("spm_st", rd=1, rs1=10, rs2=1),
             isa.encode("spm_allocate", rd=6, rs1=5, rs2=2), isa.encode("spm_deallocate", rd=6, rs1=5, rs2=31),
             isa.encode("spm_cp", rd=1, rs1=11, rs2=10), isa.encode("spm_wb", rd=4, rs1=10, rs2=11),
             isa.encode("spm_config", rd=5, rs1=5, rs2=6), isa.encode("spm_cp", rs1=11, rs2=10, funct7=0x40),
             isa.encode("spm_ld", rd=1, rs1=10, funct7=0x20), isa.encode("spm_ld", rd=0, rs1=10, vm=0),
             (4 << 12) | C.opcodes["custom-0"], (3 << 12) | C.opcodes["custom-1"] | (1 << 7)]
    for w in words:
        m.x[10], m.x[11], m.x[5] = 1 * WAY, DRAM, 0b100
        before = m.arch_snapshot()
        k.illegal(m.step(w), w, "strict decode 0x%08x" % w)
        k.eq(m.arch_snapshot(), before, "zero state change 0x%08x" % w)
        m.priv = S
    # 64-bit mtval / stval, mepc, medeleg
    big = (0xFFFF_0000_0000_0000 | 3 * WAY)
    m.priv, m.pc = U, 0x7000
    r = ld(m, big)
    k.eq((r.trap.to_priv, m.sepc, m.scause, m.stval), (S, 0x7000, CAUSE_SPM, tval("BOUNDS", "spm_ld", big)),
         "U-mode spm_fault delegated to S with 64-bit stval")
    k.eq(m.stval, 0x0130_0000_0003_0000, "hand-computed stval (operand[47:0] = 0x0000_0003_0000)")
    m.priv = M
    m.x[5] = (1 << 24) | (1 << 23) | (1 << 11)
    m.step(isa.csr_op("csrrw", 0, 0x302, 5))
    k.eq(m.medeleg, 1 << 24, "medeleg bit 24 writable, non-delegable bits WARL 0")
    m.x[5] = 1 << 24
    m.step(isa.csr_op("csrrc", 0, 0x302, 5))
    m.priv, m.pc = U, 0x7100
    m.x[10] = 1 * WAY + 3
    r = m.step(isa.spm_st(1, 10))
    k.eq((r.trap.to_priv, m.mepc, m.mcause, m.mtval), (M, 0x7100, CAUSE_SPM, tval("ALIGN", "spm_st", 1 * WAY + 3)),
         "medeleg[24] = 0 -> M-mode with 64-bit mtval / exact mepc")
    k.absorb(m)
    return k.result()


# ---------------------------------------------------------------------------------------------- V-024
def v024(vlen: int) -> Dict[str, Any]:
    k = Checker("V-024", vlen)
    vb = vlen // 8
    for seed in range(3):
        m = fresh(vlen, ways=0b1111_1110, window=(1 * WAY, 8 * WAY))   # a single normal way left
        f = FlatModel(vlen)
        f.csr_set("medeleg", (1 << CAUSE_SPM) | (1 << 2))
        f.priv = S
        f.x[5] = 0b1111_1110
        f.step(isa.spm_allocate(6, 5))
        f.csr_set("spm_base", 1 * WAY)
        f.csr_set("spm_bound", 8 * WAY)
        f.csr_set("spm_ctl", 1 | (0x1234 << 16))
        f.set_vtype(8, "m1")
        s = 300 + 4 * seed                                        # VLENB-aligned slot index
        pt = DRAM + 0x0A00_0000
        va = 0x4000_0000
        pages = [(va + i * 4096, DRAM + 0x0B00_0000 + i * WAY + s * 64 - (s * 64) % 4096, URWX) for i in range(4)]
        for mm in (m, f):
            sv39_map(mm, pt, pages, asid=3)
        tohost = DRAM + 0x0C00_0000 + s * 64
        r = random.Random(seed * 7 + vlen)
        for it in range(60):
            choice = r.random()
            w = r.randrange(1, 8)
            off = w * WAY + s * 64
            if choice < 0.3:
                d = bytes(r.randrange(256) for _ in range(vb))
                for mm in (m, f):
                    st(mm, off, d)
            elif choice < 0.5:
                i = r.randrange(4)
                for mm in (m, f):
                    mm.priv = U
                    cp(mm, va + i * 4096 + (s * 64) % 4096, off)
                    mm.priv = S
            elif choice < 0.65:
                i = r.randrange(4)
                for mm in (m, f):
                    mm.priv = U
                    wb(mm, off, va + i * 4096 + (s * 64) % 4096)
                    mm.priv = S
            else:                                                  # tohost / normal misses on the same set
                d, la = bytes([it]) * 8, tohost + r.randrange(16) * WAY
                for mm in (m, f):
                    mm.phys_store(la, d)
            if it % 10 == 9:
                k.eq(m.arch_snapshot(), f.arch_snapshot(), "seed %d it %d: oracle == flat model" % (seed, it))
        k.eq(m.arch_snapshot(), f.arch_snapshot(), "seed %d final state" % seed)
        k.absorb(m)
    for seed in range(6):
        prog = lsqtlm.random_program(2000 + seed, n=60, vlenb=vb, lines=2, slots=2)
        res = lsqtlm.TLM(prog, vlenb=vb, seed=seed, rob=32, width=4, beat_bytes=8).run()
        k.counters.update(lsqtlm.committed_counters(prog, res))
        k.eq(res["deadlock"], False, "TLM stress seed %d: no deadlock" % seed)
        sb = Scoreboard(prog, vlen)
        note_ways(sb)
        k.eq([str(v) for v in sb.check(res)], [], "TLM stress seed %d: no ordering race" % seed)
    return k.result()


# ---------------------------------------------------------------------------------------------- V-025
def v025(vlen: int, seeds: int = 6, n_ops: int = 250) -> Dict[str, Any]:
    k = Checker("V-025", vlen)
    stats = collections.Counter()
    for seed in range(seeds):
        r = fuzz.run(seed, vlen, FlatModel, n_ops=n_ops)
        k.eq(r["divergences"], [], "seed %d: DUT matches sequential oracle" % seed)
        k.eq(r["violations"], [], "seed %d: isolation / preemption invariants" % seed)
        stats.update(r["stats"])
        k.absorb(r["oracle"])
    k.true(stats["irqs"] > 0 and stats["spills"] > 0 and stats["hammer"] > 0, "IRQ, spill and hammer exercised")
    return k.result({"fuzz_stats": dict(stats)})


SUITE: Dict[str, Callable[[int], Dict[str, Any]]] = {
    "V-%03d" % i: f for i, f in enumerate((v001, v002, v003, v004, v005, v006, v007, v008, v009, v010, v011, v012,
                                           v013, v014, v015, v016, v017, v018, v019, v020, v021, v022, v023, v024,
                                           v025), start=1)}


def run(vid: str, vlen: int) -> Dict[str, Any]:
    _WAYS_SEEN[0] = 0
    try:
        r = SUITE[vid](vlen)
    except Exception as e:  # a crashing check is a FAIL, never a missing row
        r = {"id": vid, "vlen": vlen, "passed": False, "checks": 0, "failed": 1,
             "failures": ["exception: %s: %s" % (type(e).__name__, e)], "counters": {}}
    r.setdefault("variant", "CF-ON")
    r["spm_ways"] = _WAYS_SEEN[0]
    return r
