"""Flat-memory second implementation of the CacheFlex architectural semantics.

A deliberately different structure from archmodel.py, used as the differential partner of the V-025
fuzzer and of the directed suites:
  * decodes with the registry match/mask table (archmodel decodes with explicit fields);
  * fault checks are an ordered table taken from registry isa.fault_priority;
  * memory is one flat coherent byte store (no L1 / L2 / DRAM hierarchy, no lazy victim handling);
  * SPM is one flat namespace array plus a per-slot owner map (None = unconverted);
  * Sv39 walks the page table on every bridge access (no TLB), so programs must sfence.vma after
    remapping - exactly what the architecture requires for a deterministic result.

Architecturally both models must agree step by step: retire/trap, cause, 64-bit tval, target privilege,
registers, vector registers, CSRs, SPM contents/owners and the coherent memory image.
"""

from typing import Any, Dict, List, Optional, Tuple

from .archmodel import (CAUSE_ILLEGAL, CSR_MEDELEG, CSR_MSTATUS, CSR_SATP, INTERRUPT_BIT, LMUL, M, MASK64,
                        MSTATUS_MPP_SHIFT, MSTATUS_MXR, MSTATUS_SPP, MSTATUS_SUM, MSTATUS_VS_SHIFT, MSTATUS_WMASK,
                        S, STD_DELEGABLE, U, HarnessError, StepResult, Trap)
from .registry import Constants, constants, to_int


class _Fault(Exception):
    def __init__(self, cause: int, tval: int, subcode: Optional[str]):
        Exception.__init__(self, cause)
        self.cause, self.tval, self.subcode = cause, tval, subcode


