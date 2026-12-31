"""Independent RESULT_SCHEMA receipt and aggregate validator (VERIFICATION_SPEC.md section 6; ISA_ABI_SPEC
IC-T10 "receipt validator rejects missing evidence"; SPEC.md SYS-08).

Written from the specification text and the registry ``result_schema`` data; it never imports
contracts/cfcontracts (the tests cross-check the two decisions).  Every enumeration, required key, PASS
rule, tolerance policy and pin is read from contracts/interface_registry.json and contracts/source_lock.json
via cforacle.registry.  The few rules that the registry states only in prose (``consistency_rules``,
``status_rules``, ``cf_counter_rule``) are transcribed into the small tables of :class:`_Tables`; every
transcribed value is checked against the registry enumerations and the rule text on load, so registry drift
fails closed instead of silently disabling a rule.

Receipts
--------
:func:`validate_receipt` returns a list of violations (empty = accepted).  Beyond the registry rules it is
deliberately strict about JSON: the receipt must be a strict JSON value tree (dict/list/str/int/float/
bool/None, string keys, no NaN/Infinity anywhere), hashes must match the full string (no trailing newline),
and ``timestamp_utc`` must be a real calendar instant written as ``YYYY-MM-DDTHH:MM:SS[.f]Z``.

"Timeout after launch = FAIL" follows the SPE-183 ruling: optional ``execution.timeout_scope``
(``run`` | ``per_launch``) and ``execution.launches`` (``[{start_utc, end_utc, timeout_s?, exit_code?}]``)
choose whether ``execution.timeout_s`` bounds the whole run or each launch; see :func:`timeout_errors`.

Two domain rules bind the test_ids that the specification reserves (evidence layouts in the named modules):
PASS receipts of the hardware ordering tests O-09 / O-10 (and ISA-10) must carry the section 3 evidence in
``correctness.orderings`` (:mod:`cforacle.ordering`), and rtl_sim PASS receipts of IT-113 / IT-114 must state their
exact GEMM / attention scope in ``measurements.roi`` (CD-012, :mod:`cforacle.cd012`).

Aggregates (format ``cforacle-aggregate/1``)
--------------------------------------------
An aggregate qualification summary, readiness matrix or multi-test report is a JSON object::

    {
      "aggregate_schema": "cforacle-aggregate/1",
      "kind": "qualification_summary" | "readiness_matrix" | "multi_test_report",
      "scope": {"description": str,
                "required": [{"test_id": str, "cell_id": str,                 # identity of a required cell
                              "environment"?: str, "vlen_bits"?: int, "variant"?: str}, ...]},
      "entries": [{<the same identity keys as its scope item>,
                   "status": "PASS" | "FAIL" | "BLOCKED" | "NOT_RUN" | "UNSUPPORTED",
                   "receipt": {"path": str, "sha256": str} | null,
                   "note"?: str}, ...],
      "source_receipts": [{"path": str, "sha256": str}, ...],
      "totals": {"PASS": int, "FAIL": int, "BLOCKED": int, "NOT_RUN": int, "UNSUPPORTED": int},
      "generated_utc": "YYYY-MM-DDTHH:MM:SSZ"
    }

Rules (enforced by :func:`validate_aggregate`): entries correspond one-to-one to scope items (a missing
scope item, a duplicate entry or an entry outside the claimed scope is rejected - widen the scope instead);
``receipt`` may be null only for NOT_RUN (an unrun cell is listed explicitly, never omitted); every
referenced receipt exists, has the recorded SHA-256, is a valid receipt (artifacts hashed relative to the
receipt's own directory), carries the entry's identity and status; ``source_receipts`` lists exactly the
receipts referenced by entries; totals match.  Receipt paths are relative to ``base_dir``, which is the
directory the aggregate JSON is published in (absolute paths are allowed but discouraged).

Rerun invalidation
------------------
:func:`invalidate_for_rerun` removes stale mutable receipts and aggregates before an in-place rerun.  A
*receipt JSON* is a ``*.json`` file holding a JSON object with all of ``schema_version``, ``run_id``,
``test_id`` and ``status``; an *aggregate JSON* is a ``*.json`` object with an ``aggregate_schema`` or
``source_receipts`` key.  Other files (raw logs, artifacts, unrelated JSON) are never removed.
"""

import datetime
import hashlib
import json
import math
import os
import re
from typing import Any, Dict, Iterable, List, Optional, Sequence, Set, Tuple

from . import cd012, ordering
from .registry import load_registry, source_lock

_MISSING = object()

# Digest string formats named by result_schema.pass_rules.value_formats (full-string match).
_FORMAT_PATTERNS = {"sha256": re.compile(r"[0-9a-f]{64}"), "git_sha1": re.compile(r"[0-9a-f]{40}")}
_ISO_UTC = re.compile(r"(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2}):(\d{2})(\.\d+)?Z")

AGGREGATE_SCHEMA = "cforacle-aggregate/1"
AGGREGATE_KINDS = ("qualification_summary", "readiness_matrix", "multi_test_report")
SCOPE_ID_KEYS = ("test_id", "cell_id")
SCOPE_OPTIONAL_KEYS = ("environment", "runtime_mode", "vlen_bits", "variant")
_AGG_TOP_KEYS = ("aggregate_schema", "kind", "scope", "entries", "source_receipts", "totals", "generated_utc")
_RECEIPT_MARKER_KEYS = ("schema_version", "run_id", "test_id", "status")
_AGGREGATE_MARKER_KEYS = ("aggregate_schema", "source_receipts")
_MAX_SCAN_BYTES = 64 << 20
O_RULE_TEST_IDS = tuple("O-%02d" % i for i in range(1, 13))


class RegistryDrift(RuntimeError):
    """A transcribed rule no longer matches the registry; the validator refuses to judge."""


# --------------------------------------------------------------------------------------------------
# small helpers
# --------------------------------------------------------------------------------------------------

def get_path(obj: Any, dotted: str) -> Any:
    cur = obj
    for part in dotted.split("."):
        if not isinstance(cur, dict) or part not in cur:
            return _MISSING
        cur = cur[part]
    return cur


def _shown(v: Any) -> Any:
    return "<missing>" if v is _MISSING else v


def _present(v: Any) -> bool:
    """Present = exists, non-null and not an empty string/array/object."""
    if v is _MISSING or v is None:
        return False
    return not (isinstance(v, (str, list, dict)) and len(v) == 0)


def _num(v: Any) -> bool:
    """A finite JSON number (booleans are not numbers)."""
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)


def _integral(v: Any) -> bool:
    """A JSON integer (an int, or a float with zero fractional part as in JSON Schema)."""
    return _num(v) and float(v).is_integer()


def _nonempty_str(v: Any) -> bool:
    return isinstance(v, str) and len(v) > 0


def _matches(fmt: str, v: Any) -> bool:
    return isinstance(v, str) and _FORMAT_PATTERNS[fmt].fullmatch(v) is not None


def _in_enum(v: Any, values: Sequence[Any]) -> bool:
    if isinstance(v, bool) or isinstance(v, (dict, list)):
        return False
    return any(type(v) is type(x) and v == x for x in values) or (
        _num(v) and any(_num(x) and v == x for x in values))


def is_iso_utc(v: Any) -> bool:
    """``YYYY-MM-DDTHH:MM:SS[.fraction]Z`` naming a real calendar instant."""
    if not isinstance(v, str):
        return False
    m = _ISO_UTC.fullmatch(v)
    if not m:
        return False
    try:
        datetime.datetime(*(int(g) for g in m.groups()[:6]))
    except ValueError:
        return False
    return True


def utc_instant(v: Any) -> Optional[datetime.datetime]:
    """The instant named by an ISO-8601 UTC string, or None when v is not one."""
    if not is_iso_utc(v):
        return None
    m = _ISO_UTC.fullmatch(v)
    frac = float(m.group(7)) if m.group(7) else 0.0
    base = datetime.datetime(*(int(g) for g in m.groups()[:6]), tzinfo=datetime.timezone.utc)
    return base + datetime.timedelta(seconds=frac)


