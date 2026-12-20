"""Independent encoder / decoder for the seven CacheFlex instructions, Zicsr and sfence.vma.

The decoder works on explicit instruction fields and the ISA-DEC-01 reserved-field rules
(ISA_ABI_SPEC.md section 1); it never uses the registry match/mask table, so the tests can
cross-check both views of the frozen encoding against each other.  Opcode and funct3 values come
from the registry.
"""

from typing import Any, Dict, NamedTuple, Optional

from .registry import Constants, constants

OP_SYSTEM = 0x73  # RV64 base SYSTEM major opcode (Zicsr, sfence.vma)
SFENCE_VMA_FUNCT7 = 0x09
CSR_FUNCT3 = {1: "csrrw", 2: "csrrs", 3: "csrrc", 5: "csrrwi", 6: "csrrsi", 7: "csrrci"}
CSR_FUNCT3_BY_NAME = {v: k for k, v in CSR_FUNCT3.items()}

CF_OPS = ("spm_config", "spm_allocate", "spm_deallocate", "spm_ld", "spm_st", "spm_cp", "spm_wb")
# Operand roles per ISA_ABI_SPEC.md section 1 (which fields are architectural operands).
_UNUSED_RD = ("spm_config", "spm_cp", "spm_wb")
_UNUSED_RS2 = ("spm_allocate", "spm_deallocate", "spm_ld", "spm_st")
_VECTOR = ("spm_ld", "spm_st")


class Decoded(NamedTuple):
    op: str               # mnemonic, "csrrw".."csrrci", "sfence.vma", or "illegal"
    word: int
    rd: int
    rs1: int
    rs2: int
    vm: int
    csr: int
    reason: str           # why the word is illegal ("" when legal)


class NotModeled(Exception):
    """A legal RV64 instruction outside the oracle's modeled subset (harness error, not a trap)."""


def fields(word: int) -> Dict[str, int]:
    return {
        "opcode": word & 0x7F,
        "rd": (word >> 7) & 0x1F,
        "funct3": (word >> 12) & 0x7,
        "rs1": (word >> 15) & 0x1F,
        "rs2": (word >> 20) & 0x1F,
        "funct7": (word >> 25) & 0x7F,
        "vm": (word >> 25) & 0x1,
        "funct6": (word >> 26) & 0x3F,
        "csr": (word >> 20) & 0xFFF,
    }


def _illegal(word: int, reason: str) -> Decoded:
    f = fields(word)
    return Decoded("illegal", word, f["rd"], f["rs1"], f["rs2"], f["vm"], 0, reason)


def _cf_by_space_funct3(c: Constants, opcode: int, funct3: int) -> Optional[str]:
    for name, ins in c.instructions.items():
        if ins["opcode"] == opcode and ins["funct3"] == funct3:
            return name
    return None


def decode(word: int, c: Constants = None) -> Decoded:
    """Decode a 32-bit word.  CacheFlex/Zicsr/sfence.vma words decode to their op; malformed
    custom-0/custom-1 words decode to op "illegal" (ISA-DEC-01); any other opcode raises NotModeled."""
    c = c or constants()
    word &= 0xFFFFFFFF
    if word & 0x3 != 0x3:
        raise NotModeled("compressed instruction 0x%08x" % word)
    f = fields(word)
    opc = f["opcode"]
    if opc in (c.opcodes["custom-0"], c.opcodes["custom-1"]):
        op = _cf_by_space_funct3(c, opc, f["funct3"])
        if op is None:
            return _illegal(word, "reserved funct3 %d" % f["funct3"])
        if op in _VECTOR:
            if f["funct6"] != 0:
                return _illegal(word, "inst[31:26] != 0")
        elif f["funct7"] != 0:
            return _illegal(word, "funct7 != 0")
        if op in _UNUSED_RD and f["rd"] != 0:
            return _illegal(word, "unused rd != 0")
        if op in _UNUSED_RS2 and f["rs2"] != 0:
            return _illegal(word, "unused rs2 != 0")
        if op == "spm_ld" and f["vm"] == 0 and f["rd"] == 0:
            return _illegal(word, "masked spm_ld with vd == v0")
        vm = f["vm"] if op in _VECTOR else 1
        return Decoded(op, word, f["rd"], f["rs1"], f["rs2"], vm, 0, "")
    if opc == OP_SYSTEM:
        if f["funct3"] in CSR_FUNCT3:
            return Decoded(CSR_FUNCT3[f["funct3"]], word, f["rd"], f["rs1"], 0, 1, f["csr"], "")
        if f["funct3"] == 0 and f["funct7"] == SFENCE_VMA_FUNCT7 and f["rd"] == 0:
            return Decoded("sfence.vma", word, 0, f["rs1"], f["rs2"], 1, 0, "")
    raise NotModeled("opcode 0x%02x word 0x%08x" % (opc, word))


