#!/usr/bin/env python3
"""Directed strided-load check (`vlse_directed`, test id 10; source
tests/diag_vlse.c). Localizes the negative-stride stale/zero data first seen as
VLEN=2048 vmem case 34.

Built by build_tests.sh and run by run_suite.py like every other test;
oracle.py calls check() on the result dump. Tier per record (owner ruling
SPE-113): stride < 0 is ext, stride >= 0 (including the stride-64 primes) core.
"""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from diag_lmul8 import old_byte, src_byte  # noqa: E402


def to_signed(x):
    return x - (1 << 64) if x >> 63 else x


def check(vlen, recs):
    """One row per vlse record: expected = source bytes at base + i*stride for
    the active elements, the preloaded pattern for the tail (tu). Wrong
    elements are split into all-zero, equal to the preceding prime load's data
    at the same index (stale), and other."""
    vlenb = vlen // 8
    rows, data_of = [], {}
    for rid in sorted(recs):
        m, data = recs[rid]["meta"], recs[rid]["data"]
        vlo, stride, base, role, eew, avl, traps = m[0], to_signed(m[1]), m[2], m[3], m[4], m[5], m[6]
        eb = eew // 8
        exp = bytearray(old_byte(j) for j in range(vlenb))
        for i in range(min(vlo, avl)):
            for b in range(eb):
                exp[i * eb + b] = src_byte(base + i * stride + b)
        bad = sorted({j // eb for j in range(vlenb) if data[j] != exp[j]})
        data_of[rid] = (role, data)
        el = lambda buf, i: buf[i * eb:(i + 1) * eb]  # noqa: E731
        zero = [i for i in bad if not any(el(data, i))]
        prime = next((p for p in range(rid - 1, -1, -1) if p in data_of and data_of[p][0] == 0), None)
        stale = [i for i in bad if i not in zero and prime is not None and el(data, i) == el(data_of[prime][1], i)]
        errs = ([f"vl={vlo} (expected {avl})"] if vlo != avl else []) + \
               ([f"{traps} trap(s)"] if traps else []) + \
               ([f"{len(bad)} element(s) wrong [{bad[0]}..{bad[-1]}]: {len(zero)} zero, {len(stale)} stale"
                 + (f" (= prime record {prime} data)" if stale else "")
                 + f", {len(bad) - len(zero) - len(stale)} other"] if bad else [])
        rows.append(dict(id=rid, tier="ext" if stride < 0 else "core", role="target" if role else "prime",
                         eew=eew, stride=stride, base_line_off=base % 64, avl=avl, vl=vlo, traps=traps,
                         status="PASS" if not errs else "FAIL",
                         desc=f"vlse{eew}.v m1 stride={stride} base line+{base % 64} vl={avl} "
                              f"({'target' if role else 'prime'})",
                         errors=errs, bad_elems=len(bad), first_bad=bad[0] if bad else None,
                         last_bad=bad[-1] if bad else None, bad_zero=len(zero),
                         stale_from_record={str(prime): len(stale)} if stale else {},
                         bad_other=len(bad) - len(zero) - len(stale)))
    return rows
