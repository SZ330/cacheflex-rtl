#!/usr/bin/env python3
"""Directed strided-load check (gating as `vlse_directed` in make_receipts.py):
build and run tests/diag_vlse.c on one width's simulator. Localizes the
negative-stride stale/zero data first seen as VLEN=2048 vmem case 34.

  diag_vlse.py --vlen N        (source env.sh first)

Writes results/phase1/vlen_N/diag_vlse.json and logs/diag_vlse.log.
"""
import argparse
import json
import os
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from diag_lmul8 import build, old_byte, src_byte  # noqa: E402
from oracle import parse_dump  # noqa: E402
from run_suite import CONFIGS, ROOT, sha256  # noqa: E402


def to_signed(x):
    return x - (1 << 64) if x >> 63 else x


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--vlen", type=int, required=True)
    ap.add_argument("--analyze-only", action="store_true", help="re-check the existing dump/log, no build/run")
    a = ap.parse_args()
    vlen, vlenb = a.vlen, a.vlen // 8
    w = os.path.join(os.environ["P1_OUT"], f"vlen_{vlen}")
    d = os.path.join(w, "diag")
    os.makedirs(d, exist_ok=True)
    sim = os.path.join(w, f"simulator-{CONFIGS[vlen]}")
    dump = os.path.join(d, "diag_vlse.dump")
    res = os.path.join(ROOT, "results", "phase1", f"vlen_{vlen}")
    log = os.path.join(res, "logs", "diag_vlse.log")
    elf = os.path.join(d, "diag_vlse.elf")
    if not a.analyze_only:
        run(vlen, d, sim, dump, log)
    analyze(vlen, vlenb, sim, elf, dump, log, res)


def run(vlen, d, sim, dump, log):
    _, syms = build(vlen, d, "diag_vlse", 10)
    args = [sim, f"+loadmem={os.path.join(d, 'diag_vlse.hex')}", "+loadmem_addr=80000000",
            f"+tohost={syms['tohost']:x}", f"+fromhost={syms['fromhost']:x}",
            f"+progress={syms['p1_progress']:x}", "+stall=2000000", "+max-cycles=20000000",
            f"+dump={syms['p1_outbuf']:x}:0:{dump}"]
    if os.path.exists(dump):
        os.remove(dump)
    with open(log, "w") as lf:
        lf.write("# " + " ".join(args) + "\n")
        lf.flush()
        subprocess.run(args, stdout=lf, stderr=subprocess.STDOUT)


def analyze(vlen, vlenb, sim, elf, dump, log, res):
    txt = open(log, errors="replace").read()
    verdict = next((ln for ln in txt.splitlines() if "RESULT verdict=" in ln), "no RESULT line")
    recs = parse_dump(dump)["recs"] if os.path.exists(dump) else {}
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
        # non-zero wrong elements equal to the most recent prime load's data at the same index
        prime = next((p for p in range(rid - 1, -1, -1) if p in data_of and data_of[p][0] == 0), None)
        stale = [i for i in bad if i not in zero and prime is not None and el(data, i) == el(data_of[prime][1], i)]
        stale_from = {str(prime): len(stale)} if stale else {}
        rows.append(dict(id=rid, role="target" if role else "prime", eew=eew, stride=stride,
                         base_line_off=base % 64, avl=avl, vl=vlo, traps=traps,
                         status="OK" if not bad and vlo == avl and not traps else "CORRUPT",
                         bad_elems=len(bad), first_bad=bad[0] if bad else None, last_bad=bad[-1] if bad else None,
                         bad_zero=len(zero), stale_from_record=stale_from,
                         bad_other=len(bad) - len(zero) - len(stale)))
    out = dict(vlen=vlen, purpose="directed strided loads: +-stride, |stride| around the line size, EEW 8..64, primed buffers",
               simulator_sha256=sha256(sim), elf_sha256=sha256(elf), image_sha256=sha256(elf[:-4] + ".hex"),
               log=os.path.relpath(log, ROOT),
               sim_result=verdict.strip(), records=rows, corrupt=[r["id"] for r in rows if r["status"] != "OK"])
    json.dump(out, open(os.path.join(res, "diag_vlse.json"), "w"), indent=1)
    print(verdict.strip())
    for r in rows:
        print(f"{r['id']:3d} {r['role']:6s} e{r['eew']:<2d} stride={r['stride']:<5d} off={r['base_line_off']:<2d} "
              f"vl={r['vl']}/{r['avl']} {r['status']} bad={r['bad_elems']} [{r['first_bad']}..{r['last_bad']}] "
              f"zero={r['bad_zero']} stale_from={r['stale_from_record']} other={r['bad_other']}")


if __name__ == "__main__":
    main()
