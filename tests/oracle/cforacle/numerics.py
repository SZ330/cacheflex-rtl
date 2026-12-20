"""Independent numerical oracle for FP16 GEMM / attention (VERIFICATION_SPEC.md section 1 item 2; SW-009).

The reference is computed in FP64 from the exact FP16 input values:

* GEMM: every product of two FP16 values is exact in FP64 (11 + 11 significand bits, exponent range
  2^-48 .. 2^32), so ``math.fsum`` of the exact products is the correctly rounded exact dot product.
* Attention: per head, ``softmax(Q K^T * scale) V`` with exact (fsum) dot products and a max-shifted,
  numerically stable FP64 softmax.

Tolerance policies, the relative-error guard, the deterministic input ranges and the workload shape
operators all come from contracts/interface_registry.json (``numerical_tolerances`` and
``result_schema.pass_rules.numeric``) through cforacle.registry; nothing here duplicates a threshold.
The comparison implements the ratified SW-009 rule (COMPILER_SW_SPEC.md):

    element i passes  iff |out_i - ref_i| <= atol + rtol * max(|ref_i|, rel_guard)
    run passes        iff every element passes, frobenius_rel_err <= frobenius_rel_max, nan_inf_count == 0
    frobenius_rel_err  =  ||out - ref||_F / max(||ref||_F, rel_guard)

Two simulated accumulators (:func:`gemm_ref_fp32`, :func:`gemm_ref_fp16_accum`) model FP32-widening and pure
FP16 (``vfmacc.vv`` SEW=16) accumulation with a single rounding per fused multiply-add; they exist only to
demonstrate which policy each accumulation style passes and are never used as the reference.

This module is stdlib-only and never imports contracts/cfcontracts (oracle independence).
"""

import hashlib
import math
import operator
import struct
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

from .registry import load_registry

MASK64 = (1 << 64) - 1
# SplitMix64 constants (Steele, Lea & Flood, "Fast splittable pseudorandom number generators", 2014).
_SM64_GAMMA = 0x9E3779B97F4A7C15
_SM64_MUL1 = 0xBF58476D1CE4E5B9
_SM64_MUL2 = 0x94D049BB133111EB
_TWO_POW_M53 = 2.0 ** -53

# IEEE 754 binary16 canonical quiet NaN (format constant, not a project tolerance).
_FP16_QNAN = 0x7E00
_FP16_SIGN = 0x8000
_FP16_INF = 0x7C00

ORACLE_NAME = "cforacle.numerics FP64"


# --------------------------------------------------------------------------------------------------
# Registry access
# --------------------------------------------------------------------------------------------------

