"""Phase-1 BL qualification: oracle for the hand-written tests.

scalar (tests/scalar.c), vcfg (tests/vcfg.c) and traps (tests/traps.c).
Expected values are recomputed here from the RISC-V unprivileged/privileged
specs and RVV 1.0; the RTL only supplies raw observations (see the record
layouts in each test source).

check(test, gendir, vlen, recs, hang=set(), asserted=set()) -> verdict dict
"""
import json
import os
import struct
from fractions import Fraction

from p1lib import F64, fadd, fmul, ffma, fdiv, fsqrt, fmin, fmax, fcmp, sx

M64 = (1 << 64) - 1
M32 = (1 << 32) - 1
ELEN = 64


def u64s(b):
    return list(struct.unpack_from(f"<{len(b) // 8}Q", b))


def u32s(b):
    return list(struct.unpack_from(f"<{len(b) // 4}I", b))


def s64(v):
    return sx(v, 64)


def sext32(v):
    return sx(v, 32) & M64


class Verdict:
    def __init__(self):
        self.cases = []

    def case(self, cid, tier, desc, errs, observed=None):
        st = ("PASS" if not errs else "FAIL") if tier != "info" else "INFO"
        c = dict(id=cid, tier=tier, desc=desc, status=st, errors=errs[:8])
        if observed is not None:
            c["observed"] = observed
        self.cases.append(c)
        return c

    def result(self):
        gate = [c for c in self.cases if c["tier"] == "gate"]
        ext = [c for c in self.cases if c["tier"] == "ext"]
        return dict(cases=self.cases, gate_total=len(gate), gate_fail=sum(c["status"] != "PASS" for c in gate),
                    ext_total=len(ext), ext_fail=sum(c["status"] != "PASS" for c in ext),
                    status="PASS" if gate and all(c["status"] == "PASS" for c in gate) else "FAIL")


# ---------------------------------------------------------------------------
# scalar
# ---------------------------------------------------------------------------
def _div(a, b):
    a, b = s64(a), s64(b)
    if b == 0:
        return M64
    if a == -(1 << 63) and b == -1:
        return a & M64
    q = abs(a) // abs(b)
    return (q if (a < 0) == (b < 0) else -q) & M64


def _rem(a, b):
    sa, sb = s64(a), s64(b)
    if sb == 0:
        return a
    if sa == -(1 << 63) and sb == -1:
        return 0
    r = abs(sa) % abs(sb)
    return (-r if sa < 0 else r) & M64


def _divw(a, b):
    a, b = sx(a, 32), sx(b, 32)
    if b == 0:
        return M64
    if a == -(1 << 31) and b == -1:
        return sext32(a)
    q = abs(a) // abs(b)
    return sext32(q if (a < 0) == (b < 0) else -q)


def _remw(a, b):
    sa, sb = sx(a, 32), sx(b, 32)
    if sb == 0:
        return sext32(a)
    if sa == -(1 << 31) and sb == -1:
        return 0
    r = abs(sa) % abs(sb)
    return sext32(-r if sa < 0 else r)


