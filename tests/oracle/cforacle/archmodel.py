"""SIM-003: sequential architectural instruction reference model for CacheFlex.

Models, one instruction at a time (VERIFICATION_SPEC.md section 1 item 1; ISA_ABI_SPEC.md sections 1-4):
  * all seven CacheFlex instructions with ISA-DEC-01 strict decode, privilege checks and the frozen
    fault priority (registry isa.fault_priority);
  * 64 B SPM slots in the private L2 (way = off / way_bytes, set = (off % way_bytes) / 64), 16 B / 32 B
    sub-slot byte enables at VLEN 128 / 256 and 1 / 2 / 4 whole slots at 512 / 1024 / 2048;
  * window / allocation bounds, owner tags, active-slot lazy conversion with deterministic zeroing
    (clean victim invalidated, dirty victim written back exactly once), vstart != 0, masks, tails and
    vl == 0 / vstart >= vl parity (ISA-VSTART-01);
  * non-allocating, non-destructive coherent spm_cp and write-around coherent spm_wb over an inclusive
    L1 / L2 / DRAM hierarchy (HW-BYPASS-01), Sv39 translation with a TLB honouring sfence.vma and satp
    writes (ISA-TLB-01), PMP / PMA checks, TileLink denied / corrupt injection (ISA-BUS-01);
  * spm_deallocate preserve spill with atomic per-4 KiB-page / alignment / 64-bit-wrap pre-checks over
    the deallocated ways only, zero-mask probes, ack-gated invalidation and the committed-prefix rule for
    a transient mid-spill fault (ISA-SPILL-01);
  * spm_ctl W1C FAULTS, live csrrw/csrrs/csrrc read-modify-write, spm_status read-only trap, medeleg
    bit 24 delegation and the full 64-bit mtval/stval tval layout (ISA-CSR-01).

Bridges commit atomically at retirement here: the model is the sequential (program-order) reference; the
out-of-order behaviour of retained bridge records is checked by the SIM-006 scoreboard (scoreboard.py)
against this model.  Every check runs before any state change, so a trapping instruction has zero
architectural effect apart from trap CSRs and the hardware-set FAULTS bit.
"""

import collections
from typing import Any, Dict, List, NamedTuple, Optional, Tuple

from . import isa
from .registry import Constants, constants, to_int

M, S, U = 3, 1, 0
MASK64 = (1 << 64) - 1
PAGE = 4096
LMUL = {"mf8": (1, 8), "mf4": (1, 4), "mf2": (1, 2), "m1": (1, 1), "m2": (2, 1), "m4": (4, 1), "m8": (8, 1)}
ELEN = 64

# Standard RISC-V exception causes used by the model.
CAUSE_ILLEGAL = 2
CAUSE_S_TIMER_IRQ = 5
INTERRUPT_BIT = 1 << 63
# rocket-chip delegable_exceptions plus cause 24 (registry exceptions.spm_fault.delegation).
STD_DELEGABLE = (0, 1, 2, 3, 4, 5, 6, 7, 8, 12, 13, 15)

# Base RV64 / Sv39 CSR addresses (privileged spec), modeled subset.
CSR_SSTATUS, CSR_STVEC, CSR_SEPC, CSR_SCAUSE, CSR_STVAL, CSR_SATP = 0x100, 0x105, 0x141, 0x142, 0x143, 0x180
CSR_MSTATUS, CSR_MEDELEG, CSR_MTVEC, CSR_MEPC, CSR_MCAUSE, CSR_MTVAL = 0x300, 0x302, 0x305, 0x341, 0x342, 0x343
CSR_VSTART, CSR_VL, CSR_VTYPE, CSR_VLENB = 0x008, 0xC20, 0xC21, 0xC22
MSTATUS_SPP, MSTATUS_VS_SHIFT, MSTATUS_MPP_SHIFT, MSTATUS_SUM, MSTATUS_MXR = 1 << 8, 9, 11, 1 << 18, 1 << 19
MSTATUS_WMASK = MSTATUS_SPP | (3 << MSTATUS_VS_SHIFT) | (3 << MSTATUS_MPP_SHIFT) | MSTATUS_SUM | MSTATUS_MXR
SSTATUS_MASK = MSTATUS_SPP | (3 << MSTATUS_VS_SHIFT) | MSTATUS_SUM | MSTATUS_MXR
SATP_MODE_BARE, SATP_MODE_SV39 = 0, 8


class SpmFault(Exception):
    def __init__(self, subcode: str, operand: int):
        Exception.__init__(self, "%s operand=0x%x" % (subcode, operand))
        self.subcode = subcode
        self.operand = operand & MASK64


class IllegalInstruction(Exception):
    pass


class HarnessError(Exception):
    """Misuse of the model by a test harness (never an architectural event)."""


class Trap(NamedTuple):
    cause: int
    tval: int
    epc: int
    to_priv: int
    subcode: Optional[str]   # spm_fault subcode name, None for illegal_instruction
    op: str


class StepResult(NamedTuple):
    op: str
    retired: bool
    trap: Optional[Trap]


class L2Line(object):
    __slots__ = ("state", "tag", "owner", "data")

    def __init__(self, state: str, tag: int = 0, owner: int = 0, data: Optional[bytearray] = None):
        self.state = state          # "C" clean, "D" dirty (normal lines), "X" SPM slot
        self.tag = tag              # physical line address for normal lines
        self.owner = owner          # OWNER_ID for X lines
        self.data = data if data is not None else bytearray(64)


