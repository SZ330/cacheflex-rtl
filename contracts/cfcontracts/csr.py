"""Reference model of CacheFlex CSR write semantics (ISA-CSR-01).

W1C is applied to the instruction's explicit mask, never to the merged
read-modify-write data, so csrrs cannot clear or forge fault bits.
CSRs whose registry "alignment" is WARL keep their low address bits at 0.
"""

from typing import Any, Dict

from .registry import csr, csr_field, fault_codes, field_mask, to_int

XLEN_MASK = (1 << 64) - 1


class IllegalInstruction(Exception):
    pass


def csr_write(reg: Dict[str, Any], name: str, old: int, cmd: str, operand: int) -> int:
    """Return the new CSR value for csrr{w,s,c}[i] with the given operand.

    cmd: "rw", "rs" or "rc". For rs/rc a zero operand performs no write.
    Raises IllegalInstruction for write attempts to read-only CSRs.
    """
    if cmd not in ("rw", "rs", "rc"):
        raise ValueError(cmd)
    operand &= XLEN_MASK
    if cmd in ("rs", "rc") and operand == 0:
        return old
    c = csr(reg, name)
    if c["access"] == "RO":
        raise IllegalInstruction("write to read-only CSR %s" % name)
    new = 0
    for f in c["fields"]:
        fm = field_mask(f["msb"], f["lsb"])
        acc = f["access"]
        if acc == "RW":
            if cmd == "rw":
                v = operand
            elif cmd == "rs":
                v = old | operand
            else:
                v = old & ~operand
        elif acc == "W1C":
            v = old if cmd == "rs" else old & ~operand
        elif acc == "RO":
            v = old
        elif acc == "WARL":
            v = 0  # reserved fields: WARL with legal value 0 (ISA_ABI_SPEC §4)
        else:
            raise ValueError("unknown access %s" % acc)
        new |= v & fm
    al = c.get("alignment")
    if al and al["warl"]:
        new &= ~(al["bytes"] - 1)  # low address bits hardwired to 0 (spm_base / spm_bound)
    return new & XLEN_MASK


def fault_bit(reg: Dict[str, Any], code_name: str) -> int:
    faults = csr_field(reg, "spm_ctl", "FAULTS")
    code = fault_codes(reg)[code_name]
    bit = faults["lsb"] + code - 1
    if bit > faults["msb"]:
        raise ValueError("fault code %s does not fit FAULTS" % code_name)
    return 1 << bit


def hw_raise_fault(reg: Dict[str, Any], spm_ctl: int, code_name: str) -> int:
    """Hardware-side sticky latch of a fault bit."""
    return spm_ctl | fault_bit(reg, code_name)


def _tval_fields(reg: Dict[str, Any]) -> Dict[str, Dict[str, Any]]:
    return {f["name"]: f for f in reg["exceptions"]["spm_fault"]["tval_layout"]["fields"]}


def op_id(reg: Dict[str, Any], mnemonic: str) -> int:
    for o in reg["exceptions"]["spm_fault"]["op_ids"]:
        if o["name"] == mnemonic:
            return o["op_id"]
    raise KeyError(mnemonic)


def spm_fault_tval(reg: Dict[str, Any], code_name: str, mnemonic: str, operand: int) -> int:
    """(SUBCODE << 56) | (OP_ID << 52) | operand[47:0] as frozen in the registry."""
    f = _tval_fields(reg)
    code = fault_codes(reg)[code_name]
    opnd = operand & field_mask(f["OPERAND"]["msb"], f["OPERAND"]["lsb"])
    return ((code << f["SUBCODE"]["lsb"]) | (op_id(reg, mnemonic) << f["OP_ID"]["lsb"]) | opnd) & XLEN_MASK


def decode_spm_fault_tval(reg: Dict[str, Any], tval: int) -> Dict[str, int]:
    out = {}
    for name, f in _tval_fields(reg).items():
        out[name.lower()] = (tval & field_mask(f["msb"], f["lsb"])) >> f["lsb"]
    return out


def reset_value(reg: Dict[str, Any], name: str) -> int:
    return to_int(csr(reg, name)["reset"])
