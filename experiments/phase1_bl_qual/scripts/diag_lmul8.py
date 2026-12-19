#!/usr/bin/env python3
"""Directed LMUL-group unit-stride load check (`vload_lmul8`, test id 9;
source tests/diag_lmul8.c). Localizes the LMUL=8 load corruption first seen as
VLEN=1024 vmem case 10.

Built by build_tests.sh and run by run_suite.py like every other test;
oracle.py calls check() on the result dump. Tier per record (owner ruling
SPE-113): LMUL=8 with vl > 256 is ext, everything else core.
"""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

GRP = {0: ("v8", 8), 1: ("v16", 8), 2: ("v12", 4)}


def src_byte(j):
    return (j * 0x9E + (j >> 8) * 0x3D + 0x5A) & 0xFF


def old_byte(j):
    return (0xC3 ^ (j * 7) ^ (j >> 7)) & 0xFF


def tier(lmul, vl):
    return "ext" if lmul == 8 and vl > 256 else "core"


def check(vlen, recs):
    """One row per load record: expected = source bytes for the active
    elements, the preloaded pattern for the tail (tu)."""
    vlenb = vlen // 8
    rows = []
    for rid in sorted(recs):
        m, data = recs[rid]["meta"], recs[rid]["data"]
        eew, off, avl, vlo, split, grp, traps = m[:7]
        reg0, nr = GRP[grp]
        eb = eew // 8
        exp = bytearray(old_byte(j) for j in range(nr * vlenb))
        for i in range(min(vlo, avl)):
            for b in range(eb):
                exp[i * eb + b] = src_byte(off + i * eb + b)
        bad = [j for j in range(len(exp)) if data[j] != exp[j]]
        per_reg = {}
        for j in bad:
            per_reg.setdefault(j // vlenb, []).append(j % vlenb)
        regs = {f"v{int(reg0[1:]) + r}": dict(bytes=len(bs), first=bs[0], last=bs[-1],
                                             got=data[r * vlenb + bs[0]: r * vlenb + bs[0] + 8].hex(),
                                             exp=bytes(exp[r * vlenb + bs[0]: r * vlenb + bs[0] + 8]).hex())
                for r, bs in sorted(per_reg.items())}
        rb = "vse8 per register" if split else f"vs{nr}r"
        errs = ([f"vl={vlo} (expected {avl})"] if vlo != avl else []) + \
               ([f"{traps} trap(s)"] if traps else []) + \
               [f"{k}: {v['bytes']} B wrong at bytes {v['first']}..{v['last']} (got {v['got']} exp {v['exp']})"
                for k, v in regs.items()]
        rows.append(dict(id=rid, tier=tier(nr, avl), eew=eew, src_line_off=off, lmul=nr, group=reg0, vl=vlo,
                         avl=avl, readback=rb, traps=traps, status="PASS" if not errs else "FAIL",
                         desc=f"vle{eew}.v m{nr} {reg0} src line+{off} vl={avl} readback {rb}",
                         errors=errs[:8], bad_bytes=len(bad), bad_regs=regs))
    return rows
