"""Fail-closed RESULT_SCHEMA receipt validator (VERIFICATION_SPEC.md section 6).

All enumerations, required keys and conditional PASS rules come from
registry["result_schema"]; this module only interprets them. The generated
JSON Schema (contracts/generated/result_receipt.schema.json) encodes the same
rules; artifact-on-disk hash checks, expected_environment, correctness.k ==
the workload.shape reduction length, the K-scaled SW-009 atol bound and
finiteness of numbers are validator-only.
"""

import hashlib
import math
import os
import re
from typing import Any, Dict, List, Optional, Tuple

from .registry import load_registry, profile_by_id, registry_version, source_lock_pins
from .tolerance import policy as tolerance_policy

HEX64 = re.compile(r"^[0-9a-f]{64}$")
HEX40 = re.compile(r"^[0-9a-f]{40}$")
VALUE_FORMATS = {"sha256": HEX64, "git_sha1": HEX40}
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


def is_zero_spm_variant(variant: Any) -> bool:
    """BL* and CF-OFF (CF RTL present, 0 SPM ways; BENCHMARK_PERF_SPEC.md section 1) must show no SPM activity."""
    return is_bl_variant(variant) or variant == "CF-OFF"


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


def _is_finite_number(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)


def _check_value_formats(r: Dict[str, Any], rules: Dict[str, Any], errors: List[str]) -> None:
    for fmt, paths in rules["value_formats"].items():
        if fmt == "rule":
            continue
        pattern = VALUE_FORMATS[fmt]
        for path in paths:
            v = get_path(r, path)
            if v is _MISSING or v is None:
                continue
            if not (isinstance(v, str) and pattern.match(v)):
                errors.append("PASS requires %s to be a %s (got %r)" % (path, fmt, v))


def _check_per_slr(r: Dict[str, Any], env: str, rule: Dict[str, Any], errors: List[str]) -> None:
    per_slr = get_path(r, rule["path"])
    if not isinstance(per_slr, dict):
        errors.append("%s PASS requires %s as an object keyed by SLR" % (env, rule["path"]))
        return
    for slr in rule["slrs"]:
        counts = per_slr.get(slr)
        if not isinstance(counts, dict):
            errors.append("%s PASS requires %s.%s" % (env, rule["path"], slr))
            continue
        for res in rule["resources"]:
            v = counts.get(res)
            if not (_is_finite_number(v) and v >= 0):
                errors.append("%s PASS requires %s.%s.%s as a number >= 0 (got %r)" % (env, rule["path"], slr, res, v))


def _is_positive_int(v: Any) -> bool:
    return _is_finite_number(v) and float(v).is_integer() and v >= 1


def reduction_length(r: Dict[str, Any], rule: Dict[str, Any]) -> Tuple[Optional[int], Optional[str]]:
    """Reduction length (SW-009 K) of workload.shape per the registry shape_ops, or (None, error)."""
    shape = get_path(r, rule["shape_path"])
    ops = rule["shape_ops"]
    if not isinstance(shape, dict) or shape.get("op") not in ops or not isinstance(shape.get("dims"), dict):
        return None, "%s must be {op, dims} with op in %s (got %r)" % (
            rule["shape_path"], sorted(ops), None if shape is _MISSING else shape)
    op, dims = ops[shape["op"]], shape["dims"]
    bad = sorted(d for d, v in dims.items() if not _is_positive_int(v))
    missing = [d for d in op["dims"] if d not in dims]
    if bad or missing:
        return None, "%s.dims for op %s needs positive integers %s (missing %s, not positive integers %s)" % (
            rule["shape_path"], shape["op"], op["dims"], missing, bad)
    return max([int(dims[d]) for d in op["reduction_dims"]] or [1]), None


