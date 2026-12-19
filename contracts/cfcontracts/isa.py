"""Reference encoder / decoder / (dis)assembler for the seven CacheFlex ops.

The decoder implements ISA-DEC-01 exactly as frozen in the registry: a word
in custom-0/custom-1 is a CacheFlex op iff it matches exactly one
(match, mask) pair and satisfies the per-op operand constraints; anything
else is illegal_instruction.
"""

import re
from typing import Any, Dict, List, Optional, Tuple

from .registry import field_mask, instructions, to_int

XREG_ABI = [
    "zero", "ra", "sp", "gp", "tp", "t0", "t1", "t2",
    "s0", "s1", "a0", "a1", "a2", "a3", "a4", "a5",
    "a6", "a7", "s2", "s3", "s4", "s5", "s6", "s7",
    "s8", "s9", "s10", "s11", "t3", "t4", "t5", "t6",
]
_XREG_ALIASES = {"fp": 8}

OPERAND_KINDS = ("xreg", "vreg", "flag")
MASK_KINDS = ("fixed", "reserved_zero")


def compute_match_mask(ins: Dict[str, Any]) -> Tuple[int, int]:
    match = 0
    mask = 0
    for f in ins["fields"]:
        if f["kind"] in MASK_KINDS:
            m = field_mask(f["msb"], f["lsb"])
            mask |= m
            if f["kind"] == "fixed":
                match |= (to_int(f["value"]) << f["lsb"]) & m
    return match, mask


def field_layout_covers_word(ins: Dict[str, Any]) -> bool:
    """True iff the fields tile bits [31:0] exactly once."""
    covered = 0
    for f in ins["fields"]:
        m = field_mask(f["msb"], f["lsb"])
        if covered & m:
            return False
        covered |= m
    return covered == 0xFFFFFFFF


def operand_fields(ins: Dict[str, Any]) -> List[Dict[str, Any]]:
    return [f for f in ins["fields"] if f["kind"] in OPERAND_KINDS]


def encode(reg: Dict[str, Any], mnemonic: str, **operands: int) -> int:
    ins = next(i for i in instructions(reg) if i["mnemonic"] == mnemonic)
    word, _ = compute_match_mask(ins)
    names = {f["name"] for f in operand_fields(ins)}
    unknown = set(operands) - names
    if unknown:
        raise ValueError("%s has no operand(s) %s" % (mnemonic, sorted(unknown)))
    for f in operand_fields(ins):
        value = operands.get(f["name"], 1 if f["name"] == "vm" else 0)
        width = f["msb"] - f["lsb"] + 1
        if not 0 <= value < (1 << width):
            raise ValueError("%s.%s out of range: %r" % (mnemonic, f["name"], value))
        word |= value << f["lsb"]
    return word


def decode(reg: Dict[str, Any], word: int, privilege: Optional[str] = None) -> Dict[str, Any]:
    """Decode a 32-bit word.

    Returns {"mnemonic": ..., "operands": {...}} or {"illegal": reason}.
    privilege: None (decode only) or one of "U", "S", "M".
    """
    word &= 0xFFFFFFFF
    opcode = word & 0x7F
    spaces = {to_int(v["opcode"]): k for k, v in reg["isa"]["opcode_spaces"].items()}
    if opcode not in spaces:
        return {"illegal": "not a CacheFlex opcode space"}
    hits = []
    for ins in instructions(reg):
        match, mask = compute_match_mask(ins)
        if word & mask == match:
            hits.append(ins)
    if len(hits) != 1:
        return {"illegal": "ISA-DEC-01: %d matching entries" % len(hits)}
    ins = hits[0]
    ops = {}
    for f in operand_fields(ins):
        ops[f["name"]] = (word >> f["lsb"]) & ((1 << (f["msb"] - f["lsb"] + 1)) - 1)
    if ins["mnemonic"] == "spm_ld" and ops["vm"] == 0 and ops["vd"] == 0:
        return {"illegal": "masked spm_ld with vd == v0"}
    if privilege is not None and ins["privilege"] == "S" and privilege == "U":
        return {"illegal": "management op in U-mode"}
    return {"mnemonic": ins["mnemonic"], "operands": ops}


