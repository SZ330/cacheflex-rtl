"""Decoder / encoder tests for the oracle's field-based ISA view (ISA_ABI_SPEC.md section 1, ISA-DEC-01).

Three independent views of the frozen encoding are compared: literal words written out by hand from the
R-type layout, the oracle's field-rule decoder (cforacle.isa, which never reads match/mask), and the
registry match/mask table as decoded by contracts/cfcontracts/isa.py (differential partner)."""

import random
import sys

import pytest

from cforacle import isa
from cforacle.registry import REPO_ROOT, constants, load_registry

_CONTRACTS = str(REPO_ROOT / "contracts")
if _CONTRACTS not in sys.path:
    sys.path.insert(0, _CONTRACTS)
from cfcontracts import isa as cf_isa  # noqa: E402  (differential partner)

C = constants()
REG = load_registry()

# (word, op, rd, rs1, rs2, vm) -- hand-assembled: funct7|rs2|rs1|funct3|rd|opcode with custom-0 = 0x0B,
# custom-1 = 0x2B and the funct3 assignment of ISA_ABI_SPEC.md section 1.
LITERALS = [
    (0x0205008B, "spm_ld", 1, 10, 0, 1),          # spm_ld v1, (x10)
    (0x0005008B, "spm_ld", 1, 10, 0, 0),          # spm_ld v1, (x10), v0.t
    (0x0205108B, "spm_st", 1, 10, 0, 1),          # spm_st v1, (x10)
    (0x00A5A00B, "spm_cp", 0, 11, 10, 1),         # spm_cp x11(va), x10(off)
    (0x00B5300B, "spm_wb", 0, 10, 11, 1),         # spm_wb x10(off), x11(va)
    (0x0062802B, "spm_config", 0, 5, 6, 1),       # spm_config x5(sel), x6(data)
    (0x0002932B, "spm_allocate", 6, 5, 0, 1),     # spm_allocate x6, x5
    (0x0002A32B, "spm_deallocate", 6, 5, 0, 1),   # spm_deallocate x6, x5
]


@pytest.mark.parametrize("word,op,rd,rs1,rs2,vm", LITERALS)
def test_literal_words(word, op, rd, rs1, rs2, vm):
    d = isa.decode(word)
    assert (d.op, d.rd, d.rs1, d.rs2, d.vm, d.reason) == (op, rd, rs1, rs2, vm, "")
    assert isa.encode(op, rd=rd, rs1=rs1, rs2=rs2, vm=vm) == word
    ins = C.instructions[op]
    assert word & ins["mask"] == ins["match"]
    theirs = cf_isa.decode(REG, word)
    assert theirs.get("mnemonic") == op, theirs


def test_registry_instruction_set_is_the_seven_ops():
    assert sorted(C.instructions) == sorted(isa.CF_OPS)
    assert sorted(i["mnemonic"] for i in cf_isa.instructions(REG)) == sorted(isa.CF_OPS)


def test_match_mask_patterns_disjoint():
    ins = list(C.instructions.values())
    for i, a in enumerate(ins):
        for b in ins[i + 1:]:
            assert not cf_isa.patterns_overlap(a["match"], a["mask"], b["match"], b["mask"])


def _cf_view(word):
    """cfcontracts view normalised to (op, rd, rs1, rs2, vm) or None for illegal."""
    r = cf_isa.decode(REG, word)
    if "illegal" in r:
        return None
    o = r["operands"]
    rd = o.get("rd", o.get("vd", o.get("vs3", 0)))
    return r["mnemonic"], rd, o.get("rs1", 0), o.get("rs2", 0), o.get("vm", 1)


def _oracle_view(word):
    d = isa.decode(word)
    if d.op == "illegal":
        return None
    return d.op, d.rd, d.rs1, d.rs2, d.vm


def _random_words(seed, n):
    r = random.Random(seed)
    spaces = (C.opcodes["custom-0"], C.opcodes["custom-1"])
    for _ in range(n):
        w = r.getrandbits(32)
        w = (w & ~0x7F) | r.choice(spaces)
        if r.random() < 0.6:
            w &= ~(0x3F << 26)                  # often clear funct6 / funct7[6:1]
        if r.random() < 0.5:
            w &= ~(1 << 25)
        if r.random() < 0.4:
            w &= ~(0x1F << 7)                   # rd = 0
        if r.random() < 0.4:
            w &= ~(0x1F << 20)                  # rs2 = 0
        yield w


@pytest.mark.parametrize("seed", range(4))
def test_differential_decode_random_words(seed):
    legal = 0
    for w in _random_words(seed, 6000):
        mine, theirs = _oracle_view(w), _cf_view(w)
        assert mine == theirs, "0x%08x: oracle %r vs registry match/mask %r" % (w, mine, theirs)
        legal += mine is not None
    assert legal > 300, "random corpus must contain legal words"


@pytest.mark.parametrize("op", isa.CF_OPS)
def test_unused_fields_and_reserved_bits_illegal(op):
    ins = C.instructions[op]
    base = ins["match"]
    vector = op in ("spm_ld", "spm_st")
    flips = []
    if op in ("spm_config", "spm_cp", "spm_wb"):
        flips.append(1 << 7)                    # unused rd
    if op in ("spm_allocate", "spm_deallocate", "spm_ld", "spm_st"):
        flips.append(1 << 20)                   # unused rs2
    flips += [1 << b for b in (range(26, 32) if vector else range(25, 32))]
    for f in flips:
        w = base | f | (1 << 15) | ((1 << 25) if vector else 0)
        d = isa.decode(w)
        assert d.op == "illegal" and d.reason, "0x%08x must be illegal" % w
        assert _cf_view(w) is None


def test_reserved_funct3_illegal():
    used = {(i["opcode"], i["funct3"]) for i in C.instructions.values()}
    for opc in (C.opcodes["custom-0"], C.opcodes["custom-1"]):
        for f3 in range(8):
            if (opc, f3) not in used:
                w = (f3 << 12) | opc
                assert isa.decode(w).op == "illegal"
                assert _cf_view(w) is None


def test_masked_spm_ld_vd0_illegal_but_spm_st_vs3_0_legal():
    assert isa.decode(isa.encode("spm_ld", rd=0, rs1=10, vm=0)).op == "illegal"
    assert isa.decode(isa.encode("spm_ld", rd=0, rs1=10, vm=1)).op == "spm_ld"
    assert isa.decode(isa.encode("spm_st", rd=0, rs1=10, vm=0)).op == "spm_st"


def test_zicsr_and_sfence_encodings():
    ctl = C.csr_addr["spm_ctl"]
    assert ctl == 0x5C0 and C.csr_addr["spm_status"] == 0x5C4
    w = isa.csr_op("csrrw", 5, ctl, 6)
    assert w == 0x5C0312F3                      # csrrw x5, 0x5c0, x6
    d = isa.decode(w)
    assert (d.op, d.rd, d.rs1, d.csr) == ("csrrw", 5, 6, 0x5C0)
    for f3, name in isa.CSR_FUNCT3.items():
        assert isa.decode(isa.csr_op(name, 1, 0x5C4, 0)).op == name
    s = isa.sfence_vma(11, 12)
    assert s == 0x12C58073
    assert isa.decode(s)[:5] == ("sfence.vma", s, 0, 11, 12)


def test_non_cacheflex_opcode_is_not_modeled():
    with pytest.raises(isa.NotModeled):
        isa.decode(0x00000013)                  # addi x0, x0, 0
    with pytest.raises(isa.NotModeled):
        isa.decode(0x0001)                      # compressed