def sha256_file(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _reject_constant(name: str) -> Any:
    raise ValueError("non-finite number %s is not strict JSON" % name)


def _no_duplicate_keys(pairs: List[Tuple[str, Any]]) -> Dict[str, Any]:
    out = {}  # type: Dict[str, Any]
    for k, v in pairs:
        if k in out:
            raise ValueError("duplicate object key %r" % k)
        out[k] = v
    return out


def loads_strict(data: Any) -> Any:
    """json.loads that rejects NaN/Infinity, duplicate object keys and invalid UTF-8."""
    if isinstance(data, (bytes, bytearray)):
        data = bytes(data).decode("utf-8")
    return json.loads(data, parse_constant=_reject_constant, object_pairs_hook=_no_duplicate_keys)


def load_json_strict(path: str) -> Any:
    with open(path, "rb") as f:
        return loads_strict(f.read())


def _json_tree_errors(v: Any, where: str, errors: List[str]) -> None:
    if v is None or isinstance(v, (bool, str, int)):
        return
    if isinstance(v, float):
        if not math.isfinite(v):
            errors.append("non-finite number at %s (receipts are strict JSON)" % (where or "<root>"))
        return
    if isinstance(v, dict):
        for k, item in v.items():
            if not isinstance(k, str):
                errors.append("non-string object key %r at %s" % (k, where or "<root>"))
                continue
            _json_tree_errors(item, "%s.%s" % (where, k) if where else k, errors)
        return
    if isinstance(v, list):
        for i, item in enumerate(v):
            _json_tree_errors(item, "%s[%d]" % (where, i), errors)
        return
    errors.append("%s is a %s, not a JSON value" % (where or "<root>", type(v).__name__))


# --------------------------------------------------------------------------------------------------
# Registry-derived tables
# --------------------------------------------------------------------------------------------------

class _Tables:
    """Everything the validator needs, derived from (and anchored to) one registry dict."""

    def __init__(self, reg: Dict[str, Any]):
        rs = reg["result_schema"]
        self.rs = rs
        self.enums = rs["enumerations"]
        self.schema_version = rs["version"]
        self.registry_version = reg["registry"]["registry_version"]
        self.pass_rules = rs["pass_rules"]
        self.numeric = self.pass_rules["numeric"]
        self.spm_rule = self.pass_rules["spm_ways_rule"]
        self.profiles = {p["id"]: p for p in reg["hardware_profiles"]["profiles"]}
        self.allowed_profiles = list(self.profiles) + list(rs["build_profile_extra_values"])
        self.policies = {p["name"]: p for p in reg["numerical_tolerances"]["policies"]}
        consistency = rs["consistency_rules"]
        status_rules = rs["status_rules"]

        def enum(name: str, *values: str) -> Tuple[str, ...]:
            for v in values:
                if v not in self.enums[name]:
                    raise RegistryDrift("%r is no longer in result_schema.enumerations.%s" % (v, name))
            return values

        def anchor(texts: Iterable[str], *tokens: str) -> None:
            blob = "\n".join(texts)
            for t in tokens:
                if t not in blob:
                    raise RegistryDrift("transcribed token %r no longer appears in the registry rule text" % t)

        # status_rules: BLOCKED/UNSUPPORTED need blockers, PASS needs none.
        self.st_pass, = enum("status", "PASS")
        self.st_need_blockers = enum("status", "BLOCKED", "UNSUPPORTED")
        anchor(status_rules, self.st_pass, *self.st_need_blockers)
        self.st_not_run, = enum("status", "NOT_RUN")
        # consistency_rules[0..1]: the Arm reference quintuple.
        self.arm = {
            "environment": enum("environment", "arm_reference_gem5")[0],
            "runtime_mode": enum("runtime_mode", "arm_reference")[0],
            "classification": enum("classification", "REFERENCE_REPRODUCTION")[0],
            "backend_id": enum("backend_id", "arm_sve_reference")[0],
            "architecture": enum("architecture", "aarch64")[0],
        }
        anchor(consistency, *self.arm.values())
        # consistency_rules[2]: environments without a runtime.
        self.mode_none, = enum("runtime_mode", "none")
        self.no_runtime_envs = enum("environment", "build_only", "fpga_synthesis", "fpga_placed_routed")
        anchor(consistency, *self.no_runtime_envs)
        # consistency_rules[3]: linux_guest only in these environments.
        self.mode_linux, = enum("runtime_mode", "linux_guest")
        self.linux_envs = enum("environment", "rtl_sim", "fpga_hardware_emulation", "u50_board")
        anchor(consistency, self.mode_linux, *self.linux_envs)
        # consistency_rules[4]: VLEN 128/256 hardware runs are diagnostic or project-extension classified;
        # the diagnostic VLENs are those of the registry profiles whose default class is DIAGNOSTIC_BRINGUP.
        self.diag_classes = enum("classification", "DIAGNOSTIC_BRINGUP", "PROJECT_EXTENSION")
        anchor(consistency, *self.diag_classes)
        self.diag_vlens = sorted({int(p["vlen_bits"]) for p in self.profiles.values()
                                  if p.get("default_classification") == self.diag_classes[0]})
        anchor(consistency, "/".join(str(v) for v in self.diag_vlens))
        self.hw_architectures = tuple(a for a in self.enums["architecture"] if a != self.arm["architecture"])
        # VERIFICATION_SPEC section 6: "rtl_sim/isa_model: requires ... vlenb == VLEN_bits / 8" (a real VLEN).
        self.vlen_required_envs = enum("environment", "rtl_sim", "isa_model")
        # correctness verdicts used by by_environment.verdict
        self.verdict_pass, self.verdict_na = enum("correctness_verdict", "PASS", "NOT_APPLICABLE")
        for env, rule in self.pass_rules["by_environment"].items():
            enum("environment", env)
            enum("correctness_verdict", rule["verdict"])
        # cf_counter_rule (prose): environments and counter names.
        cf_rule = self.pass_rules["cf_counter_rule"]
        self.counter_envs = tuple(self.numeric["environments"])
        self.counter_names = ("spm_reads", "spm_writes", "spm_bridge_ops")
        self.counter_prefix = "measurements.counters."
        anchor([cf_rule], *(self.counter_envs + self.counter_names))
        anchor([p for r in self.pass_rules["by_environment"].values() for p in r["paths"]],
               *(self.counter_prefix + c for c in self.counter_names[:2]))
        # spm_ways_rule: BL/CF variant families come from the hardware profile modes.
        self.variant_families = sorted({p["mode"] for p in self.profiles.values()})
        self.zero_prefixes = tuple(self.spm_rule["zero_prefixes"])
        self.zero_exact = tuple(v for v, ways in self.spm_rule["exact"].items() if ways == 0)
        for p in self.zero_prefixes:
            if p not in self.variant_families:
                raise RegistryDrift("spm_ways_rule zero prefix %r is not a hardware profile mode" % p)
        for fmt in self.pass_rules["value_formats"]:
            if fmt != "rule" and fmt not in _FORMAT_PATTERNS:
                raise RegistryDrift("unknown value format %r in pass_rules.value_formats" % fmt)
        # source_revisions SHAs every PASS must carry (object_keys.source_revisions in git_sha1 format)
        git_paths = set(self.pass_rules["value_formats"]["git_sha1"])
        self.required_git_paths = ["source_revisions." + k for k in rs["object_keys"]["source_revisions"]
                                   if "source_revisions." + k in git_paths]
        self.enum_paths = {k: k for k in ("environment", "runtime_mode", "status", "classification",
                                          "architecture", "backend_id")}
        self.enum_paths.update({"correctness_verdict": "correctness.verdict", "vlen_bits": "vector.VLEN_bits"})
        missing = set(self.enums) - set(self.enum_paths)
        if missing:
            raise RegistryDrift("result_schema.enumerations gained %s; the validator does not know where to "
                                "apply it" % sorted(missing))

    # variant families -------------------------------------------------------------------------
    def is_zero_spm(self, variant: Any) -> bool:
        return isinstance(variant, str) and (variant in self.zero_exact
                                             or any(variant.startswith(p) for p in self.zero_prefixes))

    def is_spm_variant(self, variant: Any) -> bool:
        """A CF-family variant that actually has SPM ways (CF, CF-ON, CF-SPMn; not CF-OFF)."""
        return (isinstance(variant, str) and not self.is_zero_spm(variant)
                and any(variant.startswith(f) for f in self.variant_families))

    def spm_ways_range(self, variant: Any) -> Optional[Tuple[int, int]]:
        if not isinstance(variant, str):
            return None
        exact = self.spm_rule["exact"]
        if variant in exact:
            return int(exact[variant]), int(exact[variant])
        if any(variant.startswith(p) for p in self.zero_prefixes):
            return 0, 0
        if any(variant.startswith(f) for f in self.variant_families):
            lo, hi = self.spm_rule["cf_range"]
            return int(lo), int(hi)
        return None


_TABLE_CACHE = {}  # type: Dict[int, Tuple[Dict[str, Any], _Tables]]


def _tables(reg: Dict[str, Any]) -> _Tables:
    hit = _TABLE_CACHE.get(id(reg))
    if hit is not None and hit[0] is reg:
        return hit[1]
    t = _Tables(reg)
    _TABLE_CACHE[id(reg)] = (reg, t)
    return t


def lock_pins_from_source_lock(lock: Optional[Dict[str, Any]] = None) -> Dict[str, str]:
    """{pinned repo path: 40-hex SHA} from contracts/source_lock.json (``pins: [{path, sha, ...}]``)."""
    lock = source_lock() if lock is None else lock
    return {p["path"]: p["sha"] for p in lock["pins"]}


# --------------------------------------------------------------------------------------------------
# Receipt validation
# --------------------------------------------------------------------------------------------------

def _structure(r: Dict[str, Any], t: _Tables, errors: List[str]) -> None:
    rs = t.rs
    for key in rs["required_top_level"]:
        if key not in r:
            errors.append("missing top-level key %s" % key)
    if "schema_version" in r and r["schema_version"] != t.schema_version:
        errors.append("schema_version %r != result_schema version %r" % (r["schema_version"], t.schema_version))
    for name, path in t.enum_paths.items():
        v = get_path(r, path)
        if v is not _MISSING and not _in_enum(v, t.enums[name]):
            errors.append("%s=%r is not one of %s" % (path, v, t.enums[name]))
    for key in ("run_id", "test_id", "cell_id", "variant"):
        if key in r and not _nonempty_str(r[key]):
            errors.append("%s must be a non-empty string" % key)
    if "timestamp_utc" in r and not is_iso_utc(r["timestamp_utc"]):
        errors.append("timestamp_utc %r is not ISO-8601 UTC (YYYY-MM-DDTHH:MM:SS[.f]Z)" % (r["timestamp_utc"],))
    if "build_profile" in r and not _in_enum(r["build_profile"], t.allowed_profiles):
        errors.append("build_profile %r is neither a registry hardware profile nor one of %s"
                      % (r["build_profile"], rs["build_profile_extra_values"]))
    for obj, keys in rs["object_keys"].items():
        if obj in ("artifact", "blocker") or obj not in r:
            continue
        if not isinstance(r[obj], dict):
            errors.append("%s must be an object" % obj)
            continue
        for k in keys:
            if k not in r[obj]:
                errors.append("missing key %s.%s" % (obj, k))
    if "artifacts" in r:
        arts = r["artifacts"]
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
                if not _nonempty_str(a.get("path")):
                    errors.append("artifacts[%d].path must be a non-empty string" % i)
                if not _matches("sha256", a.get("sha256")):
                    errors.append("artifacts[%d].sha256 must be 64 lowercase hex" % i)
                if not _nonempty_str(a.get("kind")):
                    errors.append("artifacts[%d].kind must be a non-empty string" % i)
                if "description" in a and not isinstance(a["description"], str):
                    errors.append("artifacts[%d].description must be a string" % i)
    if "blockers" in r:
        blks = r["blockers"]
        if not isinstance(blks, list):
            errors.append("blockers must be an array")
        else:
            for i, b in enumerate(blks):
                if not isinstance(b, dict):
                    errors.append("blockers[%d] must be an object" % i)
                    continue
                for k in rs["object_keys"]["blocker"]:
                    if not _nonempty_str(b.get(k)):
                        errors.append("blockers[%d].%s must be a non-empty string" % (i, k))


def _profile_vlen(r: Dict[str, Any], t: _Tables) -> Any:
    prof = t.profiles.get(r.get("build_profile")) if isinstance(r.get("build_profile"), str) else None
    return int(prof["vlen_bits"]) if prof else _MISSING


def _consistency(r: Dict[str, Any], t: _Tables, expected_environment: Optional[str], errors: List[str]) -> None:
    env, mode, cls = r.get("environment"), r.get("runtime_mode"), r.get("classification")
    arm = t.arm
    flags = [r.get(k) == v for k, v in arm.items()]
    if flags[0] and not all(flags):
        errors.append("environment %s requires runtime_mode %s, classification %s, backend_id %s and "
                      "architecture %s" % tuple(arm.values()))
    if not flags[0] and any(flags[1:]):
        errors.append("runtime_mode %s / classification %s / backend_id %s / architecture %s are only allowed "
                      "with environment %s" % (arm["runtime_mode"], arm["classification"], arm["backend_id"],
                                               arm["architecture"], arm["environment"]))
    if env in t.no_runtime_envs and mode != t.mode_none:
        errors.append("environment %s requires runtime_mode %s (got %r)" % (env, t.mode_none, mode))
    if mode == t.mode_linux and env not in t.linux_envs:
        errors.append("runtime_mode %s is only allowed with %s (got %r)" % (t.mode_linux, list(t.linux_envs), env))
    if r.get("architecture") in t.hw_architectures:
        vlen = _profile_vlen(r, t)
        if vlen is _MISSING:
            vlen = get_path(r, "vector.VLEN_bits")
        if _num(vlen) and vlen in t.diag_vlens and cls not in t.diag_classes:
            errors.append("VLEN %s hardware runs must be classified %s (got %r)" % (vlen, list(t.diag_classes), cls))
    if env == "isa_model" and r.get("test_id") in O_RULE_TEST_IDS:
        # VERIFICATION_SPEC section 3 (SPE-157): model/TLM self-qualification of O-01..O-12 uses test_id SIM-006
        # with cell_id "O-xx/..."; O-xx test_ids are reserved for the hardware RTL dual-LSQ.
        errors.append("test_id %s is reserved for the RTL dual-LSQ; isa_model O-rule qualification must use "
                      "test_id SIM-006 with cell_id \"%s/...\"" % (r.get("test_id"), r.get("test_id")))
    if expected_environment is not None and env != expected_environment:
        errors.append("wrong environment: receipt is %r but the gate expects %r" % (env, expected_environment))


def _status(r: Dict[str, Any], t: _Tables, errors: List[str]) -> None:
    status = r.get("status")
    blks = r.get("blockers") if isinstance(r.get("blockers"), list) else []
    if status in t.st_need_blockers and not blks:
        errors.append("%s requires at least one complete blocker {reason, prerequisite, evidence, next_action}"
                      % status)
    if status == t.st_pass and blks:
        errors.append("PASS must carry zero blockers (got %d)" % len(blks))


def reduction_length(r: Dict[str, Any], t: _Tables) -> Tuple[Optional[int], Optional[str]]:
    """SW-009 K of workload.shape per result_schema.pass_rules.numeric.shape_ops, or (None, error)."""
    rule = t.numeric
    shape = get_path(r, rule["shape_path"])
    ops = rule["shape_ops"]
    if not isinstance(shape, dict) or not isinstance(shape.get("op"), str) or shape.get("op") not in ops \
            or not isinstance(shape.get("dims"), dict):
        return None, "%s must be an object {op, dims} with op in %s (got %r)" % (
            rule["shape_path"], sorted(ops), _shown(shape))
    op, dims = ops[shape["op"]], shape["dims"]
    missing = [d for d in op["dims"] if d not in dims]
    bad = sorted(d for d, v in dims.items() if not (_integral(v) and v >= 1))
    if missing or bad:
        return None, "%s.dims of op %s must be positive integers including %s (missing %s, invalid %s)" % (
            rule["shape_path"], shape["op"], op["dims"], missing, bad)
    return max([int(dims[d]) for d in op["reduction_dims"]] or [1]), None


def _numeric(r: Dict[str, Any], t: _Tables, errors: List[str]) -> None:
    """SW-009: the receipt's own numbers satisfy the policy it names, with K from workload.shape."""
    rule = t.numeric
    env = r.get("environment")
    red, shape_err = reduction_length(r, t)
    if shape_err:
        errors.append("%s PASS: %s" % (env, shape_err))
    k = get_path(r, rule["k_path"])
    k_reported = k is not _MISSING and k is not None
    if k_reported and red is not None and not (_num(k) and k == red):
        errors.append("%s PASS: %s must equal the workload reduction length %d (got %r)"
                      % (env, rule["k_path"], red, k))
    name = get_path(r, rule["policy_path"])
    pol = t.policies.get(name) if isinstance(name, str) else None
    if pol is None:
        errors.append("%s PASS: %s must name a numerical_tolerances policy %s (got %r)"
                      % (env, rule["policy_path"], sorted(t.policies), _shown(name)))
        return

    def bounded(path: str, limit: float) -> None:
        v = get_path(r, path)
        if not (_num(v) and 0 <= v <= limit):
            errors.append("%s PASS: need 0 <= %s <= %r under policy %s (got %r)" % (env, path, limit, name, _shown(v)))

    bounded(rule["norm_path"], float(pol["frobenius_rel_max"]))
    bounded(rule["rtol_path"], float(pol["rtol"]))
    if _num(pol["atol"]):
        bounded(rule["atol_path"], float(pol["atol"]))
    else:
        k_ref = pol["atol_k_ref"]
        if red is not None and red <= k_ref:
            errors.append("%s PASS: policy %s applies only to reduction length > %s but workload.shape gives %d "
                          "(use a fixed-atol policy)" % (env, name, k_ref, red))
        if not (_integral(k) and k > k_ref):
            errors.append("%s PASS: policy %s requires integer %s > %s (got %r)"
                          % (env, name, rule["k_path"], k_ref, _shown(k)))
        elif red is not None and k == red:
            bounded(rule["atol_path"], float(pol["atol_coefficient"]) * math.sqrt(k / float(k_ref)))
    for path in rule["zero_count_paths"]:
        v = get_path(r, path)
        if not (_num(v) and v == 0):
            errors.append("%s PASS: %s must be 0 (got %r)" % (env, path, _shown(v)))


def _artifact_files(r: Dict[str, Any], base_dir: str, errors: List[str]) -> None:
    for i, a in enumerate(r.get("artifacts") or []):
        if not isinstance(a, dict) or not _nonempty_str(a.get("path")):
            continue
        full = os.path.join(base_dir, a["path"])
        if not os.path.isfile(full):
            errors.append("artifacts[%d] missing on disk: %s" % (i, a["path"]))
            continue
        try:
            digest = sha256_file(full)
        except OSError as e:
            errors.append("artifacts[%d] unreadable: %s (%s)" % (i, a["path"], e))
            continue
        if digest != a.get("sha256"):
            errors.append("artifacts[%d] SHA-256 mismatch: %s" % (i, a["path"]))


# --------------------------------------------------------------------------------------------------
# Execution timeout (section 6 "timeout after launch = FAIL"; SPE-183 timeout_scope / launches)
# --------------------------------------------------------------------------------------------------

RUN, PER_LAUNCH = TIMEOUT_SCOPES = ("run", "per_launch")
_LAUNCH_SHAPE = "{start_utc, end_utc, timeout_s?, exit_code?}"
_MAX_CHILD_DEPTH = 4


def timeout_scope(exe: Dict[str, Any]) -> Any:
    """Effective scope: execution.timeout_scope when set, "per_launch" when it is omitted and
    execution.launches is present, else "run" (null counts as omitted)."""
    if exe.get("timeout_scope") is not None:
        return exe["timeout_scope"]
    return PER_LAUNCH if exe.get("launches") is not None else RUN


def _budget(v: Any) -> bool:
    """A timeout that bounds an interval: null / absent / 0 declare no budget."""
    return _num(v) and v > 0


def _execution_fields(r: Dict[str, Any], errors: List[str]) -> None:
    """Types of execution.timeout_s / timeout_scope / launches, on every receipt whatever its status."""
    exe = r.get("execution")
    if not isinstance(exe, dict):
        return
    budget = exe.get("timeout_s")
    if budget is not None and not (_num(budget) and budget >= 0):
        errors.append("execution.timeout_s must be a non-negative number of seconds or null (got %r)" % (budget,))
    scope = exe.get("timeout_scope")
    if scope is not None and scope not in TIMEOUT_SCOPES:
        errors.append("execution.timeout_scope must be one of %s or null (got %r)" % (list(TIMEOUT_SCOPES), scope))
    launches = exe.get("launches")
    if launches is None:
        return
    if not isinstance(launches, list):
        errors.append("execution.launches must be an array of %s (got %r)" % (_LAUNCH_SHAPE, launches))
        return
    for i, launch in enumerate(launches):
        where = "execution.launches[%d]" % i
        if not isinstance(launch, dict):
            errors.append("%s must be an object %s" % (where, _LAUNCH_SHAPE))
            continue
        for k in ("start_utc", "end_utc"):
            if k not in launch:
                errors.append("%s missing %s" % (where, k))
            elif launch[k] is not None and not is_iso_utc(launch[k]):
                errors.append("%s.%s %r is not ISO-8601 UTC" % (where, k, launch[k]))
        lt = launch.get("timeout_s")
        if lt is not None and not (_num(lt) and lt >= 0):
            errors.append("%s.timeout_s must be a non-negative number or null (got %r)" % (where, lt))
        code = launch.get("exit_code")
        if code is not None and not (isinstance(code, int) and not isinstance(code, bool)):
            errors.append("%s.exit_code must be an integer or null (got %r)" % (where, code))


def _launch_errors(launches: List[Any], start: Any, end: Any, budget: Any) -> List[str]:
    """Every launch lies within [start_utc, end_utc] and took <= launch.timeout_s ?? execution.timeout_s."""
    errs = []  # type: List[str]
    for i, launch in enumerate(launches):
        if not isinstance(launch, dict):
            continue                                   # reported by _execution_fields
        where = "execution.launches[%d]" % i
        ls, le = utc_instant(launch.get("start_utc")), utc_instant(launch.get("end_utc"))
        if ls is None or le is None:
            errs.append("%s needs start_utc and end_utc as ISO-8601 UTC instants" % where)
            continue
        took = (le - ls).total_seconds()
        if took < 0:
            errs.append("%s.end_utc precedes its start_utc" % where)
            continue
        if start is None or end is None:
            errs.append("%s cannot be placed within execution [start_utc, end_utc]: those are not ISO-8601 UTC "
                        "instants" % where)
        elif ls < start or le > end:
            errs.append("%s [%s, %s] lies outside execution [start_utc, end_utc]"
                        % (where, launch["start_utc"], launch["end_utc"]))
        limit = launch.get("timeout_s")
        limit = budget if limit is None else limit
        if _budget(limit) and took > limit:
            errs.append("PASS after a timeout: %s end_utc - start_utc = %.3f s exceeds timeout_s %r (timeout "
                        "after launch = FAIL)" % (where, took, limit))
    return errs


def _child_receipt_errors(r: Dict[str, Any], base_dir: Optional[str], depth: int) -> List[str]:
    """per_launch without launches: every artifact that is a receipt JSON with the recorded SHA-256 is a child
    receipt and must pass its own timeout check; at least one is required."""
    need = ("timeout scope 'per_launch' requires a non-empty execution.launches or verified child receipt "
            "artifacts (by SHA-256)")
    if base_dir is None:
        return ["%s; child receipts can only be verified with base_dir" % need]
    if depth >= _MAX_CHILD_DEPTH:
        return ["child receipts nested deeper than %d levels" % _MAX_CHILD_DEPTH]
    errs, children = [], 0  # type: List[str], int
    for i, a in enumerate(r.get("artifacts") or []):
        if not isinstance(a, dict) or not _nonempty_str(a.get("path")):
            continue
        full = os.path.join(base_dir, a["path"])
        try:
            if not os.path.isfile(full) or os.path.getsize(full) > _MAX_SCAN_BYTES:
                continue
            with open(full, "rb") as f:
                data = f.read()
        except OSError:
            continue                                   # reported by _artifact_files
        if hashlib.sha256(data).hexdigest() != a.get("sha256"):
            continue                                   # unverified (reported by _artifact_files)
        try:
            child = loads_strict(data)
        except (ValueError, RecursionError):
            continue                                   # a log, not a receipt
        if not is_receipt_json(child) or is_aggregate_json(child):
            continue
        children += 1
        if not isinstance(child.get("execution"), dict):
            errs.append("child receipt artifacts[%d] %s has no execution object" % (i, a["path"]))
            continue
        for e in timeout_errors(child, os.path.dirname(full), depth + 1):
            errs.append("child receipt artifacts[%d] %s: %s" % (i, a["path"], e))
    if children == 0:
        errs.append("%s; found neither" % need)
    return errs


def timeout_errors(r: Dict[str, Any], base_dir: Optional[str] = None, _depth: int = 0) -> List[str]:
    """SPE-183: the interval execution.timeout_s governs (r["execution"] must be an object).

    run: 0 <= end_utc - start_utc <= timeout_s, and any recorded launch lies within [start_utc, end_utc] and
    took <= launch.timeout_s ?? timeout_s.  per_launch: the whole span is never compared with timeout_s;
    either a non-empty launches array obeys the per-launch rule, or (launches omitted) every verified child
    receipt artifact passes this same check.  An empty launches array under per_launch is rejected.  A budget
    of null / 0 bounds nothing.  Applied to PASS receipts, and to their child receipts whatever their status."""
    exe = r["execution"]
    budget, scope, launches = exe.get("timeout_s"), timeout_scope(exe), exe.get("launches")
    start, end = utc_instant(exe.get("start_utc")), utc_instant(exe.get("end_utc"))
    span = (end - start).total_seconds() if start is not None and end is not None else None
    errs = []  # type: List[str]
    if span is not None and span < 0:
        errs.append("execution.end_utc precedes start_utc (need 0 <= end_utc - start_utc)")
    if launches is not None and not isinstance(launches, list):
        return errs                                    # reported by _execution_fields
    if scope == RUN:
        if span is None:
            errs.append("timeout scope 'run' needs execution.start_utc and end_utc as ISO-8601 UTC instants to "
                        "verify 0 <= end_utc - start_utc <= timeout_s")
        elif _budget(budget) and span > budget:
            errs.append("PASS after a timeout: execution end_utc - start_utc = %.3f s exceeds timeout_s %r "
                        "(timeout after launch = FAIL)" % (span, budget))
        errs += _launch_errors(launches or [], start, end, budget)
    elif scope == PER_LAUNCH:
        if launches:
            errs += _launch_errors(launches, start, end, budget)
        elif launches is not None:
            errs.append("timeout scope 'per_launch' with an empty execution.launches records no launch")
        else:
            errs += _child_receipt_errors(r, base_dir, _depth)
    return errs                                        # any other scope value is reported by _execution_fields


def _pass(r: Dict[str, Any], t: _Tables, base_dir: Optional[str], lock_pins: Optional[Dict[str, str]],
          errors: List[str]) -> None:
    rules = t.pass_rules
    env = r.get("environment")
    arts = r.get("artifacts") if isinstance(r.get("artifacts"), list) else []
    kinds = [a.get("kind") for a in arts if isinstance(a, dict)]
    if not arts:
        errors.append("PASS requires at least one artifact")
    if base_dir is not None:
        _artifact_files(r, base_dir, errors)
    for path in t.required_git_paths:
        if not _matches("git_sha1", get_path(r, path)):
            errors.append("PASS requires %s as a 40-hex git SHA (got %r)" % (path, _shown(get_path(r, path))))
    irv = get_path(r, "spec_revisions.interface_registry_version")
    if irv != t.registry_version:
        errors.append("spec_revisions.interface_registry_version %r != registry %r" % (_shown(irv), t.registry_version))
    for path in rules["all_paths"]:
        if not _present(get_path(r, path)):
            errors.append("PASS requires %s" % path)
    for fmt, paths in rules["value_formats"].items():
        if fmt == "rule":
            continue
        for path in paths:
            v = get_path(r, path)
            if v is not _MISSING and v is not None and not _matches(fmt, v):
                errors.append("PASS requires %s to be a well-formed %s (got %r)" % (path, fmt, v))
    vlen, vlenb = get_path(r, "vector.VLEN_bits"), get_path(r, "vector.vlenb")
    if _num(vlen) and vlen > 0 and not (_num(vlenb) and vlenb * 8 == vlen):
        errors.append("vector.vlenb %r != VLEN_bits / 8 (VLEN_bits %r)" % (_shown(vlenb), vlen))
    if env in t.vlen_required_envs and not (_integral(vlen) and vlen > 0):
        errors.append("%s PASS requires vector.VLEN_bits > 0 (got %r)" % (env, _shown(vlen)))
    pvlen = _profile_vlen(r, t)
    if pvlen is not _MISSING and not (_num(vlen) and vlen == pvlen):
        errors.append("build_profile %s is VLEN %d but vector.VLEN_bits is %r" % (r.get("build_profile"), pvlen,
                                                                                 _shown(vlen)))
    is_u50_none = (env == "u50_board" and r.get("runtime_mode") == "none")
    if is_u50_none:
        _check_u50_board_none(r, rules["u50_board_runtime_mode_none"], kinds, base_dir, errors)
    else:
        env_rule = rules["by_environment"].get(env)
        if env_rule is None:
            errors.append("no PASS rule for environment %r" % (env,))
            return
        verdict = get_path(r, "correctness.verdict")
        allowed = [t.verdict_pass] if env_rule["verdict"] == t.verdict_pass else [t.verdict_pass, env_rule["verdict"]]
        if verdict not in allowed:
            errors.append("%s PASS requires correctness.verdict in %s (got %r)" % (env, allowed, _shown(verdict)))
        for path in env_rule.get("paths", []):
            if not _present(get_path(r, path)):
                errors.append("%s PASS requires %s" % (env, path))
        for kind in env_rule.get("artifact_kinds", []):
            if kind not in kinds:
                errors.append("%s PASS requires an artifact of kind %s" % (env, kind))
        for path, minimum in env_rule.get("numeric_min", {}).items():
            v = get_path(r, path)
            if not (_num(v) and v >= minimum):
                errors.append("%s PASS requires %s >= %r (got %r)" % (env, path, minimum, _shown(v)))
        for path in env_rule.get("true_flags", []):
            if get_path(r, path) is not True:
                errors.append("%s PASS requires %s == true" % (env, path))
        for path, values in env_rule.get("allowed_values", {}).items():
            v = get_path(r, path)
            if not _in_enum(v, values):
                errors.append("%s PASS requires %s in %s (got %r)" % (env, path, values, _shown(v)))
        slr_rule = env_rule.get("per_slr")
        if slr_rule:
            per = get_path(r, slr_rule["path"])
            if not isinstance(per, dict):
                errors.append("%s PASS requires %s as an object keyed by SLR" % (env, slr_rule["path"]))
            else:
                for slr in slr_rule["slrs"]:
                    counts = per.get(slr)
                    if not isinstance(counts, dict):
                        errors.append("%s PASS requires %s.%s" % (env, slr_rule["path"], slr))
                        continue
                    for res in slr_rule["resources"]:
                        if not (_num(counts.get(res)) and counts[res] >= 0):
                            errors.append("%s PASS requires %s.%s.%s as a number >= 0 (got %r)"
                                          % (env, slr_rule["path"], slr, res, counts.get(res)))
        pinned = env_rule.get("pinned_revisions") or {}
        if pinned:
            pins = lock_pins_from_source_lock() if lock_pins is None else lock_pins
            for path, pin in pinned.items():
                want = pins.get(pin)
                got = get_path(r, path)
                if want is None:
                    errors.append("%s PASS: pin %s is not in contracts/source_lock.json" % (env, pin))
                elif got != want:
                    errors.append("%s PASS requires %s == pinned %s %s (got %r)" % (env, path, pin, want, _shown(got)))
        if env in t.numeric["environments"]:
            _numeric(r, t, errors)
    if isinstance(r.get("execution"), dict):
        errors.extend(timeout_errors(r, base_dir))
    mode_rule = rules["by_runtime_mode"].get(r.get("runtime_mode"))
    if mode_rule:
        mode = r.get("runtime_mode")
        for path in mode_rule.get("paths", []):
            if not _present(get_path(r, path)):
                errors.append("%s PASS requires %s" % (mode, path))
        need = list(mode_rule.get("artifact_kinds", []))
        if t.is_spm_variant(r.get("variant")):
            need += list(mode_rule.get("cf_artifact_kinds", []))
        for kind in need:
            if kind not in kinds:
                errors.append("%s PASS (variant %r) requires an artifact of kind %s" % (mode, r.get("variant"), kind))
    want = t.spm_ways_range(r.get("variant"))
    if want is not None:
        v = get_path(r, t.spm_rule["path"])
        if not (_integral(v) and want[0] <= v <= want[1]):
            errors.append("variant %r PASS requires integer %s in [%d, %d] (got %r)"
                          % (r.get("variant"), t.spm_rule["path"], want[0], want[1], _shown(v)))
    variant = r.get("variant")
    if not is_u50_none and env in t.counter_envs and (t.is_spm_variant(variant) or t.is_zero_spm(variant)):
        vals = [get_path(r, t.counter_prefix + c) for c in t.counter_names]
        if not all(isinstance(v, int) and not isinstance(v, bool) and v >= 0 for v in vals):
            errors.append("PASS requires non-negative integer counters %s (got %r)"
                          % (", ".join(t.counter_names), [_shown(v) for v in vals]))
        elif t.is_spm_variant(variant) and sum(vals) == 0:
            errors.append("variant %s PASS requires SPM activity (%s sum > 0)" % (variant, "+".join(t.counter_names)))
        elif t.is_zero_spm(variant) and sum(vals) != 0:
            errors.append("zero-SPM variant %s PASS requires %s all 0 (got %r)" % (variant, t.counter_names, vals))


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
                      % (none_rule["verdict"], _shown(verdict)))
    for path in none_rule.get("common_paths", []):
        if not _present(get_path(r, path)):
            errors.append("u50_board none PASS requires %s" % path)
    for path, values in none_rule.get("allowed_values", {}).items():
        v = get_path(r, path)
        if not _in_enum(v, values):
            errors.append("u50_board none PASS requires %s in %s (got %r)" % (path, values, _shown(v)))
    for kind in none_rule.get("common_artifact_kinds", []):
        if kind not in kinds:
            errors.append("u50_board none PASS requires an artifact of kind %s" % kind)
    tid_rule = none_rule["by_test_id"][tid]
    for path in tid_rule.get("paths", []):
        if not _present(get_path(r, path)):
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


