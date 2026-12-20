#!/usr/bin/env python3
"""Phase-1 BL qualification: independent numerical / architectural oracle.

Reads the coherent result dump(s) produced by the RTL simulation and the case
list written by gen_tests.py, recomputes every expected value from RVV 1.0 /
IEEE 754 semantics (p1lib.py, exact Fraction arithmetic, single rounding),
and writes a verdict JSON.

usage: oracle.py --test T --gen GENDIR --vlen N --dump D [--dump D2 ...]
                 [--run-status S ...] --out VERDICT.json

The verdict records the SHA-256 of every input it was derived from
(`inputs`: the dumps in --dump order and the generated case/pool files), so the
runner and the receipt writer can check that a verdict belongs to the run being
reported. The verdict is written atomically. On any error the oracle exits
non-zero and writes nothing.
"""
import argparse
import hashlib
import json
import os
import struct
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from p1lib import (FMT_BY_SEW, F64, elems, pack, sx, mask_bit, vlmax, nregs,  # noqa: E402
                   fadd, fmul, ffma, fdiv, fsqrt, fmin, fmax, fcmp, to_float, SplitMix64,
                   tier_summary)
import p1lib  # noqa: E402

MAGIC = 0x4655424f54553150


def parse_dump(path):
    raw = open(path, "rb").read()
    if len(raw) < 64:
        raise ValueError(f"{path}: short dump ({len(raw)} B)")
    magic, used, nrec, vlenb, test_id = struct.unpack_from("<5Q", raw, 0)
    if magic != MAGIC:
        raise ValueError(f"{path}: bad magic {magic:#x}")
    recs = {}
    off = 64
    while off + 64 <= min(used, len(raw)):
        rid, nbytes = struct.unpack_from("<II", raw, off)
        meta = list(struct.unpack_from("<7Q", raw, off + 8))
        data = raw[off + 64: off + 64 + nbytes]
        recs[rid] = dict(meta=meta, data=data)
        off += 64 + ((nbytes + 63) & ~63)
    return dict(vlenb=vlenb, nrec=nrec, recs=recs)


# ---------------------------------------------------------------------------
# element semantics
# ---------------------------------------------------------------------------
def trunc_div(a, b):
    q = abs(a) // abs(b)
    return q if (a < 0) == (b < 0) else -q


def int_bin(op, a, b, sew):
    M = (1 << sew) - 1
    sa, sb = sx(a, sew), sx(b, sew)
    sh = b & (sew - 1)
    r = {
        "vadd": lambda: a + b, "vsub": lambda: a - b, "vrsub": lambda: b - a,
        "vand": lambda: a & b, "vor": lambda: a | b, "vxor": lambda: a ^ b,
        "vsll": lambda: a << sh, "vsrl": lambda: a >> sh, "vsra": lambda: sa >> sh,
        "vmul": lambda: a * b, "vmulh": lambda: (sa * sb) >> sew,
        "vmulhu": lambda: (a * b) >> sew, "vmulhsu": lambda: (sa * b) >> sew,
        "vmin": lambda: min(sa, sb), "vminu": lambda: min(a, b),
        "vmax": lambda: max(sa, sb), "vmaxu": lambda: max(a, b),
        "vdiv": lambda: M if b == 0 else (a if (sa == -(1 << (sew - 1)) and sb == -1) else trunc_div(sa, sb)),
        "vdivu": lambda: M if b == 0 else a // b,
        "vrem": lambda: a if b == 0 else (0 if (sa == -(1 << (sew - 1)) and sb == -1) else sa - sb * trunc_div(sa, sb)),
        "vremu": lambda: a if b == 0 else a % b,
    }[op]()
    return r & M


def int_cmp(op, a, b, sew):
    sa, sb = sx(a, sew), sx(b, sew)
    return int({"vmseq": a == b, "vmsne": a != b, "vmslt": sa < sb, "vmsltu": a < b,
                "vmsle": sa <= sb, "vmsleu": a <= b, "vmsgt": sa > sb}[op])