def _r(opcode: int, rd: int, funct3: int, rs1: int, rs2: int, funct7: int) -> int:
    for name, v, bits in (("rd", rd, 5), ("rs1", rs1, 5), ("rs2", rs2, 5), ("funct7", funct7, 7)):
        if not 0 <= v < (1 << bits):
            raise ValueError("%s=%d out of range" % (name, v))
    return (funct7 << 25) | (rs2 << 20) | (rs1 << 15) | (funct3 << 12) | (rd << 7) | opcode


def encode(op: str, rd: int = 0, rs1: int = 0, rs2: int = 0, vm: int = 1, funct7: int = 0,
           c: Constants = None) -> int:
    """Encode a CacheFlex op.  Vector ops take vd/vs3 in rd and the mask flag in vm; funct7 (or
    inst[31:26] for vector ops) can be set non-zero only to build illegal words for tests."""
    c = c or constants()
    ins = c.instructions[op]
    if op in _VECTOR:
        top = ((funct7 & 0x3F) << 1) | (vm & 1)
    else:
        top = funct7
    return _r(ins["opcode"], rd, ins["funct3"], rs1, rs2, top)


def spm_ld(vd: int, rs1: int, vm: int = 1) -> int:
    return encode("spm_ld", rd=vd, rs1=rs1, vm=vm)


def spm_st(vs3: int, rs1: int, vm: int = 1) -> int:
    return encode("spm_st", rd=vs3, rs1=rs1, vm=vm)


def spm_cp(rs1_reg_va: int, rs2_spm_off: int) -> int:
    return encode("spm_cp", rs1=rs1_reg_va, rs2=rs2_spm_off)


def spm_wb(rs1_spm_off: int, rs2_reg_va: int) -> int:
    return encode("spm_wb", rs1=rs1_spm_off, rs2=rs2_reg_va)


def spm_config(rs1_selector: int, rs2_data: int) -> int:
    return encode("spm_config", rs1=rs1_selector, rs2=rs2_data)


def spm_allocate(rd: int, rs1: int) -> int:
    return encode("spm_allocate", rd=rd, rs1=rs1)


def spm_deallocate(rd: int, rs1: int) -> int:
    return encode("spm_deallocate", rd=rd, rs1=rs1)


def csr_op(name: str, rd: int, csr: int, rs1_or_uimm: int) -> int:
    if not 0 <= csr < 4096:
        raise ValueError("csr address out of range")
    return (csr << 20) | (rs1_or_uimm << 15) | (CSR_FUNCT3_BY_NAME[name] << 12) | (rd << 7) | OP_SYSTEM


def sfence_vma(rs1: int = 0, rs2: int = 0) -> int:
    return _r(OP_SYSTEM, 0, 0, rs1, rs2, SFENCE_VMA_FUNCT7)


def describe(d: Decoded) -> Dict[str, Any]:
    return dict(d._asdict())