def _domain_rules(r: Dict[str, Any], reg: Dict[str, Any], errors: List[str]) -> None:
    """Section 3 evidence contract and CD-012.  O-09 / O-10 / ISA-10 evidence is judged on (a) PASS receipts of these
    test_ids and (b) composite receipts of any status that credit one of them as PASS.  Model receipts are SIM-006
    self-qualification: an isa_model O-xx receipt was already rejected by _consistency."""
    if r.get("environment") != "isa_model":
        own = []  # type: List[str]
        rule = ordering.EVIDENCE_TEST_IDS.get(r["test_id"]) if isinstance(r.get("test_id"), str) else None
        if rule is not None and r.get("status") == "PASS":
            orderings = get_path(r, "correctness.orderings")
            own = ordering.evidence_errors(rule, None if orderings is _MISSING else orderings)
        errors += ["%s PASS: %s" % (r["test_id"], e) for e in own]
        errors += ["credited subgate: %s" % e for e in ordering.composite_claim_errors(r) if e not in own]
    errors += cd012.receipt_errors(r, reg)


def validate_receipt(receipt: Any, reg: Optional[Dict[str, Any]] = None, base_dir: Optional[str] = None,
                     expected_environment: Optional[str] = None,
                     lock_pins: Optional[Dict[str, str]] = None) -> List[str]:
    """Violations of VERIFICATION_SPEC section 6 / registry result_schema (empty list = accepted).

    base_dir: when given, every artifact path is resolved against it and must exist with the recorded
    SHA-256 (PASS receipts).  expected_environment: the gate's environment; a mismatch is rejected.
    lock_pins: {pin path: sha}, defaults to contracts/source_lock.json."""
    reg = load_registry() if reg is None else reg
    if not isinstance(receipt, dict):
        return ["receipt must be a JSON object (got %s)" % type(receipt).__name__]
    try:
        t = _tables(reg)
    except (RegistryDrift, KeyError, TypeError, ValueError) as e:
        return ["registry drift: cannot judge receipts (%s)" % e]
    errors = []  # type: List[str]
    _json_tree_errors(receipt, "", errors)
    _structure(receipt, t, errors)
    _execution_fields(receipt, errors)
    _consistency(receipt, t, expected_environment, errors)
    _status(receipt, t, errors)
    if receipt.get("status") == t.st_pass:
        _pass(receipt, t, base_dir, lock_pins, errors)
    _domain_rules(receipt, reg, errors)
    return errors


