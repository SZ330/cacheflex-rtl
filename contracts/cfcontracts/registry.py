"""Registry loading and small typed accessors."""

import json
import pathlib
from typing import Any, Dict, List

CONTRACTS_DIR = pathlib.Path(__file__).resolve().parent.parent
REPO_ROOT = CONTRACTS_DIR.parent
REGISTRY_PATH = CONTRACTS_DIR / "interface_registry.json"
GENERATED_DIR = CONTRACTS_DIR / "generated"
SOURCE_LOCK_PATH = CONTRACTS_DIR / "source_lock.json"


def load_registry(path: pathlib.Path = REGISTRY_PATH) -> Dict[str, Any]:
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def source_lock_pins(path: pathlib.Path = SOURCE_LOCK_PATH) -> Dict[str, str]:
    """{repo-relative submodule path: pinned 40-hex SHA} from contracts/source_lock.json."""
    with open(path, "r", encoding="utf-8") as f:
        return {p["path"]: p["sha"] for p in json.load(f)["pins"]}


def to_int(value: Any) -> int:
    """Parse registry integers that may be stored as hex/decimal strings."""
    if isinstance(value, bool):
        raise TypeError("boolean is not an integer value")
    if isinstance(value, int):
        return value
    if isinstance(value, str):
        return int(value, 0)
    raise TypeError("cannot convert %r to int" % (value,))


def field_mask(msb: int, lsb: int) -> int:
    return ((1 << (msb - lsb + 1)) - 1) << lsb


def instructions(reg: Dict[str, Any]) -> List[Dict[str, Any]]:
    return reg["isa"]["instructions"]


def instruction(reg: Dict[str, Any], mnemonic: str) -> Dict[str, Any]:
    for ins in instructions(reg):
        if ins["mnemonic"] == mnemonic:
            return ins
    raise KeyError(mnemonic)


def csr(reg: Dict[str, Any], name: str) -> Dict[str, Any]:
    for c in reg["csrs"]["registers"]:
        if c["name"] == name:
            return c
    raise KeyError(name)


def csr_field(reg: Dict[str, Any], csr_name: str, field_name: str) -> Dict[str, Any]:
    for f in csr(reg, csr_name)["fields"]:
        if f["name"] == field_name:
            return f
    raise KeyError("%s.%s" % (csr_name, field_name))


def fault_codes(reg: Dict[str, Any]) -> Dict[str, int]:
    return {c["name"]: c["code"] for c in reg["exceptions"]["spm_fault"]["codes"]}


def profiles(reg: Dict[str, Any]) -> List[Dict[str, Any]]:
    return reg["hardware_profiles"]["profiles"]


def profile_by_id(reg: Dict[str, Any]) -> Dict[str, Dict[str, Any]]:
    return {p["id"]: p for p in profiles(reg)}


def registry_version(reg: Dict[str, Any]) -> str:
    return reg["registry"]["registry_version"]


def forbidden_isa_extensions(reg: Dict[str, Any]) -> List[str]:
    return list(reg["guest_abi"]["fp16_isa_gating"]["forbidden_extensions"])


def forbidden_isa_ext_pattern(reg: Dict[str, Any]) -> str:
    """Regex matching an ISA string that names any forbidden FP16 extension."""
    alts = "|".join(sorted(forbidden_isa_extensions(reg), key=len, reverse=True))
    return "_(%s)(_|$)" % alts


def isa_string_allowed(reg: Dict[str, Any], isa: str) -> bool:
    import re
    return isa.startswith("rv64") and re.search(forbidden_isa_ext_pattern(reg), isa.lower()) is None
