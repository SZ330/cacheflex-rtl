#!/usr/bin/env python3
"""BE-07 / LNX-T15 instruction histogram for the Linux guest userspace.

Disassembles every given ELF / shared object and counts, per file, the 32-bit
instruction words in the CacheFlex custom-0 (0x0B) / custom-1 (0x2B) opcode spaces,
the RVV instructions (OP-V 0x57, vector LOAD-FP / STORE-FP widths, vector CSR
accesses) and the total.  The normal-L2 / CacheFlex-disabled build must contain zero
of the first two (exit 1 otherwise); the JSON goes into the bundle manifest.
"""
import argparse
import json
import re
import subprocess
import sys

VEC_CSRS = {0x008, 0x009, 0x00A, 0x00F, 0xC20, 0xC21, 0xC22}


def classify(word: int) -> str:
    op = word & 0x7F
    if op in (0x0B, 0x2B):
        return "cacheflex"
    if op == 0x57:
        return "rvv"
    if op in (0x07, 0x27) and ((word >> 12) & 7) in (0, 5, 6, 7):
        return "rvv"
    if op == 0x73 and ((word >> 12) & 7) not in (0, 4) and (word >> 20) in VEC_CSRS:
        return "rvv"
    return "other"


def scan(objdump: str, path: str) -> dict:
    out = subprocess.run([objdump, "-d", path],
                         capture_output=True, text=True, check=True).stdout
    counts = {"cacheflex": 0, "rvv": 0, "other": 0, "compressed": 0}
    first = {}
    for line in out.splitlines():
        m = re.match(r"^\s*([0-9a-f]+):\s+([0-9a-f]{4,8})\s+(\S.*)$", line)
        if not m:
            continue
        h = m.group(2)
        if len(h) == 4:
            counts["compressed"] += 1
            continue
        k = classify(int(h, 16))
        counts[k] += 1
        if k != "other" and k not in first:
            first[k] = "%s: %s %s" % (m.group(1), h, m.group(3).strip())
    counts["first"] = first
    return counts


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--objdump", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("files", nargs="+")
    a = ap.parse_args()
    res = {f: scan(a.objdump, f) for f in a.files}
    bad = {f: r for f, r in res.items() if r["cacheflex"] or r["rvv"]}
    with open(a.out, "w") as fh:
        json.dump({"files": res, "violations": sorted(bad)}, fh, indent=1, sort_keys=True)
    if bad:
        for f, r in bad.items():
            sys.stderr.write("scan_insns: %s has %d CacheFlex and %d RVV instructions (%s)\n"
                             % (f, r["cacheflex"], r["rvv"], r["first"]))
        sys.exit(1)


if __name__ == "__main__":
    main()