def validate_receipt_file(path: str, base_dir: Optional[str] = None, expected_environment: Optional[str] = None,
                          reg: Optional[Dict[str, Any]] = None,
                          lock_pins: Optional[Dict[str, str]] = None) -> List[str]:
    """Strict-JSON load (NaN/Infinity and duplicate keys rejected) + validate_receipt; base_dir defaults to
    the receipt's directory."""
    try:
        receipt = load_json_strict(path)
    except (OSError, ValueError) as e:
        return ["%s: not a readable strict JSON receipt (%s)" % (path, e)]
    if base_dir is None:
        base_dir = os.path.dirname(os.path.abspath(path))
    return validate_receipt(receipt, reg=reg, base_dir=base_dir, expected_environment=expected_environment,
                            lock_pins=lock_pins)


# --------------------------------------------------------------------------------------------------
# Aggregates
# --------------------------------------------------------------------------------------------------

def scope_key(item: Dict[str, Any]) -> Tuple[Any, ...]:
    """Identity of a scope item / entry: its SCOPE_ID_KEYS + SCOPE_OPTIONAL_KEYS values, None = any."""
    return tuple(item.get(k) for k in SCOPE_ID_KEYS + SCOPE_OPTIONAL_KEYS)


def _scope_item_errors(item: Any, where: str, t: _Tables, extra_keys: Sequence[str] = ()) -> List[str]:
    if not isinstance(item, dict):
        return ["%s must be an object" % where]
    errs = []
    for k in SCOPE_ID_KEYS:
        if not _nonempty_str(item.get(k)):
            errs.append("%s.%s must be a non-empty string" % (where, k))
    if "environment" in item and not _in_enum(item["environment"], t.enums["environment"]):
        errs.append("%s.environment %r is not an environment" % (where, item["environment"]))
    if "runtime_mode" in item and not _in_enum(item["runtime_mode"], t.enums["runtime_mode"]):
        errs.append("%s.runtime_mode %r is not a runtime mode" % (where, item["runtime_mode"]))
    if "vlen_bits" in item and not _in_enum(item["vlen_bits"], t.enums["vlen_bits"]):
        errs.append("%s.vlen_bits %r is not a VLEN" % (where, item["vlen_bits"]))
    if "variant" in item and not _nonempty_str(item["variant"]):
        errs.append("%s.variant must be a non-empty string" % where)
    unknown = sorted(set(item) - set(SCOPE_ID_KEYS + SCOPE_OPTIONAL_KEYS) - set(extra_keys))
    if unknown:
        errs.append("%s has unknown keys %s" % (where, unknown))
    return errs


