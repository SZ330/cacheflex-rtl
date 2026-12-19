#!/usr/bin/env python3
"""Diagnostic (non-gating): build and run tests/diag_lmul8.c on one width's
simulator and localize LMUL-group load corruption (VLEN=1024 vmem case 10).

  diag_lmul8.py --vlen N        (source env.sh first)

Writes results/phase1/vlen_N/diag_lmul8.json and logs/diag_lmul8.log.
"""
import argparse
import json
import os
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from oracle import parse_dump  # noqa: E402
from run_suite import CONFIGS, ROOT, sha256  # noqa: E402

GRP = {0: ("v8", 8), 1: ("v16", 8), 2: ("v12", 4)}


def src_byte(j):
    return (j * 0x9E + (j >> 8) * 0x3D + 0x5A) & 0xFF


def old_byte(j):
    return (0xC3 ^ (j * 7) ^ (j >> 7)) & 0xFF


def build(vlen, d, name="diag_lmul8", test_id=9):
    """Build tests/<name>.c with the qualification flags; return (elf, symbols)."""
    p1 = os.path.dirname(HERE)
    elf = os.path.join(d, f"{name}.elf")
    cflags = ["-march=rv64imafdv", "-mabi=lp64d", "-mcmodel=medany", "-O2", "-g", "-ffreestanding",
              "-fno-builtin", "-fno-tree-vectorize", "-fno-common", "-nostdlib", "-nostartfiles", "-static",
              "-Wall", "-Wno-unused-function", f"-DVLEN_BITS={vlen}", f"-DP1_TEST_ID={test_id}",
              f"-I{p1}/tests/common", "-Wl,--no-warn-rwx-segments", "-T", f"{p1}/tests/common/link.ld"]
    subprocess.run([os.environ["RV_GCC"], *cflags, "-o", elf, f"{p1}/tests/common/crt.S",
                    f"{p1}/tests/common/p1_rt.c", f"{p1}/tests/{name}.c"], check=True)
    with open(os.path.join(d, f"{name}.dis"), "w") as f:
        subprocess.run([os.environ["RV_OBJDUMP"], "-d", elf], stdout=f, check=True)
    subprocess.run([os.environ["RV_OBJCOPY"], "-O", "binary", elf, os.path.join(d, f"{name}.bin")], check=True)
    subprocess.run([sys.executable, os.path.join(HERE, "elf2hex.py"), os.path.join(d, f"{name}.bin"),
                    os.path.join(d, f"{name}.hex")], check=True)
    nm = subprocess.run([os.environ["RV_NM"], elf], capture_output=True, text=True, check=True).stdout
    syms = {p[2]: int(p[0], 16) for p in (ln.split() for ln in nm.splitlines()) if len(p) == 3}
    return elf, syms


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--vlen", type=int, required=True)
    a = ap.parse_args()
    vlen, vlenb = a.vlen, a.vlen // 8
    w = os.path.join(os.environ["P1_OUT"], f"vlen_{vlen}")
    d = os.path.join(w, "diag")
    os.makedirs(d, exist_ok=True)
    elf, syms = build(vlen, d)
    sim = os.path.join(w, f"simulator-{CONFIGS[vlen]}")
    dump = os.path.join(d, "diag_lmul8.dump")
    res = os.path.join(ROOT, "results", "phase1", f"vlen_{vlen}")
    log = os.path.join(res, "logs", "diag_lmul8.log")
    args = [sim, f"+loadmem={os.path.join(d, 'diag_lmul8.hex')}", "+loadmem_addr=80000000",
            f"+tohost={syms['tohost']:x}", f"+fromhost={syms['fromhost']:x}",
            f"+progress={syms['p1_progress']:x}", "+stall=2000000", "+max-cycles=20000000",
            f"+dump={syms['p1_outbuf']:x}:0:{dump}"]
    if os.path.exists(dump):
        os.remove(dump)
    with open(log, "w") as lf:
        lf.write("# " + " ".join(args) + "\n")
        lf.flush()
        subprocess.run(args, stdout=lf, stderr=subprocess.STDOUT)
    txt = open(log, errors="replace").read()
    verdict = next((ln for ln in txt.splitlines() if "RESULT verdict=" in ln), "no RESULT line")
    recs = parse_dump(dump)["recs"] if os.path.exists(dump) else {}
    rows = []
    for rid in sorted(recs):
        m, data = recs[rid]["meta"], recs[rid]["data"]
        eew, off, avl, vlo, split, grp, traps = m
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
        rows.append(dict(id=rid, eew=eew, src_line_off=off, lmul=nr, group=reg0, vl=vlo, avl=avl,
                         readback="vse8 per register" if split else f"vs{nr}r", traps=traps,
                         status="OK" if not bad and vlo == avl and not traps else "CORRUPT",
                         bad_bytes=len(bad), bad_regs=regs))
    out = dict(vlen=vlen, purpose="localize LMUL-group unit-stride load corruption (vmem case 10 at VLEN=1024)",
               simulator_sha256=sha256(sim), elf_sha256=sha256(elf), image_sha256=sha256(elf[:-4] + ".hex"),
               log=os.path.relpath(log, ROOT),
               sim_result=verdict.strip(), records=rows,
               corrupt=[r["id"] for r in rows if r["status"] != "OK"])
    json.dump(out, open(os.path.join(res, "diag_lmul8.json"), "w"), indent=1)
    print(verdict.strip())
    for r in rows:
        print(f"{r['id']:3d} e{r['eew']:<2d} off={r['src_line_off']:<3d} m{r['lmul']} {r['group']:<4s} "
              f"vl={r['vl']}/{r['avl']} rb={r['readback']:<18s} {r['status']} "
              + (json.dumps(r["bad_regs"]) if r["bad_regs"] else ""))


if __name__ == "__main__":
    main()
