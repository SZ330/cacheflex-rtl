#!/usr/bin/env python3
"""Boot the Image and initramfs of a guest bundle on the Spike ISA simulator (a minute, not the hours of an RTL run).

    source linux/env.sh
    python3 experiments/phase3_linux/scripts/spike_boot.py --bundle $P3_OUT/bundle --firmware fw_jump.elf --out DIR

A functional pre-check of guest software, never a qualification: Spike is not the RTL and this writes no receipt.
The firmware is a stock OpenSBI 1.2 generic fw_jump.elf (no project patch: Spike's HTIF lacks the Phase-1 string
device).  The device tree is results/phase3/diagnostics/spike_precheck/spike_no_v.dts with this bundle's initrd size.
Writes DIR/console.log and DIR/inputs.json (SHA-256 of everything that ran); exits 0 if the guest reached poweroff.
"""
import argparse
import hashlib
import json
import os
import pathlib
import re
import subprocess

ROOT = pathlib.Path(__file__).resolve().parents[3]
DTS = ROOT / "results/phase3/diagnostics/spike_precheck/spike_no_v.dts"
SPIKE = "/opt/tools/riscv-tools/bin/spike"
FW_BASE, INITRD_BASE = 0x80000000, 0x84000000
LDS = """OUTPUT_ARCH(riscv)
ENTRY(_start)
SECTIONS {
  . = 0x%x;
  .fw : { KEEP(*(.fw)) }
  . = 0x%x;
  .initrd : { KEEP(*(.initrd)) }
}
_start = 0x%x;
tohost = 0x%x;
fromhost = 0x%x;
"""


def sha256(p) -> str:
    return hashlib.sha256(pathlib.Path(p).read_bytes()).hexdigest()


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--bundle", required=True, type=pathlib.Path)
    ap.add_argument("--firmware", required=True, type=pathlib.Path)
    ap.add_argument("--out", required=True, type=pathlib.Path)
    ap.add_argument("--spike", default=SPIKE)
    ap.add_argument("--timeout", type=int, default=900, help="seconds (default 900)")
    a = ap.parse_args()
    cross = os.environ.get("P3_CROSS")
    if not cross:
        ap.error("source linux/env.sh first (P3_CROSS)")
    a.out.mkdir(parents=True, exist_ok=True)

    def tool(name, *argv):
        return subprocess.run([cross + name, *map(str, argv)], check=True, capture_output=True, text=True).stdout

    # one ELF with the firmware at the start of RAM and the initramfs where the bundle's DRAM image puts it
    # (Spike's --initrd would place it at the end of RAM, on top of the reserved regions)
    syms = {f[2]: int(f[0], 16) for f in (ln.split() for ln in tool("nm", a.firmware).splitlines()) if len(f) == 3}
    tool("objcopy", "-O", "binary", a.firmware, a.out / "fw.bin")
    for sec, src in (("fw", a.out / "fw.bin"), ("initrd", a.bundle / "initramfs.cpio")):
        tool("objcopy", "-I", "binary", "-O", "elf64-littleriscv", "-B", "riscv", "--rename-section", ".data=." + sec,
             src, a.out / (sec + ".o"))
    (a.out / "boot.ld").write_text(LDS % (FW_BASE, INITRD_BASE, FW_BASE, syms["tohost"], syms["fromhost"]))
    tool("ld", "-T", a.out / "boot.ld", "-o", a.out / "boot.elf", a.out / "fw.o", a.out / "initrd.o")

    end = INITRD_BASE + (a.bundle / "initramfs.cpio").stat().st_size
    dts, n = re.subn(r"(linux,initrd-end = <0x0 )0x[0-9a-f]+>", r"\g<1>0x%x>" % end, DTS.read_text())
    if n != 1:
        raise SystemExit("spike_boot: %s has no linux,initrd-end" % DTS)
    (a.out / "spike.dts").write_text(dts)
    subprocess.run(["dtc", "-q", "-I", "dts", "-O", "dtb", "-o", str(a.out / "spike.dtb"), str(a.out / "spike.dts")], check=True)

    isa = re.search(r'riscv,isa = "([^"]+)"', dts).group(1)
    argv = [a.spike, "--isa=" + isa, "-m256", "--dtb=%s" % (a.out / "spike.dtb"), "--kernel=%s" % (a.bundle / "Image"),
            str(a.out / "boot.elf")]
    inputs = {"argv": argv, "sha256": {str(p): sha256(p) for p in (
        a.spike, a.firmware, a.bundle / "Image", a.bundle / "initramfs.cpio", a.bundle / "cacheflex.ko", a.out / "spike.dts")}}
    if (a.bundle / "bundle_manifest.json").exists():
        inputs["bundle_manifest_sha256"] = sha256(a.bundle / "bundle_manifest.json")
    (a.out / "inputs.json").write_text(json.dumps(inputs, indent=1, sort_keys=True) + "\n")
    try:
        raw = subprocess.run(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                             timeout=a.timeout).stdout
    except subprocess.TimeoutExpired as e:
        raw = (e.stdout or b"") + b"\nspike_boot: timeout\n"
    text = raw.replace(b"\r", b"").replace(b"\0", b"").decode(errors="replace")
    (a.out / "console.log").write_text(text)
    for ln in text.splitlines():
        if re.search(r"@@CF (RESULT|CHECK \S+ \S+ FAIL|DONE)|Kernel panic|Oops|BUG:|WARNING:", ln):
            print(ln[:200])
    done = "reboot: Power down" in text
    print("spike_boot: %s, log %s" % ("guest powered off" if done else "guest did NOT reach poweroff", a.out / "console.log"))
    return 0 if done else 1


if __name__ == "__main__":
    raise SystemExit(main())