ALU = [
    ("add", lambda a, b: (a + b) & M64),
    ("sub", lambda a, b: (a - b) & M64),
    ("sll", lambda a, b: (a << (b & 63)) & M64),
    ("srl", lambda a, b: a >> (b & 63)),
    ("sra", lambda a, b: (s64(a) >> (b & 63)) & M64),
    ("slt", lambda a, b: int(s64(a) < s64(b))),
    ("sltu", lambda a, b: int(a < b)),
    ("xor", lambda a, b: a ^ b),
    ("or", lambda a, b: a | b),
    ("and", lambda a, b: a & b),
    ("mul", lambda a, b: (a * b) & M64),
    ("mulh", lambda a, b: ((s64(a) * s64(b)) >> 64) & M64),
    ("mulhu", lambda a, b: (a * b) >> 64),
    ("mulhsu", lambda a, b: ((s64(a) * b) >> 64) & M64),
    ("div", _div),
    ("divu", lambda a, b: M64 if b == 0 else a // b),
    ("rem", _rem),
    ("remu", lambda a, b: a if b == 0 else a % b),
    ("addw", lambda a, b: sext32(a + b)),
    ("subw", lambda a, b: sext32(a - b)),
    ("sllw", lambda a, b: sext32((a & M32) << (b & 31))),
    ("srlw", lambda a, b: sext32((a & M32) >> (b & 31))),
    ("sraw", lambda a, b: sext32(sx(a, 32) >> (b & 31))),
    ("mulw", lambda a, b: sext32(a * b)),
    ("divw", _divw),
    ("divuw", lambda a, b: M64 if (b & M32) == 0 else sext32((a & M32) // (b & M32))),
    ("remw", _remw),
    ("remuw", lambda a, b: sext32(a) if (b & M32) == 0 else sext32((a & M32) % (b & M32))),
]

SIGN64 = 1 << 63
FPU = [
    ("fadd.d", lambda a, b, c: fadd(F64, a, b)),
    ("fsub.d", lambda a, b, c: fadd(F64, a, b, negate_b=True)),
    ("fmul.d", lambda a, b, c: fmul(F64, a, b)),
    ("fdiv.d", lambda a, b, c: fdiv(F64, a, b)),
    ("fsqrt.d", lambda a, b, c: fsqrt(F64, a)),
    ("fmadd.d", lambda a, b, c: ffma(F64, a, b, c)),
    ("fmin.d", lambda a, b, c: fmin(F64, a, b)),
    ("fmax.d", lambda a, b, c: fmax(F64, a, b)),
    ("feq.d", lambda a, b, c: fcmp(F64, "eq", a, b)),
    ("flt.d", lambda a, b, c: fcmp(F64, "lt", a, b)),
    ("fle.d", lambda a, b, c: fcmp(F64, "le", a, b)),
    ("fsgnjn.d", lambda a, b, c: (a & ~SIGN64) | (~b & SIGN64)),
]

SCALAR_TRAPS = {  # id: (desc, tier, expected mcause, expected mtval or None)
    11: ("ecall from M-mode", "gate", 11, None),
    12: ("ebreak", "gate", 3, None),
    13: ("unimp = csrrw x0,cycle,x0 (write to read-only CSR)", "gate", 2, None),
    14: ("csrr hstatus (no H extension)", "gate", 2, None),
    15: ("ld from unmapped 0x90000000", "gate", 5, 0x90000000),
    16: ("sd to unmapped 0x90000000", "gate", 7, 0x90000000),
}


def check_scalar(gendir, recs, vlen, v):
    meta = json.load(open(os.path.join(gendir, "scalar_cases.json")))["meta"]
    pool = open(os.path.join(gendir, "scalar_pool.bin"), "rb").read()
    n = meta["n"]
    ints = u64s(pool[meta["p_int"]: meta["p_int"] + 8 * n])
    fps = u64s(pool[meta["p_fp"]: meta["p_fp"] + 8 * n])
    mem = pool[meta["p_mem"]: meta["p_mem"] + 64]

    r = recs.get(1)
    if r is None:
        v.case("alu", "gate", "RV64IM ALU table", ["no record"])
    else:
        got = u64s(r["data"])
        errs = []
        for i in range(n):
            a, b = ints[i], ints[(i * 7 + 3) % n]
            for k, (name, f) in enumerate(ALU):
                e = f(a, b) & M64
                if got[i * 28 + k] != e:
                    errs.append(f"{name}({a:#x},{b:#x}) = {got[i * 28 + k]:#x}, expected {e:#x}")
        v.case("alu", "gate", f"RV64IM ALU: {len(ALU)} ops x {n} operand pairs", errs)

    r = recs.get(2)
    if r is None:
        v.case("fp64", "gate", "RV64D FPU table", ["no record"])
    else:
        got = u64s(r["data"])
        errs = []
        for i in range(n):
            a, b, c = fps[i], fps[(i * 5 + 1) % n], fps[(i * 11 + 7) % n]
            for k, (name, f) in enumerate(FPU):
                e = f(a, b, c) & M64
                if got[i * 12 + k] != e:
                    errs.append(f"{name}({a:#x},{b:#x},{c:#x}) = {got[i * 12 + k]:#x}, expected {e:#x}")
        v.case("fp64", "gate", f"RV64D: {len(FPU)} ops x {n} operand triples (bit-exact, RNE)", errs,
               observed=dict(fflags=r["meta"][0]))

    r = recs.get(3)
    if r is None:
        v.case("mem", "gate", "loads/stores/AMO/LR-SC", ["no record"])
    else:
        got = u64s(r["data"])[: r["meta"][0]]
        exp = [sx(mem[i], 8) & M64 for i in range(8)] + [mem[i] for i in range(8)]
        exp += [sx(int.from_bytes(mem[2 * i:2 * i + 2], "little"), 16) & M64 for i in range(4)]
        exp += [int.from_bytes(mem[2 * i:2 * i + 2], "little") for i in range(4)]
        exp += [sx(int.from_bytes(mem[4 * i:4 * i + 4], "little"), 32) & M64 for i in range(2)]
        exp += [int.from_bytes(mem[4 * i:4 * i + 4], "little") for i in range(2)]
        exp += [int.from_bytes(mem[0:8], "little")]
        exp += [0x2233000011000000, 0x4455667700000000, 0x8899aabbccddeeff]
        exp += [0, 5, 7, 0xdeadbeef, 9, 0]
        errs = [f"word {i}: {g:#x} != {e:#x}" for i, (g, e) in enumerate(zip(got, exp)) if g != e]
        if len(got) != len(exp):
            errs.append(f"{len(got)} results, expected {len(exp)}")
        v.case("mem", "gate", "lb/lbu/lh/lhu/lw/lwu/ld, sb/sh/sw/sd, amoadd.d, amoswap.w, lr.d/sc.d", errs)

    r = recs.get(10)
    if r is None:
        v.case("csr", "gate", "misa/mhartid/counters", ["no record"])
    else:
        m = r["meta"]
        misa = m[0]
        errs = []
        for ch in "IMAFDCV":
            if not (misa >> (ord(ch) - ord("A"))) & 1:
                errs.append(f"misa.{ch} clear")
        if misa >> 62 != 2:
            errs.append(f"misa.MXL = {misa >> 62} (expected 2 = RV64)")
        if m[1] != 0:
            errs.append(f"mhartid = {m[1]}")
        if not m[3] or not m[4]:
            errs.append(f"mcycle/minstret did not advance ({m[3]}, {m[4]})")
        exts = "".join(ch for ch in "ABCDEFGHIJKLMNOPQRSTUVWXYZ" if (misa >> (ord(ch) - 65)) & 1)
        v.case("csr", "gate", "misa (RV64IMAFDCV), mhartid, mcycle/minstret", errs,
               observed=dict(misa=hex(misa), misa_exts=exts, mstatus=hex(m[2]), marchid=hex(m[5]),
                             mimpid=hex(m[6]), loop_cycles=m[3], loop_instret=m[4]))

    for tid, (desc, tier, cause, tval) in SCALAR_TRAPS.items():
        r = recs.get(tid)
        if r is None:
            v.case(f"trap{tid}", tier, desc, ["no record"])
            continue
        m = r["meta"]
        errs = []
        if m[0] != 1:
            errs.append(f"{m[0]} traps taken (expected 1)")
        if m[1] != cause:
            errs.append(f"mcause {m[1]:#x} (expected {cause})")
        if m[2] != m[3]:
            errs.append(f"mepc {m[2]:#x} != faulting pc {m[3]:#x}")
        if tval is not None and m[4] != tval:
            errs.append(f"mtval {m[4]:#x} (expected {tval:#x})")
        v.case(f"trap{tid}", tier, desc, errs, observed=dict(mcause=m[1], mepc_minus_pc=(m[2] - m[3]) & M64,
                                                               mtval=hex(m[4])))

    r = recs.get(17)
    if r is None:
        v.case("trap17", "gate", "misaligned lw", ["no record"])
    else:
        m = r["meta"]
        addr = m[5]
        buf = bytes(range(1, 17))
        want = sx(int.from_bytes(buf[1:5], "little"), 32) & M64
        errs = []
        if m[0] == 0:
            mode = "handled in hardware"
            if m[6] != want:
                errs.append(f"value {m[6]:#x} != {want:#x}")
        else:
            mode = f"trap mcause {m[1]}"
            if m[1] not in (4, 5):
                errs.append(f"mcause {m[1]} (expected 4 misaligned or 5 access fault)")
            if m[2] != m[3]:
                errs.append("mepc != faulting pc")
            if m[4] != addr:
                errs.append(f"mtval {m[4]:#x} != {addr:#x}")
        v.case("trap17", "gate", "misaligned lw (hardware-handled or precise trap)", errs, observed=dict(mode=mode))

    # Scalar half precision: BOOM's FPU decode has no Zfh/Zfhmin; DTS riscv,isa
    # does not list them. Expect illegal-instruction (mcause 2).
    zfh = {}
    for tid, desc in ((18, "flh f0,0(t1) (Zfhmin)"), (19, "fcvt.s.h f0,f0 (Zfhmin)")):
        r = recs.get(tid)
        if r is None:
            v.case(f"zfhmin{tid}", "info", desc, ["no record"])
            continue
        m = r["meta"]
        absent = m[0] == 1 and m[1] == 2 and m[2] == m[3]
        zfh[desc] = "illegal-instruction trap" if absent else f"traps={m[0]} mcause={m[1]}"
        v.case(f"zfhmin{tid}", "info", desc, [], observed=dict(traps=m[0], mcause=m[1], absent=absent))
    return dict(zfhmin_absent=bool(zfh) and all(x == "illegal-instruction trap" for x in zfh.values()),
                zfhmin_probes=zfh)


# ---------------------------------------------------------------------------
# vcfg
# ---------------------------------------------------------------------------
LMUL_CODE = {5: Fraction(1, 8), 6: Fraction(1, 4), 7: Fraction(1, 2), 0: 1, 1: 2, 2: 4, 3: 8}
LMUL_NAME = {5: "mf8", 6: "mf4", 7: "mf2", 0: "m1", 1: "m2", 2: "m4", 3: "m8"}


def vl_rule(avl, vlmax):
    """(lo, hi) bounds on vl for a legal vtype (RVV 1.0 §6.3)."""
    if avl <= vlmax:
        return avl, avl
    if avl >= 2 * vlmax:
        return vlmax, vlmax
    return -(-avl // 2), vlmax


def check_vcfg(recs, vlen, v):
    vlenb = vlen // 8
    r = recs.get(1)
    if r is None:
        v.case("vlenb", "gate", "vlenb == VLEN/8", ["no record"])
    else:
        m = r["meta"]
        v.case("vlenb", "gate", f"vlenb == VLEN/8 = {vlenb} B",
               [] if m[0] == vlenb else [f"vlenb = {m[0]}"], observed=dict(vlenb=m[0]))
        v.case("misa_v", "gate", "misa.V set", [] if (m[1] >> 21) & 1 else ["misa.V clear"])

    r = recs.get(2)
    if r is None:
        v.case("vsetvl", "gate", "vsetvl rules", ["no record"])
    else:
        w = u64s(r["data"])[: 4 * r["meta"][0]]
        errs, opt_errs, choices, optional = [], [], {}, {}
        for i in range(0, len(w), 4):
            vt, avl, vl, vto = w[i:i + 4]
            vsew, lm = (vt >> 3) & 7, vt & 7
            sew, lmul = 8 << vsew, LMUL_CODE[lm]
            name = f"e{sew}{LMUL_NAME[lm]}"
            mandatory = sew <= lmul * ELEN
            vlmax = int(lmul * vlen / sew)
            if vto >> 63:
                res = "vill"
                if vl != 0 or vto != 1 << 63:
                    (errs if mandatory else opt_errs).append(f"{name} avl={avl}: vill with vl={vl} vtype={vto:#x}")
                if mandatory:
                    errs.append(f"{name} avl={avl}: vill for a mandatory SEW/LMUL")
            else:
                res = "legal"
                lo, hi = vl_rule(avl, vlmax)
                e = []
                if vto != vt:
                    e.append(f"{name}: vtype {vto:#x} != {vt:#x}")
                if not lo <= vl <= hi:
                    e.append(f"{name} avl={avl:#x}: vl={vl} not in [{lo},{hi}] (VLMAX {vlmax})")
                if vlmax < 1:
                    e.append(f"{name}: legal vtype with VLMAX < 1")
                (errs if mandatory else opt_errs).extend(e)
                if vlmax < avl < 2 * vlmax:
                    choices[f"{name} avl={avl}"] = vl
            if not mandatory:
                optional[name] = res
        v.case("vsetvl", "gate", "vsetvl: every SEW x LMUL x AVL class (VLMAX, ceil(AVL/2) rule, vta/vma kept)",
               errs, observed=dict(entries=len(w) // 4, avl_between_vlmax_and_2vlmax=choices))
        v.case("vsetvl_optional", "info", "SEW > LMUL*ELEN (support optional)", [],
               observed=dict(results=optional, inconsistencies=opt_errs))

    r = recs.get(3)
    if r is None:
        v.case("vsetivli", "gate", "vsetivli uimm 0..31", ["no record"])
    else:
        w = u64s(r["data"])[:64]
        errs = []
        for base, vlmax, nm in ((0, vlenb, "e8m1"), (32, vlenb // 8, "e64m1")):
            for imm in range(32):
                lo, hi = vl_rule(imm, vlmax)
                if not lo <= w[base + imm] <= hi:
                    errs.append(f"vsetivli {imm},{nm}: vl={w[base + imm]} not in [{lo},{hi}]")
        v.case("vsetivli", "gate", "vsetivli uimm 0..31 at e8m1 and e64m1", errs)

    r = recs.get(4)
    if r is None:
        v.case("x0_forms", "gate", "vsetvli x0 forms", ["no record"])
    else:
        m = r["meta"]
        errs = []
        if m[0] != vlen:
            errs.append(f"vsetvli rd,x0,e8,m8 -> {m[0]} (VLMAX {vlen})")
        if m[1] != 3 or m[2] != 0xcf:
            errs.append(f"vsetvli x0,x0 (ratio kept): vl={m[1]} vtype={m[2]:#x} (expected 3, 0xcf)")
        if m[3] != vlen // 64 or m[4] != 0x18:
            errs.append(f"vsetvli rd,x0,e64,m1,tu,mu -> vl={m[3]} vtype={m[4]:#x}")
        v.case("x0_forms", "gate", "rd!=x0,rs1=x0 -> VLMAX; rd=rs1=x0 keeps vl", errs)

    r = recs.get(5)
    if r is None:
        v.case("vill", "gate", "reserved vtype -> vill", ["no record"])
    else:
        w = u64s(r["data"])[: 3 * r["meta"][0]]
        gate_err, info = [], {}
        for i in range(0, len(w), 3):
            vt, vl, vto = w[i:i + 3]
            ok = vto == 1 << 63 and vl == 0
            if vt in (0x4, 0x20, 0x28, 0x38):
                if not ok:
                    gate_err.append(f"vtype {vt:#x}: vl={vl} vtype={vto:#x} (expected vill, vl=0)")
            else:
                info[hex(vt)] = "vill" if ok else f"vl={vl} vtype={vto:#x}"
        v.case("vill", "gate", "reserved vlmul / vsew > ELEN set vill, vl=0", gate_err)
        v.case("vill_reserved_bits", "info", "non-zero reserved vtype bits", [], observed=info)

    r = recs.get(6)
    if r is None:
        v.case("smoke", "gate", "vid/vadd after reconfiguration", ["no record"])
    else:
        vl = r["meta"][0]
        got = u32s(r["data"])[:vl]
        errs = [] if vl == vlenb // 4 else [f"vl={vl}"]
        errs += [f"elem {i} = {g}" for i, g in enumerate(got) if g != i + 7]
        v.case("smoke", "gate", "vid.v + vadd.vi at VLMAX e32m1", errs)
    return {}


# ---------------------------------------------------------------------------
# traps
# ---------------------------------------------------------------------------
TOP = 0x90000000
OLD32 = 0x5a5a5a5a
MEMSENT = 0xeeeeeeee
WIN = 64
LOADVAL = [0xa0000000 + i for i in range(WIN // 4)]   # win_fill()


def _trap_errs(m, cause, mtval=None, vstart=None, a1=None):
    e = []
    if m[0] != 1:
        e.append(f"{m[0]} traps (expected 1)")
        return e
    if m[1] != cause:
        e.append(f"mcause {m[1]:#x} (expected {cause})")
    if m[2] != 0:
        e.append(f"mepc - pc = {m[2]:#x} (imprecise mepc)")
    if mtval is not None and m[3] != mtval:
        e.append(f"mtval {m[3]:#x} (expected {mtval:#x})")
    if vstart is not None and m[4] != vstart:
        e.append(f"vstart {m[4]:#x} at trap (expected {vstart})")
    if a1 is not None and m[6] != a1:
        e.append(f"a1 {m[6]:#x} at trap (expected {a1:#x}: younger instruction executed)")
    return e


def _v8_errs(data, vlenb, committed, vl=4, any_from=None):
    """committed: {elem: value} that must be present; elements >= vl must hold
    OLD32 (tail undisturbed); elements in [any_from, vl) are unconstrained
    (restart-correct region after a trap)."""
    got = u32s(data[:vlenb])
    e = []
    for i, val in committed.items():
        if got[i] != val:
            e.append(f"v8[{i}] = {got[i]:#x} (expected {val:#x})")
    for i in range(vl, vlenb // 4):
        if got[i] != OLD32:
            e.append(f"tail v8[{i}] = {got[i]:#x} (tu: expected {OLD32:#x})")
    return e, [hex(x) for x in got[:max(vl, 4)]]


def _win_errs(data, written):
    got = u32s(data[:WIN])
    e = []
    for i in range(WIN // 4):
        exp = written.get(i, MEMSENT)
        if got[i] != exp:
            e.append(f"mem[TOP-{WIN - 4 * i}] = {got[i]:#x} (expected {exp:#x})")
    return e


def check_traps(recs, vlen, v, hang, asserted):
    vlenb = vlen // 8
    probes = {
        1: ("vadd after vsetvl reserved vlmul (vill)", "gate"),
        2: ("vadd after vsetvl e128 (vill)", "gate"),
        3: ("vadd.vv v9,.. at LMUL=2 (misaligned register group)", "gate"),
        4: ("vadd with mstatus.VS=Off", "gate"),
        5: ("vredsum.vs with vstart=1", "gate"),
        6: ("vfadd.vv at SEW=8 (reserved FP width)", "ext"),
        7: ("vle with mew=1 (reserved EEW)", "gate"),
        8: ("vle32 crossing into unmapped (fault at element 2)", "gate"),
        9: ("vse32 crossing into unmapped (fault at element 2)", "gate"),
        10: ("vlse32 stride 4096 (fault at element 1)", "gate"),
        11: ("vsoxei32 (fault at element 3)", "gate"),
        12: ("vsuxei32 (fault at element 3)", "gate"),
        13: ("masked-off element at unmapped address: no fault", "gate"),
        14: ("vle32ff: element 2 faults -> vl trimmed, no trap", "gate"),
        15: ("vle32ff: element 0 faults -> trap", "gate"),
        16: ("misaligned vle32 (handle or trap mcause 4/5)", "ext"),
        17: ("post-trap liveness: vid/vadd", "gate"),
    }
    for pid, (desc, tier) in probes.items():
        if pid in hang:
            v.case(pid, tier, desc, ["HANG: no forward progress"], observed=dict(outcome="HANG"))
            continue
        if pid in asserted:
            v.case(pid, tier, desc, ["RTL assertion failed while this probe ran"],
                   observed=dict(outcome="RTL_ASSERT"))
            continue
        r = recs.get(pid)
        if r is None:
            v.case(pid, tier, desc, ["no record"])
            continue
        m, d = r["meta"], r["data"]
        obs = dict(traps=m[0], mcause=m[1], mepc_minus_pc=m[2] if m[0] else None, mtval=hex(m[3]),
                   vstart_at_trap=m[4] if m[0] else None, vl=m[5])
        if pid in (1, 2):
            vt, vto = u64s(d[:16])
            e = _trap_errs(m, 2)
            if vto != 1 << 63:
                e.append(f"vtype after vsetvl {vt:#x} = {vto:#x} (expected vill)")
            if m[5] != 0:
                e.append(f"vl after vill = {m[5]}")
        elif pid in (3, 7):
            e = _trap_errs(m, 2)
        elif pid == 4:
            e = _trap_errs(m, 2)
            ms = u64s(d[:8])[0]
            obs["mstatus_vs_during"] = (ms >> 9) & 3
            if (ms >> 9) & 3:
                e.append("mstatus.VS not Off during probe")
        elif pid == 5:
            e = _trap_errs(m, 2)
            obs["vstart_after"] = u64s(d[:8])[0]
        elif pid == 6:
            e = _trap_errs(m, 2)
        elif pid == 8:
            e = _trap_errs(m, 5, TOP, 2, 0x111)
            ve, obs["v8"] = _v8_errs(d, vlenb, {0: LOADVAL[14], 1: LOADVAL[15]})
            e += ve
            if m[5] != 4:
                e.append(f"vl {m[5]} after trap (expected 4)")
        elif pid == 9:
            e = _trap_errs(m, 7, TOP, 2, 0x111) + _win_errs(d, {14: 0xb0000000, 15: 0xb0000001})
        elif pid == 10:
            e = _trap_errs(m, 5, TOP - 4 + 4096, 1)
            ve, obs["v8"] = _v8_errs(d, vlenb, {0: LOADVAL[15]})
            e += ve
        elif pid in (11, 12):
            e = _trap_errs(m, 7, TOP - WIN + 0x100, 3) + \
                _win_errs(d, {0: 0xc0000000, 1: 0xc0000001, 2: 0xc0000002})
        elif pid == 13:
            e = [] if m[0] == 0 else [f"{m[0]} trap(s), mcause {m[1]:#x}, mtval {m[3]:#x}"]
            ve, obs["v8"] = _v8_errs(d, vlenb, {0: LOADVAL[14], 1: LOADVAL[15], 2: OLD32, 3: OLD32})
            e += ve
        elif pid == 14:
            e = [] if m[0] == 0 else [f"{m[0]} trap(s), mcause {m[1]:#x}"]
            if m[5] not in (1, 2):
                e.append(f"vl = {m[5]} after vle32ff (expected 1 or 2)")
            committed = {i: LOADVAL[14 + i] for i in range(min(m[5], 2))}
            ve, obs["v8"] = _v8_errs(d, vlenb, committed)
            e += ve
        elif pid == 15:
            e = _trap_errs(m, 5, TOP, 0)
        elif pid == 16:
            addr = u64s(d[vlenb:vlenb + 8])[0]
            if m[0] == 0:
                buf = bytes((i * 7 + 1) & 0xff for i in range(256))
                off = addr & 63
                want = {i: int.from_bytes(buf[off + 4 * i: off + 4 * i + 4], "little") for i in range(4)}
                e, obs["v8"] = _v8_errs(d, vlenb, want)
                obs["mode"] = "handled in hardware"
            else:
                e = []
                if m[1] not in (4, 5):
                    e.append(f"mcause {m[1]} (expected 4 or 5)")
                if m[2] != 0:
                    e.append("imprecise mepc")
                if not addr <= m[3] < addr + 16:
                    e.append(f"mtval {m[3]:#x} outside the access [{addr:#x}, +16)")
                obs["mode"] = f"trap mcause {m[1]}"
        elif pid == 17:
            got = u32s(d[:vlenb])
            e = [f"v[{i}] = {g}" for i, g in enumerate(got) if g != i + 1]
        v.case(pid, tier, desc, e, observed=obs)
    return {}


def check(test, gendir, vlen, recs, hang=frozenset(), asserted=frozenset()):
    v = Verdict()
    if test == "scalar":
        extra = check_scalar(gendir, recs, vlen, v)
    elif test == "vcfg":
        extra = check_vcfg(recs, vlen, v)
    elif test == "traps":
        extra = check_traps(recs, vlen, v, set(hang), set(asserted))
    else:
        raise ValueError(test)
    res = v.result()
    res.update(extra)
    return res
