#!/usr/bin/env python3
"""Decode the guest kernel's printk ring buffer from the harness memory dumps of a boot run.

    kmsg.py LOG_BUF_BIN PRINTK_INFOS_BIN [--out kernel_log.txt]

run_boot.py dumps (+dump, at exit or HANG) the Linux 6.2 static printk ringbuffer:
__log_buf (text data ring, CONFIG_LOG_BUF_SHIFT=17 -> 128 KiB) and _printk_rb_static_infos
(2^(17-5) = 4096 struct printk_info of 88 bytes: u64 seq, u64 ts_nsec, u16 text_len,
u8 facility, u8 flags:5/level:3, u32 caller_id, char subsystem[16], char device[48]).
Each data block is {unsigned long id; char text[text_len]} padded to 8 bytes; the record of
descriptor index i has id & (count - 1) == i.  A boot that never wraps the 128 KiB ring keeps
every record, so the decoded log is the complete kernel log (KERN_DEBUG included), which
the console only shows down to the console loglevel.
"""
import argparse
import pathlib
import struct
import sys

INFO_SIZE = 88


def decode(log_buf: bytes, infos: bytes):
    count = len(infos) // INFO_SIZE
    if count == 0 or count & (count - 1):
        raise ValueError("printk infos dump is not a power-of-two array of %d-byte records" % INFO_SIZE)
    recs = {}
    for i in range(count):
        seq, ts, tlen, fac, fl = struct.unpack_from("<QQHBB", infos, i * INFO_SIZE)
        if tlen and seq % count == i:
            recs[seq] = (ts, tlen, fl >> 5)
    out, off, problems = [], 0, []
    for seq in sorted(recs):
        if seq != (out[-1]["seq"] + 1 if out else min(recs)):
            problems.append("sequence gap before %d" % seq)
        ts, tlen, level = recs[seq]
        if off + 8 + tlen > len(log_buf):
            problems.append("record %d runs past the data ring (wrapped buffer)" % seq)
            break
        bid = struct.unpack_from("<Q", log_buf, off)[0]
        if bid & (count - 1) != seq % count:
            problems.append("record %d: data block id 0x%x does not match its descriptor" % (seq, bid))
            break
        text = log_buf[off + 8:off + 8 + tlen].decode("utf-8", "replace")
        out.append({"seq": seq, "ts_ns": ts, "level": level, "text": text})
        off += (8 + tlen + 7) & ~7
    return out, problems


def render(recs) -> str:
    return "".join("[%5d.%06d] <%d> %s\n" % (r["ts_ns"] // 10**9, (r["ts_ns"] // 1000) % 10**6, r["level"], r["text"])
                   for r in recs)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("log_buf")
    ap.add_argument("infos")
    ap.add_argument("--out")
    a = ap.parse_args()
    recs, problems = decode(pathlib.Path(a.log_buf).read_bytes(), pathlib.Path(a.infos).read_bytes())
    text = render(recs)
    if a.out:
        pathlib.Path(a.out).write_text(text)
    else:
        sys.stdout.write(text)
    for p in problems:
        print("kmsg: %s" % p, file=sys.stderr)
    return 1 if problems or not recs else 0


if __name__ == "__main__":
    sys.exit(main())
