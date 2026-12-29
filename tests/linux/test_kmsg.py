"""kmsg.py: decoding the guest's printk ring from the harness memory dumps.

The layout is Linux 6.2's static printk ringbuffer:
- each data block is {u64 id; text}, aligned to 8 bytes, and the low id bits give the
  descriptor index;
- the kernel reserves vsnprintf length + 1 before the trailing newline is stripped, so a
  block can be one 8-byte word longer than its info's text_len needs;
- the Phase-1 harness's post-storm dump has a cycle budget and can cut the descriptor array short.
"""
import importlib.util
import struct

from conftest import ROOT

spec = importlib.util.spec_from_file_location("kmsg", ROOT / "experiments/phase3_linux/scripts/kmsg.py")
kmsg = importlib.util.module_from_spec(spec)
spec.loader.exec_module(kmsg)

COUNT = 8
TEXTS = ["Linux version 6.2.0-cacheflex", "random: crng init done", "Run /init as init process"]
# record 1 takes one slack word, as 36 of the 63 records of the first RTL user-space boot did
RESERVED = [len(TEXTS[0]) + 1, len(TEXTS[1]) + 10, len(TEXTS[2]) + 1]


def ring():
    data, infos = bytearray(), bytearray(COUNT * kmsg.INFO_SIZE)
    for seq, (text, res) in enumerate(zip(TEXTS, RESERVED)):
        blk = struct.pack("<Q", 0xfffff000 | seq) + text.encode() + b"\n" + bytes(res)
        data += blk[:(8 + res + 7) & ~7]
        struct.pack_into("<QQHBB", infos, seq * kmsg.INFO_SIZE, seq, 1000 * seq, len(text), 0, 6 << 5)
    return bytes(data) + bytes(4096 - len(data)), bytes(infos)


def test_decode_complete_ring_with_slack_blocks():
    assert (8 + RESERVED[1] + 7) & ~7 > (8 + len(TEXTS[1]) + 7) & ~7     # the fixture exercises the slack
    log_buf, infos = ring()
    recs, problems = kmsg.decode(log_buf, infos)
    assert problems == []
    assert [r["text"] for r in recs] == TEXTS and [r["level"] for r in recs] == [6, 6, 6]


def test_decode_truncated_descriptor_dump_keeps_low_records():
    log_buf, infos = ring()
    recs, problems = kmsg.decode(log_buf, infos[:5 * kmsg.INFO_SIZE + 40])
    assert [r["text"] for r in recs] == TEXTS
    assert problems == ["printk infos dump truncated: %d of %d bytes" % (5 * kmsg.INFO_SIZE + 40, COUNT * kmsg.INFO_SIZE)]


def test_decode_reports_a_missing_block_instead_of_guessing():
    log_buf, infos = ring()
    bad = bytearray(log_buf)
    off = (8 + RESERVED[0] + 7) & ~7
    bad[off:off + 8 * 4] = bytes(32)                 # wipe record 1's id within the slack window
    recs, problems = kmsg.decode(bytes(bad), infos)
    assert [r["text"] for r in recs] == TEXTS[:1]
    assert problems and "record 1" in problems[0]