def _receipt_matches(receipt: Dict[str, Any], item: Dict[str, Any]) -> bool:
    actual = {"test_id": receipt.get("test_id"), "cell_id": receipt.get("cell_id"),
              "environment": receipt.get("environment"), "runtime_mode": receipt.get("runtime_mode"),
              "vlen_bits": get_path(receipt, "vector.VLEN_bits"), "variant": receipt.get("variant")}
    return all(item[k] == actual[k] for k in SCOPE_ID_KEYS + SCOPE_OPTIONAL_KEYS if k in item)


def _identity(item: Dict[str, Any]) -> Dict[str, Any]:
    return {k: item[k] for k in SCOPE_ID_KEYS + SCOPE_OPTIONAL_KEYS if k in item}


def _rel(path: str, base_dir: str) -> str:
    return os.path.relpath(os.path.abspath(path), os.path.abspath(base_dir)).replace(os.sep, "/")


def _resolve(ref_path: str, base_dir: str) -> str:
    return os.path.normpath(ref_path if os.path.isabs(ref_path) else os.path.join(base_dir, ref_path))


def _utc_now() -> str:
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def build_aggregate(receipt_paths: Sequence[str], required_scope: Sequence[Dict[str, Any]], base_dir: str,
                    kind: str = "qualification_summary", description: str = "",
                    reg: Optional[Dict[str, Any]] = None, validate_receipts: bool = True,
                    generated_utc: Optional[str] = None) -> Dict[str, Any]:
    """Build a ``cforacle-aggregate/1`` document over ``required_scope``.

    receipt_paths are absolute or relative to base_dir (the directory the aggregate will be published in).
    Each scope item takes the status of the one receipt matching its identity; an item without a receipt is
    recorded explicitly as NOT_RUN with ``receipt: null``.  Fails closed (ValueError) on unreadable or
    non-strict JSON, a receipt matching no scope item or several receipts matching one item, and - when
    validate_receipts - on any receipt that validate_receipt rejects (artifacts checked relative to the
    receipt's directory)."""
    reg = load_registry() if reg is None else reg
    t = _tables(reg)
    if kind not in AGGREGATE_KINDS:
        raise ValueError("kind must be one of %s" % (AGGREGATE_KINDS,))
    scope = list(required_scope)
    errs = []
    for i, item in enumerate(scope):
        errs += _scope_item_errors(item, "required_scope[%d]" % i, t)
    keys = [scope_key(item) for item in scope if isinstance(item, dict)]
    if len(set(keys)) != len(keys):
        errs.append("required_scope has duplicate items")
    if errs:
        raise ValueError("; ".join(errs))
    matched = {}  # type: Dict[int, Tuple[str, Dict[str, Any], str]]
    for p in receipt_paths:
        full = _resolve(p, base_dir)
        with open(full, "rb") as f:
            data = f.read()
        receipt = loads_strict(data)
        if not isinstance(receipt, dict):
            raise ValueError("%s is not a JSON object receipt" % full)
        hits = [i for i, item in enumerate(scope) if _receipt_matches(receipt, item)]
        if not hits:
            raise ValueError("%s (test %r cell %r) matches no item of the claimed scope; widen the scope"
                             % (full, receipt.get("test_id"), receipt.get("cell_id")))
        if len(hits) > 1:
            raise ValueError("%s matches several scope items %s" % (full, hits))
        if hits[0] in matched:
            raise ValueError("several receipts for scope item %r: %s and %s"
                             % (_identity(scope[hits[0]]), matched[hits[0]][0], full))
        if validate_receipts:
            v = validate_receipt(receipt, reg, base_dir=os.path.dirname(full),
                                 expected_environment=scope[hits[0]].get("environment"))
            if v:
                raise ValueError("%s is not a valid receipt: %s" % (full, "; ".join(v)))
        matched[hits[0]] = (full, receipt, hashlib.sha256(data).hexdigest())
    entries, sources = [], []
    totals = {s: 0 for s in t.enums["status"]}
    for i, item in enumerate(scope):
        entry = _identity(item)
        if i in matched:
            full, receipt, digest = matched[i]
            ref = {"path": _rel(full, base_dir), "sha256": digest}
            entry.update(status=receipt.get("status"), receipt=ref)
            sources.append(dict(ref))
        else:
            entry.update(status=t.st_not_run, receipt=None)
        if entry["status"] in totals:
            totals[entry["status"]] += 1
        entries.append(entry)
    return {
        "aggregate_schema": AGGREGATE_SCHEMA,
        "kind": kind,
        "scope": {"description": description, "required": [_identity(item) for item in scope]},
        "entries": entries,
        "source_receipts": sorted(sources, key=lambda s: s["path"]),
        "totals": totals,
        "generated_utc": generated_utc or _utc_now(),
    }


