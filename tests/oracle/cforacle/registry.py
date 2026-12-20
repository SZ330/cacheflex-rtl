"""Frozen Phase-0 constants read directly from contracts/interface_registry.json.

The oracle never duplicates constants: every encoding, CSR address, field position, fault code,
op_id, geometry value and tolerance comes from the registry file (ISA_ABI_SPEC.md ratification
rule).  This loader is deliberately independent of contracts/cfcontracts.
"""

import functools
import json
import pathlib
from typing import Any, Dict, List

REPO_ROOT = pathlib.Path(__file__).resolve().parents[3]
REGISTRY_PATH = REPO_ROOT / "contracts" / "interface_registry.json"
SOURCE_LOCK_PATH = REPO_ROOT / "contracts" / "source_lock.json"

VLENS = (128, 256, 512, 1024, 2048)  # ascending qualification order (VERIFICATION_SPEC.md section 1)


def to_int(v: Any) -> int:
    if isinstance(v, bool):
        raise TypeError("boolean is not an integer constant")
    if isinstance(v, int):
        return v
    return int(str(v), 0)


@functools.lru_cache(maxsize=None)
def _load(path: str) -> Dict[str, Any]:
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def load_registry() -> Dict[str, Any]:
    return _load(str(REGISTRY_PATH))


def source_lock() -> Dict[str, Any]:
    return _load(str(SOURCE_LOCK_PATH))


class Constants:
    """Typed view of the registry values the oracle consumes."""

    def __init__(self, reg: Dict[str, Any] = None):
        reg = reg if reg is not None else load_registry()
        self.reg = reg
        self.version = reg["registry"]["registry_version"]
        isa = reg["isa"]
        self.opcodes = {name: to_int(sp["opcode"]) for name, sp in isa["opcode_spaces"].items()}
        self.instructions = {}  # mnemonic -> dict(match, mask, funct3, space, privilege, fields)
        for ins in isa["instructions"]:
            fields = {f["name"]: f for f in ins["fields"]}
            self.instructions[ins["mnemonic"]] = {
                "match": to_int(ins["match"]),
                "mask": to_int(ins["mask"]),
                "opcode": to_int(fields["opcode"]["value"]),
                "funct3": to_int(fields["funct3"]["value"]),
                "privilege": ins["privilege"],
                "fields": fields,
            }
        self.bridge_bytes = int(isa["bridge_granularity"]["bytes"])
        geo = reg["spm"]["geometry"]
        self.l2_ways = int(geo["l2_ways"])
        self.line_bytes = int(geo["line_bytes"])
        self.sets = int(geo["sets"])
        self.way_bytes = int(geo["way_bytes"])
        self.slot_bytes = int(geo["slot_bytes"])
        self.min_normal_ways = int(geo["min_normal_ways"])
        self.max_spm_ways = int(geo["max_spm_ways"])
        self.csr_addr = {c["name"]: to_int(c["address"]) for c in reg["csrs"]["registers"]}
        self.csr_fields = {c["name"]: {f["name"]: f for f in c["fields"]} for c in reg["csrs"]["registers"]}
        st = next(c for c in reg["csrs"]["registers"] if c["name"] == "spm_status")
        self.status_const = {k: to_int(v) for k, v in st["constant_fields"].items()}
        exc = reg["exceptions"]["spm_fault"]
        self.spm_fault_cause = int(exc["cause"])
        self.fault_codes = {c["name"]: int(c["code"]) for c in exc["codes"]}
        self.op_ids = {o["name"]: int(o["op_id"]) for o in exc["op_ids"]}
        self.tval_fields = {f["name"]: f for f in exc["tval_layout"]["fields"]}
        std = {c["name"]: int(c["cause"]) for c in reg["exceptions"]["standard_causes_used"]}
        self.illegal_instruction_cause = std["illegal_instruction"]
        self.config_selectors = {s["value"]: s["csr"] for s in isa["operand_formats"]["config_selectors"]}
        self.profiles = {p["id"]: p for p in reg["hardware_profiles"]["profiles"]}

    def field(self, csr: str, name: str):
        f = self.csr_fields[csr][name]
        return int(f["msb"]), int(f["lsb"])

    def field_mask(self, csr: str, name: str) -> int:
        msb, lsb = self.field(csr, name)
        return ((1 << (msb - lsb + 1)) - 1) << lsb

    def cf_profile(self, vlen: int) -> Dict[str, Any]:
        for p in self.profiles.values():
            if p["mode"] == "CF" and int(p["vlen_bits"]) == vlen:
                return p
        raise KeyError(vlen)

    def bl_profile(self, vlen: int) -> Dict[str, Any]:
        for p in self.profiles.values():
            if p["mode"] == "BL" and int(p["vlen_bits"]) == vlen:
                return p
        raise KeyError(vlen)

    def tolerance_policies(self) -> List[Dict[str, Any]]:
        return list(self.reg["numerical_tolerances"]["policies"])


@functools.lru_cache(maxsize=None)
def constants() -> Constants:
    return Constants()
