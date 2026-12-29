#!/usr/bin/env python3
"""Console text and final state out of a U50 mailbox dump (the RTL harness's +dump=8ff00000:<bytes>:<file>).

    python3 experiments/phase4_u50_linux/scripts/mailbox_console.py DUMP [--console FILE]

Prints {"state", "exit_code", "log_head", "log_tail", "log_bytes"} as JSON.  Exit status 0: the guest shut down (DONE,
code 0); 1: any other state; 2: the dump does not hold the whole log.
"""
import argparse
import json
import pathlib
import re
import struct
import sys

ROOT = pathlib.Path(__file__).resolve().parents[3]
MEMMAP = (ROOT / "contracts/generated/cacheflex_memmap.h").read_text()
MB = {n: int(v, 0) for n, v in re.findall(r"^#define CF_MB_(\w+) (0x[0-9A-Fa-f]+|\d+)u\b", MEMMAP, re.M)}
STATES = {v: n[len("STATE_"):] for n, v in MB.items() if n.startswith("STATE_") and n != "STATE_OFFSET"}
RING = 0x1000  # CF_MB_LOG_RING_OFFSET of the firmware patch; the ring fills the rest of the 1 MiB mailbox
RING_BYTES = 0x100000 - RING


def decode(dump: bytes):
    """(record, console bytes); the console is None when the dump is too short for it"""
    u32 = lambda name: struct.unpack_from("<I", dump, MB[name])[0]  # noqa: E731
    u64 = lambda name: struct.unpack_from("<Q", dump, MB[name])[0]  # noqa: E731
    head, tail, state = u64("LOG_HEAD_OFFSET"), u64("LOG_TAIL_OFFSET"), u32("STATE_OFFSET")
    rec = {"state": STATES.get(state, "0x%x" % state), "exit_code": u32("EXIT_CODE_OFFSET"),
           "log_head": head, "log_tail": tail, "log_bytes": tail - head}
    if not 0 <= tail - head <= RING_BYTES:
        return rec, None
    ring = dump[RING:RING + RING_BYTES]
    at = [i % RING_BYTES for i in (head, max(head, tail - 1))]
    if max(at) >= len(ring) or (at[1] < at[0] and len(ring) < RING_BYTES):
        return rec, None
    return rec, bytes(ring[i % RING_BYTES] for i in range(head, tail))


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("dump", type=pathlib.Path)
    ap.add_argument("--console", type=pathlib.Path)
    a = ap.parse_args()
    rec, text = decode(a.dump.read_bytes())
    print(json.dumps(rec))
    if text is None:
        return 2
    if a.console:
        a.console.write_bytes(text)
    return 0 if (rec["state"], rec["exit_code"]) == ("DONE", 0) else 1


if __name__ == "__main__":
    sys.exit(main())