def _ref_errors(ref: Any, where: str) -> List[str]:
    if not isinstance(ref, dict):
        return ["%s must be an object {path, sha256}" % where]
    errs = []
    if not _nonempty_str(ref.get("path")):
        errs.append("%s.path must be a non-empty string" % where)
    if not _matches("sha256", ref.get("sha256")):
        errs.append("%s.sha256 must be 64 lowercase hex" % where)
    unknown = sorted(set(ref) - {"path", "sha256"})
    if unknown:
        errs.append("%s has unknown keys %s" % (where, unknown))
    return errs


def validate_aggregate(aggregate: Any, base_dir: str, required_scope: Optional[Sequence[Dict[str, Any]]] = None,
                       reg: Optional[Dict[str, Any]] = None,
                       lock_pins: Optional[Dict[str, str]] = None) -> List[str]:
    """Violations of the aggregate completeness / provenance rules (empty list = accepted).

    base_dir: directory receipt paths are relative to (the aggregate's own directory).  required_scope:
    the caller's required cells; each must be accounted for by the aggregate's recorded scope."""
    reg = load_registry() if reg is None else reg
    try:
        t = _tables(reg)
    except (RegistryDrift, KeyError, TypeError, ValueError) as e:
        return ["registry drift: cannot judge aggregates (%s)" % e]
    if not isinstance(aggregate, dict):
        return ["aggregate must be a JSON object"]
    errors = []  # type: List[str]
    _json_tree_errors(aggregate, "", errors)
    if aggregate.get("aggregate_schema") != AGGREGATE_SCHEMA:
        errors.append("aggregate_schema must be %r (got %r)" % (AGGREGATE_SCHEMA, aggregate.get("aggregate_schema")))
    if aggregate.get("kind") not in AGGREGATE_KINDS:
        errors.append("kind must be one of %s (got %r)" % (AGGREGATE_KINDS, aggregate.get("kind")))
    unknown = sorted(set(aggregate) - set(_AGG_TOP_KEYS))
    if unknown:
        errors.append("unknown aggregate keys %s" % unknown)
    if not is_iso_utc(aggregate.get("generated_utc")):
        errors.append("generated_utc must be ISO-8601 UTC")
    scope = aggregate.get("scope")
    required = scope.get("required") if isinstance(scope, dict) else None
    if not isinstance(scope, dict) or not isinstance(scope.get("description"), str) or not isinstance(required, list):
        errors.append("scope must be an object {description: str, required: [...]}")
        required = []
    scope_keys = {}  # type: Dict[Tuple[Any, ...], int]
    for i, item in enumerate(required):
        e = _scope_item_errors(item, "scope.required[%d]" % i, t)
        errors += e
        if not e:
            key = scope_key(item)
            if key in scope_keys:
                errors.append("scope.required[%d] duplicates scope.required[%d]" % (i, scope_keys[key]))
            scope_keys.setdefault(key, i)
    if not required:
        errors.append("scope.required must list at least one required test/cell")
    if required_scope is not None:
        for i, item in enumerate(required_scope):
            e = _scope_item_errors(item, "required_scope[%d]" % i, t)
            errors += e
            if not e and scope_key(item) not in scope_keys:
                errors.append("required %r is not accounted for by the aggregate scope" % (_identity(item),))
    entries = aggregate.get("entries")
    if not isinstance(entries, list):
        errors.append("entries must be an array")
        entries = []
    sources = aggregate.get("source_receipts")
    if not isinstance(sources, list):
        errors.append("source_receipts must be an array")
        sources = []

    digests = {}  # type: Dict[str, Optional[str]]

    def read(full: str) -> Tuple[Optional[str], Optional[bytes]]:
        if not os.path.isfile(full):
            return None, None
        with open(full, "rb") as f:
            data = f.read()
        digests[full] = hashlib.sha256(data).hexdigest()
        return digests[full], data

    seen_entries = {}  # type: Dict[Tuple[Any, ...], int]
    entry_refs = {}  # type: Dict[str, str]
    counts = {s: 0 for s in t.enums["status"]}
    for i, entry in enumerate(entries):
        where = "entries[%d]" % i
        e = _scope_item_errors(entry, where, t, extra_keys=("status", "receipt", "note"))
        if isinstance(entry, dict):
            if "note" in entry and not isinstance(entry["note"], str):
                e.append("%s.note must be a string" % where)
            if "status" not in entry or "receipt" not in entry:
                e.append("%s must carry status and receipt (null only for NOT_RUN)" % where)
        errors += e
        if e:
            continue
        status = entry["status"]
        if not _in_enum(status, t.enums["status"]):
            errors.append("%s.status %r is not one of %s" % (where, status, t.enums["status"]))
            continue
        counts[status] += 1
        key = scope_key(entry)
        if key in seen_entries:
            errors.append("%s duplicates entries[%d] %r" % (where, seen_entries[key], _identity(entry)))
            continue
        seen_entries[key] = i
        if key not in scope_keys:
            errors.append("%s %r is outside the claimed scope" % (where, _identity(entry)))
        ref = entry["receipt"]
        if ref is None:
            if status != t.st_not_run:
                errors.append("%s claims %s without a source receipt" % (where, status))
            continue
        re_ = _ref_errors(ref, where + ".receipt")
        errors += re_
        if re_:
            continue
        full = _resolve(ref["path"], base_dir)
        if full in entry_refs:
            errors.append("%s reuses the receipt of %s" % (where, entry_refs[full]))
            continue
        entry_refs[full] = where
        digest, data = read(full)
        if digest is None:
            errors.append("%s source receipt missing: %s" % (where, ref["path"]))
            continue
        if digest != ref["sha256"]:
            errors.append("%s source receipt SHA-256 differs (edited after aggregation?): %s" % (where, ref["path"]))
            continue
        try:
            receipt = loads_strict(data)
        except ValueError as ex:
            errors.append("%s source receipt is not strict JSON: %s (%s)" % (where, ref["path"], ex))
            continue
        if not isinstance(receipt, dict) or not _receipt_matches(receipt, entry):
            errors.append("%s receipt %s does not carry the entry identity %r"
                          % (where, ref["path"], _identity(entry)))
            continue
        if receipt.get("status") != status:
            errors.append("%s status %s disagrees with receipt status %r (%s)"
                          % (where, status, receipt.get("status"), ref["path"]))
        v = validate_receipt(receipt, reg, base_dir=os.path.dirname(full),
                             expected_environment=entry.get("environment"), lock_pins=lock_pins)
        if v:
            errors.append("%s receipt %s (status %r) fails validation: %s"
                          % (where, ref["path"], receipt.get("status"), "; ".join(v)))
    for key, i in scope_keys.items():
        if key not in seen_entries:
            errors.append("scope.required[%d] %r has no entry (silently omitted)" % (i, _identity(required[i])))
    source_paths = {}  # type: Dict[str, int]
    for i, src in enumerate(sources):
        where = "source_receipts[%d]" % i
        e = _ref_errors(src, where)
        errors += e
        if e:
            continue
        full = _resolve(src["path"], base_dir)
        if full in source_paths:
            errors.append("%s duplicates source_receipts[%d]" % (where, source_paths[full]))
            continue
        source_paths[full] = i
        digest = digests[full] if full in digests else read(full)[0]
        if digest is None:
            errors.append("%s missing: %s" % (where, src["path"]))
        elif digest != src["sha256"]:
            errors.append("%s SHA-256 differs: %s" % (where, src["path"]))
        if full not in entry_refs:
            errors.append("%s %s is not referenced by any entry (dropped entry?)" % (where, src["path"]))
    for full, where in sorted(entry_refs.items()):
        if full not in source_paths:
            errors.append("%s receipt %s is not recorded in source_receipts" % (where, full))
    if "totals" in aggregate and aggregate["totals"] != counts:
        errors.append("totals %r disagree with the entries %r" % (aggregate["totals"], counts))
    return errors


