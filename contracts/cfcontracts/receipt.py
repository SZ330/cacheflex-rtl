"""Fail-closed RESULT_SCHEMA receipt validator (VERIFICATION_SPEC.md section 6).

All enumerations, required keys and conditional PASS rules come from
registry["result_schema"]; this module only interprets them. The generated
JSON Schema (contracts/generated/result_receipt.schema.json) encodes the same
structural rules; artifact-on-disk hash checks and expected_environment are
validator-only.
"""

import hashlib
import os
import re
from typing import Any, Dict, List, Optional, Tuple

from .registry import load_registry, profile_by_id, registry_version

HEX64 = re.compile(r"^[0-9a-f]{64}$")
HEX40 = re.compile(r"^[0-9a-f]{40}$")
ISO_UTC = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d+)?Z$")

HW_ENVIRONMENTS_WITH_COUNTERS = ("rtl_sim", "isa_model", "fpga_hardware_emulation", "u50_board")
NO_RUNTIME_ENVIRONMENTS = ("build_only", "fpga_synthesis", "fpga_placed_routed")
LINUX_ENVIRONMENTS = ("rtl_sim", "fpga_hardware_emulation", "u50_board")
DIAGNOSTIC_CLASSES = ("DIAGNOSTIC_BRINGUP", "PROJECT_EXTENSION")
NON_EMPTY_STRING_KEYS = ("run_id", "test_id", "cell_id", "build_profile", "variant")
_MISSING = object()


def get_path(obj: Any, dotted: str) -> Any:
    cur = obj
    for part in dotted.split("."):
        if not isinstance(cur, dict) or part not in cur:
            return _MISSING
        cur = cur[part]
    return cur


def is_present(value: Any) -> bool:
    if value is _MISSING or value is None:
        return False
    if isinstance(value, (str, list, dict)) and len(value) == 0:
        return False
    return True


def is_cf_variant(variant: Any) -> bool:
    return isinstance(variant, str) and variant.startswith("CF") and variant != "CF-OFF"


def is_bl_variant(variant: Any) -> bool:
    return isinstance(variant, str) and variant.startswith("BL")


