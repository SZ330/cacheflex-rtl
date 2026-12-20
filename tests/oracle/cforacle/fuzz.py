"""V-025 cf_fuzz: seeded randomized differential fuzzer with cache hammer and timer-IRQ preemption.

A seed and a VLEN fully determine an *action stream* (JSON-serialisable dicts).  The stream is generated
online against the SIM-003 oracle (archmodel.ArchModel), so every action carries the oracle's expected
observation ("expect"); any device under test (the flat second model here, the RTL harness later)
replays the stream and must match every step identically:

  insn   execute one encoded instruction  -> retired / cause / 64-bit tval / target privilege
  ld     coherent core load               -> bytes
  st     coherent core store, setx / setv / vtype / vstart / priv / ret / irq harness state changes
  bus    TileLink denied/corrupt injection, pte / sfence Sv39 remaps, check (full snapshot compare)

Stream content (VERIFICATION_SPEC.md V-025): alloc / dealloc (discard and preserve, legal and illegal
bitmaps), spm_cp / spm_wb (aligned, misaligned, faulting, remapped, PMA, bus-faulted), spm_ld / spm_st
with random SEW / LMUL (incl. illegal), masks, tails, vl == 0, vstart != 0 (incl. vstart*SEW >= 32 B),
CSR read-modify-writes incl. W1C FAULTS, strict-decode corruptions, privilege violations, cache-hammer
traffic aliasing the SPM sets, and timer interrupts whose S-mode handler performs the OSK-012 context
switch (retain or spill + refill) between two owners.  The generator also checks the oracle-independent
isolation property after each restore: a thread's SPM window reads back exactly as it was saved.
"""

import json
import random
from typing import Any, Callable, Dict, List, Optional, Tuple

from . import isa
from .archmodel import ArchModel, HarnessError, M, S, U
from .registry import VLENS, constants

DRAM = 0x8000_0000
USER_PA = 0x8100_0000        # 16 user pages
ALT_PA = 0x8110_0000         # remap targets
PT_ROOT, PT_L1, PT_L0 = 0x8200_0000, 0x8200_1000, 0x8200_2000
BACKING = {0: 0x8400_0000, 1: 0x8480_0000}
HAMMER_PA = 0x8800_0000
USER_VA = 0x1000_0000
N_USER_PAGES = 16
MMIO_PA = 0x0200_0000        # CLINT: PMA violation for bridges
PTE_V, PTE_R, PTE_W, PTE_X, PTE_U, PTE_G, PTE_A, PTE_D = 1, 2, 4, 8, 16, 32, 64, 128
SEWS = (8, 16, 32, 64)
LMULS = ("mf8", "mf4", "mf2", "m1", "m1", "m1", "m1", "m1", "m2")
FRAC_MAX_SEW = {"mf8": 8, "mf4": 16, "mf2": 32}
REG_OFF, REG_VA, REG_AUX, REG_RD = 10, 11, 12, 7


def _pte(ppn: int, flags: int) -> int:
    return (ppn << 10) | flags


class Thread(object):
    def __init__(self, tid: int, owner: int, ways: int, base: int, bound: int, backing: int):
        self.tid, self.owner, self.ways, self.base, self.bound, self.backing = tid, owner, ways, base, bound, backing
        self.enable, self.pd = 1, 1
        self.spilled = False
        self.saved_window = None   # bytes of [base, bound) at save time
        self.latched_faults = 0

    def window_slots(self):
        return list(range(self.base, self.bound, 64))