def validate_aggregate_file(path: str, required_scope: Optional[Sequence[Dict[str, Any]]] = None,
                            reg: Optional[Dict[str, Any]] = None) -> List[str]:
    try:
        aggregate = load_json_strict(path)
    except (OSError, ValueError) as e:
        return ["%s: not a readable strict JSON aggregate (%s)" % (path, e)]
    return validate_aggregate(aggregate, os.path.dirname(os.path.abspath(path)), required_scope, reg)


# --------------------------------------------------------------------------------------------------
# Rerun invalidation
# --------------------------------------------------------------------------------------------------

def is_receipt_json(obj: Any) -> bool:
    return isinstance(obj, dict) and all(k in obj for k in _RECEIPT_MARKER_KEYS)


def is_aggregate_json(obj: Any) -> bool:
    return isinstance(obj, dict) and any(k in obj for k in _AGGREGATE_MARKER_KEYS)


def _inside(path: str, directory: str) -> bool:
    return path == directory or path.startswith(directory.rstrip(os.sep) + os.sep)


def _classify(path: str) -> Tuple[Optional[str], Any]:
    try:
        if os.path.getsize(path) > _MAX_SCAN_BYTES:
            return None, None
        obj = load_json_strict(path)
    except (OSError, ValueError):
        return None, None
    if is_aggregate_json(obj):
        return "aggregate", obj
    if is_receipt_json(obj):
        return "receipt", obj
    return None, None


