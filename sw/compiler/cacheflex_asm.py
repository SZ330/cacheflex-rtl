#!/usr/bin/env python3
"""cacheflex_asm.py - deterministic CacheFlex assembler / disassembler, ELF verifier and build-time
generators for the RV64/RVV guest toolchain (COMPILER_SW_SPEC.md CC-001..017, BE-03, BE-07).

Single source of truth: the seven ops come from contracts/generated/cacheflex_asm_table.json (and its
golden / illegal vectors), CSR numbers from contracts/generated/cacheflex_isa.h, the memory map from
contracts/generated/cacheflex_memmap.h, tolerances / versions / profiles from
contracts/interface_registry.json.  Nothing here restates an encoding, CSR number or address.

Subcommands
  asm TEXT...                 CacheFlex assembly -> 32-bit words
  disasm WORD...              words -> canonical assembly ("illegal" for ISA-DEC-01 rejects)
  roundtrip [--gcc GCC]       golden vectors: table asm <-> word, and .insn source -> GCC object ->
                              words (no silent NOP), plus every illegal vector rejected (BE-03, CC-T01/T05)
  annotate ELF                objdump -d with CacheFlex words disassembled (readable disassembly, BE-07)
  verify-elf ELF --variant BL|CF [--vlen N] [--json OUT]
                              histograms + gates: BL has zero CacheFlex ops, CF issues spm_* ops,
                              privileged ops and SPM CSR accesses only in .text.monitor, zero scalar
                              FP16 instructions, no zvfh/zfh/zfhmin in the ELF arch attribute, guest
                              ISA and e_flags ABI (registry guest_abi), 4 KiB-aligned PT_LOADs, ABI
                              stamp (CC-T08..T10, BE-04..07)
  gen-header --out H          cf_registry_gen.h (SW-009 tolerances, input ranges, versions)
  gen-ld --out LD             cf_memmap.ld (linker symbols + MEMORY from cacheflex_memmap.h)
  manifest ELF ...            CFIM image manifest (registry image_manifest), schema-validated; segments
                              are the exact PT_LOADs the U50 loader matches; stack / bss / trap vector /
                              mailbox are the ELF's own, in guest DRAM and mapped by the image; written
                              only if the ELF also passes verify-elf for the profile and its ISA, stamp
                              and provenance match (fail closed: no manifest otherwise)
  toolchain-id --cc CC ...    exact compiler identity: target triple, version, recorded commit and the
                              SHA-256 of every component the driver runs or links (CC-001..005)
  capability-report ...       toolchain / op support report (CC-016..017)
"""

import argparse
import hashlib
import json
import os
import pathlib
import re
import shutil
import struct
import subprocess
import sys
import tempfile
from collections import Counter
from typing import Any, Dict, List, Optional, Sequence, Tuple

HERE = pathlib.Path(__file__).resolve().parent
REPO = HERE.parent.parent
CONTRACTS = REPO / "contracts"
GENERATED = CONTRACTS / "generated"
sys.path.insert(0, str(CONTRACTS))

from cfcontracts import fp16scan, isa as cfisa, minischema  # noqa: E402
from cfcontracts.registry import load_registry, to_int  # noqa: E402

TOOLCHAIN_BIN = os.environ.get("CF_RISCV_BIN", "/opt/eda_tools/vortex_tools/riscv64-gnu-toolchain/bin")
PREFIX = "riscv64-unknown-elf-"
NOP = 0x00000013
MONITOR_SECTIONS = (".text.monitor",)


def tool(name: str) -> str:
    return str(pathlib.Path(TOOLCHAIN_BIN) / (PREFIX + name))


# --------------------------------------------------------------------------------------------------
# table / header loading
# --------------------------------------------------------------------------------------------------
def load_table() -> Dict[str, Any]:
    return json.loads((GENERATED / "cacheflex_asm_table.json").read_text(encoding="utf-8"))


def table_as_registry(table: Dict[str, Any]) -> Dict[str, Any]:
    """cfcontracts.isa works on {"isa": {...}}; the generated table carries the same entries."""
    return {"isa": {"instructions": table["instructions"], "opcode_spaces": table["opcode_spaces"]}}


_DEFINE = re.compile(r"^#define\s+(CF_\w+)\s+\(?\s*(0x[0-9A-Fa-f]+|\d+)(?:u|ull|ul)?\s*\)?\s*(?:/\*.*)?$")


def header_defines(path: pathlib.Path) -> Dict[str, int]:
    out = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        m = _DEFINE.match(line.strip())
        if m:
            out[m.group(1)] = int(m.group(2), 0)
    return out


def spm_csrs() -> Dict[int, str]:
    d = header_defines(GENERATED / "cacheflex_isa.h")
    return {v: k[len("CF_CSR_"):].lower() for k, v in d.items() if k.startswith("CF_CSR_SPM_")}


def custom_opcodes(table: Dict[str, Any]) -> Dict[int, str]:
    return {to_int(v["opcode"]): k for k, v in table["opcode_spaces"].items()}


# --------------------------------------------------------------------------------------------------
# asm / disasm / roundtrip
# --------------------------------------------------------------------------------------------------
def cmd_asm(args) -> int:
    reg = table_as_registry(load_table())
    for text in args.text:
        print("0x%08X" % cfisa.assemble(reg, text))
    return 0


def cmd_disasm(args) -> int:
    reg = table_as_registry(load_table())
    for w in args.word:
        print(cfisa.disassemble(reg, int(w, 0)))
    return 0


def _objdump_words(objdump_text: str) -> List[Tuple[str, int, str]]:
    """[(section, word, mnemonic-text)] for every 32-bit instruction line."""
    out, sec = [], ""
    for line in objdump_text.splitlines():
        m = re.match(r"^Disassembly of section (\S+):", line)
        if m:
            sec = m.group(1)
            continue
        m = re.match(r"^\s*([0-9a-f]+):\s+([0-9a-f]{8})\s+(.*)$", line)
        if m:
            out.append((sec, int(m.group(2), 16), m.group(3).strip()))
    return out


