#!/usr/bin/env python3
"""Replay the Ocelot BOOM L1D failed-SC debug count over a Spike commit log.

    sc_fail_replay.py COMMITS --restore-all 0x<System.map restore_all>

COMMITS is Spike's --log-commits output filtered to the LR/SC lines and restore_all's
`ld a2,0(sp)` (README.md has the command).  Spike logs no address for a failed `sc.d zero`,
so the trap-return SCs take theirs from that load: PT_EPC(sp) = sp, and with patch 0004
the second SC at PT_STATUS(sp) = sp + 256.  The count follows boom lsu/dcache.scala:686-704:

    same address:      failed SC -> count + 1, successful SC -> 0
    other address:     failed SC -> address := it, count := 1 (successful SC: no change)
    assert(count < 100)
"""
import argparse
import json
import re

LINE = re.compile(r"core\s+0: (\d) (0x[0-9a-f]+) \((0x[0-9a-f]+)\)(.*)$")
SC_EPC = 0x18c1302f      # sc.d zero, a2, (sp)
SC_STATUS = 0x18a2b02f   # sc.d zero, a0, (t0)   (0004: t0 = sp + PT_STATUS)
PT_STATUS = 256


def replay(path, restore_all):
    ld_pc = restore_all + 2
    sp = lr_addr = None
    addr, cnt = None, 0
    st = {"sc": 0, "trap_return_sc": 0, "trap_return_sc_ok": 0, "other_sc_failed": 0,
          "max_count": 0, "max_count_addr": None, "max_count_line": None, "first_count_100_line": None}
    for i, ln in enumerate(open(path), 1):
        m = LINE.match(ln.rstrip())
        if not m:
            continue
        pc, ins, rest = int(m.group(2), 16), int(m.group(3), 16), m.group(4)
        if pc == ld_pc:
            sp = int(re.search(r"mem (0x[0-9a-f]+)", rest).group(1), 16)
            continue
        if ins & 0x7f != 0x2f or ins >> 27 not in (2, 3):
            continue
        mem = re.findall(r"mem (0x[0-9a-f]+)( 0x[0-9a-f]+)?", rest)
        if ins >> 27 == 2:                                   # LR
            lr_addr = int(mem[0][0], 16) if mem else None
            continue
        st["sc"] += 1
        if pc in (restore_all + 4, restore_all + 12) and ins in (SC_EPC, SC_STATUS):
            a, ok = sp + (PT_STATUS if ins == SC_STATUS else 0), bool(mem and mem[0][1])
            st["trap_return_sc"] += 1
            st["trap_return_sc_ok"] += ok
        else:
            rd = re.search(r" x\d+ (0x[0-9a-f]+)", rest)
            ok = int(rd.group(1), 16) == 0 if rd else bool(mem and mem[0][1])
            a = int(mem[0][0], 16) if mem else lr_addr
            st["other_sc_failed"] += not ok
        if a == addr:
            cnt = 0 if ok else cnt + 1
        elif not ok:
            addr, cnt = a, 1
        if cnt > st["max_count"]:
            st.update(max_count=cnt, max_count_addr=hex(addr), max_count_line=i)
        if cnt >= 100 and st["first_count_100_line"] is None:
            st["first_count_100_line"] = i
    return st


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("commits")
    ap.add_argument("--restore-all", required=True, type=lambda s: int(s, 16))
    a = ap.parse_args()
    print(json.dumps(replay(a.commits, a.restore_all), indent=1, sort_keys=True))


if __name__ == "__main__":
    main()