class ArchModel(object):
    def __init__(self, vlen: int = 512, c: Constants = None, dram_base: Optional[int] = None,
                 dram_size: Optional[int] = None, l1_lines: int = 512):
        c = c or constants()
        if vlen not in (128, 256, 512, 1024, 2048):
            raise HarnessError("unsupported VLEN %r" % vlen)
        self.c = c
        self.vlen = vlen
        self.vlenb = vlen // 8
        self.line = c.line_bytes
        mm = c.reg["memory_map"]
        dram = next(r for r in mm["regions"] if r["name"] == "DRAM")
        self.dram_base = to_int(dram["base"]) if dram_base is None else dram_base
        self.dram_size = (to_int(mm["dram_size_by_environment"]["rtl_sim"]) if dram_size is None else dram_size)
        self.l1_capacity = l1_lines
        self.reset()

    # ------------------------------------------------------------------ state
    def reset(self) -> None:
        self.priv = M
        self.pc = 0x8000_0000
        self.x = [0] * 32
        self.v = [bytearray(self.vlenb) for _ in range(32)]
        self.sew, self.lmul, self.vill, self.vta, self.vma = 8, "m1", 0, 0, 0
        self.vl = 0
        self.vstart = 0
        self.mstatus = 1 << MSTATUS_VS_SHIFT  # VS = Initial
        # spm_ctl fields and the other CacheFlex CSRs (registry csrs.registers, reset 0).
        self.enable = 0
        self.preserve_default = 0
        self.owner_id = 0
        self.faults = 0
        self.active_ways = 0
        self.spm_base = 0
        self.spm_bound = 0
        self.spm_backing_ptr = 0
        self.medeleg = 0
        self.mtvec, self.stvec = 0x8000_0100, 0x8000_0200
        self.mepc = self.sepc = self.mcause = self.scause = self.mtval = self.stval = 0
        self.satp = 0
        # memory system
        self.dram = {}                              # line PA -> bytearray(64)
        self.l2 = {}                                # (set, way) -> L2Line
        self.l2_lru = collections.defaultdict(list)  # set -> ways, least recently used first
        self.l1 = collections.OrderedDict()          # line PA -> [bytearray, dirty]
        self.tlb = {}                               # (asid or None for global, level, tag) -> leaf PTE dict
        self.pmp = None                             # None: no PMP entries (all S/U accesses allowed)
        self.bus_faults = {}                        # line PA -> {"kind", "ops", "count"}
        self.counters = collections.Counter()
        self.trace = []                             # (op, retired, trap) history

    # ------------------------------------------------------------------ helpers
    @property
    def num_ways(self) -> int:
        return self.c.l2_ways

    def _set_x(self, r: int, value: int) -> None:
        if r != 0:
            self.x[r] = value & MASK64

    def set_vtype(self, sew: int = 8, lmul: str = "m1", avl: Optional[int] = None, vta: int = 0,
                  vma: int = 0) -> int:
        """vsetvli-like helper: sets vtype and vl = min(avl, VLMAX) (avl None = VLMAX)."""
        num, den = LMUL[lmul]
        legal = sew in (8, 16, 32, 64) and (den == 1 or sew <= ELEN // den)
        self.sew, self.lmul, self.vta, self.vma = sew, lmul, vta, vma
        if not legal:
            self.vill, self.vl = 1, 0
            return 0
        self.vill = 0
        vlmax = self.vlen * num // (den * sew)
        self.vl = vlmax if avl is None else min(avl, vlmax)
        self.vstart = 0
        return self.vl

    @property
    def vs(self) -> int:
        return (self.mstatus >> MSTATUS_VS_SHIFT) & 3

    def set_vs(self, vs: int) -> None:
        self.mstatus = (self.mstatus & ~(3 << MSTATUS_VS_SHIFT)) | ((vs & 3) << MSTATUS_VS_SHIFT)

    def mask_bit(self, i: int) -> int:
        return (self.v[0][i // 8] >> (i % 8)) & 1

    def slot_of(self, off: int) -> Tuple[int, int]:
        return off // self.c.way_bytes, (off % self.c.way_bytes) // self.line

    def spm_off(self, way: int, set_idx: int) -> int:
        return way * self.c.way_bytes + set_idx * self.line

    def l2_set_of(self, pa: int) -> int:
        return (pa // self.line) % self.c.sets

    def spm_ctl_value(self) -> int:
        c = self.c
        v = self.enable << c.field("spm_ctl", "ENABLE")[1]
        v |= self.active_ways << c.field("spm_ctl", "ACTIVE_WAYS")[1]
        v |= self.preserve_default << c.field("spm_ctl", "PRESERVE_DEFAULT")[1]
        v |= self.owner_id << c.field("spm_ctl", "OWNER_ID")[1]
        v |= self.faults << c.field("spm_ctl", "FAULTS")[1]
        return v

    def spm_status_value(self) -> int:
        c = self.c
        sc = c.status_const
        v = self.vlenb << c.field("spm_status", "VLENB")[1]
        v |= sc["MAX_WAYS"] << c.field("spm_status", "MAX_WAYS")[1]
        v |= self.active_ways << c.field("spm_status", "ACTIVE_WAYS")[1]
        v |= 0 << c.field("spm_status", "PENDING_BRIDGES")[1]  # sequential model: bridges never pending
        v |= sc["ISA_VER"] << c.field("spm_status", "ISA_VER")[1]
        v |= sc["NUM_SETS_LOG2"] << c.field("spm_status", "NUM_SETS_LOG2")[1]
        return v

    def tval(self, subcode: str, op: str, operand: int) -> int:
        f = self.c.tval_fields
        return ((self.c.fault_codes[subcode] << int(f["SUBCODE"]["lsb"]))
                | (self.c.op_ids[op] << int(f["OP_ID"]["lsb"]))
                | (operand & ((1 << (int(f["OPERAND"]["msb"]) + 1)) - 1)))

    # ------------------------------------------------------------------ physical memory / PMA / PMP / bus
    def pma_ok(self, pa: int, size: int) -> bool:
        return self.dram_base <= pa and pa + size <= self.dram_base + self.dram_size

    def pmp_ok(self, pa: int, size: int, access: str, priv: int) -> bool:
        if priv == M or self.pmp is None:
            return True
        for base, length, perms in self.pmp:   # first match wins, entry must cover the whole access
            if base <= pa < base + length:
                return pa + size <= base + length and access in perms
        return False

    def set_pmp(self, entries: Optional[List[Tuple[int, int, str]]]) -> None:
        self.pmp = None if entries is None else [(b, l, p) for b, l, p in entries]

    def inject_bus_fault(self, pa: int, kind: str = "denied", ops: Tuple[str, ...] = ("get", "put", "probe"),
                         count: Optional[int] = None) -> None:
        """TileLink denied/corrupt response for the line containing pa on the listed operations;
        count None = persistent, otherwise the number of responses that fault (transient)."""
        if kind not in ("denied", "corrupt"):
            raise HarnessError(kind)
        self.bus_faults[pa & ~63] = {"kind": kind, "ops": tuple(ops), "count": count}

    def _bus_fault(self, op: str, la: int, consume: bool) -> Optional[str]:
        f = self.bus_faults.get(la)
        if not f or op not in f["ops"] or f["count"] == 0:
            return None
        if consume and f["count"] is not None:
            f["count"] -= 1
        return f["kind"]

    def _dram_line(self, la: int) -> bytearray:
        d = self.dram.get(la)
        return bytearray(d) if d is not None else bytearray(64)

    def _dram_write(self, la: int, data: bytes) -> None:
        self.dram[la] = bytearray(data)
        self.counters["dram_writes"] += 1

    def coherent_line(self, la: int) -> bytes:
        """Newest coherent value of a physical line (L1, then normal L2, then DRAM), no side effects."""
        e = self.l1.get(la)
        if e is not None:
            return bytes(e[0])
        hit = self._l2_find(la)
        if hit is not None:
            return bytes(self.l2[hit].data)
        return bytes(self._dram_line(la))

    def coherent_read(self, pa: int, n: int) -> bytes:
        out = bytearray()
        while n > 0:
            la, o = pa & ~63, pa & 63
            take = min(n, 64 - o)
            out += self.coherent_line(la)[o:o + take]
            pa, n = pa + take, n - take
        return bytes(out)

    # ------------------------------------------------------------------ L1 / L2 hierarchy (inclusive)
    def _l2_find(self, la: int) -> Optional[Tuple[int, int]]:
        s = self.l2_set_of(la)
        for w in range(self.num_ways):
            e = self.l2.get((s, w))
            if e is not None and e.state in ("C", "D") and e.tag == la:
                return (s, w)
        return None

    def _l2_touch(self, s: int, w: int) -> None:
        lru = self.l2_lru[s]
        if w in lru:
            lru.remove(w)
        lru.append(w)

    def _l1_back_invalidate(self, la: int) -> None:
        """Probe the L1 copy of la away; dirty data moves into the inclusive L2 line (or DRAM)."""
        e = self.l1.pop(la, None)
        if e is None or not e[1]:
            return
        hit = self._l2_find(la)
        if hit is not None:
            line = self.l2[hit]
            line.data[:] = e[0]
            line.state = "D"
        else:  # unreachable with inclusion; keep data safe
            self._dram_write(la, e[0])

    def _l2_evict(self, s: int, w: int) -> None:
        e = self.l2.get((s, w))
        if e is None:
            return
        if e.state in ("C", "D"):
            self._l1_back_invalidate(e.tag)
            if e.state == "D":
                self._dram_write(e.tag, e.data)
                self.counters["l2_writebacks"] += 1
            self.counters["l2_evictions"] += 1
        del self.l2[(s, w)]
        if w in self.l2_lru[s]:
            self.l2_lru[s].remove(w)

    def _l2_alloc(self, la: int) -> Tuple[int, int]:
        s = self.l2_set_of(la)
        normal = [w for w in range(self.num_ways) if not (self.active_ways >> w) & 1]
        free = [w for w in normal if (s, w) not in self.l2]
        if free:
            w = free[0]
        else:
            lru = [w for w in self.l2_lru[s] if w in normal]
            w = lru[0] if lru else normal[0]
            self._l2_evict(s, w)
        self.l2[(s, w)] = L2Line("C", la, 0, self._dram_line(la))
        self._l2_touch(s, w)
        self.counters["l2_allocations"] += 1
        return (s, w)

    def _l1_insert(self, la: int, data: bytearray, dirty: bool) -> None:
        self.l1[la] = [data, dirty]
        self.l1.move_to_end(la)
        while len(self.l1) > self.l1_capacity:
            old, (odata, odirty) = self.l1.popitem(last=False)
            if odirty:
                hit = self._l2_find(old)
                if hit is not None:
                    self.l2[hit].data[:] = odata
                    self.l2[hit].state = "D"
                else:
                    self._dram_write(old, odata)

    def _core_line(self, la: int) -> List[Any]:
        e = self.l1.get(la)
        if e is not None:
            self.l1.move_to_end(la)
            return e
        hit = self._l2_find(la)
        if hit is None:
            hit = self._l2_alloc(la)
        else:
            self._l2_touch(*hit)
        self._l1_insert(la, bytearray(self.l2[hit].data), False)
        return self.l1[la]

    def phys_load(self, pa: int, n: int) -> bytes:
        """Ordinary cached core load from physical memory (allocating, through L1 and L2)."""
        out = bytearray()
        while n > 0:
            la, o = pa & ~63, pa & 63
            take = min(n, 64 - o)
            out += self._core_line(la)[0][o:o + take]
            pa, n = pa + take, n - take
        self.counters["core_loads"] += 1
        return bytes(out)

    def phys_store(self, pa: int, data: bytes) -> None:
        """Ordinary cached core store (write-allocate, write-back)."""
        i = 0
        while i < len(data):
            la, o = (pa + i) & ~63, (pa + i) & 63
            take = min(len(data) - i, 64 - o)
            e = self._core_line(la)
            e[0][o:o + take] = data[i:i + take]
            e[1] = True
            i += take
        self.counters["core_stores"] += 1

    def mem_load(self, va: int, n: int) -> bytes:
        pa = self._translate_or_raise(va, "r", n)
        return self.phys_load(pa, n)

    def mem_store(self, va: int, data: bytes) -> None:
        pa = self._translate_or_raise(va, "w", len(data))
        self.phys_store(pa, data)

    def _translate_or_raise(self, va: int, access: str, n: int) -> int:
        if (va & 63) + n > 64 and ((va + n - 1) >> 12) != (va >> 12):
            raise HarnessError("core access crosses a page")
        pa = self.translate(va, access)
        if pa is None or not self.pma_ok(pa, n) or not self.pmp_ok(pa, n, access, self.priv):
            raise HarnessError("core access fault at va 0x%x" % va)
        return pa

    def dram_poke(self, pa: int, data: bytes) -> None:
        """Back-door DRAM initialisation (only for lines not cached anywhere)."""
        i = 0
        while i < len(data):
            la, o = (pa + i) & ~63, (pa + i) & 63
            if la in self.l1 or self._l2_find(la) is not None:
                raise HarnessError("dram_poke on a cached line 0x%x" % la)
            take = min(len(data) - i, 64 - o)
            line = self._dram_line(la)
            line[o:o + take] = data[i:i + take]
            self.dram[la] = line
            i += take

    # ------------------------------------------------------------------ Sv39 translation + TLB
    def _ptw_read(self, pa: int) -> Optional[int]:
        if not self.pma_ok(pa, 8):
            return None
        self.counters["ptw_reads"] += 1
        return int.from_bytes(self.coherent_read(pa, 8), "little")

    def _tlb_lookup(self, va: int) -> Optional[Dict[str, Any]]:
        asid = (self.satp >> 44) & 0xFFFF
        for level in (0, 1, 2):
            tag = (va >> (12 + 9 * level)) & ((1 << (27 - 9 * level)) - 1)
            for key in ((asid, level, tag), (None, level, tag)):
                e = self.tlb.get(key)
                if e is not None:
                    return e
        return None

    def _walk(self, va: int, fill: bool = True) -> Optional[Dict[str, Any]]:
        a = (self.satp & ((1 << 44) - 1)) * PAGE
        vpn = [(va >> 12) & 511, (va >> 21) & 511, (va >> 30) & 511]
        for level in (2, 1, 0):
            pte = self._ptw_read(a + vpn[level] * 8)
            if pte is None:
                return None
            vbit, r, w, x = pte & 1, (pte >> 1) & 1, (pte >> 2) & 1, (pte >> 3) & 1
            if not vbit or (not r and w):
                return None
            ppn = (pte >> 10) & ((1 << 44) - 1)
            if r or x:
                if level > 0 and ppn & ((1 << (9 * level)) - 1):
                    return None  # misaligned superpage
                e = {"ppn": ppn, "level": level, "r": r, "w": w, "x": x, "u": (pte >> 4) & 1,
                     "g": (pte >> 5) & 1, "a": (pte >> 6) & 1, "d": (pte >> 7) & 1}
                if fill:
                    asid = (self.satp >> 44) & 0xFFFF
                    tag = (va >> (12 + 9 * level)) & ((1 << (27 - 9 * level)) - 1)
                    self.tlb[(None if e["g"] else asid, level, tag)] = e
                    self.counters["tlb_fills"] += 1
                return e
            a = ppn * PAGE
        return None

    def translate(self, va: int, access: str, priv: Optional[int] = None, fill: bool = True) -> Optional[int]:
        """VA -> PA for a data access ("r"/"w") at the given privilege, or None on a page fault.
        fill=False is a side-effect-free harness peek (no TLB lookup or fill)."""
        priv = self.priv if priv is None else priv
        mode = self.satp >> 60
        if priv == M or mode == SATP_MODE_BARE:
            return va & MASK64
        top = va >> 38
        if top not in (0, (1 << 26) - 1):
            return None  # non-canonical Sv39 VA
        e = self._tlb_lookup(va) if fill else None
        if e is None:
            e = self._walk(va, fill)
            if e is None:
                return None
        if access == "r" and not (e["r"] or (e["x"] and self.mstatus & MSTATUS_MXR)):
            return None
        if access == "w" and not (e["w"] and e["r"]):
            return None
        if priv == U and not e["u"]:
            return None
        if priv == S and e["u"] and not self.mstatus & MSTATUS_SUM:
            return None
        if not e["a"] or (access == "w" and not e["d"]):
            return None  # Svade: no hardware A/D update
        off_bits = 12 + 9 * e["level"]
        return ((e["ppn"] << 12) & ~((1 << off_bits) - 1)) | (va & ((1 << off_bits) - 1))

    def sfence(self, va: Optional[int], asid: Optional[int]) -> None:
        if va is None and asid is None:
            self.tlb.clear()
        else:
            for key in list(self.tlb):
                kasid, level, tag = key
                if asid is not None and (kasid is None or kasid != asid):
                    continue
                if va is not None and tag != (va >> (12 + 9 * level)) & ((1 << (27 - 9 * level)) - 1):
                    continue
                del self.tlb[key]
        self.counters["tlb_flushes"] += 1

    # ------------------------------------------------------------------ CSRs
    def _csr_name(self, addr: int) -> str:
        for name, a in self.c.csr_addr.items():
            if a == addr:
                return name
        names = {CSR_SSTATUS: "sstatus", CSR_STVEC: "stvec", CSR_SEPC: "sepc", CSR_SCAUSE: "scause",
                 CSR_STVAL: "stval", CSR_SATP: "satp", CSR_MSTATUS: "mstatus", CSR_MEDELEG: "medeleg",
                 CSR_MTVEC: "mtvec", CSR_MEPC: "mepc", CSR_MCAUSE: "mcause", CSR_MTVAL: "mtval",
                 CSR_VSTART: "vstart", CSR_VL: "vl", CSR_VTYPE: "vtype", CSR_VLENB: "vlenb"}
        if addr not in names:
            raise isa.NotModeled("csr 0x%03x" % addr)
        return names[addr]

    def csr_read(self, name: str) -> int:
        if name == "spm_ctl":
            return self.spm_ctl_value()
        if name == "spm_status":
            return self.spm_status_value()
        if name in ("spm_base", "spm_bound", "spm_backing_ptr", "medeleg", "mtvec", "stvec", "mepc", "sepc",
                    "mcause", "scause", "mtval", "stval", "satp", "mstatus", "vstart", "vl", "vlenb"):
            return getattr(self, name)
        if name == "sstatus":
            return self.mstatus & SSTATUS_MASK
        if name == "vtype":
            num, den = LMUL[self.lmul]
            vlmul = {(1, 1): 0, (2, 1): 1, (4, 1): 2, (8, 1): 3, (1, 8): 5, (1, 4): 6, (1, 2): 7}[(num, den)]
            if self.vill:
                return 1 << 63
            return vlmul | ({8: 0, 16: 1, 32: 2, 64: 3}[self.sew] << 3) | (self.vta << 6) | (self.vma << 7)
        raise isa.NotModeled(name)

    def _csr_merge(self, old: int, cmd: str, operand: int) -> int:
        if cmd == "w":
            return operand
        if cmd == "s":
            return old | operand
        return old & ~operand

    def csr_write(self, name: str, cmd: str, operand: int) -> None:
        """Apply a CSR write (cmd w/s/c) with the frozen field semantics.  The caller has already
        decided that the instruction writes (csrrs/csrrc with x0 / uimm 0 never call this)."""
        operand &= MASK64
        c = self.c
        if name == "spm_ctl":
            fields = {}
            for f in ("ENABLE", "PRESERVE_DEFAULT", "OWNER_ID"):
                msb, lsb = c.field("spm_ctl", f)
                width = (1 << (msb - lsb + 1)) - 1
                old = {"ENABLE": self.enable, "PRESERVE_DEFAULT": self.preserve_default,
                       "OWNER_ID": self.owner_id}[f]
                fields[f] = self._csr_merge(old, cmd, (operand >> lsb) & width) & width
            self.enable, self.preserve_default, self.owner_id = (fields["ENABLE"], fields["PRESERVE_DEFAULT"],
                                                                 fields["OWNER_ID"])
            msb, lsb = c.field("spm_ctl", "FAULTS")
            req = (operand >> lsb) & ((1 << (msb - lsb + 1)) - 1)
            if cmd in ("w", "c"):          # W1C on the explicit write data / clear mask only
                self.faults &= ~req
            # cmd "s": software can never set a fault bit
            return
        if name == "spm_status":
            raise IllegalInstruction("write to read-only spm_status")
        if name in ("spm_base", "spm_bound"):
            setattr(self, name, self._csr_merge(getattr(self, name), cmd, operand) & MASK64 & ~63)
            return
        if name == "spm_backing_ptr":
            self.spm_backing_ptr = self._csr_merge(self.spm_backing_ptr, cmd, operand) & MASK64
            return
        if name == "medeleg":
            mask = (1 << c.spm_fault_cause)
            for b in STD_DELEGABLE:
                mask |= 1 << b
            self.medeleg = self._csr_merge(self.medeleg, cmd, operand) & mask
            return
        if name in ("mstatus", "sstatus"):
            wmask = MSTATUS_WMASK if name == "mstatus" else SSTATUS_MASK
            new = self._csr_merge(self.mstatus & wmask, cmd, operand) & wmask
            self.mstatus = (self.mstatus & ~wmask) | new
            return
        if name == "satp":
            new = self._csr_merge(self.satp, cmd, operand) & MASK64
            if (new >> 60) not in (SATP_MODE_BARE, SATP_MODE_SV39):
                return  # unsupported MODE: the whole write has no effect
            if new != self.satp:
                self.satp = new
                self.tlb.clear()  # ISA-TLB-01: satp change invalidates bridge TLB state
                self.counters["tlb_flushes"] += 1
            return
        if name == "vstart":
            self.vstart = self._csr_merge(self.vstart, cmd, operand) & (self.vlen - 1 if self.vlen > 1 else 0)
            return
        if name in ("vl", "vtype", "vlenb"):
            raise IllegalInstruction("write to read-only %s" % name)
        if name in ("mtvec", "stvec", "mepc", "sepc", "mcause", "scause", "mtval", "stval"):
            val = self._csr_merge(getattr(self, name), cmd, operand) & MASK64
            if name in ("mepc", "sepc"):
                val &= ~1
            setattr(self, name, val)
            return
        raise isa.NotModeled(name)

    def csr_set(self, name: str, value: int) -> None:
        """Harness back door: csrrw-equivalent write without privilege checks."""
        self.csr_write(name, "w", value)

    def _csr_priv_ok(self, addr: int) -> bool:
        return self.priv >= ((addr >> 8) & 3)

    def _exec_csr(self, d: isa.Decoded) -> None:
        name = self._csr_name(d.csr)
        if not self._csr_priv_ok(d.csr):
            raise IllegalInstruction("csr 0x%03x needs higher privilege" % d.csr)
        if name in ("vstart", "vl", "vtype", "vlenb") and self.vs == 0:
            raise IllegalInstruction("vector CSR with mstatus.VS == Off")
        imm = d.op.endswith("i")
        operand = d.rs1 if imm else self.x[d.rs1]
        cmd = {"csrrw": "w", "csrrs": "s", "csrrc": "c"}[d.op.rstrip("i")]
        writes = cmd == "w" or d.rs1 != 0
        read_ro = (d.csr >> 10) & 3 == 3
        if writes and (read_ro or name == "spm_status"):
            raise IllegalInstruction("write to read-only csr 0x%03x" % d.csr)
        old = self.csr_read(name)
        if writes:
            self.csr_write(name, cmd, operand)
        self._set_x(d.rd, old)

    # ------------------------------------------------------------------ traps
    def _deliver(self, cause: int, tval: int, subcode: Optional[str], op: str) -> Trap:
        if subcode is not None:
            self.faults |= 1 << (self.c.fault_codes[subcode] - 1)  # hardware-set sticky FAULTS bit
        epc = self.pc
        if self.priv <= S and (self.medeleg >> cause) & 1:
            self.sepc, self.scause, self.stval = epc, cause, tval & MASK64
            self.mstatus = (self.mstatus & ~MSTATUS_SPP) | (MSTATUS_SPP if self.priv == S else 0)
            self.priv, self.pc = S, self.stvec
            to = S
        else:
            self.mepc, self.mcause, self.mtval = epc, cause, tval & MASK64
            self.mstatus = (self.mstatus & ~(3 << MSTATUS_MPP_SHIFT)) | (self.priv << MSTATUS_MPP_SHIFT)
            self.priv, self.pc = M, self.mtvec
            to = M
        return Trap(cause, tval & MASK64, epc, to, subcode, op)

    def interrupt(self, code: int = CAUSE_S_TIMER_IRQ, to_priv: int = S) -> None:
        """Take an asynchronous interrupt between instructions (precise: no instruction in flight)."""
        if to_priv == S:
            self.sepc, self.scause, self.stval = self.pc, INTERRUPT_BIT | code, 0
            self.mstatus = (self.mstatus & ~MSTATUS_SPP) | (MSTATUS_SPP if self.priv == S else 0)
            self.priv, self.pc = S, self.stvec
        else:
            self.mepc, self.mcause, self.mtval = self.pc, INTERRUPT_BIT | code, 0
            self.priv, self.pc = M, self.mtvec
        self.counters["interrupts"] += 1

    def xret(self, to_priv: int, pc: int) -> None:
        """sret/mret equivalent used by harness handlers."""
        self.priv, self.pc = to_priv, pc

    # ------------------------------------------------------------------ execution
    def step(self, word: int) -> StepResult:
        d = isa.decode(word, self.c)
        try:
            if d.op == "illegal":
                raise IllegalInstruction(d.reason)
            if d.op.startswith("csrr"):
                self._exec_csr(d)
            elif d.op == "sfence.vma":
                if self.priv == U:
                    raise IllegalInstruction("sfence.vma in U-mode")
                self.sfence(None if d.rs1 == 0 else self.x[d.rs1], None if d.rs2 == 0 else self.x[d.rs2] & 0xFFFF)
            else:
                getattr(self, "_exec_" + d.op)(d)
        except IllegalInstruction:
            res = StepResult(d.op, False, self._deliver(CAUSE_ILLEGAL, word & 0xFFFFFFFF, None, d.op))
            self.trace.append(res)
            return res
        except SpmFault as f:
            tv = self.tval(f.subcode, d.op, f.operand)
            res = StepResult(d.op, False, self._deliver(self.c.spm_fault_cause, tv, f.subcode, d.op))
            self.counters["spm_faults"] += 1
            self.trace.append(res)
            return res
        self.pc = (self.pc + 4) & MASK64
        res = StepResult(d.op, True, None)
        self.trace.append(res)
        return res

    def issue(self, op: str, regs: Optional[Dict[int, int]] = None, **fields: int) -> StepResult:
        """Set integer registers, then execute one encoded CacheFlex instruction."""
        for r, val in (regs or {}).items():
            self._set_x(r, val)
        return self.step(isa.encode(op, c=self.c, **fields))

    def csr_insn(self, op: str, csr: Any, rs1_or_uimm: int = 0, rd: int = 0,
                 regs: Optional[Dict[int, int]] = None) -> StepResult:
        for r, val in (regs or {}).items():
            self._set_x(r, val)
        addr = csr if isinstance(csr, int) else self.c.csr_addr[csr]
        return self.step(isa.csr_op(op, rd, addr, rs1_or_uimm))

    # ---- management ops (S/M)
    def _require_s(self) -> None:
        if self.priv == U:
            raise IllegalInstruction("management op in U-mode")

    def _exec_spm_config(self, d: isa.Decoded) -> None:
        self._require_s()
        sel = self.x[d.rs1]
        if sel not in self.c.config_selectors:
            raise SpmFault("ILLEGAL_BITMAP_SELECTOR", sel)
        self.csr_write(self.c.config_selectors[sel], "w", self.x[d.rs2])

    def _exec_spm_allocate(self, d: isa.Decoded) -> None:
        self._require_s()
        val = self.x[d.rs1]
        ways = val & 0xFF
        if val >> 8 or ways == 0:
            raise SpmFault("ILLEGAL_BITMAP_SELECTOR", val)
        new = self.active_ways | ways
        if ways & self.active_ways or bin(new).count("1") > self.num_ways - self.c.min_normal_ways:
            raise SpmFault("CAPACITY_BUSY", val)
        self.active_ways = new
        self._set_x(d.rd, new)

    def _exec_spm_deallocate(self, d: isa.Decoded) -> None:
        self._require_s()
        val = self.x[d.rs1]
        ways = val & 0xFF
        preserve = (val >> 8) & 1
        if val >> 9 or ways == 0 or ways & ~self.active_ways:
            raise SpmFault("ILLEGAL_BITMAP_SELECTOR", val)
        # Drain: the sequential model has no pending SPM LSQ entries or retained bridge records.
        dealloc = [w for w in range(self.num_ways) if (ways >> w) & 1]
        if preserve:
            self._spill(dealloc)
        for w in dealloc:
            for s in range(self.c.sets):
                e = self.l2.get((s, w))
                if e is not None and e.state == "X":   # wipe/invalidate X_STATE only; normal lines stay
                    del self.l2[(s, w)]
                    if w in self.l2_lru[s]:
                        self.l2_lru[s].remove(w)
        self.active_ways &= ~ways
        self._set_x(d.rd, self.active_ways)

    def backing_pa(self, k: int, set_idx: int) -> int:
        return (self.spm_backing_ptr + k * self.c.way_bytes + set_idx * self.line) & MASK64

    def _spill(self, dealloc: List[int]) -> None:
        ptr, m, wb = self.spm_backing_ptr, len(dealloc), self.c.way_bytes
        # Phase 0: atomic pre-checks (alignment, 64-bit wrap, every 4 KiB page, deallocated ways only).
        if ptr % PAGE:
            raise SpmFault("BACKING_PMP_WRAP", ptr)
        end = ptr + m * wb
        if end > (1 << 64):
            raise SpmFault("BACKING_PMP_WRAP", ptr)
        for page in range(ptr, end, PAGE):
            if not (self.pma_ok(page, PAGE) and self.pmp_ok(page, PAGE, "w", S)):
                raise SpmFault("BACKING_PMP_WRAP", page)
        # Phase 1: zero-mask PutPartialData write-permission probes on every backing line (ascending).
        for la in sorted(a for a in self.bus_faults if ptr <= a < end):
            if self._bus_fault("probe", la, consume=True):
                raise SpmFault("BUS_DENIED_CORRUPT", la)
        self.counters["spill_probes"] += m * (wb // self.line)
        # Phase 2: spill live X_STATE slots of the current owner in ascending (k, set) order.
        lines = []
        for k, w in enumerate(dealloc):
            for s in range(self.c.sets):
                e = self.l2.get((s, w))
                if e is not None and e.state == "X" and e.owner == self.owner_id:
                    lines.append((self.backing_pa(k, s), e))
        for pa, e in lines:
            self._l1_back_invalidate(pa)                 # L1 shootdown of the backing line
            if self._bus_fault("put", pa, consume=True):
                # Transient failure: halt; lines before this one form the committed prefix; X slots,
                # ACTIVE_WAYS and rd untouched (the caller raises before mutating them).
                raise SpmFault("BUS_DENIED_CORRUPT", pa)
            self._dram_write(pa, e.data)
            hit = self._l2_find(pa)                      # ack-gated normal-L2 hit invalidation
            if hit is not None:
                del self.l2[hit]
                if hit[1] in self.l2_lru[hit[0]]:
                    self.l2_lru[hit[0]].remove(hit[1])
            self.counters["spill_lines"] += 1

    # ---- user SPM ops
    def _check_enable(self, off: int) -> None:
        if not self.enable:
            raise SpmFault("OWNER_DISABLED", off)

    def _check_bounds(self, off: int, span: int) -> List[Tuple[int, int]]:
        if off < self.spm_base or off + span > self.spm_bound or off + span > (1 << 64):
            raise SpmFault("BOUNDS", off)
        slots = []
        for a in range(off - off % self.line, off + span, self.line):
            w, s = self.slot_of(a)
            if w >= self.num_ways or not (self.active_ways >> w) & 1:
                raise SpmFault("BOUNDS", off)
            slots.append((w, s))
        return slots

    def _check_owner(self, off: int, slots: List[Tuple[int, int]]) -> None:
        for w, s in slots:   # read-only Directory lookups: never convert
            e = self.l2.get((s, w))
            if e is not None and e.state == "X" and e.owner != self.owner_id:
                raise SpmFault("OWNER_DISABLED", off)

    def _convert(self, w: int, s: int) -> L2Line:
        e = self.l2.get((s, w))
        if e is not None and e.state == "X":
            return e
        if e is not None:   # resident normal victim: clean -> invalidate, dirty -> write back once
            self._l1_back_invalidate(e.tag)
            if e.state == "D":
                self._dram_write(e.tag, e.data)
                self.counters["conversion_writebacks"] += 1
            else:
                self.counters["conversion_clean_invalidations"] += 1
            if w in self.l2_lru[s]:
                self.l2_lru[s].remove(w)
        x = L2Line("X", 0, self.owner_id, bytearray(64))   # deterministic zeroing on first conversion
        self.l2[(s, w)] = x
        self.counters["conversions"] += 1
        return x

    def _vector_prechecks(self, d: isa.Decoded) -> None:
        if self.vs == 0:
            raise IllegalInstruction("mstatus.VS == Off")
        if self.vill:
            raise IllegalInstruction("vtype.vill")
        if LMUL[self.lmul][0] > 1:
            raise IllegalInstruction("LMUL > 1")

    def _vector_common(self, d: isa.Decoded) -> Tuple[int, List[Tuple[int, int]], List[int]]:
        self._vector_prechecks(d)
        off = self.x[d.rs1]
        self._check_enable(off)
        if off % self.vlenb:
            raise SpmFault("ALIGN", off)
        slots = self._check_bounds(off, self.vlenb)
        self._check_owner(off, slots)
        active = [i for i in range(self.vstart, self.vl) if d.vm or self.mask_bit(i)]
        return off, slots, active

    def _exec_spm_ld(self, d: isa.Decoded) -> None:
        off, _, active = self._vector_common(d)
        esz = self.sew // 8
        for i in active:
            a = off + i * esz
            w, s = self.slot_of(a)
            e = self._convert(w, s)
            self.v[d.rd][i * esz:(i + 1) * esz] = e.data[a % 64:a % 64 + esz]
        if active:
            self.set_vs(3)
            self.counters["spm_reads"] += 1
            self.counters["spm_lsq_ops"] += 1
        self.vstart = 0

    def _exec_spm_st(self, d: isa.Decoded) -> None:
        off, _, active = self._vector_common(d)
        esz = self.sew // 8
        for i in active:
            a = off + i * esz
            w, s = self.slot_of(a)
            e = self._convert(w, s)
            e.data[a % 64:a % 64 + esz] = self.v[d.rd][i * esz:(i + 1) * esz]
        if active:
            self.counters["spm_writes"] += 1
            self.counters["spm_lsq_ops"] += 1
        self.vstart = 0

    def _bridge_checks(self, op: str, off: int, va: int, access: str) -> Tuple[Tuple[int, int], int]:
        self._check_enable(off)
        if off % self.c.bridge_bytes:
            raise SpmFault("ALIGN", off)
        if va % self.c.bridge_bytes:
            raise SpmFault("ALIGN", va)
        slot = self._check_bounds(off, self.c.bridge_bytes)[0]
        self._check_owner(off, [slot])
        pa = self.translate(va, access)
        if pa is None:
            raise SpmFault("BRIDGE_XLATE", va)
        if not (self.pma_ok(pa, 64) and self.pmp_ok(pa, 64, access, self.priv)):
            raise SpmFault("BACKING_PMP_WRAP", pa)
        if self._bus_fault("get" if access == "r" else "put", pa & ~63, consume=True):
            raise SpmFault("BUS_DENIED_CORRUPT", pa)
        return slot, pa

    def _exec_spm_cp(self, d: isa.Decoded) -> None:
        va, off = self.x[d.rs1], self.x[d.rs2]
        (w, s), pa = self._bridge_checks("spm_cp", off, va, "r")
        data = self.coherent_line(pa)          # non-allocating, non-destructive coherent read
        e = self._convert(w, s)                # installs at commit
        e.data[:] = data
        self.counters["spm_bridge_ops"] += 1
        self.counters["spm_lsq_ops"] += 1
        self.counters["spm_cp"] += 1

    def _exec_spm_wb(self, d: isa.Decoded) -> None:
        off, va = self.x[d.rs1], self.x[d.rs2]
        (w, s), pa = self._bridge_checks("spm_wb", off, va, "w")
        e = self._convert(w, s)                # an unconverted source slot converts (reads zeros)
        data = bytes(e.data)
        self._l1_back_invalidate(pa)           # coherent full-line write: shoot down L1 ...
        self._dram_write(pa, data)             # ... write around normal L2 ways ...
        hit = self._l2_find(pa)                # ... and invalidate any normal-L2 hit after the ack
        if hit is not None:
            del self.l2[hit]
            if hit[1] in self.l2_lru[hit[0]]:
                self.l2_lru[hit[0]].remove(hit[1])
        self.counters["spm_bridge_ops"] += 1
        self.counters["spm_lsq_ops"] += 1
        self.counters["spm_wb"] += 1

    # ------------------------------------------------------------------ observation
    def spm_slots(self) -> Dict[Tuple[int, int], Tuple[int, bytes]]:
        """X_STATE slots: (way, set) -> (owner, data)."""
        return {(w, s): (e.owner, bytes(e.data)) for (s, w), e in sorted(self.l2.items()) if e.state == "X"}

    def spm_read(self, off: int, n: int) -> bytes:
        """Architectural SPM bytes (unconverted slots read as zeros), harness view only."""
        out = bytearray()
        for a in range(off, off + n):
            w, s = self.slot_of(a)
            e = self.l2.get((s, w))
            out.append(e.data[a % 64] if e is not None and e.state == "X" else 0)
        return bytes(out)

    def memory_image(self) -> Dict[int, bytes]:
        lines = set(self.dram) | set(self.l1) | {e.tag for e in self.l2.values() if e.state in ("C", "D")}
        img = {}
        for la in sorted(lines):
            data = self.coherent_line(la)
            if any(data):
                img[la] = data
        return img

    def arch_snapshot(self, include_trap_state: bool = False) -> Dict[str, Any]:
        snap = {
            "x": tuple(self.x), "v": tuple(bytes(r) for r in self.v),
            "vtype": (self.sew, self.lmul, self.vill, self.vta, self.vma), "vl": self.vl,
            "vstart": self.vstart, "vs": self.vs,
            "spm_ctl_rw": (self.enable, self.preserve_default, self.owner_id), "active_ways": self.active_ways,
            "spm_base": self.spm_base, "spm_bound": self.spm_bound, "spm_backing_ptr": self.spm_backing_ptr,
            "satp": self.satp, "medeleg": self.medeleg, "spm_slots": self.spm_slots(),
            "memory": self.memory_image(),
        }
        if include_trap_state:
            snap.update(priv=self.priv, pc=self.pc, faults=self.faults, mepc=self.mepc, mcause=self.mcause,
                        mtval=self.mtval, sepc=self.sepc, scause=self.scause, stval=self.stval,
                        mstatus=self.mstatus)
        return snap

    def micro_snapshot(self) -> Dict[str, Any]:
        return {
            "l2": {k: (e.state, e.tag, e.owner, bytes(e.data)) for k, e in sorted(self.l2.items())},
            "l1": {k: (bytes(v[0]), v[1]) for k, v in self.l1.items()},
            "dram": {k: bytes(v) for k, v in sorted(self.dram.items())},
        }