def roundtrip_report(gcc: str) -> Dict[str, Any]:
    table = load_table()
    reg = table_as_registry(table)
    rep: Dict[str, Any] = {"golden": [], "illegal": [], "errors": []}
    for gv in table["golden_vectors"]:
        word = to_int(gv["word"])
        a = cfisa.assemble(reg, gv["asm"])
        d = cfisa.disassemble(reg, word)
        ok = a == word and d == gv["asm"] and cfisa.assemble(reg, d) == word and word != NOP
        rep["golden"].append({"asm": gv["asm"], "word": "0x%08X" % word, "table_asm_ok": ok})
        if not ok:
            rep["errors"].append("table round trip failed: %s" % gv["asm"])
    for iv in table["illegal_vectors"]:
        word = to_int(iv["word"])
        dec = cfisa.decode(reg, word)
        rej = "illegal" in dec
        rep["illegal"].append({"word": "0x%08X" % word, "reason": iv["reason"], "rejected": rej})
        if not rej:
            rep["errors"].append("illegal vector accepted: 0x%08X (%s)" % (word, iv["reason"]))
    # source -> object -> disassembly with the real toolchain
    with tempfile.TemporaryDirectory(dir=os.environ.get("TMPDIR")) as td:
        src = pathlib.Path(td) / "golden.S"
        obj = pathlib.Path(td) / "golden.o"
        src.write_text(".text\n.globl golden\ngolden:\n" + "".join("  %s\n" % gv["insn"] for gv in table["golden_vectors"]))
        r = subprocess.run([gcc, "-march=rv64imafdv", "-mabi=lp64d", "-c", str(src), "-o", str(obj)],
                           capture_output=True, text=True)
        if r.returncode:
            rep["errors"].append("gcc failed: " + r.stderr.strip())
            rep["gcc_words"] = []
        else:
            dump = subprocess.run([tool("objdump"), "-d", "-w", str(obj)], capture_output=True, text=True, check=True).stdout
            words = [w for _, w, _ in _objdump_words(dump)]
            rep["gcc_words"] = ["0x%08X" % w for w in words]
            expect = [to_int(gv["word"]) for gv in table["golden_vectors"]]
            if words != expect:
                rep["errors"].append("gcc .insn object words differ from golden vectors")
            if NOP in words:
                rep["errors"].append("silent NOP emitted")
            for w in words:
                if "illegal" in cfisa.decode(reg, w):
                    rep["errors"].append("gcc emitted an illegal CacheFlex word 0x%08X" % w)
    rep["pass"] = not rep["errors"]
    return rep


def cmd_roundtrip(args) -> int:
    rep = roundtrip_report(args.gcc or tool("gcc"))
    text = json.dumps(rep, indent=1, sort_keys=True)
    if args.json:
        pathlib.Path(args.json).write_text(text + "\n")
    print("roundtrip: %d golden, %d illegal, %s" % (len(rep["golden"]), len(rep["illegal"]),
                                                    "PASS" if rep["pass"] else "FAIL: " + "; ".join(rep["errors"])))
    return 0 if rep["pass"] else 1