def _xname(n: int) -> str:
    return XREG_ABI[n]


def disassemble(reg: Dict[str, Any], word: int) -> str:
    d = decode(reg, word)
    if "illegal" in d:
        return "illegal"
    m, o = d["mnemonic"], d["operands"]
    if m == "spm_config":
        return "spm_config %s, %s" % (_xname(o["rs1"]), _xname(o["rs2"]))
    if m in ("spm_allocate", "spm_deallocate"):
        return "%s %s, %s" % (m, _xname(o["rd"]), _xname(o["rs1"]))
    if m in ("spm_ld", "spm_st"):
        vreg = o["vd"] if m == "spm_ld" else o["vs3"]
        tail = "" if o["vm"] else ", v0.t"
        return "%s v%d, (%s)%s" % (m, vreg, _xname(o["rs1"]), tail)
    if m in ("spm_cp", "spm_wb"):
        return "%s %s, %s" % (m, _xname(o["rs1"]), _xname(o["rs2"]))
    raise AssertionError(m)


def _xreg(tok: str) -> int:
    tok = tok.strip()
    if tok in _XREG_ALIASES:
        return _XREG_ALIASES[tok]
    if tok in XREG_ABI:
        return XREG_ABI.index(tok)
    m = re.fullmatch(r"x([0-9]|[12][0-9]|3[01])", tok)
    if m:
        return int(m.group(1))
    raise ValueError("bad integer register %r" % tok)


def _vreg(tok: str) -> int:
    m = re.fullmatch(r"v([0-9]|[12][0-9]|3[01])", tok.strip())
    if not m:
        raise ValueError("bad vector register %r" % tok)
    return int(m.group(1))


def assemble(reg: Dict[str, Any], text: str) -> int:
    text = text.strip()
    mnem, _, rest = text.partition(" ")
    args = [a.strip() for a in rest.split(",")] if rest.strip() else []
    if mnem == "spm_config" and len(args) == 2:
        return encode(reg, "spm_config", rs1=_xreg(args[0]), rs2=_xreg(args[1]))
    if mnem in ("spm_allocate", "spm_deallocate") and len(args) == 2:
        return encode(reg, mnem, rd=_xreg(args[0]), rs1=_xreg(args[1]))
    if mnem in ("spm_ld", "spm_st") and len(args) in (2, 3):
        mem = re.fullmatch(r"\((.+)\)", args[1])
        if not mem:
            raise ValueError("expected (rs1) in %r" % text)
        vm = 1
        if len(args) == 3:
            if args[2] != "v0.t":
                raise ValueError("expected v0.t in %r" % text)
            vm = 0
        vfield = "vd" if mnem == "spm_ld" else "vs3"
        word = encode(reg, mnem, **{vfield: _vreg(args[0]), "rs1": _xreg(mem.group(1)), "vm": vm})
        if "illegal" in decode(reg, word):
            raise ValueError("illegal operand combination: %r" % text)
        return word
    if mnem in ("spm_cp", "spm_wb") and len(args) == 2:
        return encode(reg, mnem, rs1=_xreg(args[0]), rs2=_xreg(args[1]))
    raise ValueError("cannot assemble %r" % text)


def patterns_overlap(match_a: int, mask_a: int, match_b: int, mask_b: int) -> bool:
    """Two (match, mask) patterns overlap iff they agree on every jointly fixed bit."""
    return ((match_a ^ match_b) & mask_a & mask_b) == 0


def bitpat_to_match_mask(bitpat: str) -> Tuple[int, int]:
    """Convert a Chisel BitPat string body ('01?..', 32 chars) to (match, mask)."""
    bits = bitpat.replace("_", "")
    if len(bits) != 32 or set(bits) - set("01?"):
        raise ValueError("not a 32-bit BitPat: %r" % bitpat)
    match = mask = 0
    for ch in bits:
        match <<= 1
        mask <<= 1
        if ch != "?":
            mask |= 1
            match |= int(ch)
    return match, mask


def match_mask_to_bitpat(match: int, mask: int) -> str:
    out = []
    for bit in range(31, -1, -1):
        if (mask >> bit) & 1:
            out.append(str((match >> bit) & 1))
        else:
            out.append("?")
    return "b" + "".join(out)