def _tolerances(reg: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    return (load_registry() if reg is None else reg)["numerical_tolerances"]


def _numeric_rule(reg: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    return (load_registry() if reg is None else reg)["result_schema"]["pass_rules"]["numeric"]


def rel_guard(reg: Optional[Dict[str, Any]] = None) -> float:
    """metrics.rel_guard: denominator floor of the guarded relative error and of the Frobenius metric."""
    return float(_tolerances(reg)["metrics"]["rel_guard"])


def input_range(op: str, reg: Optional[Dict[str, Any]] = None) -> Tuple[float, float]:
    """Pinned deterministic input range of an operator (numerical_tolerances.input_ranges)."""
    lo, hi = _tolerances(reg)["input_ranges"][op]
    return float(lo), float(hi)


def policy_names(reg: Optional[Dict[str, Any]] = None) -> List[str]:
    return [p["name"] for p in _tolerances(reg)["policies"]]


def policy(name: str, reg: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    for p in _tolerances(reg)["policies"]:
        if p["name"] == name:
            return p
    raise KeyError("unknown numerical_tolerances policy %r (known: %s)" % (name, policy_names(reg)))


def _is_number(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def is_k_scaled(name: str, reg: Optional[Dict[str, Any]] = None) -> bool:
    """True for a policy whose atol is a function of K (it carries atol_coefficient / atol_k_ref)."""
    return not _is_number(policy(name, reg)["atol"])


def policy_roles(reg: Optional[Dict[str, Any]] = None) -> Dict[str, str]:
    """Identify the three SW-009 policies structurally from the registry data.

    ``exact``: fixed policy with all-zero thresholds; ``fixed``: the fixed-atol policy with non-zero
    thresholds (FP32 widening or K <= atol_k_ref); ``k_scaled``: the policy whose atol scales with K."""
    exact, fixed, scaled = [], [], []
    for p in _tolerances(reg)["policies"]:
        if not _is_number(p["atol"]):
            scaled.append(p["name"])
        elif float(p["atol"]) == 0.0 and float(p["rtol"]) == 0.0 and float(p["frobenius_rel_max"]) == 0.0:
            exact.append(p["name"])
        else:
            fixed.append(p["name"])
    if len(exact) != 1 or len(fixed) != 1 or len(scaled) != 1:
        raise RuntimeError("registry numerical_tolerances.policies no longer has exactly one exact, one fixed "
                           "and one K-scaled policy: %r / %r / %r" % (exact, fixed, scaled))
    return {"exact": exact[0], "fixed": fixed[0], "k_scaled": scaled[0]}


def atol_k_ref(reg: Optional[Dict[str, Any]] = None) -> int:
    return int(policy(policy_roles(reg)["k_scaled"], reg)["atol_k_ref"])


def _check_positive_int(name: str, v: Any) -> int:
    if isinstance(v, bool) or not isinstance(v, int) or v < 1:
        raise ValueError("%s must be a positive integer (got %r)" % (name, v))
    return v


def select_policy(k: int, fp32_widening: bool, reg: Optional[Dict[str, Any]] = None) -> str:
    """SW-009 policy for a reduction of length k.

    FP32-widening accumulation (any K) or K <= atol_k_ref -> the fixed-atol policy
    (fp32_widening_or_small_k); pure FP16 accumulation with K > atol_k_ref -> the K-scaled policy
    (fp16_accum_large_k).  Integer/copy checks use :func:`exact_policy`."""
    _check_positive_int("k", k)
    roles = policy_roles(reg)
    if fp32_widening or k <= atol_k_ref(reg):
        return roles["fixed"]
    return roles["k_scaled"]


def exact_policy(reg: Optional[Dict[str, Any]] = None) -> str:
    """The exact_bitwise policy (integer, copy and data-movement checks)."""
    return policy_roles(reg)["exact"]


def thresholds(policy_name: str, k: Optional[int] = None, reg: Optional[Dict[str, Any]] = None) -> Dict[str, float]:
    """Applied thresholds {atol, rtol, frobenius_rel_max} of a registry policy.

    For the K-scaled policy atol = atol_coefficient * sqrt(k / atol_k_ref) and k must be an integer
    > atol_k_ref (a reduction length <= atol_k_ref must use a fixed-atol policy).  ``k`` is ignored by
    fixed policies."""
    p = policy(policy_name, reg)
    out = {"rtol": float(p["rtol"]), "frobenius_rel_max": float(p["frobenius_rel_max"])}
    if _is_number(p["atol"]):
        out["atol"] = float(p["atol"])
        return out
    k_ref = p["atol_k_ref"]
    if k is None or isinstance(k, bool) or not isinstance(k, int) or k <= k_ref:
        raise ValueError("policy %s is only valid for an integer reduction length k > %s (got %r)"
                         % (policy_name, k_ref, k))
    out["atol"] = float(p["atol_coefficient"]) * math.sqrt(k / float(k_ref))
    return out


# --------------------------------------------------------------------------------------------------
# IEEE binary16 / binary32 helpers
# --------------------------------------------------------------------------------------------------

def _check_bits(bits: Any) -> int:
    if isinstance(bits, bool) or not isinstance(bits, int) or not 0 <= bits <= 0xFFFF:
        raise ValueError("FP16 bit pattern must be an integer in [0, 0xFFFF] (got %r)" % (bits,))
    return bits


def fp16_to_float(bits: int) -> float:
    """Exact value of an IEEE binary16 bit pattern."""
    return struct.unpack("<e", struct.pack("<H", _check_bits(bits)))[0]


def float_to_fp16(x: float) -> int:
    """IEEE binary16 bit pattern of x, round-to-nearest-even.

    Uses struct 'e' (CPython PyFloat_Pack2: correct RNE incl. subnormals).  Overflow (|x| >= 65520, the
    65504/65536 tie rounds to even = infinity) returns +/-inf; NaN returns the canonical quiet NaN
    0x7E00 with the sign of x."""
    x = float(x)
    if math.isnan(x):
        return _FP16_QNAN | (_FP16_SIGN if math.copysign(1.0, x) < 0 else 0)
    try:
        return struct.unpack("<H", struct.pack("<e", x))[0]
    except OverflowError:
        return _FP16_INF | (_FP16_SIGN if x < 0 else 0)


def round_fp16(x: float) -> float:
    return fp16_to_float(float_to_fp16(x))


def round_fp32(x: float) -> float:
    """Round an FP64 value to the nearest IEEE binary32 value (RNE); overflow -> +/-inf."""
    x = float(x)
    if math.isnan(x) or math.isinf(x):
        return x
    try:
        return struct.unpack("<f", struct.pack("<f", x))[0]
    except OverflowError:
        return math.copysign(math.inf, x)


def _two_sum(a: float, b: float) -> Tuple[float, float]:
    """Knuth TwoSum: s = fl(a + b) and the exact error e with s + e == a + b."""
    s = a + b
    bb = s - a
    return s, (a - (s - bb)) + (b - bb)


def _step_toward(x: float, direction: float) -> float:
    """The FP64 neighbour of a finite x in the direction of the sign of ``direction`` (math.nextafter
    is Python >= 3.9 only)."""
    if x == 0.0:
        return math.copysign(5e-324, direction)
    u = struct.unpack("<Q", struct.pack("<d", x))[0]
    u = u + 1 if (x > 0) == (direction > 0) else u - 1
    return struct.unpack("<d", struct.pack("<Q", u))[0]


def _fused_round(acc: float, a: float, b: float, rounder: Callable[[float], float]) -> float:
    """rounder(acc + a*b) with a single rounding of the exact value (fused multiply-add).

    a*b is exact in FP64 for FP16 operands.  If fl(acc + a*b) is inexact the exact sum lies strictly
    between s and its FP64 neighbour toward the error; no rounding boundary of a narrower format lies in
    that open interval, so rounding the neighbour reproduces the single rounding of the exact value."""
    s, e = _two_sum(acc, a * b)
    if e != 0.0 and math.isfinite(s):
        s = _step_toward(s, e)
    return rounder(s)


# --------------------------------------------------------------------------------------------------
# Deterministic inputs
# --------------------------------------------------------------------------------------------------

def splitmix64(state: int) -> Tuple[int, int]:
    """One SplitMix64 step: returns (new_state, output) for a 64-bit state."""
    state = (state + _SM64_GAMMA) & MASK64
    z = state
    z = ((z ^ (z >> 30)) * _SM64_MUL1) & MASK64
    z = ((z ^ (z >> 27)) * _SM64_MUL2) & MASK64
    return state, z ^ (z >> 31)


def gen_fp16(seed: int, n: int, lo: float, hi: float) -> List[int]:
    """n deterministic finite FP16 bit patterns with values in [lo, hi].

    Exact algorithm (reproducible from the seed alone)::

        state = seed mod 2**64
        repeat n times:
            state = (state + 0x9E3779B97F4A7C15) mod 2**64            # SplitMix64
            z = state
            z = ((z ^ (z >> 30)) * 0xBF58476D1CE4E5B9) mod 2**64
            z = ((z ^ (z >> 27)) * 0x94D049BB133111EB) mod 2**64
            z = z ^ (z >> 31)
            u = (z >> 11) * 2**-53                                   # FP64 uniform in [0, 1)
            x = lo + (hi - lo) * u                                   # FP64 arithmetic
            emit float_to_fp16(x)                                    # IEEE binary16, ties-to-even

    lo and hi must be finite, lo <= hi and exactly representable in FP16 (true for the registry
    input_ranges); rounding is monotone, so every emitted value lies in [lo, hi]."""
    if isinstance(seed, bool) or not isinstance(seed, int):
        raise ValueError("seed must be an integer (got %r)" % (seed,))
    if isinstance(n, bool) or not isinstance(n, int) or n < 0:
        raise ValueError("n must be a non-negative integer (got %r)" % (n,))
    lo, hi = float(lo), float(hi)
    if not (math.isfinite(lo) and math.isfinite(hi) and lo <= hi):
        raise ValueError("need finite lo <= hi (got %r, %r)" % (lo, hi))
    if round_fp16(lo) != lo or round_fp16(hi) != hi:
        raise ValueError("lo/hi must be exactly representable in FP16 (got %r, %r)" % (lo, hi))
    state = seed & MASK64
    span = hi - lo
    out = []
    for _ in range(n):
        state, z = splitmix64(state)
        bits = float_to_fp16(lo + span * ((z >> 11) * _TWO_POW_M53))
        v = fp16_to_float(bits)
        if not (lo <= v <= hi):  # impossible for representable lo/hi; fail loudly rather than emit garbage
            raise RuntimeError("gen_fp16 produced %r outside [%r, %r]" % (v, lo, hi))
        out.append(bits)
    return out


def gemm_inputs(seed: int, M: int, N: int, K: int) -> Tuple[List[int], List[int]]:
    """(A[M,K], B[K,N]) FP16 bit patterns, row-major, from one gen_fp16 stream over the registry GEMM
    input range: the first M*K values are A, the next K*N values are B."""
    for name, v in (("M", M), ("N", N), ("K", K)):
        _check_positive_int(name, v)
    lo, hi = input_range("gemm")
    bits = gen_fp16(seed, M * K + K * N, lo, hi)
    return bits[:M * K], bits[M * K:]


def attention_inputs(seed: int, tokens: int, heads: int, head_dim: int) -> Tuple[List[int], List[int], List[int]]:
    """(Q, K, V) FP16 bit patterns, each laid out [heads][tokens][head_dim] row-major, from one gen_fp16
    stream over the registry attention input range: Q first, then K, then V."""
    for name, v in (("tokens", tokens), ("heads", heads), ("head_dim", head_dim)):
        _check_positive_int(name, v)
    lo, hi = input_range("attention")
    n = heads * tokens * head_dim
    bits = gen_fp16(seed, 3 * n, lo, hi)
    return bits[:n], bits[n:2 * n], bits[2 * n:]


# --------------------------------------------------------------------------------------------------
# References
# --------------------------------------------------------------------------------------------------

def _gemm_operands(A_bits: Sequence[int], B_bits: Sequence[int], M: int, N: int, K: int,
                   lda: Optional[int], ldb: Optional[int]) -> Tuple[List[List[float]], List[List[float]]]:
    for name, v in (("M", M), ("N", N), ("K", K)):
        _check_positive_int(name, v)
    lda = K if lda is None else lda
    ldb = N if ldb is None else ldb
    _check_positive_int("lda", lda)
    _check_positive_int("ldb", ldb)
    if lda < K or ldb < N:
        raise ValueError("leading dimensions must satisfy lda >= K and ldb >= N (lda=%d K=%d ldb=%d N=%d)"
                         % (lda, K, ldb, N))
    need_a, need_b = (M - 1) * lda + K, (K - 1) * ldb + N
    if len(A_bits) < need_a or len(B_bits) < need_b:
        raise ValueError("operand too short: len(A)=%d needs %d, len(B)=%d needs %d"
                         % (len(A_bits), need_a, len(B_bits), need_b))
    rows = [[fp16_to_float(A_bits[i * lda + p]) for p in range(K)] for i in range(M)]
    cols = [[fp16_to_float(B_bits[p * ldb + j]) for p in range(K)] for j in range(N)]
    return rows, cols


def gemm_ref(A_bits: Sequence[int], B_bits: Sequence[int], M: int, N: int, K: int,
             lda: Optional[int] = None, ldb: Optional[int] = None) -> List[float]:
    """FP64 reference C[M,N] = A[M,K] x B[K,N] (BLIS row-major, leading dims lda >= K, ldb >= N;
    C is dense row-major with ldc = N).  Each element is the correctly rounded exact dot product."""
    rows, cols = _gemm_operands(A_bits, B_bits, M, N, K, lda, ldb)
    return [math.fsum(map(operator.mul, r, c)) for r in rows for c in cols]


def _gemm_accumulate(A_bits, B_bits, M, N, K, lda, ldb, rounder) -> List[float]:
    rows, cols = _gemm_operands(A_bits, B_bits, M, N, K, lda, ldb)
    out = []
    for r in rows:
        for c in cols:
            acc = 0.0
            for a, b in zip(r, c):
                acc = _fused_round(acc, a, b, rounder)
            out.append(acc)
    return out


def gemm_ref_fp32(A_bits: Sequence[int], B_bits: Sequence[int], M: int, N: int, K: int,
                  lda: Optional[int] = None, ldb: Optional[int] = None) -> List[float]:
    """Simulated FP32-widening accumulation: acc = round_fp32(acc + a*b) sequentially over k
    (single rounding per fused multiply-add, like vfwmacc).  Result values are FP32-representable."""
    return _gemm_accumulate(A_bits, B_bits, M, N, K, lda, ldb, round_fp32)


def gemm_ref_fp16_accum(A_bits: Sequence[int], B_bits: Sequence[int], M: int, N: int, K: int,
                        lda: Optional[int] = None, ldb: Optional[int] = None) -> List[float]:
    """Simulated pure FP16 accumulation (vfmacc.vv SEW=16): acc = round_fp16(acc + a*b) sequentially over
    k with a single rounding per fused multiply-add.  Result values are FP16-representable."""
    return _gemm_accumulate(A_bits, B_bits, M, N, K, lda, ldb, round_fp16)


def attention_ref(Q: Sequence[int], K: Sequence[int], V: Sequence[int], tokens: int, heads: int, head_dim: int,
                  causal: bool = False, scale: Optional[float] = None) -> List[float]:
    """FP64 reference attention over FP16 bit-pattern inputs.

    Layout of Q, K, V and the result: [heads][tokens][head_dim] row-major.  Per head h and query i:
    s_j = scale * (q_i . k_j) for j < tokens (j <= i when causal), w = exp(s - max(s)),
    out_i = sum_j w_j v_j / sum_j w_j.  scale defaults to 1 / sqrt(head_dim)."""
    for name, v in (("tokens", tokens), ("heads", heads), ("head_dim", head_dim)):
        _check_positive_int(name, v)
    n = heads * tokens * head_dim
    for name, arr in (("Q", Q), ("K", K), ("V", V)):
        if len(arr) != n:
            raise ValueError("%s has %d elements, expected heads*tokens*head_dim = %d" % (name, len(arr), n))
    scale = 1.0 / math.sqrt(head_dim) if scale is None else float(scale)
    q = [fp16_to_float(b) for b in Q]
    k = [fp16_to_float(b) for b in K]
    v = [fp16_to_float(b) for b in V]
    out = []
    for h in range(heads):
        base = h * tokens * head_dim
        qr = [q[base + t * head_dim: base + (t + 1) * head_dim] for t in range(tokens)]
        kr = [k[base + t * head_dim: base + (t + 1) * head_dim] for t in range(tokens)]
        vc = [[v[base + t * head_dim + d] for t in range(tokens)] for d in range(head_dim)]
        for i in range(tokens):
            span = i + 1 if causal else tokens
            s = [scale * math.fsum(map(operator.mul, qr[i], kr[j])) for j in range(span)]
            m = max(s)
            w = [math.exp(x - m) for x in s]
            denom = math.fsum(w)
            for d in range(head_dim):
                out.append(math.fsum(map(operator.mul, w, vc[d][:span])) / denom)
    return out


# --------------------------------------------------------------------------------------------------
# Shapes (result_schema.pass_rules.numeric.shape_ops)
# --------------------------------------------------------------------------------------------------

def _shape(op: str, dims: Dict[str, int]) -> Dict[str, Any]:
    ops = _numeric_rule()["shape_ops"]
    if op not in ops:
        raise KeyError("registry shape_ops has no op %r" % op)
    missing = [d for d in ops[op]["dims"] if d not in dims]
    if missing:
        raise KeyError("registry shape op %s requires dims %s" % (op, missing))
    for name, v in dims.items():
        _check_positive_int(name, v)
    return {"op": op, "dims": dict(dims)}


def gemm_shape(M: int, N: int, K: int) -> Dict[str, Any]:
    """workload.shape of a BLIS GEMM C[M,N] = A[M,K] x B[K,N]."""
    return _shape("gemm", {"M": M, "N": N, "K": K})


def attention_shape(tokens: int, heads: int, head_dim: int) -> Dict[str, Any]:
    """workload.shape of an end-to-end attention output (heads is an extra named dim)."""
    return _shape("attention", {"tokens": tokens, "heads": heads, "head_dim": head_dim})


def _is_positive_integral(v: Any) -> bool:
    return _is_number(v) and math.isfinite(v) and float(v).is_integer() and v >= 1


def reduction_length(shape: Dict[str, Any], reg: Optional[Dict[str, Any]] = None) -> int:
    """SW-009 reduction length K of a workload shape: the largest of the op's reduction_dims (1 if none)."""
    ops = _numeric_rule(reg)["shape_ops"]
    if not isinstance(shape, dict) or shape.get("op") not in ops or not isinstance(shape.get("dims"), dict):
        raise ValueError("shape must be {op, dims} with op in %s (got %r)" % (sorted(ops), shape))
    op, dims = ops[shape["op"]], shape["dims"]
    bad = sorted(d for d, v in dims.items() if not _is_positive_integral(v))
    missing = [d for d in op["dims"] if d not in dims]
    if bad or missing:
        raise ValueError("shape %s dims must be positive integers incl. %s (missing %s, bad %s)"
                         % (shape["op"], op["dims"], missing, bad))
    return max([int(dims[d]) for d in op["reduction_dims"]] or [1])


def policy_for_shape(shape: Dict[str, Any], fp32_widening: bool, reg: Optional[Dict[str, Any]] = None) -> str:
    return select_policy(reduction_length(shape, reg), fp32_widening, reg)


# --------------------------------------------------------------------------------------------------
# Comparison, checksums and receipt correctness block
# --------------------------------------------------------------------------------------------------

def sha256_fp16(bits_list: Sequence[int]) -> str:
    """SHA-256 of the FP16 bit patterns as little-endian uint16 bytes."""
    bits = [_check_bits(b) for b in bits_list]
    return hashlib.sha256(struct.pack("<%dH" % len(bits), *bits)).hexdigest()


def sha256_f64(values: Sequence[float]) -> str:
    """SHA-256 of the values as little-endian IEEE binary64 bytes."""
    vals = [float(v) for v in values]
    return hashlib.sha256(struct.pack("<%dd" % len(vals), *vals)).hexdigest()


def compare(out: Sequence[Any], ref: Sequence[float], policy_name: str, k: Optional[int] = None,
            out_is_fp16_bits: bool = False, reg: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Judge ``out`` against the FP64 reference under a registry policy (SW-009 combined allclose).

    Report keys: max_abs_err, max_rel_err (guarded by rel_guard), frobenius_rel_err, nan_inf_count,
    failing_elements, atol / rtol / frobenius_rel_max (the APPLIED policy thresholds), policy, k, n,
    output_sha256 (FP16 LE bytes when out_is_fp16_bits, else FP64 LE bytes), reference_sha256 (FP64 LE),
    errors (structural problems) and verdict.  Error metrics are computed over the finite (out, ref)
    pairs; NaN/Inf outputs are counted in nan_inf_count and as failing elements.  A length mismatch, an
    empty comparison or a non-finite reference value is a FAIL with an entry in ``errors`` (never a
    silent pass); the policy itself is validated by :func:`thresholds` (raises on misuse)."""
    th = thresholds(policy_name, k, reg)
    guard = rel_guard(reg)
    atol, rtol, fro_max = th["atol"], th["rtol"], th["frobenius_rel_max"]
    errors = []  # type: List[str]
    out = list(out)
    if out_is_fp16_bits:
        bits = [_check_bits(b) for b in out]
        out_vals = [fp16_to_float(b) for b in bits]
        out_sha = sha256_fp16(bits)
    else:
        out_vals = [float(v) for v in out]
        out_sha = sha256_f64(out_vals)
    ref_vals = [float(v) for v in ref]
    n = len(out_vals)
    if n != len(ref_vals):
        errors.append("length mismatch: out has %d elements, ref has %d" % (n, len(ref_vals)))
    if n == 0:
        errors.append("empty output: nothing was compared")

    failing = abs(n - len(ref_vals))  # every missing or surplus element fails
    nan_inf = 0
    ref_nonfinite = 0
    max_abs = max_rel = 0.0
    diff_sq = []  # type: List[float]
    for o, r in zip(out_vals, ref_vals):
        if not math.isfinite(r):
            ref_nonfinite += 1
            failing += 1
            if not math.isfinite(o):
                nan_inf += 1
            continue
        if not math.isfinite(o):
            nan_inf += 1
            failing += 1
            continue
        d = abs(o - r)
        denom = max(abs(r), guard)
        max_abs = max(max_abs, d)
        max_rel = max(max_rel, d / denom)
        diff_sq.append(d * d)
        if not d <= atol + rtol * denom:
            failing += 1
    # out elements beyond len(ref) are also checked for NaN/Inf (they already count as failing)
    nan_inf += sum(1 for o in out_vals[len(ref_vals):] if not math.isfinite(o))
    if ref_nonfinite:
        errors.append("reference has %d non-finite values" % ref_nonfinite)
    ref_norm = math.sqrt(math.fsum(r * r for r in ref_vals if math.isfinite(r)))
    fro = math.sqrt(math.fsum(diff_sq)) / max(ref_norm, guard)
    verdict = "PASS" if (not errors and failing == 0 and nan_inf == 0 and fro <= fro_max) else "FAIL"
    return {
        "policy": policy_name, "k": k, "n": n,
        "atol": atol, "rtol": rtol, "frobenius_rel_max": fro_max, "rel_guard": guard,
        "max_abs_err": max_abs, "max_rel_err": max_rel, "frobenius_rel_err": fro,
        "nan_inf_count": nan_inf, "failing_elements": failing,
        "output_sha256": out_sha, "reference_sha256": sha256_f64(ref_vals),
        "errors": errors, "verdict": verdict,
    }


def to_receipt_correctness(report: Dict[str, Any], oracle_name: str = ORACLE_NAME,
                           reg: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """RESULT_SCHEMA ``correctness`` block for a :func:`compare` report.

    ``tolerances`` is the policy name; ``atol``/``rtol`` are the applied policy thresholds and
    ``norm_error`` the Frobenius relative error (the quantities result_schema.pass_rules.numeric bounds);
    the measured max_abs_err / max_rel_err are recorded as extra keys.  ``k`` is included when the policy
    is K-scaled or a k was given."""
    corr = {
        "oracle": oracle_name,
        "tolerances": report["policy"],
        "atol": report["atol"],
        "rtol": report["rtol"],
        "norm_error": report["frobenius_rel_err"],
        "nan_inf_count": report["nan_inf_count"],
        "failing_elements": report["failing_elements"],
        "checksums": {"output_sha256": report["output_sha256"], "reference_sha256": report["reference_sha256"]},
        "verdict": report["verdict"],
        "max_abs_err": report["max_abs_err"],
        "max_rel_err": report["max_rel_err"],
        "frobenius_rel_max": report["frobenius_rel_max"],
    }
    if report.get("k") is not None or is_k_scaled(report["policy"], reg):
        corr["k"] = report.get("k")
    if report.get("errors"):
        corr["errors"] = list(report["errors"])
    return corr