class Fuzzer(object):
    def __init__(self, seed: int, vlen: int, n_ops: int = 200, sv39: Optional[bool] = None,
                 irq_rate: float = 0.03, hammer_rate: float = 0.12):
        self.seed, self.vlen, self.n_ops = seed, vlen, n_ops
        self.rng = random.Random((seed << 16) ^ vlen)
        self.c = constants()
        self.m = ArchModel(vlen, self.c)
        self.vlenb = vlen // 8
        self.sv39 = self.rng.random() < 0.5 if sv39 is None else sv39
        self.irq_rate, self.hammer_rate = irq_rate, hammer_rate
        self.actions: List[Dict[str, Any]] = []
        self.violations: List[str] = []
        self.user_pc = 0x1000
        self.mapped = {}           # user VA page index -> (PA page, flags)
        self.stats = {"insn": 0, "traps": 0, "irqs": 0, "spills": 0, "retains": 0, "remaps": 0,
                      "hammer": 0, "bus_faults": 0}

    # ----------------------------------------------------------- action emission (applies to oracle)
    def emit(self, a: Dict[str, Any]) -> Dict[str, Any]:
        a["expect"] = apply_action(self.m, a)
        self.actions.append(a)
        return a

    def insn(self, word: int, regs: Optional[Dict[int, int]] = None) -> Dict[str, Any]:
        for r, v in (regs or {}).items():
            self.emit({"op": "setx", "r": r, "v": v & ((1 << 64) - 1)})
        a = self.emit({"op": "insn", "w": word})
        self.stats["insn"] += 1
        return a["expect"]

    def csrw(self, csr: str, value: int) -> Dict[str, Any]:
        return self.insn(isa.csr_op("csrrw", 0, self.c.csr_addr.get(csr, _STD_CSR.get(csr)), REG_AUX),
                         {REG_AUX: value})

    def user_insn(self, word: int, regs: Optional[Dict[int, int]] = None) -> Dict[str, Any]:
        """Execute in U-mode; on a trap the harness handler records it and returns to U-mode."""
        e = self.insn(word, regs)
        if not e["retired"]:
            self.stats["traps"] += 1
            self.emit({"op": "ret", "p": U, "pc": self.user_pc + 4})
        self.user_pc += 4
        return e

    # ----------------------------------------------------------- setup
    def setup(self) -> None:
        r = self.rng
        self.emit({"op": "priv", "p": M, "pc": DRAM})
        self.csrw("mstatus", (1 << 9) | ((1 << 18) if r.random() < 0.3 else 0))
        deleg = (1 << self.c.spm_fault_cause) | (1 << 2) if r.random() < 0.7 else 0
        self.csrw("medeleg", deleg)
        if self.sv39:
            self._build_page_tables()
        self.emit({"op": "priv", "p": S, "pc": DRAM + 0x1000})
        # two owners with disjoint contiguous ways and small windows (some straddle a way boundary)
        free = list(range(8))
        self.threads = []
        for tid in (0, 1):
            nways = r.choice((1, 1, 2, 3))
            start = r.choice([w for w in free if all((w + i) in free for i in range(nways))
                              and w + nways <= 8] or [free[0]])
            ways = 0
            for i in range(nways):
                ways |= 1 << (start + i)
                free.remove(start + i)
            way_bytes = self.c.way_bytes
            span = way_bytes * nways
            nslots = r.choice((4, 8, 12, 16, 24))
            if nways > 1 and r.random() < 0.5:     # straddle the first way boundary (bank boundary)
                first = start * way_bytes + way_bytes - (nslots // 2) * 64
            else:
                first = start * way_bytes + r.randrange(0, span - nslots * 64 + 1, 256)
            first -= first % 256
            owner = r.randrange(1, 0xFFFF)
            self.threads.append(Thread(tid, owner, ways, first, first + nslots * 64, BACKING[tid]))
        if self.threads[0].owner == self.threads[1].owner:
            self.threads[1].owner ^= 0x5A5A
        # Pre-allocation traffic: fill every way of the window sets (some lines dirty) so that lazy
        # conversion meets clean and dirty resident victims (V-005 / V-006).
        for t in self.threads:
            for off in t.window_slots():
                s = (off % self.c.way_bytes) // 64
                for j in range(10):
                    pa = HAMMER_PA + j * self.c.way_bytes + s * 64
                    if r.random() < 0.5:
                        self.emit({"op": "st", "pa": pa, "hex": bytes(r.randrange(256) for _ in range(8)).hex()})
                    else:
                        self.emit({"op": "ld", "pa": pa, "n": 8})
        for t in self.threads:
            self.insn(isa.spm_allocate(REG_RD, REG_AUX), {REG_AUX: t.ways})
        self.cur = self.threads[0]
        self._install(self.cur)
        self.emit({"op": "priv", "p": U, "pc": self.user_pc})

    def _build_page_tables(self) -> None:
        r = self.rng
        st = lambda pa, val: self.emit({"op": "st", "pa": pa, "hex": val.to_bytes(8, "little").hex()})
        # gigapage identity map of DRAM for S-mode (kernel / backing buffers), global
        st(PT_ROOT + 2 * 8, _pte(DRAM >> 12, PTE_V | PTE_R | PTE_W | PTE_A | PTE_D | PTE_G))
        st(PT_ROOT + 0 * 8, _pte(PT_L1 >> 12, PTE_V))
        st(PT_L1 + ((USER_VA >> 21) & 511) * 8, _pte(PT_L0 >> 12, PTE_V))
        for i in range(N_USER_PAGES):
            roll = r.random()
            flags = PTE_V | PTE_R | PTE_W | PTE_U | PTE_A | PTE_D
            if roll < 0.08:
                flags = 0                                        # unmapped
            elif roll < 0.14:
                flags &= ~PTE_W                                  # read-only (spm_wb faults)
            elif roll < 0.18:
                flags &= ~PTE_D                                  # Svade dirty fault on write
            self.mapped[i] = (USER_PA + i * 4096, flags)
            st(PT_L0 + (((USER_VA >> 12) + i) & 511) * 8, _pte((USER_PA >> 12) + i, flags))
        asid = r.randrange(1, 0xFFFF)
        self.csrw("satp", (8 << 60) | (asid << 44) | (PT_ROOT >> 12))

    def _install(self, t: Thread) -> None:
        self.csrw("spm_base", t.base)
        self.csrw("spm_bound", t.bound)
        self.csrw("spm_backing_ptr", t.backing)
        self.csrw("spm_ctl", t.enable | (t.pd << 9) | (t.owner << 16))

    # ----------------------------------------------------------- address choices
    def _spm_off(self, align: int) -> int:
        r, t = self.rng, self.cur
        roll = r.random()
        if roll < 0.80:
            cands = [o for o in range(t.base, t.bound, align) if o + max(align, 64) <= t.bound]
            if cands:
                return r.choice(cands if r.random() < 0.7 else [cands[0], cands[-1]])
        if roll < 0.85:
            return t.base + r.randrange(1, align if align > 1 else 64)
        if roll < 0.90:
            return t.bound - (align // 2 if align > 64 else 0)          # crosses the upper bound
        if roll < 0.95:
            other = self.threads[1 - t.tid]
            return other.base                                           # other owner / outside window
        return r.choice((0, (1 << 64) - 64, 8 * self.c.way_bytes))

    def _reg_va(self) -> int:
        r = self.rng
        roll = r.random()
        page = r.randrange(N_USER_PAGES)
        line = r.randrange(64) * 64
        if roll < 0.04:
            return (USER_VA if self.sv39 else USER_PA) + page * 4096 + line + r.choice((8, 32))
        if roll < 0.07:
            return MMIO_PA
        if roll < 0.09 and self.sv39:
            return USER_VA + (N_USER_PAGES + 3) * 4096                   # unmapped
        if roll < 0.10 and self.sv39:
            return 1 << 40                                               # non-canonical Sv39 VA
        return (USER_VA if self.sv39 else USER_PA) + page * 4096 + line

    # ----------------------------------------------------------- op generators
    def gen_vector(self, store: bool) -> None:
        r = self.rng
        lmul = r.choice(LMULS)
        sews = [w for w in SEWS if w <= FRAC_MAX_SEW.get(lmul, 64)] if r.random() < 0.9 else SEWS
        sew = r.choice(sews)
        vlmax_guess = max(1, self.vlen // sew)
        avl = r.choice((0, 1, r.randrange(1, vlmax_guess + 1), vlmax_guess, vlmax_guess + 3))
        self.emit({"op": "vtype", "sew": sew, "lmul": lmul, "avl": avl, "vta": r.randrange(2), "vma": r.randrange(2)})
        if r.random() < 0.04:
            self.emit({"op": "vill"})
        vl = self.m.vl
        if r.random() < 0.4 and vl:
            esz = sew // 8
            choices = [r.randrange(0, vl + 1), vl, vl + 1]
            big = [i for i in range(vl) if i * esz >= 32]                # vstart * SEW >= 32 B
            if big:
                choices.append(r.choice(big))
            self.emit({"op": "vstart", "v": r.choice(choices)})
        vm = 1 if r.random() < 0.6 else 0
        if not vm:
            self.emit({"op": "setv", "r": 0, "hex": bytes(r.randrange(256) for _ in range(self.vlenb)).hex()})
        reg = r.randrange(1, 32) if r.random() < 0.95 else 0
        if store:
            self.emit({"op": "setv", "r": reg, "hex": bytes(r.randrange(256) for _ in range(self.vlenb)).hex()})
        off = self._spm_off(self.vlenb)
        word = isa.spm_st(reg, REG_OFF, vm) if store else isa.spm_ld(reg, REG_OFF, vm)
        self.user_insn(word, {REG_OFF: off})

    def gen_bridge(self, cp: bool) -> None:
        off, va = self._spm_off(64), self._reg_va()
        if self.rng.random() < 0.03:
            pa = va if not self.sv39 else self.m.translate(va, "r", U, fill=False)
            if pa is not None:
                self.emit({"op": "bus", "pa": pa, "kind": self.rng.choice(("denied", "corrupt")),
                           "ops": ["get"] if cp else ["put"], "count": 1})
                self.stats["bus_faults"] += 1
        word = isa.spm_cp(REG_VA, REG_OFF) if cp else isa.spm_wb(REG_OFF, REG_VA)
        self.user_insn(word, {REG_OFF: off, REG_VA: va})

    def gen_hammer(self) -> None:
        """Cache-hammer: core traffic on lines that alias the L2 sets of the SPM windows, plus lines
        that bridges read and write."""
        r = self.rng
        self.stats["hammer"] += 1
        for _ in range(r.randrange(1, 6)):
            if r.random() < 0.7:
                off = r.choice(r.choice(self.threads).window_slots())
                s = (off % self.c.way_bytes) // 64
                pa = HAMMER_PA + r.randrange(16) * self.c.way_bytes + s * 64 + r.choice((0, 8, 56))
            else:
                pa = USER_PA + r.randrange(N_USER_PAGES) * 4096 + r.randrange(64) * 64
            if r.random() < 0.5:
                self.emit({"op": "st", "pa": pa, "hex": bytes(r.randrange(256) for _ in range(8)).hex()})
            else:
                self.emit({"op": "ld", "pa": pa, "n": 8})

    def gen_mgmt_user(self) -> None:
        r = self.rng
        op = r.choice(("spm_config", "spm_allocate", "spm_deallocate"))
        if op == "spm_config":
            self.user_insn(isa.spm_config(REG_AUX, REG_VA), {REG_AUX: r.randrange(6), REG_VA: r.getrandbits(64)})
        else:
            self.user_insn(isa.encode(op, rd=REG_RD, rs1=REG_AUX), {REG_AUX: r.randrange(1, 0x1FF)})

    def gen_mgmt_s(self) -> None:
        """S-mode management attempts that must trap atomically (V-001): way bitmaps with reserved bits,
        empty, already-active or capacity-exceeding masks, deallocation of inactive ways, spm_config
        selectors >= 4, and idempotent legal spm_config rewrites of the live window."""
        r, t = self.rng, self.cur
        self.emit({"op": "priv", "p": S, "pc": DRAM + 0x5000})
        roll = r.random()
        active = self.m.active_ways
        if roll < 0.25:
            val = r.choice((0, 1 << r.randrange(8, 64), active & -active or 1, 0xFF, active | 0x100))
            self.insn(isa.spm_allocate(REG_RD, REG_AUX), {REG_AUX: val})
        elif roll < 0.5:
            inactive = 0xFF & ~active
            val = r.choice((0, 1 << r.randrange(9, 64), inactive & -inactive or 0x200, t.ways | (1 << 9)))
            self.insn(isa.spm_deallocate(REG_RD, REG_AUX), {REG_AUX: val})
        elif roll < 0.75:
            self.insn(isa.spm_config(REG_AUX, REG_VA), {REG_AUX: r.choice((4, 5, 255, 1 << 63)),
                                                       REG_VA: r.getrandbits(64)})
        else:
            sel = r.randrange(4)
            val = (t.enable | (t.pd << 9) | (t.owner << 16), t.base, t.bound, t.backing)[sel]
            self.insn(isa.spm_config(REG_AUX, REG_VA), {REG_AUX: sel, REG_VA: val})
        self.emit({"op": "priv", "p": U, "pc": self.user_pc})

    def gen_illegal(self) -> None:
        r = self.rng
        op = r.choice(isa.CF_OPS)
        word = isa.encode(op, rd=r.randrange(1, 32), rs1=r.randrange(32), rs2=r.randrange(32), c=self.c) \
            if op in ("spm_cp", "spm_wb", "spm_config") else \
            isa.encode(op, rd=r.randrange(32), rs1=r.randrange(32), rs2=r.randrange(1, 32), c=self.c)
        if r.random() < 0.3:
            word |= 1 << r.randrange(26, 32)
        if r.random() < 0.2:   # reserved funct3
            word = (word & ~(7 << 12)) | (r.choice((4, 5, 6, 7)) << 12)
        self.user_insn(word)

    def gen_csr_user(self) -> None:
        r = self.rng
        name = r.choice(("spm_ctl", "spm_status", "spm_base"))
        self.user_insn(isa.csr_op(r.choice(("csrrw", "csrrs", "csrrc")), REG_RD, self.c.csr_addr[name], REG_AUX),
                       {REG_AUX: r.getrandbits(64)})

    def gen_remap(self) -> None:
        """V-019: remap or revoke one user page, then sfence.vma (S-mode)."""
        if not self.sv39:
            return
        r = self.rng
        i = r.randrange(N_USER_PAGES)
        target = (ALT_PA if r.random() < 0.6 else USER_PA) + r.randrange(N_USER_PAGES) * 4096
        flags = r.choice((PTE_V | PTE_R | PTE_W | PTE_U | PTE_A | PTE_D, PTE_V | PTE_R | PTE_U | PTE_A, 0))
        self.emit({"op": "priv", "p": S, "pc": DRAM + 0x2000})
        self.emit({"op": "st", "pa": PT_L0 + (((USER_VA >> 12) + i) & 511) * 8,
                   "hex": _pte(target >> 12, flags).to_bytes(8, "little").hex()})
        self.mapped[i] = (target, flags)
        if r.random() < 0.5:
            self.insn(isa.sfence_vma(0, 0))
        else:
            self.insn(isa.sfence_vma(REG_VA, 0), {REG_VA: USER_VA + i * 4096})
        self.emit({"op": "priv", "p": U, "pc": self.user_pc})
        self.stats["remaps"] += 1

    def gen_owner_event(self, recover: bool = False) -> None:
        """S-mode owner management: ENABLE toggle, new OWNER_ID generation on the same ways (later
        accesses to the old generation's slots fault OWNER_DISABLED), or discard + re-allocate of the
        thread's ways (V-013 / V-017: reused ways never expose stale data).  Disable / rotate events
        schedule a recovery a few operations later."""
        r, t = self.rng, self.cur
        ctl = self.c.csr_addr["spm_ctl"]
        self.emit({"op": "priv", "p": S, "pc": DRAM + 0x4000})
        roll = r.random()
        if not t.enable:
            t.enable = 1
            self.insn(isa.csr_op("csrrsi", 0, ctl, 1))
        elif recover or roll < 0.4:
            self.insn(isa.spm_deallocate(REG_RD, REG_AUX), {REG_AUX: t.ways})
            self.insn(isa.spm_allocate(REG_RD, REG_AUX), {REG_AUX: t.ways})
            if any(self.m.spm_read(t.base, t.bound - t.base)):
                self.violations.append("seed %d: discarded ways expose stale data" % self.seed)
        elif roll < 0.7:
            t.enable = 0
            self.insn(isa.csr_op("csrrci", 0, ctl, 1))
        else:
            t.owner = r.randrange(1, 0xFFFF)
            if t.owner == self.threads[1 - t.tid].owner:
                t.owner ^= 0x00F0
            self.csrw("spm_ctl", t.enable | (t.pd << 9) | (t.owner << 16))
        if not t.enable or (not recover and roll >= 0.7):
            self.recover = (t, r.randrange(2, 8))
        t.saved_window = None
        self.emit({"op": "priv", "p": U, "pc": self.user_pc})

    def gen_irq(self) -> None:
        """Timer interrupt: OSK-012 context switch cur -> other in an S-mode handler, then return."""
        r = self.rng
        self.stats["irqs"] += 1
        self.emit({"op": "irq"})
        t, n = self.cur, self.threads[1 - self.cur.tid]
        ctl = self.c.csr_addr["spm_ctl"]
        # save: read FAULTS, W1C-clear them with csrrc (never csrrw)
        e = self.insn(isa.csr_op("csrrs", REG_RD, ctl, 0))
        t.latched_faults |= (self.m.x[REG_RD] >> 32) & 0xFF if e["retired"] else 0
        self.insn(isa.csr_op("csrrc", 0, ctl, REG_AUX), {REG_AUX: 0xFF << 32})
        if r.random() < 0.5:
            # preserve_image: only X_STATE slots of the current OWNER_ID survive a spill + refill
            slots = self.m.spm_slots()
            exp = bytearray()
            for off in t.window_slots():
                owner, data = slots.get(self.m.slot_of(off), (None, bytes(64)))
                exp += data if owner == t.owner else bytes(64)
            t.saved_window = bytes(exp)
            self._spill(t)
        else:
            t.saved_window = self.m.spm_read(t.base, t.bound - t.base)
            t.spilled = False
            self.stats["retains"] += 1
        self._restore(n)
        self.cur = n
        self.emit({"op": "ret", "p": U, "pc": self.user_pc})

    def _spill(self, t: Thread) -> None:
        r = self.rng
        ways = [w for w in range(8) if t.ways >> w & 1]
        for off in t.window_slots():               # zero-fill the in-window backing lines
            w, s = off // self.c.way_bytes, (off % self.c.way_bytes) // 64
            self.emit({"op": "st", "pa": t.backing + ways.index(w) * self.c.way_bytes + s * 64, "hex": "00" * 64})
        live = [(w, s) for (w, s), (owner, _) in self.m.spm_slots().items() if t.ways >> w & 1 and owner == t.owner]
        if live and r.random() < 0.15:             # transient mid-spill denied/corrupt -> retry
            w, s = r.choice(live)
            self.emit({"op": "bus", "pa": t.backing + ways.index(w) * self.c.way_bytes + s * 64,
                       "kind": r.choice(("denied", "corrupt")), "ops": ["put"], "count": 1})
            self.stats["bus_faults"] += 1
        for _ in range(3):
            e = self.insn(isa.spm_deallocate(REG_RD, REG_AUX), {REG_AUX: t.ways | (1 << 8)})
            if e["retired"]:
                t.spilled = True
                self.stats["spills"] += 1
                return
            self.emit({"op": "priv", "p": S, "pc": DRAM + 0x3000})   # handler continues; retry the whole dealloc
        self.violations.append("seed %d: spm_deallocate(preserve) never succeeded" % self.seed)

    def _restore(self, n: Thread) -> None:
        ctl = self.c.csr_addr["spm_ctl"]
        self.csrw("spm_base", n.base)
        self.csrw("spm_bound", n.bound)
        self.csrw("spm_backing_ptr", n.backing)
        if n.spilled:
            e = self.insn(isa.spm_allocate(REG_RD, REG_AUX), {REG_AUX: n.ways})
            if not e["retired"]:
                self.violations.append("seed %d: restore spm_allocate trapped" % self.seed)
            self.csrw("spm_ctl", 1 | (n.pd << 9) | (n.owner << 16))
            ways = [w for w in range(8) if n.ways >> w & 1]
            for off in n.window_slots():             # refill only in-window slots via spm_cp
                w, s = off // self.c.way_bytes, (off % self.c.way_bytes) // 64
                bpa = n.backing + ways.index(w) * self.c.way_bytes + s * 64
                e = self.insn(isa.spm_cp(REG_VA, REG_OFF), {REG_VA: bpa, REG_OFF: off})
                if not e["retired"]:
                    self.violations.append("seed %d: refill spm_cp trapped %r" % (self.seed, e))
            if not n.enable:
                self.insn(isa.csr_op("csrrci", 0, ctl, 1))
            n.spilled = False
        else:
            self.csrw("spm_ctl", n.enable | (n.pd << 9) | (n.owner << 16))
        if n.saved_window is not None:
            now = self.m.spm_read(n.base, n.bound - n.base)
            if now != n.saved_window:
                self.violations.append("seed %d vlen %d: owner %d window changed across preemption"
                                       % (self.seed, self.vlen, n.owner))

    # ----------------------------------------------------------- main
    def generate(self) -> List[Dict[str, Any]]:
        self.setup()
        r = self.rng
        gens: List[Tuple[float, Callable[[], None]]] = [
            (0.22, lambda: self.gen_vector(True)), (0.20, lambda: self.gen_vector(False)),
            (0.14, lambda: self.gen_bridge(True)), (0.12, lambda: self.gen_bridge(False)),
            (self.hammer_rate, self.gen_hammer), (0.03, self.gen_mgmt_user), (0.03, self.gen_illegal),
            (0.03, self.gen_csr_user), (0.03, self.gen_remap), (self.irq_rate, self.gen_irq),
            (0.03, self.gen_owner_event), (0.02, self.gen_mgmt_s),
        ]
        total = sum(w for w, _ in gens)
        self.recover = None
        for i in range(self.n_ops):
            if self.recover is not None:
                t, left = self.recover
                if t is not self.cur:
                    self.recover = None
                elif left <= 0:
                    self.recover = None
                    self.gen_owner_event(recover=True)
                    continue
                else:
                    self.recover = (t, left - 1)
            x = r.random() * total
            for w, g in gens:
                if x < w:
                    g()
                    break
                x -= w
            if i % 50 == 49:
                self.emit({"op": "check"})
        self.emit({"op": "check"})
        return self.actions


_STD_CSR = {"mstatus": 0x300, "medeleg": 0x302, "satp": 0x180}


def apply_action(dut: Any, a: Dict[str, Any]) -> Dict[str, Any]:
    """Apply one action to a model (oracle or DUT) and return its observation."""
    op = a["op"]
    if op == "insn":
        res = dut.step(a["w"])
        t = res.trap
        return {"retired": res.retired, "cause": None if t is None else t.cause,
                "tval": None if t is None else t.tval, "to_priv": None if t is None else t.to_priv}
    if op == "setx":
        if a["r"]:
            dut.x[a["r"]] = a["v"]
    elif op == "setv":
        dut.v[a["r"]][:] = bytes.fromhex(a["hex"])
    elif op == "vtype":
        dut.set_vtype(a["sew"], a["lmul"], a["avl"], a["vta"], a["vma"])
        return {"vl": dut.vl}
    elif op == "vill":
        dut.vill, dut.vl = 1, 0
    elif op == "vstart":
        dut.vstart = a["v"]
    elif op in ("priv", "ret"):
        dut.xret(a["p"], a["pc"])
    elif op == "irq":
        dut.interrupt()
    elif op == "st":
        dut.phys_store(a["pa"], bytes.fromhex(a["hex"]))
    elif op == "ld":
        return {"hex": dut.phys_load(a["pa"], a["n"]).hex()}
    elif op == "bus":
        dut.inject_bus_fault(a["pa"], a["kind"], tuple(a["ops"]), a["count"])
    elif op == "check":
        return {"digest": snapshot_digest(dut)}
    else:
        raise HarnessError("unknown action %r" % op)
    return {}


def snapshot_digest(dut: Any) -> str:
    import hashlib
    snap = dut.arch_snapshot(include_trap_state=True)
    blob = json.dumps(_jsonable(snap), sort_keys=True).encode("utf-8")
    return hashlib.sha256(blob).hexdigest()


def _jsonable(o: Any) -> Any:
    if isinstance(o, dict):
        return {str(k): _jsonable(v) for k, v in o.items()}
    if isinstance(o, (list, tuple)):
        return [_jsonable(v) for v in o]
    if isinstance(o, (bytes, bytearray)):
        return o.hex()
    return o


def replay(actions: List[Dict[str, Any]], dut: Any, stop_at_first: bool = True) -> List[str]:
    """Replay an action stream on a DUT; return the list of divergences from the recorded oracle."""
    diffs = []
    for i, a in enumerate(actions):
        got = apply_action(dut, {k: v for k, v in a.items() if k != "expect"})
        if got != a.get("expect", {}):
            diffs.append("action %d %s: expected %r got %r" % (i, json.dumps({k: v for k, v in a.items()
                                                                              if k != "expect"}),
                                                               a.get("expect"), got))
            if stop_at_first:
                break
    return diffs


def snapshot_diff(a: Any, b: Any) -> List[str]:
    sa, sb = a.arch_snapshot(True), b.arch_snapshot(True)
    out = []
    for k in sorted(set(sa) | set(sb)):
        if sa.get(k) != sb.get(k):
            out.append(k)
    return out


def run(seed: int, vlen: int, dut_factory: Callable[[int], Any], n_ops: int = 200, **kw) -> Dict[str, Any]:
    f = Fuzzer(seed, vlen, n_ops, **kw)
    actions = f.generate()
    dut = dut_factory(vlen)
    diffs = replay(actions, dut)
    if not diffs:
        extra = snapshot_diff(f.m, dut)
        if extra:
            diffs.append("final snapshot differs in %s" % extra)
    return {"seed": seed, "vlen": vlen, "actions": len(actions), "divergences": diffs,
            "violations": f.violations, "stats": f.stats, "sv39": f.sv39, "oracle": f.m}


def campaign(seeds, dut_factory: Callable[[int], Any], vlens=VLENS, n_ops: int = 200, **kw) -> List[Dict[str, Any]]:
    """Run every seed at every width in ascending VLEN order (128 -> 2048)."""
    out = []
    for vlen in sorted(vlens):
        for seed in seeds:
            out.append(run(seed, vlen, dut_factory, n_ops, **kw))
    return out


def write_stream(path: str, seed: int, vlen: int, actions: List[Dict[str, Any]]) -> None:
    """cf_fuzz replay file: one JSON header line then one action (with expected observation) per line."""
    with open(path, "w", encoding="utf-8") as f:
        f.write(json.dumps({"cf_fuzz": 1, "seed": seed, "vlen_bits": vlen,
                            "registry_version": constants().version}) + "\n")
        for a in actions:
            f.write(json.dumps(a, sort_keys=True) + "\n")


def read_stream(path: str) -> Tuple[Dict[str, Any], List[Dict[str, Any]]]:
    with open(path, "r", encoding="utf-8") as f:
        lines = [json.loads(l) for l in f if l.strip()]
    return lines[0], lines[1:]