class FlatModel(object):
    def __init__(self, vlen: int = 512, c: Constants = None):
        self.c = c or constants()
        self.vlen, self.vlenb = vlen, vlen // 8
        mm = self.c.reg["memory_map"]
        dram = next(r for r in mm["regions"] if r["name"] == "DRAM")
        self.dram_lo = to_int(dram["base"])
        self.dram_hi = self.dram_lo + to_int(mm["dram_size_by_environment"]["rtl_sim"])
        self.ns_bytes = self.c.l2_ways * self.c.way_bytes
        self.table = sorted(self.c.instructions.items())
        self.reset()

    def reset(self) -> None:
        self.priv, self.pc = M, 0x8000_0000
        self.x = [0] * 32
        self.v = [bytearray(self.vlenb) for _ in range(32)]
        self.sew, self.lmul, self.vill, self.vta, self.vma, self.vl, self.vstart = 8, "m1", 0, 0, 0, 0, 0
        self.mstatus = 1 << MSTATUS_VS_SHIFT
        self.ctl = {"ENABLE": 0, "PRESERVE_DEFAULT": 0, "OWNER_ID": 0, "FAULTS": 0}
        self.ways = 0
        self.base = self.bound = self.backing = 0
        self.medeleg = self.satp = 0
        self.mtvec, self.stvec = 0x8000_0100, 0x8000_0200
        self.mepc = self.sepc = self.mcause = self.scause = self.mtval = self.stval = 0
        self.spm = bytearray(self.ns_bytes)
        self.owner = {}            # slot index -> owner id (converted slots only)
        self.mem = {}              # line PA -> bytearray(64), flat coherent memory
        self.pmp = None
        self.bus = {}              # line PA -> [kind, ops, count]

    # ---------------------------------------------------------------- harness API (mirrors ArchModel)
    def set_vtype(self, sew=8, lmul="m1", avl=None, vta=0, vma=0) -> int:
        num, den = LMUL[lmul]
        self.sew, self.lmul, self.vta, self.vma = sew, lmul, vta, vma
        if sew not in (8, 16, 32, 64) or (den > 1 and sew * den > 64):
            self.vill, self.vl = 1, 0
            return 0
        self.vill = 0
        vlmax = (self.vlen // sew) * num // den
        self.vl = vlmax if avl is None else min(avl, vlmax)
        self.vstart = 0
        return self.vl

    def set_pmp(self, entries) -> None:
        self.pmp = None if entries is None else list(entries)

    def inject_bus_fault(self, pa, kind="denied", ops=("get", "put", "probe"), count=None) -> None:
        self.bus[pa - pa % 64] = [kind, tuple(ops), count]

    def interrupt(self, code: int = 5, to_priv: int = S) -> None:
        if to_priv != S:
            raise HarnessError("flat model interrupts target S-mode")
        self.sepc, self.scause, self.stval = self.pc, INTERRUPT_BIT | code, 0
        self.mstatus = (self.mstatus & ~MSTATUS_SPP) | (MSTATUS_SPP if self.priv == S else 0)
        self.priv, self.pc = S, self.stvec

    def xret(self, to_priv: int, pc: int) -> None:
        self.priv, self.pc = to_priv, pc

    def _line(self, la: int) -> bytearray:
        if la not in self.mem:
            self.mem[la] = bytearray(64)
        return self.mem[la]

    def coherent_read(self, pa: int, n: int) -> bytes:
        return bytes(self._line((pa + i) - (pa + i) % 64)[(pa + i) % 64] for i in range(n))

    def phys_store(self, pa: int, data: bytes) -> None:
        for i, b in enumerate(data):
            self._line((pa + i) - (pa + i) % 64)[(pa + i) % 64] = b

    def phys_load(self, pa: int, n: int) -> bytes:
        return self.coherent_read(pa, n)

    dram_poke = phys_store

    def mem_store(self, va: int, data: bytes) -> None:
        pa = self._xlate(va, "w")
        if pa is None or not self._pmp(pa, len(data), "w", self.priv) or not self._pma(pa, len(data)):
            raise HarnessError("core access fault")
        self.phys_store(pa, data)

    def mem_load(self, va: int, n: int) -> bytes:
        pa = self._xlate(va, "r")
        if pa is None or not self._pmp(pa, n, "r", self.priv) or not self._pma(pa, n):
            raise HarnessError("core access fault")
        return self.phys_load(pa, n)

    def csr_set(self, name: str, value: int) -> None:
        self._csr_rmw(name, "w", value)

    def spm_read(self, off: int, n: int) -> bytes:
        return bytes(self.spm[off + i] if (off + i) // 64 in self.owner else 0 for i in range(n))

    def spm_slots(self) -> Dict[Tuple[int, int], Tuple[int, bytes]]:
        out = {}
        for idx in sorted(self.owner):
            off = idx * 64
            out[(off // self.c.way_bytes, (off % self.c.way_bytes) // 64)] = (self.owner[idx],
                                                                               bytes(self.spm[off:off + 64]))
        return out

    def memory_image(self) -> Dict[int, bytes]:
        return {la: bytes(d) for la, d in sorted(self.mem.items()) if any(d)}

    def spm_ctl_value(self) -> int:
        return (self.ctl["ENABLE"] | (self.ways << 1) | (self.ctl["PRESERVE_DEFAULT"] << 9)
                | (self.ctl["OWNER_ID"] << 16) | (self.ctl["FAULTS"] << 32))

    def arch_snapshot(self, include_trap_state: bool = False) -> Dict[str, Any]:
        snap = {
            "x": tuple(self.x), "v": tuple(bytes(r) for r in self.v),
            "vtype": (self.sew, self.lmul, self.vill, self.vta, self.vma), "vl": self.vl,
            "vstart": self.vstart, "vs": (self.mstatus >> MSTATUS_VS_SHIFT) & 3,
            "spm_ctl_rw": (self.ctl["ENABLE"], self.ctl["PRESERVE_DEFAULT"], self.ctl["OWNER_ID"]),
            "active_ways": self.ways, "spm_base": self.base, "spm_bound": self.bound,
            "spm_backing_ptr": self.backing, "satp": self.satp, "medeleg": self.medeleg,
            "spm_slots": self.spm_slots(), "memory": self.memory_image(),
        }
        if include_trap_state:
            snap.update(priv=self.priv, pc=self.pc, faults=self.ctl["FAULTS"], mepc=self.mepc,
                        mcause=self.mcause, mtval=self.mtval, sepc=self.sepc, scause=self.scause,
                        stval=self.stval, mstatus=self.mstatus)
        return snap

    # ---------------------------------------------------------------- checks
    def _pma(self, pa: int, n: int) -> bool:
        return self.dram_lo <= pa and pa + n <= self.dram_hi

    def _pmp(self, pa: int, n: int, acc: str, priv: int) -> bool:
        if priv == M or self.pmp is None:
            return True
        for base, length, perms in self.pmp:
            if base <= pa < base + length:
                return pa + n <= base + length and acc in perms
        return False

    def _busf(self, op: str, la: int) -> bool:
        f = self.bus.get(la)
        if f is None or op not in f[1] or f[2] == 0:
            return False
        if f[2] is not None:
            f[2] -= 1
        return True

    def _xlate(self, va: int, acc: str) -> Optional[int]:
        if self.priv == M or (self.satp >> 60) == 0:
            return va
        if (va >> 38) not in (0, (1 << 26) - 1):
            return None
        table = (self.satp & ((1 << 44) - 1)) << 12
        for level in (2, 1, 0):
            pte_pa = table + ((va >> (12 + 9 * level)) & 511) * 8
            if not self._pma(pte_pa, 8):
                return None
            pte = int.from_bytes(self.coherent_read(pte_pa, 8), "little")
            flags = pte & 0xFF
            ppn = pte >> 10 & ((1 << 44) - 1)
            if not flags & 1 or (flags & 0b110) == 0b100:
                return None
            if not flags & 0b1010:
                table = ppn << 12
                continue
            if ppn % (1 << (9 * level)):
                return None
            r, w, xx, u, a, d = (flags >> 1) & 1, (flags >> 2) & 1, (flags >> 3) & 1, (flags >> 4) & 1, \
                (flags >> 6) & 1, (flags >> 7) & 1
            readable = r or (xx and self.mstatus & MSTATUS_MXR)
            if (acc == "r" and not readable) or (acc == "w" and not (w and r)):
                return None
            if (self.priv == U and not u) or (self.priv == S and u and not self.mstatus & MSTATUS_SUM):
                return None
            if not a or (acc == "w" and not d):
                return None
            span = 1 << (12 + 9 * level)
            return (ppn << 12) - (ppn << 12) % span + va % span
        return None

    def _tval(self, sub: str, op: str, operand: int) -> int:
        return (self.c.fault_codes[sub] << 56) | (self.c.op_ids[op] << 52) | (operand % (1 << 48))

    def _spm_fault(self, sub: str, op: str, operand: int) -> _Fault:
        return _Fault(self.c.spm_fault_cause, self._tval(sub, op, operand & MASK64), sub)

    # ---------------------------------------------------------------- decode (match / mask table)
    def _match(self, word: int) -> Optional[str]:
        hits = [name for name, ins in self.table if word & ins["mask"] == ins["match"]]
        return hits[0] if len(hits) == 1 else None

    # ---------------------------------------------------------------- step
    def step(self, word: int) -> StepResult:
        word &= 0xFFFFFFFF
        opc = word & 0x7F
        name = "illegal"
        try:
            if opc in (self.c.opcodes["custom-0"], self.c.opcodes["custom-1"]):
                name = self._match(word) or "illegal"
                if name == "illegal" or (name == "spm_ld" and not word >> 25 & 1 and not word >> 7 & 31):
                    raise _Fault(CAUSE_ILLEGAL, word, None)
                getattr(self, "_" + name)(word, name)
            elif opc == 0x73 and (word >> 12) & 7 in (1, 2, 3, 5, 6, 7):
                name = ("", "csrrw", "csrrs", "csrrc", "", "csrrwi", "csrrsi", "csrrci")[(word >> 12) & 7]
                self._csr_insn(word)
            elif opc == 0x73 and (word >> 25) == 9 and (word >> 12) & 7 == 0 and (word >> 7) & 31 == 0:
                name = "sfence.vma"
                if self.priv == U:
                    raise _Fault(CAUSE_ILLEGAL, word, None)
            else:
                raise HarnessError("not modeled: 0x%08x" % word)
        except _Fault as f:
            return StepResult(name, False, self._take(f, name))
        self.pc = (self.pc + 4) & MASK64
        return StepResult(name, True, None)

    def _take(self, f: _Fault, name: str) -> Trap:
        if f.subcode is not None:
            self.ctl["FAULTS"] |= 1 << (self.c.fault_codes[f.subcode] - 1)
        epc = self.pc
        if self.priv != M and self.medeleg >> f.cause & 1:
            self.mstatus = (self.mstatus & ~MSTATUS_SPP) | (MSTATUS_SPP if self.priv == S else 0)
            self.sepc, self.scause, self.stval, self.priv, self.pc = epc, f.cause, f.tval, S, self.stvec
        else:
            self.mstatus = (self.mstatus & ~(3 << MSTATUS_MPP_SHIFT)) | (self.priv << MSTATUS_MPP_SHIFT)
            self.mepc, self.mcause, self.mtval, self.priv, self.pc = epc, f.cause, f.tval, M, self.mtvec
        return Trap(f.cause, f.tval, epc, self.priv, f.subcode, name)

    # ---------------------------------------------------------------- CSRs
    _CSR_NAMES = {0x5C0: "spm_ctl", 0x5C1: "spm_base", 0x5C2: "spm_bound", 0x5C3: "spm_backing_ptr",
                  0x5C4: "spm_status", CSR_MEDELEG: "medeleg", CSR_SATP: "satp", CSR_MSTATUS: "mstatus",
                  0x100: "sstatus", 0x105: "stvec", 0x141: "sepc", 0x142: "scause", 0x143: "stval",
                  0x305: "mtvec", 0x341: "mepc", 0x342: "mcause", 0x343: "mtval"}

    def _csr_value(self, name: str) -> int:
        if name == "spm_ctl":
            return self.spm_ctl_value()
        if name == "spm_status":
            sc = self.c.status_const
            return (self.vlenb | (sc["MAX_WAYS"] << 16) | (self.ways << 24) | (sc["ISA_VER"] << 40)
                    | (sc["NUM_SETS_LOG2"] << 56))
        if name == "sstatus":
            return self.mstatus & (MSTATUS_SPP | (3 << MSTATUS_VS_SHIFT) | MSTATUS_SUM | MSTATUS_MXR)
        return getattr(self, {"spm_base": "base", "spm_bound": "bound", "spm_backing_ptr": "backing"}.get(name, name))

    def _csr_rmw(self, name: str, kind: str, val: int) -> None:
        def merge(old, v):
            return v if kind == "w" else (old | v if kind == "s" else old & ~v)
        val &= MASK64
        if name == "spm_ctl":
            self.ctl["ENABLE"] = merge(self.ctl["ENABLE"], val & 1) & 1
            self.ctl["PRESERVE_DEFAULT"] = merge(self.ctl["PRESERVE_DEFAULT"], (val >> 9) & 1) & 1
            self.ctl["OWNER_ID"] = merge(self.ctl["OWNER_ID"], (val >> 16) & 0xFFFF) & 0xFFFF
            if kind != "s":
                self.ctl["FAULTS"] &= ~((val >> 32) & 0xFF)
        elif name in ("spm_base", "spm_bound"):
            attr = "base" if name == "spm_base" else "bound"
            setattr(self, attr, merge(getattr(self, attr), val) & MASK64 & ~0x3F)
        elif name == "spm_backing_ptr":
            self.backing = merge(self.backing, val) & MASK64
        elif name == "medeleg":
            allowed = sum(1 << b for b in STD_DELEGABLE) | (1 << self.c.spm_fault_cause)
            self.medeleg = merge(self.medeleg, val) & allowed
        elif name in ("mstatus", "sstatus"):
            wm = MSTATUS_WMASK if name == "mstatus" else (MSTATUS_SPP | (3 << MSTATUS_VS_SHIFT) | MSTATUS_SUM
                                                          | MSTATUS_MXR)
            self.mstatus = (self.mstatus & ~wm) | (merge(self.mstatus & wm, val) & wm)
        elif name == "satp":
            new = merge(self.satp, val) & MASK64
            if new >> 60 in (0, 8):
                self.satp = new
        elif name in ("mepc", "sepc"):
            setattr(self, name, merge(getattr(self, name), val) & MASK64 & ~1)
        elif name in ("stvec", "scause", "stval", "mtvec", "mcause", "mtval"):
            setattr(self, name, merge(getattr(self, name), val) & MASK64)
        else:
            raise HarnessError(name)

    def _csr_insn(self, word: int) -> None:
        addr, rd, rs1, f3 = word >> 20, (word >> 7) & 31, (word >> 15) & 31, (word >> 12) & 7
        name = self._CSR_NAMES.get(addr)
        if name is None:
            raise HarnessError("csr 0x%x not modeled" % addr)
        if self.priv < (addr >> 8) & 3:
            raise _Fault(CAUSE_ILLEGAL, word, None)
        kind = {1: "w", 2: "s", 3: "c", 5: "w", 6: "s", 7: "c"}[f3]
        operand = rs1 if f3 >= 5 else self.x[rs1]
        does_write = kind == "w" or rs1 != 0
        if does_write and name == "spm_status":
            raise _Fault(CAUSE_ILLEGAL, word, None)
        old = self._csr_value(name)
        if does_write:
            self._csr_rmw(name, kind, operand)
        if rd:
            self.x[rd] = old & MASK64

    # ---------------------------------------------------------------- CacheFlex ops
    def _w(self, word: int, field: str) -> int:
        return {"rd": (word >> 7) & 31, "rs1": (word >> 15) & 31, "rs2": (word >> 20) & 31, "vm": (word >> 25) & 1}[field]

    def _setx(self, r: int, val: int) -> None:
        if r:
            self.x[r] = val & MASK64

    def _priv_s(self, word: int) -> None:
        if self.priv == U:
            raise _Fault(CAUSE_ILLEGAL, word, None)

    def _spm_config(self, word: int, op: str) -> None:
        self._priv_s(word)
        sel = self.x[self._w(word, "rs1")]
        if sel > 3:
            raise self._spm_fault("ILLEGAL_BITMAP_SELECTOR", op, sel)
        self._csr_rmw(("spm_ctl", "spm_base", "spm_bound", "spm_backing_ptr")[sel], "w", self.x[self._w(word, "rs2")])

    def _spm_allocate(self, word: int, op: str) -> None:
        self._priv_s(word)
        val = self.x[self._w(word, "rs1")]
        if val > 0xFF or val == 0:
            raise self._spm_fault("ILLEGAL_BITMAP_SELECTOR", op, val)
        if val & self.ways or bin(self.ways | val).count("1") > self.c.max_spm_ways:
            raise self._spm_fault("CAPACITY_BUSY", op, val)
        self.ways |= val
        self._setx(self._w(word, "rd"), self.ways)

    def _spm_deallocate(self, word: int, op: str) -> None:
        self._priv_s(word)
        val = self.x[self._w(word, "rs1")]
        sel = val & 0xFF
        if val >= 1 << 9 or sel == 0 or sel & ~self.ways:
            raise self._spm_fault("ILLEGAL_BITMAP_SELECTOR", op, val)
        ways = [w for w in range(8) if sel >> w & 1]
        wb = self.c.way_bytes
        if val >> 8 & 1:
            ptr, size = self.backing, len(ways) * wb
            if ptr % 4096 or ptr + size > 1 << 64:
                raise self._spm_fault("BACKING_PMP_WRAP", op, ptr)
            bad = [p for p in range(ptr, ptr + size, 4096) if not (self._pma(p, 4096) and self._pmp(p, 4096, "w", S))]
            if bad:
                raise self._spm_fault("BACKING_PMP_WRAP", op, bad[0])
            for la in sorted(self.bus):
                if ptr <= la < ptr + size and self._busf("probe", la):
                    raise self._spm_fault("BUS_DENIED_CORRUPT", op, la)
            for k, w in enumerate(ways):
                for s in range(wb // 64):
                    idx = (w * wb + s * 64) // 64
                    if self.owner.get(idx) == self.ctl["OWNER_ID"]:
                        pa = ptr + k * wb + s * 64
                        if self._busf("put", pa):
                            raise self._spm_fault("BUS_DENIED_CORRUPT", op, pa)
                        self.phys_store(pa, bytes(self.spm[idx * 64:idx * 64 + 64]))
        for w in ways:
            for idx in range(w * wb // 64, (w + 1) * wb // 64):
                if idx in self.owner:
                    del self.owner[idx]
                    self.spm[idx * 64:idx * 64 + 64] = bytes(64)
        self.ways &= ~sel
        self._setx(self._w(word, "rd"), self.ways)

    def _span_checks(self, op: str, off: int, span: int, align: int) -> List[int]:
        """Registry fault order after decode: ENABLE, ALIGN, BOUNDS/allocation, owner (read-only)."""
        if not self.ctl["ENABLE"]:
            raise self._spm_fault("OWNER_DISABLED", op, off)
        if off % align:
            raise self._spm_fault("ALIGN", op, off)
        return self._bounds_owner(op, off, span)

    def _bounds_owner(self, op: str, off: int, span: int) -> List[int]:
        if not (self.base <= off and off + span <= self.bound and off + span <= self.ns_bytes):
            raise self._spm_fault("BOUNDS", op, off)
        idxs = list(range(off // 64, (off + span - 1) // 64 + 1))
        if any(not self.ways >> (i * 64 // self.c.way_bytes) & 1 for i in idxs):
            raise self._spm_fault("BOUNDS", op, off)
        if any(i in self.owner and self.owner[i] != self.ctl["OWNER_ID"] for i in idxs):
            raise self._spm_fault("OWNER_DISABLED", op, off)
        return idxs

    def _touch(self, idx: int) -> None:
        if idx not in self.owner:  # lazy conversion with deterministic zeroing
            self.owner[idx] = self.ctl["OWNER_ID"]
            self.spm[idx * 64:idx * 64 + 64] = bytes(64)

    def _vec(self, word: int, op: str):
        if (self.mstatus >> MSTATUS_VS_SHIFT) & 3 == 0 or self.vill or LMUL[self.lmul][0] > 1:
            raise _Fault(CAUSE_ILLEGAL, word, None)
        off = self.x[self._w(word, "rs1")]
        self._span_checks(op, off, self.vlenb, self.vlenb)
        vm = self._w(word, "vm")
        esz = self.sew // 8
        act = [i for i in range(self.vstart, self.vl) if vm or (self.v[0][i >> 3] >> (i & 7)) & 1]
        return off, esz, act

    def _spm_ld(self, word: int, op: str) -> None:
        off, esz, act = self._vec(word, op)
        vd = self._w(word, "rd")
        for i in act:
            a = off + i * esz
            self._touch(a // 64)
            self.v[vd][i * esz:(i + 1) * esz] = self.spm[a:a + esz]
        if act:
            self.mstatus |= 3 << MSTATUS_VS_SHIFT
        self.vstart = 0

    def _spm_st(self, word: int, op: str) -> None:
        off, esz, act = self._vec(word, op)
        vs3 = self._w(word, "rd")
        for i in act:
            a = off + i * esz
            self._touch(a // 64)
            self.spm[a:a + esz] = self.v[vs3][i * esz:(i + 1) * esz]
        self.vstart = 0

    def _bridge(self, word: int, op: str, off: int, va: int, acc: str) -> Tuple[int, int]:
        if not self.ctl["ENABLE"]:
            raise self._spm_fault("OWNER_DISABLED", op, off)
        for operand in (off, va):
            if operand % 64:
                raise self._spm_fault("ALIGN", op, operand)
        idx = self._bounds_owner(op, off, 64)[0]
        pa = self._xlate(va, acc)
        if pa is None:
            raise self._spm_fault("BRIDGE_XLATE", op, va)
        if not (self._pma(pa, 64) and self._pmp(pa, 64, acc, self.priv)):
            raise self._spm_fault("BACKING_PMP_WRAP", op, pa)
        if self._busf("get" if acc == "r" else "put", pa):
            raise self._spm_fault("BUS_DENIED_CORRUPT", op, pa)
        return idx, pa

    def _spm_cp(self, word: int, op: str) -> None:
        idx, pa = self._bridge(word, op, self.x[self._w(word, "rs2")], self.x[self._w(word, "rs1")], "r")
        data = self.coherent_read(pa, 64)
        self._touch(idx)
        self.spm[idx * 64:idx * 64 + 64] = data

    def _spm_wb(self, word: int, op: str) -> None:
        idx, pa = self._bridge(word, op, self.x[self._w(word, "rs1")], self.x[self._w(word, "rs2")], "w")
        self._touch(idx)
        self.phys_store(pa, bytes(self.spm[idx * 64:idx * 64 + 64]))