def _references(path: str, kind: str, obj: Dict[str, Any]) -> List[str]:
    """Real paths a published document depends on: an aggregate's source/entry receipts, a receipt's
    artifacts (resolved against the document's directory)."""
    base = os.path.dirname(path)
    raw = []  # type: List[Any]
    if kind == "aggregate":
        for src in obj.get("source_receipts") or []:
            if isinstance(src, dict):
                raw.append(src.get("path"))
        for entry in obj.get("entries") or []:
            if isinstance(entry, dict) and isinstance(entry.get("receipt"), dict):
                raw.append(entry["receipt"].get("path"))
    else:
        for art in obj.get("artifacts") or []:
            if isinstance(art, dict):
                raw.append(art.get("path"))
    return [os.path.realpath(_resolve(p, base)) for p in raw if _nonempty_str(p)]


def invalidate_for_rerun(publication_root: str, rerun_dir: str,
                         archive_dirnames: Sequence[str] = ("out",)) -> List[str]:
    """Remove stale mutable receipts and aggregates before an in-place rerun of ``rerun_dir``.

    Removed (and returned, sorted, as real absolute paths):
      * every receipt JSON and aggregate JSON inside rerun_dir (any depth);
      * every aggregate JSON directly in each ancestor directory of rerun_dir up to and including
        publication_root (parent summaries such as results/phase1/summary.json);
      * transitively, every other receipt or aggregate under publication_root that references a path inside
        rerun_dir or a removed document (sibling aggregates, aggregates of aggregates, receipts whose
        artifacts live in rerun_dir).
    Never touched: anything below a directory whose name is in archive_dirnames (immutable out/<date>/<run_id>/
    archives), symlinks (neither followed nor removed), non-JSON files and JSON that is neither a receipt nor an
    aggregate.  Raises ValueError when rerun_dir (after resolving symlinks) is not inside publication_root or
    lies inside an archive directory."""
    root = os.path.realpath(publication_root)
    if not os.path.isdir(root):
        raise ValueError("publication_root %r is not a directory" % publication_root)
    rd = os.path.realpath(rerun_dir)
    if not _inside(rd, root):
        raise ValueError("rerun_dir %r is not inside publication_root %r" % (rerun_dir, publication_root))
    rel_parts = [] if rd == root else os.path.relpath(rd, root).split(os.sep)
    if any(part in archive_dirnames for part in rel_parts):
        raise ValueError("rerun_dir %r lies inside an immutable archive (%s)" % (rerun_dir, list(archive_dirnames)))
    docs = {}  # type: Dict[str, Tuple[str, Any]]
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        dirnames[:] = sorted(d for d in dirnames
                             if d not in archive_dirnames and not os.path.islink(os.path.join(dirpath, d)))
        for fn in filenames:
            full = os.path.join(dirpath, fn)
            if not fn.endswith(".json") or os.path.islink(full) or not os.path.isfile(full):
                continue
            kind, obj = _classify(full)
            if kind is not None:
                docs[full] = (kind, obj)
    ancestors = set()  # type: Set[str]
    d = rd
    while True:
        ancestors.add(d)
        if d == root:
            break
        d = os.path.dirname(d)
    remove = set()  # type: Set[str]
    for full, (kind, _obj) in docs.items():
        if _inside(full, rd):
            remove.add(full)
        elif kind == "aggregate" and os.path.dirname(full) in ancestors:
            remove.add(full)
    refs = {full: _references(full, kind, obj) for full, (kind, obj) in docs.items()}
    changed = True
    while changed:
        changed = False
        for full in docs:
            if full in remove:
                continue
            if any(_inside(ref, rd) or ref in remove for ref in refs[full]):
                remove.add(full)
                changed = True
    for full in sorted(remove):
        os.unlink(full)
    return sorted(remove)
