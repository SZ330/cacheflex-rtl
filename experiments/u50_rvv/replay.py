#!/usr/bin/env python3
"""Verdict on one on-card run of a directed CacheFlex program (board_rt.c): replay of its log on the ISA model.

  replay.py --program cf_bridge --vlen 128 --ops ops.bin --console console.txt --cases V-009/,O-06/ [--json FILE]

  --ops      the result buffer as the host downloaded it from HBM (u50-run --output)
  --console  the mailbox log (u50-run --console-out)
  --cases    prefixes of the case names the caller needs; each must match at least one case

The program logs every CacheFlex and CSR instruction with its operands and its outcome.  cfcheck.Replay executes the
same instructions on the independent sequential model (tests/oracle/cforacle/archmodel.py) and compares traps, registers,
bridged lines and memory.  PASS needs: the downloaded bytes are the ones the guest wrote (their FNV-1a is in the log),
the program finished without a failed self-check, every case agrees with the model, and the requested cases exist.
Two observables of the simulation exist only there; the report names them under `not_observable` when they apply.

Exit 0 = PASS, 1 = FAIL.  Standard library only.
"""
import argparse
import hashlib
import json
import os
import re
import struct
import sys
from collections import OrderedDict

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(ROOT, "experiments", "phase2_cf_rtl", "scripts"))
import cfcheck  # noqa: E402
import p2lib  # noqa: E402

TEST_ID = {"cf_vec": 3, "cf_bridge": 4}     # p2catalog.py
FINISH = r"^\[p1\] %s: checks=(\d+) failures=(\d+) "
BUFFER = re.compile(r"^\[u50\] result buffer: bytes=(\d+) records=(\d+) fnv64=([0-9a-f]+)$", re.M)


def fnv64(data):
    h = 0xCBF29CE484222325
    for (w,) in struct.iter_unpack("<Q", data):
        h = ((h ^ w) * 0x100000001B3) & 0xFFFFFFFFFFFFFFFF
    return h


def judge(program, vlen, ops, console, wanted):
    """Report of one run; `verdict` is PASS only when `failures` is empty."""
    bad, cases, notes = [], OrderedDict(), []
    rep = OrderedDict([("program", program), ("vlen_bits", vlen), ("verdict", "FAIL"), ("failures", bad), ("requested", wanted),
                       ("oracle", "tests/oracle/cforacle/archmodel.py (sequential ISA model)"), ("ops_sha256", None),
                       ("records", 0), ("instructions", 0), ("not_observable", notes), ("cases", cases)])
    data = open(ops, "rb").read()
    log = open(console, errors="replace").read()
    rep["ops_sha256"] = hashlib.sha256(data).hexdigest()
    done, buf = re.search(FINISH % re.escape(program), log, re.M), BUFFER.search(log)
    if not done or int(done.group(2)) or not int(done.group(1)):
        bad.append("the log does not say that %s finished without a failed check" % program)
    if not buf:
        bad.append("the log does not describe the result buffer")
        return rep
    used, sent = int(buf.group(1)), int(buf.group(3), 16)
    if used > len(data) or used % 8 or fnv64(data[:used]) != sent:
        bad.append("the %d downloaded bytes are not the %d bytes the guest wrote" % (len(data), used))
        return rep
    try:
        head, recs = p2lib.parse_outbuf(ops)
    except (ValueError, struct.error) as x:
        bad.append("unreadable log: %s" % x)
        return rep
    if (head["test_id"], head["vlenb"]) != (TEST_ID[program], vlen // 8):
        bad.append("the log is of program %d at vlenb %d" % (head["test_id"], head["vlenb"]))
        return rep
    rp = cfcheck.Replay(vlen)
    for rid, meta, body in recs:
        rp.record(rid, meta, body)
    rep["records"], rep["instructions"] = len(recs), rp.ops
    if rp.busfaults:
        bad.append("the program expects injected bus faults")
    for case, line, _, _ in rp.dram_watch:
        notes.append("%s: number of HBM transactions of line 0x%x" % (case, line))
    for name, c in rp.cases.items():
        if name in ("(prologue)", "(end)") and not c["ops"] and not c["mismatches"]:
            continue
        ok = bool(c["compared"]) and not c["mismatches"]
        cases[name] = OrderedDict([("verdict", "PASS" if ok else "FAIL"), ("instructions", c["ops"]), ("traps", c["traps"]),
                                   ("compared", c["compared"]), ("mismatches", c["mismatches"])])
        if not ok:
            bad.append("%s: %s" % (name, (c["mismatches"] or ["nothing compared"])[0]))
    for w in wanted:
        if not any(n.startswith(w) for n in cases):
            bad.append("no case %s in the log" % w)
    rep["verdict"] = "FAIL" if bad else "PASS"
    return rep


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--program", choices=sorted(TEST_ID), required=True)
    ap.add_argument("--vlen", type=int, choices=p2lib.VLENS, required=True)
    ap.add_argument("--ops", required=True)
    ap.add_argument("--console", required=True)
    ap.add_argument("--cases", required=True, type=lambda s: [x for x in s.split(",") if x])
    ap.add_argument("--json")
    a = ap.parse_args(argv)
    rep = judge(a.program, a.vlen, a.ops, a.console, a.cases)
    if a.json:
        with open(a.json, "w") as f:
            f.write(json.dumps(rep, indent=1) + "\n")
    print("%s %s VLEN %d: %d instructions in %d cases%s" % (rep["verdict"], a.program, a.vlen, rep["instructions"], len(rep["cases"]),
                                                           "; " + "; ".join(rep["failures"][:3]) if rep["failures"] else ""))
    return 0 if rep["verdict"] == "PASS" else 1


if __name__ == "__main__":
    sys.exit(main())
