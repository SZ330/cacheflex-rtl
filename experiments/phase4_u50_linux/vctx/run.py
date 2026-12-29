#!/usr/bin/env python3
"""Run a bare-metal image (default: the S-mode vector context) on a CacheFlex RTL simulator and write a run record.

  run.py --sim <simulator> --image <build dir> --out <run dir> [--name rvvops] [--stall N] [--max-cycles N] [--plusarg P ...]

The record keeps the argv, the hashes of simulator/ELF/log and the verdict read from the harness result line."""
import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
import time


def sha(p):
    return hashlib.sha256(open(p, "rb").read()).hexdigest()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--sim", required=True)
    ap.add_argument("--image", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--name", default="vctx", help="name of the files in the build directory")
    ap.add_argument("--stall", type=int, default=1_000_000)
    ap.add_argument("--max-cycles", type=int, default=60_000_000)
    ap.add_argument("--plusarg", action="append", default=[])
    a = ap.parse_args()
    os.makedirs(a.out, exist_ok=True)
    img = os.path.abspath(a.image)
    syms = dict(l.split() for l in open(os.path.join(img, a.name + ".syms")))
    log = os.path.join(a.out, a.name + ".log")
    argv = [os.path.abspath(a.sim), "+loadmem=%s/%s.hex" % (img, a.name), "+loadmem_addr=80000000", "+tohost=" + syms["tohost"],
            "+fromhost=" + syms["fromhost"], "+progress=" + syms["p1_progress"], "+stall=%d" % a.stall,
            "+max-cycles=%d" % a.max_cycles] + a.plusarg
    t0 = time.time()
    with open(log, "w") as f:
        rc = subprocess.run(argv, stdout=f, stderr=subprocess.STDOUT, cwd=a.out).returncode
    txt = open(log, errors="replace").read()
    m = re.search(r"RESULT[^\n]*", txt)
    fails = re.findall(r"\[CHECK-FAIL\][^\n]*|UNEXPECTED[^\n]*", txt)
    ok = rc == 0 and bool(m) and "PASS" in m.group(0) and not fails
    rec = dict(argv=argv, rc=rc, wall_s=round(time.time() - t0, 1), result_line=m.group(0) if m else None,
               verdict="PASS" if ok else "FAIL", check_failures=fails[:50], simulator_sha256=sha(argv[0]),
               elf_sha256=sha(os.path.join(img, a.name + ".elf")), log_sha256=sha(log))
    if a.name == "vctx":
        rec["kernel_code_sha256"] = sha(os.path.join(img, "vctx_kernel.h"))
    json.dump(rec, open(os.path.join(a.out, "run.json"), "w"), indent=1, sort_keys=True)
    print(txt[-6000:])
    print("[%s-run] %s rc=%s %s wall=%ss" % (a.name, rec["verdict"], rc, rec["result_line"], rec["wall_s"]))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