def _sha256_file(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _check_structure(r: Dict[str, Any], rs: Dict[str, Any], reg: Dict[str, Any], errors: List[str]) -> None:
    for key in rs["required_top_level"]:
        if key not in r:
            errors.append("missing top-level key: %s" % key)
    enums = rs["enumerations"]
    for key in ("environment", "runtime_mode", "status", "classification", "architecture", "backend_id"):
        if key in r and r[key] not in enums[key]:
            errors.append("%s=%r not in %s" % (key, r[key], enums[key]))
    if "schema_version" in r and r["schema_version"] != rs["version"]:
        errors.append("schema_version %r != %s" % (r.get("schema_version"), rs["version"]))
    for key in NON_EMPTY_STRING_KEYS:
        if key in r and not (isinstance(r[key], str) and r[key]):
            errors.append("%s must be a non-empty string" % key)
    if "timestamp_utc" in r and not (isinstance(r["timestamp_utc"], str) and ISO_UTC.match(r["timestamp_utc"])):
        errors.append("timestamp_utc must be ISO-8601 UTC (YYYY-MM-DDTHH:MM:SS[.f]Z)")
    allowed_profiles = list(profile_by_id(reg)) + rs["build_profile_extra_values"]
    if "build_profile" in r and r["build_profile"] not in allowed_profiles:
        errors.append("build_profile %r is not a registry hardware profile" % r["build_profile"])
    for obj_key, keys in rs["object_keys"].items():
        if obj_key in ("artifact", "blocker") or obj_key not in r:
            continue
        val = r[obj_key]
        if not isinstance(val, dict):
            errors.append("%s must be an object" % obj_key)
            continue
        for k in keys:
            if k not in val:
                errors.append("missing key %s.%s" % (obj_key, k))
    vec = r.get("vector")
    if isinstance(vec, dict) and "VLEN_bits" in vec and vec["VLEN_bits"] not in enums["vlen_bits"]:
        errors.append("vector.VLEN_bits=%r not in %s" % (vec["VLEN_bits"], enums["vlen_bits"]))
    corr = r.get("correctness")
    if isinstance(corr, dict) and "verdict" in corr and corr["verdict"] not in enums["correctness_verdict"]:
        errors.append("correctness.verdict=%r not in %s" % (corr["verdict"], enums["correctness_verdict"]))
    arts = r.get("artifacts")
    if "artifacts" in r:
        if not isinstance(arts, list):
            errors.append("artifacts must be an array")
        else:
            for i, a in enumerate(arts):
                if not isinstance(a, dict):
                    errors.append("artifacts[%d] must be an object" % i)
                    continue
                for k in rs["object_keys"]["artifact"]:
                    if k not in a:
                        errors.append("artifacts[%d] missing %s" % (i, k))
                if not (isinstance(a.get("path"), str) and a.get("path")):
                    errors.append("artifacts[%d].path must be a non-empty string" % i)
                if not (isinstance(a.get("sha256"), str) and HEX64.match(a.get("sha256", ""))):
                    errors.append("artifacts[%d].sha256 must be 64 lowercase hex" % i)
                if not (isinstance(a.get("kind"), str) and a.get("kind")):
                    errors.append("artifacts[%d].kind must be a non-empty string" % i)
    blks = r.get("blockers")
    if "blockers" in r:
        if not isinstance(blks, list):
            errors.append("blockers must be an array")
        else:
            for i, b in enumerate(blks):
                if not isinstance(b, dict):
                    errors.append("blockers[%d] must be an object" % i)
                    continue
                for k in rs["object_keys"]["blocker"]:
                    if not (isinstance(b.get(k), str) and b.get(k)):
                        errors.append("blockers[%d].%s must be a non-empty string" % (i, k))


def _check_consistency(r: Dict[str, Any], reg: Dict[str, Any], expected_environment: Optional[str],
                       errors: List[str]) -> None:
    env = r.get("environment")
    mode = r.get("runtime_mode")
    cls = r.get("classification")
    is_arm_env = env == "arm_reference_gem5"
    if is_arm_env != (mode == "arm_reference") or is_arm_env != (cls == "REFERENCE_REPRODUCTION"):
        errors.append("arm_reference_gem5 <=> runtime_mode arm_reference <=> REFERENCE_REPRODUCTION violated")
    if is_arm_env and (r.get("backend_id") != "arm_sve_reference" or r.get("architecture") != "aarch64"):
        errors.append("arm_reference_gem5 requires backend_id arm_sve_reference and architecture aarch64")
    if not is_arm_env and (r.get("backend_id") == "arm_sve_reference" or r.get("architecture") == "aarch64"):
        errors.append("arm_sve_reference/aarch64 only allowed with environment arm_reference_gem5")
    if env in NO_RUNTIME_ENVIRONMENTS and mode != "none":
        errors.append("environment %s requires runtime_mode none" % env)
    if mode == "linux_guest" and env not in LINUX_ENVIRONMENTS:
        errors.append("runtime_mode linux_guest only with %s" % (LINUX_ENVIRONMENTS,))
    prof = profile_by_id(reg).get(r.get("build_profile"))
    vec = r.get("vector") if isinstance(r.get("vector"), dict) else {}
    vlen = prof["vlen_bits"] if prof else vec.get("VLEN_bits")
    if r.get("architecture") == "riscv64" and vlen in (128, 256) and cls not in DIAGNOSTIC_CLASSES:
        errors.append("VLEN %s runs must be classified %s" % (vlen, DIAGNOSTIC_CLASSES))
    if expected_environment is not None and env != expected_environment:
        errors.append("wrong environment: %r (expected %r)" % (env, expected_environment))


def _check_status(r: Dict[str, Any], errors: List[str]) -> None:
    status = r.get("status")
    blks = r.get("blockers") if isinstance(r.get("blockers"), list) else []
    if status in ("BLOCKED", "UNSUPPORTED") and not blks:
        errors.append("%s requires at least one blocker" % status)
    if status == "PASS" and blks:
        errors.append("PASS must not carry blockers")


def _artifact_kinds(r: Dict[str, Any]) -> List[str]:
    arts = r.get("artifacts") if isinstance(r.get("artifacts"), list) else []
    return [a.get("kind") for a in arts if isinstance(a, dict)]


def _check_pass(r: Dict[str, Any], rs: Dict[str, Any], reg: Dict[str, Any], base_dir: Optional[str],
                errors: List[str]) -> None:
    env = r.get("environment")
    rules = rs["pass_rules"]
    arts = r.get("artifacts") if isinstance(r.get("artifacts"), list) else []
    if not arts:
        errors.append("PASS requires at least one artifact")
    if base_dir is not None:
        for i, a in enumerate(arts):
            if not isinstance(a, dict) or not isinstance(a.get("path"), str):
                continue
            path = os.path.join(base_dir, a["path"])
            if not os.path.isfile(path):
                errors.append("artifacts[%d] missing on disk: %s" % (i, a["path"]))
            elif _sha256_file(path) != a.get("sha256"):
                errors.append("artifacts[%d] hash mismatch: %s" % (i, a["path"]))
    src = r.get("source_revisions") if isinstance(r.get("source_revisions"), dict) else {}
    for k in ("parent", "chipyard", "ocelot"):
        if not (isinstance(src.get(k), str) and HEX40.match(src.get(k, ""))):
            errors.append("PASS requires source_revisions.%s as a 40-hex SHA" % k)
    spec = r.get("spec_revisions") if isinstance(r.get("spec_revisions"), dict) else {}
    if spec.get("interface_registry_version") != registry_version(reg):
        errors.append("spec_revisions.interface_registry_version %r != registry %s"
                      % (spec.get("interface_registry_version"), registry_version(reg)))
    vec = r.get("vector") if isinstance(r.get("vector"), dict) else {}
    vlen, vlenb = vec.get("VLEN_bits"), vec.get("vlenb")
    if isinstance(vlen, int) and vlen > 0 and vlenb != vlen // 8:
        errors.append("vlenb %r != VLEN_bits/8 (%d)" % (vlenb, vlen // 8))
    if env in ("rtl_sim", "isa_model") and not (isinstance(vlen, int) and vlen > 0):
        errors.append("%s PASS requires vector.VLEN_bits > 0" % env)
    prof = profile_by_id(reg).get(r.get("build_profile"))
    if prof and vlen != prof["vlen_bits"]:
        errors.append("build_profile %s is VLEN %d but vector.VLEN_bits = %r" % (prof["id"], prof["vlen_bits"], vlen))
    env_rule = rules["by_environment"].get(env, {})
    corr = r.get("correctness") if isinstance(r.get("correctness"), dict) else {}
    allowed = ("PASS",) if env_rule.get("verdict") == "PASS" else ("PASS", "NOT_APPLICABLE")
    if corr.get("verdict") not in allowed:
        errors.append("PASS with correctness.verdict %r (allowed %s)" % (corr.get("verdict"), allowed))
    kinds = _artifact_kinds(r)
    for path in env_rule.get("paths", []):
        if not is_present(get_path(r, path)):
            errors.append("%s PASS requires %s" % (env, path))
    for kind in env_rule.get("artifact_kinds", []):
        if kind not in kinds:
            errors.append("%s PASS requires an artifact of kind %s" % (env, kind))
    for path, minimum in env_rule.get("numeric_min", {}).items():
        v = get_path(r, path)
        if not (isinstance(v, (int, float)) and not isinstance(v, bool) and v >= minimum):
            errors.append("%s PASS requires %s >= %s (got %r)" % (env, path, minimum, None if v is _MISSING else v))
    for path in env_rule.get("true_flags", []):
        if get_path(r, path) is not True:
            errors.append("%s PASS requires %s == true" % (env, path))
    for path, values in env_rule.get("allowed_values", {}).items():
        if get_path(r, path) not in values:
            errors.append("%s PASS requires %s in %s" % (env, path, values))
    mode_rule = rules["by_runtime_mode"].get(r.get("runtime_mode"))
    if mode_rule:
        for path in mode_rule["paths"]:
            if not is_present(get_path(r, path)):
                errors.append("%s PASS requires %s" % (r.get("runtime_mode"), path))
        need = list(mode_rule["artifact_kinds"])
        if is_cf_variant(r.get("variant")):
            need += mode_rule["cf_artifact_kinds"]
        for kind in need:
            if kind not in kinds:
                errors.append("%s PASS requires an artifact of kind %s" % (r.get("runtime_mode"), kind))
    if env in HW_ENVIRONMENTS_WITH_COUNTERS and (is_cf_variant(r.get("variant")) or is_bl_variant(r.get("variant"))):
        vals = [get_path(r, "measurements.counters." + c) for c in ("spm_reads", "spm_writes", "spm_bridge_ops")]
        if not all(isinstance(v, int) and not isinstance(v, bool) and v >= 0 for v in vals):
            errors.append("PASS requires integer SPM counters spm_reads/spm_writes/spm_bridge_ops")
        elif is_cf_variant(r.get("variant")) and sum(vals) == 0:
            errors.append("CF PASS requires non-zero SPM counters")
        elif is_bl_variant(r.get("variant")) and sum(vals) != 0:
            errors.append("BL PASS requires zero SPM counters")


def validate_receipt(receipt: Any, reg: Optional[Dict[str, Any]] = None, base_dir: Optional[str] = None,
                     expected_environment: Optional[str] = None) -> List[str]:
    """Return a list of violations; an empty list means the receipt is accepted."""
    if reg is None:
        reg = load_registry()
    if not isinstance(receipt, dict):
        return ["receipt must be a JSON object"]
    rs = reg["result_schema"]
    errors: List[str] = []
    _check_structure(receipt, rs, reg, errors)
    _check_consistency(receipt, reg, expected_environment, errors)
    _check_status(receipt, errors)
    if receipt.get("status") == "PASS":
        _check_pass(receipt, rs, reg, base_dir, errors)
    return errors


def is_valid(receipt: Any, **kwargs: Any) -> Tuple[bool, List[str]]:
    errs = validate_receipt(receipt, **kwargs)
    return not errs, errs