def _check_numeric(r: Dict[str, Any], reg: Dict[str, Any], rule: Dict[str, Any], errors: List[str]) -> None:
    """SW-009: the receipt's own numbers must satisfy the tolerance policy it names, with K taken from the
    workload shape."""
    env = r.get("environment")
    red, shape_err = reduction_length(r, rule)
    if shape_err:
        errors.append("%s PASS: %s" % (env, shape_err))
    k = get_path(r, rule["k_path"])
    if red is not None and k is not _MISSING and k is not None and not (_is_finite_number(k) and k == red):
        errors.append("%s PASS requires %s == workload reduction length %d (got %r)" % (env, rule["k_path"], red, k))
    name = get_path(r, rule["policy_path"])
    try:
        pol = tolerance_policy(reg, name) if isinstance(name, str) else None
    except KeyError:
        pol = None
    if pol is None:
        errors.append("%s PASS requires %s to name a numerical_tolerances policy (got %r)"
                      % (env, rule["policy_path"], None if name is _MISSING else name))
        return

    def bounded(path: str, limit: float) -> None:
        v = get_path(r, path)
        if not (_is_finite_number(v) and 0 <= v <= limit):
            errors.append("%s PASS requires 0 <= %s <= %s under policy %s (got %r)"
                          % (env, path, limit, name, None if v is _MISSING else v))

    bounded(rule["norm_path"], float(pol["frobenius_rel_max"]))
    bounded(rule["rtol_path"], float(pol["rtol"]))
    if isinstance(pol["atol"], (int, float)):
        bounded(rule["atol_path"], float(pol["atol"]))
    else:
        k_ref = pol["atol_k_ref"]
        if red is not None and red <= k_ref:
            errors.append("%s PASS: policy %s needs a reduction length > %s but workload.shape gives %d; "
                          "use a fixed-atol policy" % (env, name, k_ref, red))
        if not (_is_finite_number(k) and float(k).is_integer() and k > k_ref):
            errors.append("%s PASS under policy %s requires integer %s > %s (got %r)"
                          % (env, name, rule["k_path"], k_ref, None if k is _MISSING else k))
        elif red is not None and k == red:
            bounded(rule["atol_path"], float(pol["atol_coefficient"]) * math.sqrt(k / float(k_ref)))
    for path in rule["zero_count_paths"]:
        v = get_path(r, path)
        if not (_is_finite_number(v) and v == 0):
            errors.append("%s PASS requires %s == 0 (got %r)" % (env, path, None if v is _MISSING else v))


def expected_spm_ways(variant: Any, rule: Dict[str, Any]) -> Optional[Tuple[int, int]]:
    """Allowed config.spm_ways range for a BL*/CF* variant (BENCHMARK_PERF_SPEC.md section 1), else None."""
    if not isinstance(variant, str):
        return None
    if variant in rule["exact"]:
        return rule["exact"][variant], rule["exact"][variant]
    if any(variant.startswith(p) for p in rule["zero_prefixes"]):
        return 0, 0
    if variant.startswith("CF"):
        return rule["cf_range"][0], rule["cf_range"][1]
    return None


def _check_spm_ways(r: Dict[str, Any], rule: Dict[str, Any], errors: List[str]) -> None:
    want = expected_spm_ways(r.get("variant"), rule)
    if want is None:
        return
    v = get_path(r, rule["path"])
    if not (_is_finite_number(v) and float(v).is_integer() and want[0] <= v <= want[1]):
        errors.append("%s PASS requires integer %s in [%d, %d] (got %r)"
                      % (r.get("variant"), rule["path"], want[0], want[1], None if v is _MISSING else v))