def fp_bin(op, fm, a, b):
    sbit = 1 << (fm.width - 1)
    return {
        "vfadd": lambda: fadd(fm, a, b), "vfsub": lambda: fadd(fm, a, b, negate_b=True),
        "vfrsub": lambda: fadd(fm, b, a, negate_b=True), "vfmul": lambda: fmul(fm, a, b),
        "vfdiv": lambda: fdiv(fm, a, b), "vfmin": lambda: fmin(fm, a, b),
        "vfmax": lambda: fmax(fm, a, b),
        "vfsgnj": lambda: (a & ~sbit) | (b & sbit),
        "vfsgnjn": lambda: (a & ~sbit) | (~b & sbit),
        "vfsgnjx": lambda: a ^ (b & sbit),
    }[op]()


def fp_tern(op, fm, s1, s2, d):
    """s1 = vs1 or f[rs1]; s2 = vs2; d = old vd."""
    return {
        "vfmacc": lambda: ffma(fm, s1, s2, d),
        "vfnmacc": lambda: ffma(fm, s1, s2, d, neg_prod=True, neg_c=True),
        "vfmsac": lambda: ffma(fm, s1, s2, d, neg_c=True),
        "vfnmsac": lambda: ffma(fm, s1, s2, d, neg_prod=True),
        "vfmadd": lambda: ffma(fm, s1, d, s2),
        "vfnmadd": lambda: ffma(fm, s1, d, s2, neg_prod=True, neg_c=True),
        "vfmsub": lambda: ffma(fm, s1, d, s2, neg_c=True),
        "vfnmsub": lambda: ffma(fm, s1, d, s2, neg_prod=True),
    }[op]()


class Checker:
    """Element-wise comparison honouring mask/tail policies."""

    def __init__(self):
        self.errs = []
        self.fp = dict(n=0, nan_exp=0, nan_got=0, max_abs=0.0, max_rel=0.0, max_ulp=0)

    def elem(self, i, got, allowed, fm=None, exp=None):
        if got in allowed:
            if fm is not None and exp is not None:
                self.fp["n"] += 1
                if fm.is_nan(exp):
                    self.fp["nan_exp"] += 1
            return
        if fm is not None and exp is not None and got not in allowed:
            if fm.is_nan(got):
                self.fp["nan_got"] += 1
            ge, ee = to_float(fm, got), to_float(fm, exp)
            if ge == ge and ee == ee and abs(ge) != float("inf") and abs(ee) != float("inf"):
                d = abs(ge - ee)
                self.fp["max_abs"] = max(self.fp["max_abs"], d)
                if ee != 0:
                    self.fp["max_rel"] = max(self.fp["max_rel"], d / abs(ee))
                self.fp["max_ulp"] = max(self.fp["max_ulp"], abs(got - exp))
        if len(self.errs) < 8:
            self.errs.append(f"elem {i}: got {got:#x} allowed {[hex(x) for x in sorted(allowed)]}")
        else:
            self.errs.append(None)


def policy_allowed(i, vl, masked, mbuf, vta, vma, old, ones, exp_fn, start=0):
    if i < start:
        return {old}, None
    if i < vl:
        if masked and not mask_bit(mbuf, i):
            return ({old} if not vma else {old, ones}), None
        e = exp_fn(i)
        return {e}, e
    return ({old} if not vta else {old, ones}), None


