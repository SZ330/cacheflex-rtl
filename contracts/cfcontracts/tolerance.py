"""SW-009 numerical tolerance policy evaluator (registry-driven)."""

import math
from typing import Any, Dict, Iterable, Optional


def policy(reg: Dict[str, Any], name: str) -> Dict[str, Any]:
    for p in reg["numerical_tolerances"]["policies"]:
        if p["name"] == name:
            return p
    raise KeyError(name)


def select_policy(reg: Dict[str, Any], k: int, fp32_widening: bool) -> str:
    """Pick the frozen policy for a reduction of length k."""
    if fp32_widening or k <= 64:
        return "fp32_widening_or_small_k"
    return "fp16_accum_large_k"


def thresholds(reg: Dict[str, Any], name: str, k: Optional[int] = None):
    p = policy(reg, name)
    if isinstance(p["atol"], (int, float)):
        return float(p["atol"]), float(p["rtol"])
    if k is None:
        raise ValueError("policy %s needs K" % name)
    atol = float(p["atol_coefficient"]) * math.sqrt(k / float(p["atol_k_ref"]))
    return atol, float(p["rtol"])


def evaluate(reg: Dict[str, Any], out: Iterable[float], ref: Iterable[float], name: str,
             k: Optional[int] = None) -> Dict[str, Any]:
    """Return metrics and verdict under the combined-allclose element rule."""
    guard = float(reg["numerical_tolerances"]["metrics"]["rel_guard"])
    atol, rtol = thresholds(reg, name, k)
    out = list(out)
    ref = list(ref)
    if len(out) != len(ref):
        raise ValueError("shape mismatch")
    abs_err = rel_err = 0.0
    diff_sq = ref_sq = 0.0
    nan_inf = 0
    failures = 0
    for o, r in zip(out, ref):
        if math.isnan(o) or math.isinf(o):
            nan_inf += 1
            failures += 1
            continue
        d = abs(o - r)
        denom = max(abs(r), guard)
        abs_err = max(abs_err, d)
        rel_err = max(rel_err, d / denom)
        diff_sq += d * d
        ref_sq += r * r
        if d > atol + rtol * denom:
            failures += 1
    fro = math.sqrt(diff_sq) / max(math.sqrt(ref_sq), guard)
    return {
        "policy": name, "atol": atol, "rtol": rtol, "abs_err": abs_err, "rel_err": rel_err,
        "frobenius_rel_err": fro, "nan_inf_count": nan_inf, "failing_elements": failures,
        "frobenius_rel_max": float(policy(reg, name)["frobenius_rel_max"]),
        "verdict": "PASS" if failures == 0 and nan_inf == 0 and fro <= float(policy(reg, name)["frobenius_rel_max"]) else "FAIL",
    }
