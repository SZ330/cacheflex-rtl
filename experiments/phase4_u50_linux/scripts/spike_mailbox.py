#!/usr/bin/env python3
"""Boot the U50 firmware (OpenSBI with the mailbox console) of a LINUX_RVV bundle on Spike.  Development aid only.

    python3 experiments/phase4_u50_linux/scripts/spike_mailbox.py --bundle DIR/bundle --spike-run DIR --out DIR [--tree NAME]

--spike-run is the output directory of a spike_rvv.py run: Spike and its hart are the same here.  The device tree is
u50/NAME.dtb of the bundle, the file the card gets, less the UART, which Spike does not have (hart, CLINT and PLIC are
where the SoC has them); without --tree it is the one of that run.  The memory image is what u50-run loads: firmware, Image, initramfs and device tree at their guest addresses.  Spike has
no L2 flush register at 0x02010200; its CLINT ignores the write.  The debugger stops at the firmware's final wfi loop
and dumps the memory, where mailbox_console.py finds the console.
"""
import argparse
import json
import pathlib
import re
import subprocess
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import mailbox_console  # noqa: E402

CROSS = "/opt/eda_tools/vortex_tools/riscv64-gnu-toolchain/bin/riscv64-unknown-elf-"
DRAM, MAILBOX, DRAM_BYTES = 0x80000000, 0x8FF00000, 0x10000000
PARTS = ((0x80000000, "u50/fw_jump.bin"), (0x80200000, "Image"), (0x84000000, "initramfs.cpio"))
DTB = 0x88000000


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    for n in ("--bundle", "--spike-run", "--out"):
        ap.add_argument(n, required=True, type=pathlib.Path)
    ap.add_argument("--tree", help="<boot mode>.<list>")
    ap.add_argument("--timeout", type=int, default=900)
    a = ap.parse_args()
    a.out.mkdir(parents=True, exist_ok=True)
    out = a.out.resolve()
    image = bytearray(DTB - DRAM)
    for base, name in PARTS:
        data = (a.bundle / name).read_bytes()
        image[base - DRAM:base - DRAM + len(data)] = data
    tree = a.spike_run / "spike.dtb"
    if a.tree:
        dts = subprocess.run(["dtc", "-q", "-I", "dtb", "-O", "dts", a.bundle / "u50" / (a.tree + ".dtb")], check=True,
                             stdout=subprocess.PIPE, universal_newlines=True).stdout
        dts, n = re.subn(r"^(\t+)serial@[0-9a-f]+ \{\n.*?^\1\};\n", "", dts, flags=re.M | re.S)
        if n != 1:
            raise SystemExit("spike_mailbox: %d UART nodes in %s.dtb" % (n, a.tree))
        tree = out / "spike.dtb"
        subprocess.run(["dtc", "-q", "-I", "dts", "-O", "dtb", "-o", tree, "-"], input=dts, check=True,
                       universal_newlines=True)
    image += tree.read_bytes()
    (out / "dram.bin").write_bytes(image)
    subprocess.run([CROSS + "objcopy", "-I", "binary", "-O", "elf64-littleriscv", "-B", "riscv", "--set-start",
                    hex(DRAM), "--change-section-address", ".data=%#x" % DRAM, "--set-section-flags",
                    ".data=alloc,load,code", "dram.bin", "dram.o"], cwd=out, check=True)
    # -n: no program headers in the segment, they would lie below the start of the memory
    subprocess.run([CROSS + "ld", "-n", "-Tdata=%#x" % DRAM, "-e", hex(DRAM), "-o", "dram.elf", "dram.o"], cwd=out,
                   check=True)
    code = subprocess.run([CROSS + "objdump", "-d", "--disassemble=htif_system_reset", a.bundle / "u50/fw_jump.elf"],
                          check=True, capture_output=True, text=True).stdout
    final = re.search(r"^\s*([0-9a-f]+):.*\bwfi\b", code, re.M).group(1)
    (out / "debug.txt").write_text("until pc 0 %s\ndump\nquit\n" % final)
    spike, isa = json.loads((a.spike_run / "inputs.json").read_text())["argv"][:2]
    memory = out / ("mem.%#x.bin" % DRAM)
    memory.unlink(missing_ok=True)
    try:
        with open(out / "spike.log", "wb") as log:
            subprocess.run([spike, isa, "-m%#x:%#x" % (DRAM, DRAM_BYTES), "-d", "--debug-cmd=debug.txt", "dram.elf"],
                           cwd=out, stdin=subprocess.DEVNULL, stdout=log, stderr=log, timeout=a.timeout)
    except subprocess.TimeoutExpired:
        raise SystemExit("spike_mailbox: the firmware did not reach its final wfi in %d s" % a.timeout)
    if not memory.exists():
        raise SystemExit("spike_mailbox: Spike wrote no memory dump, see %s" % (out / "spike.log"))
    with open(memory, "rb") as f:
        f.seek(MAILBOX - DRAM)
        (out / "mailbox.bin").write_bytes(f.read(DRAM + DRAM_BYTES - MAILBOX))
    for name in (memory, out / "dram.bin", out / "dram.o", out / "dram.elf"):
        name.unlink()
    rec, text = mailbox_console.decode((out / "mailbox.bin").read_bytes())
    (out / "console.log").write_bytes(text or b"")
    print("spike_mailbox: %s, log %s" % (json.dumps(rec), out / "console.log"))
    return 0 if (rec["state"], rec["exit_code"]) == ("DONE", 0) else 1


if __name__ == "__main__":
    sys.exit(main())