# ---------------------------------------------------------------------------
# arith (int / fp)
# ---------------------------------------------------------------------------
def check_vec_case(c, rec, pool, vlen):
    vlenb = vlen // 8
    sew, lm, form, op = c["sew"], c["lmul"], c["form"], c["op"]
    base = op.split(".")[0]
    vmax_ = vlmax(vlen, sew, lm)
    nsrc = nregs(lm)
    ndst = 1 if form in ("red", "cmp", "cmpx", "mlog", "mscal") else nsrc
    M = (1 << sew) - 1
    meta, data = rec["meta"], rec["data"]
    ck = Checker()
    if meta[2]:
        return ["trapped: mcause=%#x" % meta[4]], ck
    vl = meta[0]
    if vl != c["avl"]:
        return [f"vl {vl} != AVL {c['avl']} (VLMAX {vmax_})"], ck
    old_b = pool[c["p_vd"]: c["p_vd"] + ndst * vlenb]
    vs2_b = pool[c["p_vs2"]: c["p_vs2"] + 4 * vlenb]
    vs1_b = pool[c["p_vs1"]: c["p_vs1"] + 4 * vlenb]
    mbuf = pool[c["p_m"]: c["p_m"] + vlenb]
    masked = c["masked"]
    fm = FMT_BY_SEW.get(sew) if c["op"].startswith(("vf", "vmf")) else None

    if form in ("cmp", "cmpx", "mlog"):
        # mask destination: VLEN bits; tail always agnostic
        for i in range(vlen):
            old = (old_b[i // 8] >> (i % 8)) & 1
            got = (data[i // 8] >> (i % 8)) & 1
            if i < vl:
                if masked and not mask_bit(mbuf, i):
                    allowed = {old} if not c["vma"] else {old, 1}
                elif form == "mlog":
                    x, y = mask_bit(vs2_b, i), mask_bit(vs1_b, i)
                    allowed = {{"vmand": x & y, "vmor": x | y, "vmxor": x ^ y,
                                "vmnand": 1 - (x & y)}[base]}
                elif fm is not None:
                    a, b = elems(vs2_b, sew)[i], elems(vs1_b, sew)[i]
                    allowed = {fcmp(fm, {"vmfeq": "eq", "vmflt": "lt", "vmfle": "le",
                                         "vmfne": "ne"}[base], a, b)}
                else:
                    a = elems(vs2_b, sew)[i]
                    b = (c["sc"] & M) if form == "cmpx" else elems(vs1_b, sew)[i]
                    allowed = {int_cmp(base, a, b, sew)}
            else:
                allowed = {old, 1}
            ck.elem(i, got, allowed)
        return ck.errs, ck

    if form == "mscal":
        res = meta[3]
        act = [i for i in range(vl) if (not masked or mask_bit(mbuf, i)) and mask_bit(vs2_b, i)]
        exp = len(act) if base == "vcpop" else ((act[0] if act else -1) & ((1 << 64) - 1))
        errs = [] if res == exp else [f"{base} result {res:#x} != {exp:#x}"]
        if data[:vlenb] != old_b[:vlenb]:
            errs.append("v8 modified by scalar-result op")
        return errs, ck

    got_e = elems(data[: ndst * vlenb], sew)
    old_e = elems(old_b, sew)
    vs2 = elems(vs2_b, sew)
    vs1 = elems(vs1_b, sew)

    if form == "red":
        act = [i for i in range(vl) if not masked or mask_bit(mbuf, i)]
        if fm is not None:
            acc = vs1[0]
            for i in act:
                acc = {"vfredosum": lambda x, y: fadd(fm, x, y), "vfredmax": lambda x, y: fmax(fm, x, y),
                       "vfredmin": lambda x, y: fmin(fm, x, y)}[base](acc, vs2[i])
        else:
            acc = vs1[0]
            for i in act:
                v = vs2[i]
                if base == "vredsum":
                    acc = (acc + v) & M
                elif base == "vredmax":
                    acc = acc if sx(acc, sew) >= sx(v, sew) else v
                elif base == "vredminu":
                    acc = min(acc, v)
                elif base == "vredxor":
                    acc ^= v
        ck.elem(0, got_e[0], {acc}, fm, acc)
        for i in range(1, vlen // sew):
            ck.elem(i, got_e[i], {old_e[i]} if not c["vta"] else {old_e[i], M})
        return ck.errs, ck

    sc = c["sc"] & M
    imm = c["imm"] & M
    fsc = c["fsc"] & M

    def exp_fn(i):
        a = vs2[i]
        if form == "vv":
            return fp_bin(base, fm, a, vs1[i]) if fm else int_bin(base, a, vs1[i], sew)
        if form == "vx":
            return int_bin(base, a, sc, sew)
        if form == "vi":
            return int_bin(base, a, imm, sew)
        if form == "vf":
            return fp_bin(base, fm, a, fsc)
        if form == "un":
            return fsqrt(fm, a)
        if form == "tvv":
            if fm:
                return fp_tern(base, fm, vs1[i], a, old_e[i])
            d = old_e[i]
            return {"vmacc": d + vs1[i] * a, "vnmsac": d - vs1[i] * a,
                    "vmadd": vs1[i] * d + a}[base] & M
        if form == "tvx":
            return (old_e[i] + sc * a) & M
        if form == "tvf":
            return fp_tern(base, fm, fsc, a, old_e[i])
        if form == "mvv":
            return vs1[i]
        if form == "mvx":
            return sc
        if form == "mvi":
            return imm
        if form == "mvf":
            return fsc
        if form == "merge":
            return vs1[i] if mask_bit(mbuf, i) else a
        if form == "gather":
            return 0 if vs1[i] >= vmax_ else vs2[vs1[i]]
        if form == "slide":
            off = c["sc"]
            if base == "vslideup":
                return vs2[i - off]
            j = i + off
            return vs2[j] if j < vmax_ else 0
        if form == "vid":
            return i & M
        if form == "iota":   # RVV 1.0 §15.8: when masked, only enabled elements contribute
            return sum(mask_bit(vs2_b, j) for j in range(i)
                       if not masked or mask_bit(mbuf, j)) & M
        raise ValueError(form)

    start = c["sc"] if (form == "slide" and base == "vslideup") else 0
    eff_masked = masked and form != "merge"
    for i in range(len(got_e)):
        allowed, e = policy_allowed(i, vl, eff_masked, mbuf, c["vta"], c["vma"], old_e[i], M,
                                    exp_fn, start=min(start, vl))
        ck.elem(i, got_e[i], allowed, fm, e)
    return ck.errs, ck


# ---------------------------------------------------------------------------
# strip-mining and vl == 0
# ---------------------------------------------------------------------------
def check_strip(c, rec, pool, vlen):
    meta, data = rec["meta"], rec["data"]
    if meta[2]:
        return ["trapped: mcause=%#x" % meta[4]]
    sew = c["sew"]
    M = (1 << sew) - 1
    eb = sew // 8
    if c["kind"] == "vl0":
        errs = []
        if meta[0] != 0:
            errs.append(f"vl {meta[0]} != 0")
        if data[: vlen // 8] != pool[c["p_old"]: c["p_old"] + vlen // 8]:
            errs.append("destination register modified with vl == 0")
        return errs
    n = c["n"]
    a = elems(pool[c["p_a"]: c["p_a"] + n * eb], sew)
    b = elems(pool[c["p_b"]: c["p_b"] + n * eb], sew)
    cc = elems(pool[c["p_c"]: c["p_c"] + n * eb], sew)
    got = elems(data[: n * eb], sew)
    k = c["kernel"]
    errs = []
    for i in range(n):
        if k.startswith("f"):
            fm = FMT_BY_SEW[sew]
            e = ffma(fm, c["fsc"] & M, a[i], cc[i])
        elif "vmacc" in k:
            e = (cc[i] + (c["k"] & M) * a[i]) & M
        else:
            e = (a[i] + b[i]) & M
        if got[i] != e and len(errs) < 8:
            errs.append(f"elem {i}: got {got[i]:#x} exp {e:#x}")
    if data[n * eb: n * eb + 64] != b"\xa5" * 64:
        errs.append("guard bytes after the array were overwritten")
    return errs


# ---------------------------------------------------------------------------
# vector memory
# ---------------------------------------------------------------------------
def check_vmem(c, rec, pool, memsrc, vlen):
    vlenb = vlen // 8
    meta, data = rec["meta"], rec["data"]
    if meta[2]:
        return ["trapped: mcause=%#x" % meta[4]]
    k = c["kind"]
    sew = c["sew"]
    eew = c["eew"]
    vl = meta[0]
    if k not in ("vlre", "vsr") and vl != c["avl"]:
        return [f"vl {vl} != AVL {c['avl']}"]
    mbuf = pool[c["p_m"]: c["p_m"] + vlenb]
    masked = c["masked"] and k not in ("vlre", "vsr", "vlm", "vsm")
    eb = eew // 8
    ck = Checker()
    if k in ("vle", "vlse", "vluxei", "vloxei", "vlseg2", "vlre", "vlm"):
        nd = c["nd"]
        old = pool[c["p_old"]: c["p_old"] + nd * vlenb]
        if k == "vlre":
            exp = memsrc[c["base"]: c["base"] + nd * vlenb]
            return [] if data == exp else ["whole-register load mismatch"]
        if k == "vlm":
            evl = (vl + 7) // 8
            for i in range(vlenb):
                allowed = {memsrc[c["base"] + i]} if i < evl else {old[i], 0xFF}
                ck.elem(i, data[i], allowed)
            return ck.errs
        idx = elems(pool[c["p_idx"]: c["p_idx"] + vlenb], eew) if k in ("vluxei", "vloxei") else None
        M = (1 << eew) - 1
        nf = 2 if k == "vlseg2" else 1
        per_field = (nd // nf) * vlenb
        for f in range(nf):
            got = elems(data[f * per_field:(f + 1) * per_field], eew)
            oldf = elems(old[f * per_field:(f + 1) * per_field], eew)

            def addr(i, f=f):
                if k == "vle":
                    return c["base"] + i * eb
                if k == "vlse":
                    return c["base"] + i * c["stride"]
                if k == "vlseg2":
                    return c["base"] + (i * 2 + f) * eb
                return c["base"] + idx[i]

            def exp_fn(i):
                a = addr(i)
                return int.from_bytes(memsrc[a:a + eb], "little")

            for i in range(len(got)):
                allowed, e = policy_allowed(i, vl, masked, mbuf, c["vta"], c["vma"], oldf[i], M, exp_fn)
                ck.elem(i, got[i], allowed)
        return ck.errs
    # stores: model the record area
    span = c["span"]
    mem = bytearray(b"\xa5" * span)
    src = pool[c["p_src"]: c["p_src"] + c["ns"] * vlenb]
    if k == "vsr":
        mem[c["base"]: c["base"] + len(src)] = src
    elif k == "vsm":
        evl = (vl + 7) // 8
        mem[c["base"]: c["base"] + evl] = src[:evl]
    else:
        idx = elems(pool[c["p_idx"]: c["p_idx"] + vlenb], eew) if k in ("vsuxei", "vsoxei") else None
        nf = 2 if k == "vsseg2" else 1
        for i in range(vl):
            if masked and not mask_bit(mbuf, i):
                continue
            for f in range(nf):
                val = src[f * vlenb + i * eb: f * vlenb + (i + 1) * eb]
                if k == "vse":
                    a = c["base"] + i * eb
                elif k == "vsse":
                    a = c["base"] + i * c["stride"]
                elif k == "vsseg2":
                    a = c["base"] + (i * 2 + f) * eb
                else:
                    a = c["base"] + idx[i]
                mem[a:a + eb] = val
    if bytes(mem) == data[:span]:
        return []
    diffs = [i for i in range(span) if mem[i] != data[i]]
    return [f"{len(diffs)} byte(s) differ, first at +{diffs[0]}: got {data[diffs[0]]:#x} "
            f"exp {mem[diffs[0]]:#x}"]


def check_vmem_stress(doc, recs, pool, memsrc):
    st = doc["stress"]
    out = []
    first = st["first_id"]
    words = [int.from_bytes(memsrc[i:i + 8], "little") for i in range(0, st["copy_bytes"], 8)]
    csum = 0
    for i, w in enumerate(words):
        csum = (csum + w * (2 * i + 1)) & ((1 << 64) - 1)
    idx_raw = pool[st["gather_idx_off"]: st["gather_idx_off"] + 8 * st["gather_n"]]
    idx = elems(idx_raw, 64)
    gsum = sum(int.from_bytes(memsrc[o:o + 8], "little") for o in idx) & ((1 << 64) - 1)
    stride = st["stride_bytes"]
    n_str = (len(memsrc) - 8) // stride + 1
    ssum = sum(int.from_bytes(memsrc[i * stride:i * stride + 8], "little")
               for i in range(n_str)) & ((1 << 64) - 1)
    checks = [
        (first + 0, "stream_copy", lambda m: (m[0] == 0 and m[1] == csum,
                                              f"mismatch_words={m[0]} csum={m[1]:#x} exp={csum:#x}")),
        (first + 1, "gather_sum", lambda m: (m[0] == gsum, f"sum={m[0]:#x} exp={gsum:#x}")),
        (first + 2, "strided_sum", lambda m: (m[0] == ssum and m[1] == n_str,
                                              f"sum={m[0]:#x} exp={ssum:#x} n={m[1]} exp_n={n_str}")),
        (first + 3, "scalar_vector_ordering", lambda m: (m[0] == 0 and m[1] == 0 and m[2] == 0,
                                                         f"raw_s2v={m[0]} raw_v2s={m[1]} war={m[2]}")),
    ]
    for rid, name, fn in checks:
        r = recs.get(rid)
        if r is None:
            out.append(dict(id=rid, name=name, tier="core", status="FAIL", errors=["no record"]))
            continue
        ok, msg = fn(r["meta"])
        if r["meta"][6]:
            ok = False
            msg += f" traps={r['meta'][6]}"
        out.append(dict(id=rid, name=name, tier="core", status="PASS" if ok else "FAIL",
                        detail=msg, cycles=r["meta"][5]))
    return out


# ---------------------------------------------------------------------------
# vstart diagnostic probes
# ---------------------------------------------------------------------------
def classify_probe(p, rec, pool, vlen):
    vlenb = vlen // 8
    meta, data = rec["meta"], rec["data"]
    if meta[2]:
        return "TRAP", f"mcause={meta[4]:#x}"
    sew, k = p["sew"], p["vstart"]
    eb = sew // 8
    M = (1 << sew) - 1
    nr = nregs(p["lmul"])
    src = elems(pool[p["p_src"]: p["p_src"] + nr * vlenb], sew)
    mbuf = pool[p["p_m"]: p["p_m"] + vlenb]
    masked = p["kind"].endswith("_m")
    errs = []
    if meta[1] != 0:
        errs.append(f"vstart after = {meta[1]} (expected 0)")
    kind = p["kind"].split("_")[0]
    if kind == "vse":
        span = nr * vlenb + 64
        mem = bytearray(b"\xa5" * span)
        for i in range(k, p["vmax"]):
            if masked and not mask_bit(mbuf, i):
                continue
            mem[i * eb:(i + 1) * eb] = src[i].to_bytes(eb, "little")
        diffs = [i for i in range(span) if mem[i] != data[i]]
        if diffs:
            pre = [d for d in diffs if d < k * eb]
            errs.append(f"{len(diffs)} byte(s) differ (first +{diffs[0]}, {len(pre)} below vstart)")
    else:
        old = elems(pool[p["p_old"]: p["p_old"] + nr * vlenb], sew)
        got = elems(data[: nr * vlenb], sew)
        bad = []
        for i in range(len(got)):
            if i < k or (masked and not mask_bit(mbuf, i)):
                e = old[i]
            else:
                e = src[i] if kind == "vle" else (2 * src[i]) & M
            if got[i] != e:
                bad.append(i)
        if bad:
            errs.append(f"{len(bad)} element(s) wrong (first {bad[0]})")
    return ("OK" if not errs else "CORRUPT"), "; ".join(errs)


# ---------------------------------------------------------------------------
# directed checks: test name -> module with check(vlen, recs) -> per-record rows
DIRECTED = {"vload_lmul8": "diag_lmul8", "vlse_directed": "diag_vlse"}


def case_desc(test, c):
    if test.startswith("arith"):
        return f"{c['op']} e{c['sew']} m{c['lmul']} vl={c['avl']} " \
               f"{'masked ' if c['masked'] else ''}{'ta' if c['vta'] else 'tu'}/{'ma' if c['vma'] else 'mu'}"
    if test == "strip":
        return f"{c['kernel']} n={c['n']}" if c["kind"] == "strip" else f"vl0 {c['op']}"
    return f"{c['kind']} e{c['eew']} m{c['lmul']} vl={c['avl']} " \
           f"{'masked' if c['masked'] else ''} stride={c.get('stride', 0)}"


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


def input_hashes(test, gen, dumps):
    """SHA-256 of the dumps (in --dump order) and of the generated case/pool/blob files of `test`."""
    files = {}
    cj = os.path.join(gen, f"{test}_cases.json")
    if os.path.exists(cj):
        doc = json.load(open(cj))
        names = [f"{test}_cases.json", doc.get("pool") or f"{test}_pool.bin", *(doc.get("blobs") or {}).values()]
        files = {n: sha256(os.path.join(gen, n)) for n in names if os.path.exists(os.path.join(gen, n))}
    return dict(dumps=[dict(path=d, sha256=sha256(d) if os.path.exists(d) else None) for d in dumps], gen=files)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--test", required=True)
    ap.add_argument("--gen", required=True)
    ap.add_argument("--vlen", type=int, required=True)
    ap.add_argument("--dump", action="append", default=[])
    ap.add_argument("--run-status", action="append", default=[])
    ap.add_argument("--hang-progress", action="append", default=[])
    ap.add_argument("--assert-probe", action="append", default=[])
    ap.add_argument("--out", required=True)
    a = ap.parse_args()
    vlen = a.vlen
    verdict = dict(test=a.test, vlen=vlen, oracle="p1lib exact-rational RVV/IEEE754 model",
                   tolerance="bit-exact (0 ULP): single IEEE op, RNE, canonical NaN")
    dumps = []
    for d in a.dump:
        try:
            dumps.append(parse_dump(d))
        except Exception as e:  # noqa: BLE001
            dumps.append(None)
            verdict.setdefault("dump_errors", []).append(str(e))
    recs = {}
    for d in dumps:
        if d:
            if d["vlenb"] != vlen // 8:
                verdict.setdefault("dump_errors", []).append(f"dump vlenb {d['vlenb']} != {vlen // 8}")
            recs.update(d["recs"])

    if a.test in ("scalar", "vcfg", "traps"):
        import oracle_hand  # noqa: E402
        res = oracle_hand.check(a.test, a.gen, vlen, recs,
                                hang={int(x) for x in a.hang_progress},
                                asserted={int(x) for x in a.assert_probe})
        verdict.update(res)
    elif a.test in DIRECTED:
        mod = __import__(DIRECTED[a.test])
        rows = mod.check(vlen, recs) or [dict(id=0, tier="core", status="FAIL", desc="directed check",
                                              errors=["no record (no result dump)"])]
        verdict["tolerance"] = "bit-exact: every destination byte (active elements = source, tail = preload)"
        verdict["cases"] = rows
        verdict.update(tier_summary(rows))
    else:
        doc = json.load(open(os.path.join(a.gen, f"{a.test}_cases.json")))
        pool = open(os.path.join(a.gen, doc["pool"]), "rb").read()
        results = []
        if a.test == "vstart":
            hang_at = {int(x) for x in a.hang_progress}
            assert_at = {int(x) for x in a.assert_probe}
            for p in doc["cases"]:
                r = recs.get(p["id"])
                if p["id"] in hang_at:
                    out, det = "HANG", "no forward progress within the watchdog window"
                elif p["id"] in assert_at:
                    out, det = "RTL_ASSERT", "RTL assertion failed while this probe ran (see logs)"
                elif r is None:
                    out, det = "NOT_RUN", "no record"
                else:
                    out, det = classify_probe(p, r, pool, vlen)
                results.append(dict(id=p["id"], kind=p["kind"], sew=p["sew"], lmul=p["lmul"],
                                    vstart=p["vstart"], byte_off=p["byte_off"],
                                    ge32B=p["byte_off"] >= 32, outcome=out, detail=det))
            verdict["probes"] = results
            cnt = {}
            for r in results:
                cnt[r["outcome"]] = cnt.get(r["outcome"], 0) + 1
            verdict["outcome_counts"] = cnt
            verdict["status"] = "DIAGNOSTIC"
        else:
            memsrc = open(os.path.join(a.gen, doc["blobs"]["memsrc"]), "rb").read() if "blobs" in doc else None
            fpagg = dict(n=0, nan_exp=0, nan_got=0, max_abs=0.0, max_rel=0.0, max_ulp=0)
            hang_at = {int(x) for x in a.hang_progress}
            assert_at = {int(x) for x in a.assert_probe}
            for c in doc["cases"]:
                r = recs.get(c["id"])
                why = ("HANG: pipeline wedged during this case (re-launched past it)" if c["id"] in hang_at else
                       "RTL assertion failed during this case (re-launched past it)" if c["id"] in assert_at else
                       "no record" if r is None else None)
                desc = case_desc(a.test, c)
                if why:
                    results.append(dict(id=c["id"], tier=c["tier"], status="FAIL", errors=[why], desc=desc,
                                        outcome=why.split(":")[0].split(" ")[0]))
                    continue
                if a.test.startswith("arith"):
                    errs, ck = check_vec_case(c, r, pool, vlen)
                    for kk in ("n", "nan_exp", "nan_got", "max_ulp"):
                        fpagg[kk] = max(fpagg[kk], ck.fp[kk]) if kk == "max_ulp" else fpagg[kk] + ck.fp[kk]
                    fpagg["max_abs"] = max(fpagg["max_abs"], ck.fp["max_abs"])
                    fpagg["max_rel"] = max(fpagg["max_rel"], ck.fp["max_rel"])
                elif a.test == "strip":
                    errs = check_strip(c, r, pool, vlen)
                else:
                    errs = check_vmem(c, r, pool, memsrc, vlen)
                errs = [e for e in errs if e is not None] + (["..."] if None in errs else [])
                results.append(dict(id=c["id"], tier=c["tier"], desc=desc,
                                    status="PASS" if not errs else "FAIL", errors=errs[:8]))
            if a.test == "vmem":
                results += check_vmem_stress(doc, recs, pool, memsrc)
            if a.test.startswith("arith") or a.test == "strip":
                verdict["fp_metrics"] = fpagg
            verdict["cases"] = results
            verdict.update(tier_summary(results))
    if a.run_status and any(s not in ("PASS", "FAIL") for s in a.run_status) \
            and a.test not in ("vstart", "traps"):
        verdict["status"] = verdict["full_status"] = "FAIL"
        if verdict.get("core_status") == "PASS":
            verdict["core_status"] = "FAIL"
        verdict["run_status"] = a.run_status
    if verdict.get("dump_errors") and a.test != "vstart":
        verdict["status"] = verdict["full_status"] = "FAIL"
        if verdict.get("core_status") == "PASS":
            verdict["core_status"] = "FAIL"
    verdict["inputs"] = input_hashes(a.test, a.gen, a.dump)
    tmp = a.out + ".tmp"
    with open(tmp, "w") as f:
        json.dump(verdict, f, indent=1)
    os.replace(tmp, a.out)
    print(json.dumps({k: verdict.get(k) for k in ("test", "status", "core_status", "full_status", "core_total",
                                                  "core_fail", "ext_total", "ext_fail", "outcome_counts")}))


if __name__ == "__main__":
    main()
