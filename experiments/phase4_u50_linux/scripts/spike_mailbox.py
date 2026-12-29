#!/usr/bin/env python3
"""Boot the U50 firmware (OpenSBI with the mailbox console) of a LINUX_RVV bundle on Spike.  Development aid only.

    python3 experiments/phase4_u50_linux/scripts/spike_mailbox.py --bundle DIR/bundle --spike-run DIR --out DIR [--tree NAME]

--spike-run is the output directory of a spike_rvv.py run: Spike and its hart are the same here.  The device tree is
u50/NAME.dtb of the bundle, the file the card gets, less the UART, which Spike does not have (hart, CLINT and PLIC are
where the SoC has them); without --tree it is the one of that run.  The memory image is what u50-run loads: firmware, Image, initramfs and device tree at their guest addresses.  Spike has
no L2 flush register at 0x02010200; its CLINT ignores the write.  The debugger stops at the firmware's final wfi loop
and dumps the memory, where mailbox_console.py finds the console.

--handoff N runs LNX-T13 (tree <boot mode>.handoff): HOST_SHARED is then a device with a cache in front of it and the
host's half of the exchange behind it, and Flush64 works (spike_hostshm/).  handoff.json has the host's verdict.
The CLINT of Spike, which would cover the L2's page, is moved to 0x03000000 in both device trees.
--skip 1 or 2 makes the guest's module leave out the discard or the clean; both runs have to fail.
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
HOST_SHARED, HOST_SHARED_END = 0x8F000000, 0x8FEFF000
CLINT, CLINT_MOVED = "2000000", "3000000"
PLUGIN = pathlib.Path(__file__).resolve().parents[1] / "spike_hostshm" / "build.sh"


def dtc(dts, dtb):
    subprocess.run(["dtc", "-q", "-I", "dts", "-O", "dtb", "-o", dtb, "-"], input=dts, check=True, universal_newlines=True)


def move_clint(dts):
    dts, n = re.subn(r"(clint@)%s( \{.*?\breg = <(?:0x0 )?0x)%s\b" % (CLINT, CLINT), r"\g<1>%s\g<2>%s" % ((CLINT_MOVED,) * 2),
                     dts, flags=re.S)
    if n != 1:
        raise SystemExit("spike_mailbox: %d CLINT nodes at 0x%s" % (n, CLINT))
    return dts


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    for n in ("--bundle", "--spike-run", "--out"):
        ap.add_argument(n, required=True, type=pathlib.Path)
    ap.add_argument("--tree", help="<boot mode>.<list>")
    ap.add_argument("--timeout", type=int, default=900)
    ap.add_argument("--handoff", type=int, metavar="ROUNDS")
    ap.add_argument("--skip", type=int, choices=(1, 2), help="with --handoff: a negative control")
    ap.add_argument("--zicbom", action="store_true", help="with --handoff: a negative control, a device tree whose core has Zicbom: "
                    "the module must not load")
    ap.add_argument("--evict", type=int, default=0, metavar="K", help="with --handoff: a line leaves the cache every K accesses")
    a = ap.parse_args()
    if a.handoff and not (a.tree or "").endswith(".handoff"):
        ap.error("--handoff needs --tree <boot mode>.handoff")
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
        if a.skip:
            dts, n = re.subn(r'(bootargs = "[^"]*)"', r'\1 CF_HANDOFF_SKIP=%d"' % a.skip, dts)
            if n != 1:
                raise SystemExit("spike_mailbox: %d bootargs in %s.dtb" % (n, a.tree))
        if a.zicbom:
            dts, n = re.subn(r'(riscv,isa = "[^"]*)";', r'\1_zicbom";\n\t\t\triscv,cbom-block-size = <0x40>;', dts)
            if n != 1:
                raise SystemExit("spike_mailbox: %d ISA strings in %s.dtb" % (n, a.tree))
        tree = out / "spike.dtb"
        dtc(move_clint(dts) if a.handoff else dts, tree)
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
    regions, devices = [(DRAM, DRAM_BYTES)], []
    if a.handoff:
        subprocess.run(["sh", PLUGIN, out / "plugin"], check=True)
        regions = [(DRAM, HOST_SHARED - DRAM), (HOST_SHARED_END, DRAM + DRAM_BYTES - HOST_SHARED_END)]
        own = subprocess.run([spike, isa, "-m" + ",".join("%#x:%#x" % r for r in regions), "--dump-dts", "dram.elf"], cwd=out,
                             check=True, stdout=subprocess.PIPE, universal_newlines=True).stdout
        dtc(move_clint(own), out / "harts.dtb")
        devices = ["--dtb=harts.dtb", "--extlib=%s" % (out / "plugin/libhostshm_spike.so"), "--device=cf_l2ctl",
                   "--device=cf_hostshm,rounds=%d,json=handoff.json,evict=%d" % (a.handoff, a.evict)]
        (out / "handoff.json").unlink(missing_ok=True)
    dumps = [out / ("mem.%#x.bin" % base) for base, _ in regions]
    for d in dumps:
        d.unlink(missing_ok=True)
    try:
        with open(out / "spike.log", "wb") as log:
            subprocess.run([spike, isa, "-m" + ",".join("%#x:%#x" % r for r in regions)] + devices +
                           ["-d", "--debug-cmd=debug.txt", "dram.elf"], cwd=out,
                           stdin=subprocess.DEVNULL, stdout=log, stderr=log, timeout=a.timeout)
    except subprocess.TimeoutExpired:
        raise SystemExit("spike_mailbox: the firmware did not reach its final wfi in %d s" % a.timeout)
    if not dumps[-1].exists():
        raise SystemExit("spike_mailbox: Spike wrote no memory dump, see %s" % (out / "spike.log"))
    with open(dumps[-1], "rb") as f:
        f.seek(MAILBOX - regions[-1][0])
        (out / "mailbox.bin").write_bytes(f.read(DRAM + DRAM_BYTES - MAILBOX))
    for name in (*dumps, out / "dram.bin", out / "dram.o", out / "dram.elf"):
        name.unlink()
    rec, text = mailbox_console.decode((out / "mailbox.bin").read_bytes())
    (out / "console.log").write_bytes(text or b"")
    print("spike_mailbox: %s, log %s" % (json.dumps(rec), out / "console.log"))
    done = (rec["state"], rec["exit_code"]) == ("DONE", 0)
    if a.handoff:
        host = json.loads((out / "handoff.json").read_text())
        print("spike_mailbox: host: %s" % json.dumps({k: v for k, v in host.items() if k != "log"}))
        done = done and host["ok"]
    return 0 if done else 1


if __name__ == "__main__":
    sys.exit(main())
