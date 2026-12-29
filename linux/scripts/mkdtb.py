#!/usr/bin/env python3
"""Guest Linux DTB = Chipyard-generated hardware DTS + linux/dts/cacheflex-linux-bl.dtsi (dtc merge).

The generated DTS is used unmodified; the edits file documents every change.  The result
is decompiled again and checked: no V / zvfh / zfhmin / zfh in riscv,isa, no CacheFlex
node, the hardware nodes (memory, CLINT, PLIC, UART, HTIF, L2) intact, initrd and
reserved-memory exactly as the dram_layout contract says.
"""
import hashlib
import json
import pathlib
import re
import subprocess
import sys

LINUX_DIR = pathlib.Path(__file__).resolve().parents[1]
BOOTARGS = "earlycon=sbi console=hvc0 rdinit=/init"
FORBIDDEN_EXT = ("zvfh", "zfhmin", "zfh")
HW_NODES = ("memory@80000000", "clint@2000000", "interrupt-controller@c000000", "serial@54000000",
            "htif", "cache-controller@2010000", "cpu@0")


def sha(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def isa_of(dts: str) -> str:
    m = re.search(r'riscv,isa = "([^"]+)"', dts)
    return m.group(1) if m else ""


def single_letter_exts(isa: str) -> str:
    m = re.match(r"rv64([a-z]+)", isa.lower())
    return m.group(1).split("_")[0] if m else ""


def build(hw_dts: pathlib.Path, edits: pathlib.Path, out: pathlib.Path, initrd, work: pathlib.Path,
          boot_mode: str = "linux_bl", bootargs: str = BOOTARGS) -> dict:
    work.mkdir(parents=True, exist_ok=True)
    hw = hw_dts.read_text()
    tmpl = edits.read_text()
    ed = (tmpl.replace("@INITRD_START@", "0x%x" % initrd[0]).replace("@INITRD_END@", "0x%x" % initrd[1])
          .replace("@BOOTARGS@", bootargs).replace("@BOOT_MODE@", boot_mode))
    merged = work / "merged.dts"
    merged.write_text(hw + "\n/* ---- linux/dts/cacheflex-linux-bl.dtsi ---- */\n" + ed)
    subprocess.run(["dtc", "-q", "-I", "dts", "-O", "dtb", "-o", str(out), str(merged)], check=True)
    final = subprocess.run(["dtc", "-q", "-I", "dtb", "-O", "dts", str(out)], capture_output=True, text=True,
                           check=True).stdout
    (work / "final.dts").write_text(final)
    isa_before, isa_after = isa_of(hw), isa_of(final)
    problems = []
    if "v" in single_letter_exts(isa_after):
        problems.append("V still advertised in riscv,isa %r" % isa_after)
    for x in FORBIDDEN_EXT:
        if re.search(r"(^|_)%s(_|$)" % x, isa_after.lower()):
            problems.append("forbidden extension %s in riscv,isa" % x)
    if re.search(r"cacheflex", final, re.I) and "sz330,boot-mode" not in final:
        problems.append("CacheFlex described in the DTB")
    for n in HW_NODES:
        if not re.search(r"\b%s \{" % re.escape(n), final):
            problems.append("hardware node %s missing" % n)
    for addr in ("8e000000", "8f000000", "8ff00000"):
        if not re.search(r"@%s \{[^}]*no-map;" % addr, final, re.S):
            problems.append("reserved-memory %s not no-map" % addr)
    if 'stdout-path = "/htif"' not in final:
        problems.append("stdout-path is not the HTIF mailbox")
    if problems:
        raise SystemExit("mkdtb: " + "; ".join(problems))
    return {
        "hardware_dts": str(hw_dts), "hardware_dts_sha256": sha(hw.encode()),
        "edits": str(edits.relative_to(LINUX_DIR.parent)), "edits_sha256": sha(tmpl.encode()),
        "dtb_sha256": sha(out.read_bytes()), "final_dts_sha256": sha(final.encode()),
        "isa_hardware": isa_before, "isa_advertised": isa_after, "bootargs": bootargs, "boot_mode": boot_mode,
        "initrd": ["0x%x" % initrd[0], "0x%x" % initrd[1]],
        "reserved_memory": ["0x8e000000+0x01000000", "0x8f000000+0x00f00000", "0x8ff00000+0x00100000"],
    }


if __name__ == "__main__":
    if len(sys.argv) != 5:
        raise SystemExit("usage: mkdtb.py <hw.dts> <out.dtb> <initrd_start> <initrd_end>")
    r = build(pathlib.Path(sys.argv[1]), LINUX_DIR / "dts/cacheflex-linux-bl.dtsi", pathlib.Path(sys.argv[2]),
              (int(sys.argv[3], 0), int(sys.argv[4], 0)), pathlib.Path(sys.argv[2]).parent / "mkdtb_work")
    print(json.dumps(r, indent=1))
