#!/usr/bin/env python3
"""Flat binary (objcopy -O binary, base 0x80000000) -> testchipip mm_t +loadmem hex.

mm_t::load_mem reads one line at a time; the last two hex digits of a line are
the byte at the lowest address, and the start address advances by line/2
bytes. 16 B per line, lowercase (parse_nibble only handles a-f).
"""
import sys


def main():
    src, dst = sys.argv[1], sys.argv[2]
    data = open(src, "rb").read()
    data += b"\0" * (-len(data) % 16)
    with open(dst, "w") as f:
        for i in range(0, len(data), 16):
            f.write(data[i:i + 16][::-1].hex() + "\n")


if __name__ == "__main__":
    main()