# --------------------------------------------------------------------------------------------------
# ELF parsing (ELF64 little-endian)
# --------------------------------------------------------------------------------------------------
class Elf:
    def __init__(self, path: str):
        self.path = path
        self.data = pathlib.Path(path).read_bytes()
        d = self.data
        if d[:4] != b"\x7fELF" or d[4] != 2 or d[5] != 1:
            raise ValueError("%s: not an ELF64 little-endian file" % path)
        (self.e_type, self.e_machine, _, self.entry, phoff, shoff, self.e_flags, _, phentsize, phnum, shentsize,
         shnum, shstrndx) = struct.unpack_from("<HHIQQQIHHHHHH", d, 16)
        self.phdrs = []
        for i in range(phnum):
            t, fl, off, va, pa, fsz, msz, al = struct.unpack_from("<IIQQQQQQ", d, phoff + i * phentsize)
            self.phdrs.append(dict(type=t, flags=fl, offset=off, vaddr=va, paddr=pa, filesz=fsz, memsz=msz, align=al))
        raw = []
        for i in range(shnum):
            raw.append(struct.unpack_from("<IIQQQQIIQQ", d, shoff + i * shentsize))
        names = raw[shstrndx] if shnum else None
        self.sections = []
        for (nm, t, fl, addr, off, size, link, info, al, es) in raw:
            name = self._str(names[4], nm) if names else ""
            self.sections.append(dict(name=name, type=t, flags=fl, addr=addr, offset=off, size=size, link=link,
                                      entsize=es))
        self.symbols = {}
        for s in self.sections:
            if s["type"] == 2:  # SHT_SYMTAB
                strtab = self.sections[s["link"]]
                for k in range(s["size"] // 24):
                    nm, info, other, shndx, val, sz = struct.unpack_from("<IBBHQQ", d, s["offset"] + k * 24)
                    if nm:
                        self.symbols[self._str(strtab["offset"], nm)] = val

    def _str(self, base: int, off: int) -> str:
        end = self.data.index(b"\0", base + off)
        return self.data[base + off:end].decode("ascii", "replace")

    def section(self, name: str) -> Optional[Dict[str, Any]]:
        return next((s for s in self.sections if s["name"] == name), None)

    def section_bytes(self, name: str) -> bytes:
        s = self.section(name)
        return self.data[s["offset"]:s["offset"] + s["size"]] if s else b""


def abi_stamp(elf: Elf) -> Optional[Dict[str, Any]]:
    b = elf.section_bytes(".cacheflex.abi")
    if len(b) < 112:
        return None
    magic, sver, pabi, sisa, prof, vlen = struct.unpack_from("<6I", b, 0)
    txt = lambda o, n: b[o:o + n].split(b"\0")[0].decode("ascii", "replace")  # noqa: E731
    return dict(magic=magic, stamp_version=sver, project_abi_version=pabi, spm_isa_version=sisa,
                hardware_profile_code=prof, vlen_bits=vlen, source_sha=txt(24, 40), build_id=txt(64, 32),
                schema_version=txt(96, 16))


def stamp_errors(st: Optional[Dict[str, Any]], reg: Dict[str, Any], prof: Optional[Dict[str, Any]]) -> List[str]:
    """IC-001 stamp against the registry and the image's hardware profile (CC-006..011, CC-T08).
    The toolchain stamps exactly the ratified versions, so any other project ABI or SPM ISA version
    means the image was not built against this contract: it fails closed at link and package time."""
    if st is None:
        return ["missing .cacheflex.abi stamp (IC-001)"]
    errs = []
    v = reg["versions"]
    if st["magic"] != header_defines(GENERATED / "cacheflex_runtime.h").get("CF_ABI_STAMP_MAGIC"):
        errs.append("ABI stamp magic")
    want_abi = to_int(v["project_abi_version"]["packed"])
    if st["project_abi_version"] != want_abi:
        errs.append("ABI stamp project_abi_version 0x%08x != registry 0x%08x" % (st["project_abi_version"], want_abi))
    if st["schema_version"] != v["result_schema_version"]:
        errs.append("ABI stamp schema_version %r != registry %r" % (st["schema_version"], v["result_schema_version"]))
    if not re.fullmatch(r"[0-9a-f]{40}", st["source_sha"]):
        errs.append("ABI stamp source_sha %r is not 40 lowercase hex" % st["source_sha"])
    if not st["build_id"]:
        errs.append("ABI stamp build_id is empty")
    if prof is None:
        errs.append("ABI stamp hardware profile 0x%04x is not a registry profile" % st["hardware_profile_code"])
        return errs
    if st["hardware_profile_code"] != to_int(prof["code"]):
        errs.append("ABI stamp profile 0x%04x != %s (0x%04x)" % (st["hardware_profile_code"], prof["id"], to_int(prof["code"])))
    if st["vlen_bits"] != prof["vlen_bits"]:
        errs.append("ABI stamp vlen %d != profile %s vlen %d" % (st["vlen_bits"], prof["id"], prof["vlen_bits"]))
    want_isa = to_int(v["spm_isa_version"]["packed"]) if prof["mode"] == "CF" else 0
    if st["spm_isa_version"] != want_isa:
        errs.append("ABI stamp spm_isa_version 0x%04x != 0x%04x" % (st["spm_isa_version"], want_isa))
    return errs


def scalar_fp16_word(word: int) -> bool:
    """Raw-encoding Zfh/Zfhmin check, independent of which extensions objdump knows how to print:
    FLH/FSH (LOAD-FP/STORE-FP funct3 = 1; vector loads/stores use 0/5/6/7), fused multiply-add and
    OP-FP with fmt = H, and FCVT.{S,D,Q}.H (OP-FP conversion group with rs2 = H)."""
    op, f3, fmt = word & 0x7F, (word >> 12) & 7, (word >> 25) & 3
    if op in (0x07, 0x27):
        return f3 == 1
    if op in (0x43, 0x47, 0x4B, 0x4F):
        return fmt == 2
    if op == 0x53:
        return fmt == 2 or ((word >> 27) == 0x08 and ((word >> 20) & 0x1F) == 2)
    return False


def arch_attribute(path: str) -> str:
    r = subprocess.run([tool("readelf"), "-A", path], capture_output=True, text=True)
    m = re.search(r'Tag_RISCV_arch:\s*"([^"]+)"', r.stdout)
    return m.group(1) if m else ""


# Owner ruling on FW-T03 / CC-T10 (ISA_ABI_SPEC §6 IC-001, COMPILER_SW_SPEC §2 CC-006..011): GCC/binutils
# record these multi-letter extensions in Tag_RISCV_arch as implied by the declared base letters, so an
# ISA string need not repeat them.  Any other multi-letter extension in an ELF (zfh, zfhmin, zvfh, zvfhmin,
# zba, zbb, zvl256b, ...) is rejected unless the ISA string declares it.
IMPLIED_MULTI_LETTER = frozenset(("zicsr", "zifencei", "zmmul", "zve32x", "zve32f", "zve64x", "zve64f", "zve64d",
                                  "zvl32b", "zvl64b", "zvl128b"))


def isa_extensions(isa: str) -> Optional[Tuple[frozenset, frozenset]]:
    """(single-letter, multi-letter) extensions of an -march string ("rv64imafdv", "rv64gv_zba") or an ELF
    Tag_RISCV_arch attribute ("rv64i2p1_m2p0_..._v1p0_zicsr2p0"), versions dropped and g -> imafd; None if
    it is not an RV64 ISA string."""
    m = re.fullmatch(r"rv64([a-z0-9]*)((?:_[a-z0-9]+)*)", isa.lower())
    if not m:
        return None
    single = set(re.findall(r"([a-z])(?:\d+(?:p\d+)?)?", m.group(1)))
    multi = set()
    for tok in m.group(2).split("_")[1:]:
        name = re.sub(r"\d+p\d+$", "", tok)
        (single if len(name) == 1 else multi).add(name)
    if "g" in single:
        single = (single - {"g"}) | set("imafd")
    return frozenset(single), frozenset(multi)


def isa_errors(declared: str, arch: str, what: str = "isa_string") -> List[str]:
    """FW-T03 / CC-T10: an ELF's Tag_RISCV_arch against a declared ISA string - identical single-letter
    extensions, and every multi-letter extension of the ELF not in IMPLIED_MULTI_LETTER declared."""
    have, want = isa_extensions(declared), isa_extensions(arch)
    if want is None:
        return ["ELF Tag_RISCV_arch %r is not an RV64 ISA string" % arch]
    if have is None:
        return ["%s %r is not an RV64 ISA string" % (what, declared)]
    errs = []
    if have[0] != want[0]:
        errs.append("%s %r != ELF Tag_RISCV_arch %r (base extensions %s vs %s)" % (
            what, declared, arch, "".join(sorted(have[0])), "".join(sorted(want[0]))))
    undeclared = sorted(want[1] - IMPLIED_MULTI_LETTER - have[1])
    if undeclared:
        errs.append("ELF Tag_RISCV_arch %r uses %s not declared in %s %r" % (arch, ", ".join(undeclared), what, declared))
    return errs


# RISC-V psABI ELF header: e_machine EM_RISCV, e_flags RVC / float ABI / RVE / TSO
EM_RISCV, ET_EXEC = 243, 2
EF_RISCV_RVC, EF_RISCV_FLOAT_ABI, EF_RISCV_RVE, EF_RISCV_TSO = 0x1, 0x6, 0x8, 0x10
FLOAT_ABI = {"": 0x0, "f": 0x2, "d": 0x4, "q": 0x6}  # lp64 / lp64f / lp64d / lp64q
FLOAT_ABI_NAME = {0x0: "soft-float", 0x2: "single-float", 0x4: "double-float", 0x6: "quad-float"}


def abi_errors(elf: Elf, mabi: str, march: str) -> List[str]:
    """CC-006..011 / CC-T08: the ELF header ABI against the registry guest ABI (guest_abi.mabi / march) - an
    RV64 executable whose e_flags float ABI is the declared one (lp64d: double-float), not RV64E, and with
    RVC / TSO set only when the declared ISA has C / Ztso.  GNU ld already refuses to link objects of
    different float ABIs; this rejects a whole image built for another ABI."""
    m = re.fullmatch(r"lp64([fdq]?)", mabi)
    ext = isa_extensions(march)
    if not m or ext is None:
        return ["guest_abi %r / %r is not an RV64 ABI" % (mabi, march)]
    errs = []
    if elf.e_machine != EM_RISCV or elf.e_type != ET_EXEC:
        errs.append("ELF is not a RISC-V executable (e_machine %d, e_type %d)" % (elf.e_machine, elf.e_type))
    fl = elf.e_flags
    if fl & EF_RISCV_FLOAT_ABI != FLOAT_ABI[m.group(1)]:
        errs.append("ELF e_flags 0x%x: %s ABI != guest_abi.mabi %s (%s)" % (
            fl, FLOAT_ABI_NAME[fl & EF_RISCV_FLOAT_ABI], mabi, FLOAT_ABI_NAME[FLOAT_ABI[m.group(1)]]))
    if fl & EF_RISCV_RVE:
        errs.append("ELF e_flags 0x%x: RV64E ABI != guest_abi.mabi %s" % (fl, mabi))
    if fl & EF_RISCV_RVC and "c" not in ext[0]:
        errs.append("ELF e_flags 0x%x: RVC set but guest_abi.march %s has no C" % (fl, march))
    if fl & EF_RISCV_TSO and "ztso" not in ext[1]:
        errs.append("ELF e_flags 0x%x: TSO set but guest_abi.march %s has no Ztso" % (fl, march))
    if fl & ~(EF_RISCV_RVC | EF_RISCV_FLOAT_ABI | EF_RISCV_RVE | EF_RISCV_TSO):
        errs.append("ELF e_flags 0x%x: unknown flag bits" % fl)
    return errs


def load_segments(elf: Elf) -> List[Dict[str, Any]]:
    """The PT_LOAD segments a loader places (p_memsz != 0), as the CFIM manifest records them: exact
    p_paddr / p_memsz / perms, SHA-256 of the file bytes zero-extended to p_memsz (host/src/u50_load.c)."""
    segs = []
    for ph in (p for p in elf.phdrs if p["type"] == 1 and p["memsz"]):
        if ph["filesz"] > ph["memsz"] or ph["offset"] + ph["filesz"] > len(elf.data):
            raise ValueError("PT_LOAD at 0x%x out of bounds" % ph["paddr"])
        img = elf.data[ph["offset"]:ph["offset"] + ph["filesz"]] + b"\0" * (ph["memsz"] - ph["filesz"])
        perms = ("R" if ph["flags"] & 4 else "") + ("W" if ph["flags"] & 2 else "") + ("X" if ph["flags"] & 1 else "")
        segs.append({"gpa": ph["paddr"], "size": ph["memsz"], "perms": perms, "sha256": hashlib.sha256(img).hexdigest()})
    return segs


def segment_errors(elf: Elf) -> List[str]:
    """FW-T04 / registry image_manifest.segments: every loaded segment starts and ends 4 KiB aligned in the
    ELF itself, so the manifest can state its exact size (never a size rounded up past p_memsz)."""
    try:
        segs = load_segments(elf)
    except ValueError as e:
        return [str(e)]
    errs = ["PT_LOAD at 0x%x size 0x%x not 4 KiB aligned" % (s["gpa"], s["size"])
            for s in segs if s["gpa"] % 4096 or s["size"] % 4096]
    return errs or ([] if segs else ["no loadable segment"])


# --------------------------------------------------------------------------------------------------
# verify-elf
# --------------------------------------------------------------------------------------------------
def scan(path: str) -> Dict[str, Any]:
    table = load_table()
    reg = table_as_registry(table)
    priv = {i["mnemonic"] for i in table["instructions"] if i["privilege"] != "U"}
    copc = custom_opcodes(table)
    csrs = spm_csrs()
    # another e_machine has no RISC-V code to decode; verify fails it on the ELF header (abi_errors)
    dump = "" if Elf(path).e_machine != EM_RISCV else \
        subprocess.run([tool("objdump"), "-d", "-w", path], capture_output=True, text=True, check=True).stdout
    hist: Counter = Counter()
    cf_by_section: Dict[str, Counter] = {}
    violations, illegal, annotated = [], [], []
    vec = 0
    fp16_raw = []
    for sec, word, text in _objdump_words(dump):
        mn = text.split()[0] if text else "?"
        if scalar_fp16_word(word) and not fp16scan.scalar_fp16_hits("0: %08x %s" % (word, text)):
            fp16_raw.append("%s: 0x%08X %s (raw scalar FP16 encoding)" % (sec, word, text))
        if (word & 0x7F) in copc:
            d = cfisa.decode(reg, word)
            if "illegal" in d:
                illegal.append({"section": sec, "word": "0x%08X" % word, "reason": d["illegal"]})
                continue
            mn = d["mnemonic"]
            cf_by_section.setdefault(sec, Counter())[mn] += 1
            annotated.append("%s: 0x%08X %s" % (sec, word, cfisa.disassemble(reg, word)))
            if mn in priv and sec not in MONITOR_SECTIONS:
                violations.append("privileged %s in %s (0x%08X)" % (mn, sec, word))
        elif (word & 0x7F) == 0x73 and ((word >> 12) & 7) not in (0, 4):
            csr = word >> 20
            if csr in csrs:
                hist["csr_" + csrs[csr]] += 1
                if sec not in MONITOR_SECTIONS:
                    violations.append("SPM CSR 0x%03x (%s) accessed in %s" % (csr, csrs[csr], sec))
        if mn.startswith("v"):
            vec += 1
        hist[mn] += 1
    cf_total: Counter = Counter()
    for c in cf_by_section.values():
        cf_total.update(c)
    return {
        "histogram": dict(sorted(hist.items())),
        "cf_ops": {i["mnemonic"]: cf_total.get(i["mnemonic"], 0) for i in table["instructions"]},
        "cf_ops_by_section": {k: dict(sorted(v.items())) for k, v in sorted(cf_by_section.items())},
        "vector_instructions": vec,
        "privilege_violations": violations,
        "illegal_custom_words": illegal,
        "scalar_fp16": [h[1] for h in fp16scan.scalar_fp16_hits(dump)] + fp16_raw,
        "cf_disassembly": annotated,
    }


def verify(path: str, variant: str, vlen: Optional[int]) -> Dict[str, Any]:
    rep = scan(path)
    errors = list(rep["privilege_violations"])
    reg = load_registry()
    user_ops = ("spm_ld", "spm_st", "spm_cp", "spm_wb")
    if rep["illegal_custom_words"]:
        errors.append("illegal CacheFlex encodings present")
    if rep["scalar_fp16"]:
        errors.append("%d scalar FP16 instructions (CC-T10)" % len(rep["scalar_fp16"]))
    total = sum(rep["cf_ops"].values())
    if variant == "BL" and total:
        errors.append("BL image contains %d CacheFlex ops (BE-07)" % total)
    if variant == "CF" and not all(rep["cf_ops"][m] > 0 for m in user_ops):
        errors.append("CF image lacks one of %s" % (user_ops,))
    arch = arch_attribute(path)
    rep["arch_attribute"] = arch
    if re.search(r"(^|_)(zvfhmin|zvfh|zfhmin|zfh)\d", arch):
        errors.append("FP16 extension in ELF arch attribute: %s" % arch)
    # FW-T03 / CC-T10: the image targets exactly the ratified guest ISA (registry guest_abi.march)
    errors.extend(isa_errors(reg["guest_abi"]["march"], arch, "guest_abi.march"))
    elf = Elf(path)
    # CC-006..011 / CC-T08: ... and the ratified calling convention (registry guest_abi.mabi, ELF e_flags)
    rep["e_flags"] = "0x%x" % elf.e_flags
    errors.extend(abi_errors(elf, reg["guest_abi"]["mabi"], reg["guest_abi"]["march"]))
    errors.extend(segment_errors(elf))
    st = abi_stamp(elf)
    rep["abi_stamp"] = st
    p = None
    if st is not None:
        p = {to_int(q["code"]): q for q in reg["hardware_profiles"]["profiles"]}.get(st["hardware_profile_code"])
    errors.extend(stamp_errors(st, reg, p))
    if st is not None:
        if p is not None and p["mode"] != variant:
            errors.append("ABI stamp profile 0x%04x does not match variant %s" % (st["hardware_profile_code"], variant))
        if vlen is not None and st["vlen_bits"] != vlen:
            errors.append("ABI stamp vlen %d != %d" % (st["vlen_bits"], vlen))
    if elf.section(".text.monitor") is None:
        errors.append("no .text.monitor section (privilege separation)")
    rep["image_sha256"] = hashlib.sha256(elf.data).hexdigest()  # the exact image this result describes
    rep["variant"] = variant
    rep["errors"] = errors
    rep["pass"] = not errors
    return rep


def cmd_verify(args) -> int:
    rep = verify(args.elf, args.variant, args.vlen)
    if args.json:
        pathlib.Path(args.json).write_text(json.dumps(rep, indent=1, sort_keys=True) + "\n")
    if args.hist:
        with open(args.hist, "w") as f:
            f.write("# %s variant=%s\n" % (os.path.basename(args.elf), args.variant))
            for k, v in rep["cf_ops"].items():
                f.write("cf %-16s %d\n" % (k, v))
            for k, v in rep["histogram"].items():
                f.write("insn %-16s %d\n" % (k, v))
    cf = " ".join("%s=%d" % kv for kv in rep["cf_ops"].items())
    # a failure goes to stderr so it stays visible when the build discards the PASS lines
    print("verify-elf %s [%s]: %s | %s" % (args.elf, args.variant, cf,
                                         "PASS" if rep["pass"] else "FAIL: " + "; ".join(rep["errors"])),
          file=sys.stdout if rep["pass"] else sys.stderr)
    return 0 if rep["pass"] else 1


def cmd_annotate(args) -> int:
    reg = table_as_registry(load_table())
    copc = custom_opcodes(load_table())
    dump = subprocess.run([tool("objdump"), "-d", "-w", args.elf], capture_output=True, text=True, check=True).stdout
    out = []
    for line in dump.splitlines():
        m = re.match(r"^(\s*[0-9a-f]+:\s+)([0-9a-f]{8})(\s+)(.*)$", line)
        if m and (int(m.group(2), 16) & 0x7F) in copc:
            line = "%s%s%s%s" % (m.group(1), m.group(2), m.group(3), cfisa.disassemble(reg, int(m.group(2), 16)))
        out.append(line)
    text = "\n".join(out) + "\n"
    if args.out:
        pathlib.Path(args.out).write_text(text)
    else:
        sys.stdout.write(text)
    return 0


# --------------------------------------------------------------------------------------------------
# generators
# --------------------------------------------------------------------------------------------------
def _c_double(x: float) -> str:
    s = repr(float(x))
    return s if ("." in s or "e" in s) else s + ".0"


def gen_header() -> str:
    reg = load_registry()
    nt = reg["numerical_tolerances"]
    lines = [
        "/* Generated by sw/compiler/cacheflex_asm.py gen-header from contracts/interface_registry.json",
        " * (registry_version %s).  Do not edit. */" % reg["registry"]["registry_version"],
        "#ifndef CF_REGISTRY_GEN_H",
        "#define CF_REGISTRY_GEN_H",
        "",
        "#define CF_TOL_POLICY_ID \"%s\"" % nt["id"],
        "#define CF_TOL_REL_GUARD %s" % _c_double(nt["metrics"]["rel_guard"]),
    ]
    for p in nt["policies"]:
        n = "CF_TOL_" + re.sub(r"[^A-Z0-9]", "_", p["name"].upper())
        lines.append("#define %s_NAME \"%s\"" % (n, p["name"]))
        if isinstance(p["atol"], (int, float)):
            lines.append("#define %s_ATOL %s" % (n, _c_double(p["atol"])))
        else:
            lines.append("#define %s_ATOL_COEFFICIENT %s" % (n, _c_double(p["atol_coefficient"])))
            lines.append("#define %s_ATOL_K_REF %s" % (n, _c_double(p["atol_k_ref"])))
        lines.append("#define %s_RTOL %s" % (n, _c_double(p["rtol"])))
        lines.append("#define %s_FROB_MAX %s" % (n, _c_double(p["frobenius_rel_max"])))
    for k, v in sorted(nt["input_ranges"].items()):
        if isinstance(v, list):
            lines.append("#define CF_INPUT_RANGE_%s_LO %s" % (k.upper(), _c_double(v[0])))
            lines.append("#define CF_INPUT_RANGE_%s_HI %s" % (k.upper(), _c_double(v[1])))
    lines.append("#define CF_RESULT_SCHEMA_VERSION \"%s\"" % reg["versions"]["result_schema_version"])
    classes = reg["result_schema"]["enumerations"]["classification"]
    for c in ("FUNCTIONAL_SUBSET", "DIAGNOSTIC_BRINGUP"):
        if c not in classes:
            raise SystemExit("gen-header: result_schema classification lacks %s" % c)
    lines.append("/* hardware_profiles: X(code, id, default_classification) */")
    lines.append("#define CF_PROFILE_CLASSIFICATIONS(X) \\")
    for pr in sorted(reg["hardware_profiles"]["profiles"], key=lambda q: q["order"]):
        if pr["default_classification"] not in classes:
            raise SystemExit("gen-header: profile %s classification %s" % (pr["id"], pr["default_classification"]))
        lines.append("  X(0x%04Xu, \"%s\", \"%s\") \\" % (to_int(pr["code"]), pr["id"], pr["default_classification"]))
    lines.append("")
    lines += ["", "#endif /* CF_REGISTRY_GEN_H */", ""]
    return "\n".join(lines)


def gen_ld() -> str:
    d = header_defines(GENERATED / "cacheflex_memmap.h")
    lines = ["/* Generated by sw/compiler/cacheflex_asm.py gen-ld from contracts/generated/cacheflex_memmap.h.",
             " * Do not edit. */"]
    for k in sorted(d):
        if k.startswith("CF_MM_") and (k.endswith("_BASE") or k.endswith("_SIZE") or k.endswith("_LIMIT")):
            lines.append("%s = 0x%X;" % (k, d[k]))
    lines.append("MEMORY")
    lines.append("{")
    lines.append("  LOAD (rwx) : ORIGIN = 0x%X, LENGTH = 0x%X" % (d["CF_MM_LOAD_REGION_BASE"], d["CF_MM_LOAD_REGION_SIZE"]))
    lines.append("}")
    return "\n".join(lines) + "\n"


def gen_mk() -> str:
    """Make fragment: build profiles (variant-vlen) -> registry profile id / code."""
    reg = load_registry()
    lines = ["# Generated by sw/compiler/cacheflex_asm.py gen-mk from contracts/interface_registry.json. Do not edit."]
    keys = []
    for p in sorted(reg["hardware_profiles"]["profiles"], key=lambda q: q["order"]):
        k = "%s-%d" % (p["mode"].lower(), p["vlen_bits"])
        keys.append(k)
        lines.append("CF_PROFILE_ID_%s := %s" % (k, p["id"]))
        lines.append("CF_PROFILE_CODE_%s := 0x%04X" % (k, to_int(p["code"])))
    lines.append("CF_PROFILES := %s" % " ".join(keys))
    return "\n".join(lines) + "\n"


def cmd_gen(args) -> int:
    text = {"gen-header": gen_header, "gen-ld": gen_ld, "gen-mk": gen_mk}[args.cmd]()
    out = pathlib.Path(args.out)
    if not out.exists() or out.read_text() != text:
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(text)
    return 0


# --------------------------------------------------------------------------------------------------
# image manifest (registry image_manifest, FW-T02..T04)
# --------------------------------------------------------------------------------------------------
def _hex(v: int) -> str:
    return "0x%X" % v


def build_manifest(path: str, profile_id: str, boot_mode: str, march: str, source_sha: str, build_id: str) -> Dict[str, Any]:
    reg = load_registry()
    mm = header_defines(GENERATED / "cacheflex_memmap.h")
    prof = {p["id"]: p for p in reg["hardware_profiles"]["profiles"]}[profile_id]
    elf = Elf(path)
    # exactly the ELF's PT_LOADs (size = p_memsz, never rounded: an unaligned segment fails manifest_errors)
    segs = [{"name": "seg%d" % i, "gpa": _hex(s["gpa"]), "size": _hex(s["size"]), "perms": s["perms"],
             "sha256": s["sha256"]} for i, s in enumerate(load_segments(elf))]
    sym = elf.symbols
    v = reg["versions"]
    # the version fields describe the image as stamped (manifest_errors rejects a stamp that does
    # not match the registry and the profile); the registry values stand in only for a stamp-less
    # image, which manifest_errors rejects anyway
    st = abi_stamp(elf)
    pabi = st["project_abi_version"] if st else to_int(v["project_abi_version"]["packed"])
    sisa = st["spm_isa_version"] if st else (to_int(v["spm_isa_version"]["packed"]) if prof["mode"] == "CF" else 0)
    man = {
        "magic": reg["image_manifest"]["magic"],
        "manifest_version": reg["image_manifest"]["manifest_version"],
        "isa_class": "RV64-LE",
        "isa_string": march,
        "vlen_bits": prof["vlen_bits"],
        "spm_isa_version": "0x%04x" % sisa,
        "project_abi_version": "%d.%d.0" % (pabi >> 16, pabi & 0xFFFF),
        "hardware_profile_id": profile_id,
        "boot_mode": boot_mode,
        "entry_pc": _hex(elf.entry),
        "segments": segs,
        "stack": {"base": _hex(sym["__user_stack_bottom"]), "size": _hex(sym["__user_stack_top"] - sym["__user_stack_bottom"])},
        "bss": {"base": _hex(sym["__bss_start"]), "size": _hex(sym["__bss_end"] - sym["__bss_start"])},
        "trap_vector": _hex(sym["cf_trap_entry"]),
        "mailbox": {"gpa": _hex(mm["CF_MM_MAILBOX_BASE"]), "size": _hex(mm["CF_MM_MAILBOX_SIZE"])},
        "image_sha256": hashlib.sha256(elf.data).hexdigest(),
        "source_sha": source_sha,
        "build_id": build_id,
        "schema_version": v["result_schema_version"],
    }
    return man


def loader_errors(man: Dict[str, Any], elf: Elf) -> List[str]:
    """The (ELF, manifest) pair as the U50 loader checks it (host/src/u50_load.c u50_elf_check): e_entry ==
    entry_pc, and every PT_LOAD with p_memsz != 0 matches exactly one manifest segment with gpa == p_paddr,
    size == p_memsz, the same perms and the SHA-256 of its zero-extended bytes, none left unmatched."""
    errs = []
    if elf.entry != int(str(man.get("entry_pc", "-1")), 16):
        errs.append("ELF e_entry 0x%x != manifest entry_pc %s" % (elf.entry, man.get("entry_pc")))
    try:
        loads = load_segments(elf)
    except ValueError as e:
        return errs + [str(e)]
    unmatched = list(man.get("segments", []))
    for s in loads:
        g = next((g for g in unmatched if int(g["gpa"], 16) == s["gpa"]), None)
        if g is None:
            errs.append("PT_LOAD at 0x%x is not a manifest segment" % s["gpa"])
            continue
        unmatched.remove(g)
        if int(g["size"], 16) != s["size"] or g["perms"] != s["perms"]:
            errs.append("manifest segment %s (size %s, %s) != PT_LOAD at 0x%x (p_memsz 0x%x, %s)" % (
                g["name"], g["size"], g["perms"], s["gpa"], s["size"], s["perms"]))
        elif g["sha256"] != s["sha256"]:
            errs.append("manifest segment %s SHA-256 != PT_LOAD at 0x%x" % (g["name"], s["gpa"]))
    errs.extend("manifest segment %s has no PT_LOAD in the ELF" % g["name"] for g in unmatched)
    return errs


def _within(b: int, n: int, base: int, size: int) -> bool:
    """[b, b + n) inside [base, base + size), no wrap (host/src/u50_load.c within())"""
    return b >= base and n <= size and b - base <= size - n


def layout_errors(man: Dict[str, Any], mm: Dict[str, int], spans: list) -> List[str]:
    """CC-006..011 package-time memory check of the runtime regions (stack, bss, trap vector, mailbox):
    the U50 loader's rules (host/src/u50_load.c u50_manifest_validate: stack / bss {base, size} inside the
    guest DRAM window without wrapping, mailbox == memory_map MAILBOX), and mapped memory of this image -
    the stack (non-empty) and bss inside one writable segment (baremetal.ld: NOLOAD .bss / .stack of the RW
    PT_LOAD), the trap vector inside an executable segment."""
    errs = []
    dlo = mm["CF_MM_WINDOW_DRAM_BASE"]
    dsize = mm["CF_MM_WINDOW_DRAM_LIMIT"] - dlo + 1
    for key, bkey in (("stack", "base"), ("bss", "base"), ("mailbox", "gpa")):
        try:
            b, n = int(man[key][bkey], 16), int(man[key]["size"], 16)
        except (KeyError, TypeError, ValueError):
            errs.append("%s must be a {%s, size} object of 0x-hex values" % (key, bkey))
            continue
        if key == "mailbox":
            if (b, n) != (mm["CF_MM_MAILBOX_BASE"], mm["CF_MM_MAILBOX_SIZE"]):
                errs.append("mailbox {0x%x, 0x%x} != memory_map MAILBOX {0x%x, 0x%x}" % (
                    b, n, mm["CF_MM_MAILBOX_BASE"], mm["CF_MM_MAILBOX_SIZE"]))
            continue
        if not _within(b, n, dlo, dsize):
            errs.append("%s [0x%x, +0x%x) outside the guest DRAM window [0x%x, 0x%x] or overflowing" % (
                key, b, n, dlo, mm["CF_MM_WINDOW_DRAM_LIMIT"]))
        if key == "stack" and n == 0:
            errs.append("stack is empty")
        if not any("W" in s["perms"] and _within(b, n, a0, a1 - a0) for a0, a1, s in spans):
            errs.append("%s [0x%x, +0x%x) is not inside a writable segment of the image (unmapped)" % (key, b, n))
    try:
        tv = int(man["trap_vector"], 16)
    except (KeyError, TypeError, ValueError):
        return errs + ["trap_vector must be a 0x-hex value"]
    if not any(a0 <= tv < a1 and "X" in s["perms"] for a0, a1, s in spans):
        errs.append("trap_vector 0x%x outside an executable segment" % tv)
    return errs


def manifest_errors(man: Dict[str, Any], elf_path: Optional[str] = None) -> List[str]:
    schema = json.loads((GENERATED / "image_manifest.schema.json").read_text())
    errs = list(minischema.errors(schema, man))
    mm = header_defines(GENERATED / "cacheflex_memmap.h")
    lo, hi = mm["CF_MM_LOAD_REGION_BASE"], mm["CF_MM_LOAD_REGION_BASE"] + mm["CF_MM_LOAD_REGION_SIZE"]
    spans = []
    for s in man.get("segments", []):
        b, n = int(s["gpa"], 16), int(s["size"], 16)
        if b % 4096 or n % 4096:
            errs.append("segment %s not 4 KiB aligned" % s["name"])
        if b < lo or b + n > hi or b + n < b:
            errs.append("segment %s outside LOAD_REGION" % s["name"])
        spans.append((b, b + n, s))
    spans.sort(key=lambda t: t[0])
    for (a0, a1, sa), (b0, b1, sb) in zip(spans, spans[1:]):
        if b0 < a1:
            errs.append("segments %s and %s overlap" % (sa["name"], sb["name"]))
    ep = int(man["entry_pc"], 16)
    if not any(a <= ep < b and "X" in s["perms"] for a, b, s in spans):
        errs.append("entry_pc outside an executable segment")
    errs.extend(layout_errors(man, mm, spans))
    if re.search(r"(zvfh|zfhmin|zfh)", man.get("isa_string", "")):
        errs.append("FP16 extension in isa_string")
    # FW-T03 reject rules: vlen_bits / ISA / ABI major / profile
    reg = load_registry()
    v = reg["versions"]
    prof = {p["id"]: p for p in reg["hardware_profiles"]["profiles"]}.get(man.get("hardware_profile_id"))
    abi = re.match(r"^(\d+)\.(\d+)\.\d+$", str(man.get("project_abi_version", "")))
    if not abi or int(abi.group(1)) != v["project_abi_version"]["major"]:
        errs.append("project_abi_version %r: major != registry %d" % (man.get("project_abi_version"), v["project_abi_version"]["major"]))
    if prof is None:
        errs.append("unknown hardware_profile_id %r" % man.get("hardware_profile_id"))
    else:
        if man.get("vlen_bits") != prof["vlen_bits"]:
            errs.append("vlen_bits %r != profile %s vlen %d" % (man.get("vlen_bits"), prof["id"], prof["vlen_bits"]))
        isa_ok = {v["spm_isa_version"]["packed"]} | ({"0x0000"} if prof["mode"] == "BL" else set())
        if man.get("spm_isa_version") not in isa_ok:
            errs.append("spm_isa_version %r not allowed for %s profile" % (man.get("spm_isa_version"), prof["mode"]))
    if elf_path is not None:
        elf = Elf(elf_path)
        if hashlib.sha256(elf.data).hexdigest() != man["image_sha256"]:
            errs.append("image SHA-256 mismatch")
        errs.extend(loader_errors(man, elf))
        # the runtime regions are this ELF's own (baremetal.ld symbols), never another layout
        sym = elf.symbols
        for key, lo_s, hi_s in (("stack", "__user_stack_bottom", "__user_stack_top"), ("bss", "__bss_start", "__bss_end")):
            try:
                got = (int(man[key]["base"], 16), int(man[key]["size"], 16))
            except (KeyError, TypeError, ValueError):
                continue  # reported by layout_errors
            if lo_s not in sym or hi_s not in sym or got != (sym[lo_s], sym[hi_s] - sym[lo_s]):
                errs.append("manifest %s != the ELF's [%s, %s)" % (key, lo_s, hi_s))
        if "cf_trap_entry" not in sym or str(man.get("trap_vector", "")).lower() != "0x%x" % sym["cf_trap_entry"]:
            errs.append("manifest trap_vector != the ELF's cf_trap_entry")
        st = abi_stamp(elf)
        errs.extend(stamp_errors(st, reg, prof))
        if st is not None:
            if st["vlen_bits"] != man.get("vlen_bits"):
                errs.append("ABI stamp vlen mismatch")
            if abi and (st["project_abi_version"] >> 16, st["project_abi_version"] & 0xFFFF) != (int(abi.group(1)), int(abi.group(2))):
                errs.append("ABI stamp project_abi_version 0x%08x != manifest %s" % (st["project_abi_version"], man["project_abi_version"]))
            if "0x%04x" % st["spm_isa_version"] != str(man.get("spm_isa_version", "")).lower():
                errs.append("ABI stamp spm_isa_version 0x%04x != manifest %s" % (st["spm_isa_version"], man.get("spm_isa_version")))
            # IC-001 provenance: the manifest describes this image, never another build
            for k in ("source_sha", "build_id", "schema_version"):
                if man.get(k) != st[k]:
                    errs.append("ABI stamp %s %r != manifest %r" % (k, st[k], man.get(k)))
        # CC-006..011 / CC-T08 / CC-T10: packaging is gated on the same instruction-level verification
        # as verify-elf (scalar FP16, privileged ops / SPM CSRs outside .text.monitor, illegal CacheFlex
        # words, BL zero-SPM / CF SPM ops, FP16 arch attribute, guest ISA, e_flags ABI, 4 KiB segments) for
        # the profile's variant and VLEN, so no image that verify-elf rejects is ever packaged
        if prof is not None:
            ver = verify(elf_path, prof["mode"], prof["vlen_bits"])
            errs.extend("verify-elf: %s" % e for e in ver["errors"] if e not in errs)
            # FW-T03 ISA: the manifest declares the ISA the ELF was built for
            errs.extend(isa_errors(str(man.get("isa_string", "")), ver["arch_attribute"]))
    return errs


def cmd_manifest(args) -> int:
    out = pathlib.Path(args.out)
    try:
        man = build_manifest(args.elf, args.profile, args.boot_mode, args.march, args.source_sha, args.build_id)
        errs = manifest_errors(man, args.elf)
    except Exception as e:  # unreadable / malformed ELF, unknown profile, missing symbols: no manifest
        man, errs = None, ["cannot package %s: %s: %s" % (args.elf, type(e).__name__, e)]
    if errs:  # fail closed: no manifest is left for a loader to consume
        if out.exists():
            out.unlink()
        print("manifest %s: FAIL: %s" % (args.out, "; ".join(errs)))
        return 1
    out.write_text(json.dumps(man, indent=1, sort_keys=True) + "\n")
    return 0


# --------------------------------------------------------------------------------------------------
# toolchain identity (CC-001..005)
# --------------------------------------------------------------------------------------------------
TOOLCHAIN_PROGS = ("cc1", "collect2", "lto-wrapper", "as", "ld")


def _file_sha256(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def toolchain_identity(cc: str, flags: Sequence[str] = (), triple: Optional[str] = None) -> Dict[str, Any]:
    """CC-001..005: the exact compiler behind a build.  A version line does not identify one (another GCC
    commit installed at the same path can print the same `--version`), so the identity is the SHA-256 of
    every component the driver runs or links for `flags` - the driver, cc1, collect2, lto-wrapper, as, ld
    and the multilib libgcc - with the target triple the driver reports (-dumpmachine, checked against
    `triple`), its version and the VCS commit it records in its pkgversion (None when the toolchain was
    built without one; toolchain_sha256 then identifies the build).  Raises ValueError if any is missing."""
    def run(*args: str) -> subprocess.CompletedProcess:
        return subprocess.run([cc, *args], capture_output=True, text=True, check=True)

    def resolve(p: str) -> str:
        p = p if os.sep in p else (shutil.which(p) or "")  # a host gcc names tools found on PATH bare
        if not p or not os.path.isfile(p):
            raise ValueError("%s: toolchain component %r not found" % (cc, p))
        return os.path.realpath(p)

    try:
        got = run("-dumpmachine").stdout.strip()
        version = run("-dumpfullversion").stdout.strip()
        version_line = run("--version").stdout.splitlines()[0].strip()
        verbose = run("-v").stderr
        comps = {"driver": resolve(cc)}
        for prog in TOOLCHAIN_PROGS:
            comps[prog] = resolve(run("-print-prog-name=" + prog).stdout.strip())
        comps["libgcc"] = resolve(run(*flags, "-print-libgcc-file-name").stdout.strip())
    except (OSError, subprocess.CalledProcessError, IndexError) as e:
        raise ValueError("%s: cannot identify the toolchain: %s" % (cc, e))
    if triple is not None and got != triple:
        raise ValueError("%s: target triple %r != %r" % (cc, got, triple))
    m = re.search(r"^gcc version \S+ \(([^)]*)\)", verbose, re.M)
    pkg = m.group(1) if m else ""
    c = re.fullmatch(r"g?([0-9a-f]{7,40})(?:-dirty)?", pkg)
    cfg = re.search(r"^Configured with: (.*)$", verbose, re.M)
    files = {k: {"path": p, "sha256": _file_sha256(p)} for k, p in comps.items()}
    return {
        "cc": cc, "target_triple": got, "version": version, "version_line": version_line, "pkgversion": pkg,
        "commit": c.group(1) if c else None,
        "commit_note": "recorded by the toolchain (pkgversion)" if c else
        "the toolchain records no VCS commit (pkgversion %r); toolchain_sha256 identifies the exact build" % pkg,
        "configured_with": cfg.group(1) if cfg else "", "flags": list(flags), "components": files,
        "toolchain_sha256": hashlib.sha256("".join("%s %s\n" % (k, files[k]["sha256"])
                                                  for k in sorted(files)).encode()).hexdigest(),
    }


def toolchain_stamp(ident: Dict[str, Any]) -> str:
    """the configuration-stamp text of a toolchain identity (sw/Makefile CFG_GUEST / CFG_HOST)"""
    return "triple=%s version=%s commit=%s toolchain_sha256=%s" % (
        ident["target_triple"], ident["version"], ident["commit"] or "none", ident["toolchain_sha256"])


def cmd_toolchain_id(args) -> int:
    try:
        ident = toolchain_identity(args.cc, args.cflags.split(), args.triple)
    except ValueError as e:
        print("toolchain-id: %s" % e, file=sys.stderr)
        return 1
    if args.json:
        pathlib.Path(args.json).write_text(json.dumps(ident, indent=1, sort_keys=True) + "\n")
    print(toolchain_stamp(ident))
    return 0


# --------------------------------------------------------------------------------------------------
# capability report (CC-016..017)
# --------------------------------------------------------------------------------------------------
def cmd_capability(args) -> int:
    def ver(cmd: List[str]) -> str:
        try:
            return subprocess.run(cmd, capture_output=True, text=True).stdout.splitlines()[0].strip()
        except (OSError, IndexError):
            return "unavailable"

    table = load_table()
    rt = roundtrip_report(tool("gcc"))
    ident = toolchain_identity(tool("gcc"), ["-march=" + args.march, "-mabi=" + args.mabi], args.triple)
    rep = {
        "toolchain": {"gcc": ident, "binutils_objdump": ver([tool("objdump"), "--version"]),
                      "target_triple": ident["target_triple"], "march": args.march, "mabi": args.mabi,
                      "cflags": args.cflags, "linker_script": "sw/compiler/baremetal.ld"},
        "cacheflex_ops": [{"mnemonic": i["mnemonic"], "privilege": i["privilege"], "lowering": ".insn r (exact encoding, "
                           "operands from contracts/generated/cacheflex_isa.h)", "supported": True}
                          for i in table["instructions"]],
        "fp16": {"vector_arithmetic": "scoped .option arch,+zvfh inline asm (vfwmacc.vv, vfncvt.f.f.w, vfwcvt.f.f.v)",
                 "scalar_fp16": "unsupported by policy (BOOM has no Zfh/Zfhmin); rejected by verify-elf (CC-T10)",
                 "global_march_fp16_extensions": "rejected"},
        "golden_disassembly": [g["asm"] + "  # " + g["word"] for g in rt["golden"]],
        "roundtrip_pass": rt["pass"],
        "receipts": args.receipt or [],
    }
    pathlib.Path(args.out).write_text(json.dumps(rep, indent=1, sort_keys=True) + "\n")
    return 0 if rt["pass"] else 1


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("asm")
    p.add_argument("text", nargs="+")
    p.set_defaults(fn=cmd_asm)
    p = sub.add_parser("disasm")
    p.add_argument("word", nargs="+")
    p.set_defaults(fn=cmd_disasm)
    p = sub.add_parser("roundtrip")
    p.add_argument("--gcc")
    p.add_argument("--json")
    p.set_defaults(fn=cmd_roundtrip)
    p = sub.add_parser("annotate")
    p.add_argument("elf")
    p.add_argument("--out")
    p.set_defaults(fn=cmd_annotate)
    p = sub.add_parser("verify-elf")
    p.add_argument("elf")
    p.add_argument("--variant", choices=("BL", "CF"), required=True)
    p.add_argument("--vlen", type=int)
    p.add_argument("--json")
    p.add_argument("--hist")
    p.set_defaults(fn=cmd_verify)
    for name in ("gen-header", "gen-ld", "gen-mk"):
        p = sub.add_parser(name)
        p.add_argument("--out", required=True)
        p.set_defaults(fn=cmd_gen)
    p = sub.add_parser("manifest")
    p.add_argument("elf")
    p.add_argument("--profile", required=True)
    p.add_argument("--boot-mode", default="bare_metal")
    p.add_argument("--march", default="rv64imafdv")
    p.add_argument("--source-sha", required=True)
    p.add_argument("--build-id", required=True)
    p.add_argument("--out", required=True)
    p.set_defaults(fn=cmd_manifest)
    p = sub.add_parser("toolchain-id")
    p.add_argument("--cc", required=True)
    p.add_argument("--cflags", default="", help="target flags selecting the multilib (e.g. -march / -mabi)")
    p.add_argument("--triple", help="required target triple (-dumpmachine)")
    p.add_argument("--json")
    p.set_defaults(fn=cmd_toolchain_id)
    p = sub.add_parser("capability-report")
    p.add_argument("--march", default="rv64imafdv")
    p.add_argument("--mabi", default="lp64d")
    p.add_argument("--triple", default="riscv64-unknown-elf")
    p.add_argument("--cflags", default="")
    p.add_argument("--receipt", action="append")
    p.add_argument("--out", required=True)
    p.set_defaults(fn=cmd_capability)
    args = ap.parse_args(argv)
    return args.fn(args)


if __name__ == "__main__":
    sys.exit(main())