def _check_pass(r: Dict[str, Any], rs: Dict[str, Any], reg: Dict[str, Any], base_dir: Optional[str],
                lock_pins: Optional[Dict[str, str]], errors: List[str]) -> None:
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
    for path in rules["all_paths"]:
        if not is_present(get_path(r, path)):
            errors.append("PASS requires %s" % path)
    _check_value_formats(r, rules, errors)
    vec = r.get("vector") if isinstance(r.get("vector"), dict) else {}
    vlen, vlenb = vec.get("VLEN_bits"), vec.get("vlenb")
    if isinstance(vlen, int) and vlen > 0 and vlenb != vlen // 8:
        errors.append("vlenb %r != VLEN_bits/8 (%d)" % (vlenb, vlen // 8))
    if env in ("rtl_sim", "isa_model") and not (isinstance(vlen, int) and vlen > 0):
        errors.append("%s PASS requires vector.VLEN_bits > 0" % env)
    prof = profile_by_id(reg).get(r.get("build_profile"))
    if prof and vlen != prof["vlen_bits"]:
        errors.append("build_profile %s is VLEN %d but vector.VLEN_bits = %r" % (prof["id"], prof["vlen_bits"], vlen))
    kinds = _artifact_kinds(r)
    is_u50_none = (env == "u50_board" and r.get("runtime_mode") == "none")
    if is_u50_none:
        _check_u50_board_none(r, rules["u50_board_runtime_mode_none"], kinds, base_dir, errors)
    else:
        env_rule = rules["by_environment"].get(env, {})
        corr = r.get("correctness") if isinstance(r.get("correctness"), dict) else {}
        allowed = ("PASS",) if env_rule.get("verdict") == "PASS" else ("PASS", "NOT_APPLICABLE")
        if corr.get("verdict") not in allowed:
            errors.append("PASS with correctness.verdict %r (allowed %s)" % (corr.get("verdict"), allowed))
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
        if "per_slr" in env_rule:
            _check_per_slr(r, env, env_rule["per_slr"], errors)
        if env_rule.get("pinned_revisions"):
            pins = source_lock_pins() if lock_pins is None else lock_pins
            for path, pin_path in env_rule["pinned_revisions"].items():
                v = get_path(r, path)
                if v != pins.get(pin_path):
                    errors.append("%s PASS requires %s == %s pin %s (got %r)"
                                  % (env, path, pin_path, pins.get(pin_path), None if v is _MISSING else v))
        if env in rules["numeric"]["environments"]:
            _check_numeric(r, reg, rules["numeric"], errors)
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
    _check_spm_ways(r, rules["spm_ways_rule"], errors)
    if (not is_u50_none and env in HW_ENVIRONMENTS_WITH_COUNTERS
            and (is_cf_variant(r.get("variant")) or is_zero_spm_variant(r.get("variant")))):
        vals = [get_path(r, "measurements.counters." + c) for c in ("spm_reads", "spm_writes", "spm_bridge_ops")]
        if not all(isinstance(v, int) and not isinstance(v, bool) and v >= 0 for v in vals):
            errors.append("PASS requires integer SPM counters spm_reads/spm_writes/spm_bridge_ops")
        elif is_cf_variant(r.get("variant")) and sum(vals) == 0:
            errors.append("CF PASS requires non-zero SPM counters")
        elif is_zero_spm_variant(r.get("variant")) and sum(vals) != 0:
            errors.append("%s PASS requires zero SPM counters" % r.get("variant"))


def _parse_utc_instant(value: Any) -> Any:
    import re as _re
    from datetime import datetime as _dt, timedelta as _td
    if not isinstance(value, str):
        return None
    m = _re.match(
        r"^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2}):(\d{2})(?:\.(\d+))?(Z|([+-])(\d{2}):(\d{2}))$",
        value,
    )
    if not m:
        return None
    y, mo, d, h, mi, s, frac, tz, sign, oh, om = m.groups()
    us = int((frac + "000000")[:6]) if frac else 0
    try:
        dt = _dt(int(y), int(mo), int(d), int(h), int(mi), int(s), us)
    except ValueError:
        return None
    if tz != "Z":
        ohi, omi = int(oh), int(om)
        if ohi > 23 or omi > 59:
            return None
        delta = _td(hours=ohi, minutes=omi)
        dt = dt - delta if sign == "+" else dt + delta
    return dt


def _check_u50_board_none(
    r: Dict[str, Any],
    none_rule: Dict[str, Any],
    kinds: set,
    base_dir: Optional[str],
    errors: List[str],
) -> None:
    import json as _json
    import os as _os
    import re as _re
    tid = r.get("test_id")
    allowed_ids = none_rule["allowed_test_ids"]
    if tid not in allowed_ids:
        errors.append("u50_board runtime_mode 'none' PASS is restricted to %s (got %r)" % (allowed_ids, tid))
        return
    verdict = get_path(r, "correctness.verdict")
    if verdict != none_rule["verdict"]:
        errors.append("u50_board none PASS requires correctness.verdict == %r (got %r)"
                      % (none_rule["verdict"], None if verdict is _MISSING else verdict))
    for path in none_rule.get("common_paths", []):
        if not is_present(get_path(r, path)):
            errors.append("u50_board none PASS requires %s" % path)
    for path, values in none_rule.get("allowed_values", {}).items():
        v = get_path(r, path)
        if v not in values:
            errors.append("u50_board none PASS requires %s in %s (got %r)"
                          % (path, values, None if v is _MISSING else v))
    for kind in none_rule.get("common_artifact_kinds", []):
        if kind not in kinds:
            errors.append("u50_board none PASS requires an artifact of kind %s" % kind)
    tid_rule = none_rule["by_test_id"][tid]
    for path in tid_rule.get("paths", []):
        if not is_present(get_path(r, path)):
            errors.append("u50_board none %s PASS requires %s" % (tid, path))
    for kind in tid_rule.get("artifact_kinds", []):
        if kind not in kinds:
            errors.append("u50_board none %s PASS requires an artifact of kind %s" % (tid, kind))
    cfg = r.get("config")
    board = cfg.get("board") if isinstance(cfg, dict) else None
    ts = board.get("telemetry_source") if isinstance(board, dict) else None
    ts_rule = none_rule["telemetry_source_rule"]
    if ts is not None:
        if tid not in ts_rule["fallback_test_ids"]:
            errors.append("config.board.telemetry_source is only allowed for %s (got %r)"
                          % (ts_rule["fallback_test_ids"], tid))
            return
        start = _parse_utc_instant(get_path(r, "execution.start_utc"))
        cutoff = _parse_utc_instant(ts_rule["cutoff_utc"])
        if start is None or cutoff is None:
            errors.append("config.board.telemetry_source requires a parseable UTC execution.start_utc")
            return
        if start >= cutoff:
            errors.append("config.board.telemetry_source is prohibited when execution.start_utc >= %s"
                          % ts_rule["cutoff_utc"])
            return
        req_fields = set(ts_rule["fields"])
        if (not isinstance(ts, dict) or set(ts.keys()) != req_fields
                or not isinstance(ts.get("test_id"), str) or not ts["test_id"]
                or not isinstance(ts.get("path"), str) or not ts["path"]
                or not isinstance(ts.get("sha256"), str)
                or not _re.match(r"^[0-9a-f]{64}$", ts["sha256"])):
            errors.append("config.board.telemetry_source must be {test_id, path, sha256(64-hex)}")
            return
        req_tid = (ts_rule.get("required_source_test_id") or {}).get(tid)
        if req_tid and ts["test_id"] != req_tid:
            errors.append("%s config.board.telemetry_source.test_id must be %r (got %r)"
                          % (tid, req_tid, ts["test_id"]))
        arts = r.get("artifacts") if isinstance(r.get("artifacts"), list) else []
        if not any(isinstance(a, dict) and a.get("path") == ts["path"] and a.get("sha256") == ts["sha256"]
                   for a in arts):
            errors.append("config.board.telemetry_source (path, sha256) must match an entry in artifacts[]")
        if base_dir is not None:
            ref_full = _os.path.realpath(_os.path.join(base_dir, ts["path"]))
            bs_dirs = [
                _os.path.dirname(_os.path.realpath(_os.path.join(base_dir, a["path"])))
                for a in arts
                if isinstance(a, dict) and a.get("kind") == "board_session"
                and isinstance(a.get("path"), str) and a["path"]
            ]
            try:
                same_sess = bool(bs_dirs) and any(
                    _os.path.commonpath([bd, ref_full]) == bd and ref_full != bd for bd in bs_dirs
                )
            except ValueError:
                same_sess = False
            if not same_sess:
                errors.append("config.board.telemetry_source path %r must lie under the same session directory as board_session"
                              % ts["path"])
            try:
                with open(ref_full, "r", encoding="utf-8") as fh:
                    ref = _json.load(fh)
            except (OSError, ValueError) as exc:
                errors.append("config.board.telemetry_source %r unreadable JSON: %s" % (ts["path"], exc))
                return
            if not isinstance(ref, dict):
                errors.append("config.board.telemetry_source %r must be a JSON object" % ts["path"])
                return
            if ref.get("test_id") != ts["test_id"]:
                errors.append("telemetry_source %r test_id %r != %r"
                              % (ts["path"], ref.get("test_id"), ts["test_id"]))
            if get_path(ref, "config.board.serial") != get_path(r, "config.board.serial"):
                errors.append("telemetry_source %r config.board.serial mismatch" % ts["path"])
            ref_pw = get_path(ref, "measurements.power_w")
            r_pw = get_path(r, "measurements.power_w")
            if isinstance(ref_pw, bool) or isinstance(r_pw, bool) or ref_pw != r_pw:
                errors.append("telemetry_source %r measurements.power_w mismatch" % ts["path"])
            if get_path(ref, "measurements.thermal_status") != get_path(r, "measurements.thermal_status"):
                errors.append("telemetry_source %r measurements.thermal_status mismatch" % ts["path"])
            ref_start = _parse_utc_instant(get_path(ref, "execution.start_utc"))
            if ref_start is None or ref_start >= cutoff:
                errors.append("telemetry_source %r execution.start_utc must be a UTC instant < %s"
                              % (ts["path"], ts_rule["cutoff_utc"]))


def validate_receipt(receipt: Any, reg: Optional[Dict[str, Any]] = None, base_dir: Optional[str] = None,
                     expected_environment: Optional[str] = None,
                     lock_pins: Optional[Dict[str, str]] = None) -> List[str]:
    """Return a list of violations; an empty list means the receipt is accepted.

    lock_pins defaults to contracts/source_lock.json (pinned revisions such as cacheflex-ae)."""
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
        _check_pass(receipt, rs, reg, base_dir, lock_pins, errors)
    return errors


def is_valid(receipt: Any, **kwargs: Any) -> Tuple[bool, List[str]]:
    errs = validate_receipt(receipt, **kwargs)
    return not errs, errs
