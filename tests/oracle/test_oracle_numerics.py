"""Tests of the independent SW-009 numerical oracle (cforacle.numerics).

Hand-calculated vectors, exact-arithmetic (Fraction) cross-checks, registry-driven thresholds and a
differential check against contracts/cfcontracts/tolerance.py (VERIFICATION_SPEC.md section 1 item 2,
COMPILER_SW_SPEC.md SW-009 / SW-T08)."""

import hashlib
import json
import math
import struct
import sys
from fractions import Fraction

import pytest

from cforacle import numerics
from cforacle.registry import REPO_ROOT, load_registry

_CONTRACTS = str(REPO_ROOT / "contracts")
if _CONTRACTS not in sys.path:
    sys.path.insert(0, _CONTRACTS)
from cfcontracts import tolerance as cf_tolerance  # noqa: E402  (differential partner, tests only)

REG = load_registry()
TOL = REG["numerical_tolerances"]
POL = {p["name"]: p for p in TOL["policies"]}
GUARD = TOL["metrics"]["rel_guard"]
ROLES = numerics.policy_roles()
FIXED, SCALED, EXACT = ROLES["fixed"], ROLES["k_scaled"], ROLES["exact"]
K_REF = POL[SCALED]["atol_k_ref"]


def f16(x):
    return numerics.float_to_fp16(x)


def f16s(xs):
    return [f16(x) for x in xs]


# ------------------------------------------------------------------------------------------------
# FP16 / FP32 encoding
# ------------------------------------------------------------------------------------------------

def test_policy_roles_name_the_registry_policies():
    assert (FIXED, SCALED, EXACT) == ("fp32_widening_or_small_k", "fp16_accum_large_k", "exact_bitwise")
    assert set(numerics.policy_names()) == set(POL)


@pytest.mark.parametrize("bits,value", [
    (0x3C00, 1.0), (0xC000, -2.0), (0x3800, 0.5), (0x3400, 0.25), (0xB400, -0.25),
    (0x0001, 2.0 ** -24), (0x03FF, 1023 * 2.0 ** -24), (0x0400, 2.0 ** -14), (0x7BFF, 65504.0),
    (0x3C01, 1.0 + 2.0 ** -10), (0x0000, 0.0),
])
def test_fp16_known_bit_patterns(bits, value):
    assert numerics.fp16_to_float(bits) == value
    assert numerics.float_to_fp16(value) == bits


def test_fp16_specials():
    assert numerics.fp16_to_float(0x7C00) == math.inf
    assert numerics.fp16_to_float(0xFC00) == -math.inf
    assert math.isnan(numerics.fp16_to_float(0x7E00))
    neg_zero = numerics.fp16_to_float(0x8000)
    assert neg_zero == 0.0 and math.copysign(1.0, neg_zero) == -1.0
    assert numerics.float_to_fp16(-0.0) == 0x8000
    assert numerics.float_to_fp16(math.inf) == 0x7C00 and numerics.float_to_fp16(-math.inf) == 0xFC00
    nan_bits = numerics.float_to_fp16(math.nan)
    assert nan_bits & 0x7C00 == 0x7C00 and nan_bits & 0x03FF != 0
    # overflow: 65519.99 rounds to 65504; 65520 is the 65504/65536 tie -> even -> inf; beyond -> inf
    assert numerics.float_to_fp16(65519.99) == 0x7BFF
    assert numerics.float_to_fp16(65520.0) == 0x7C00
    assert numerics.float_to_fp16(1e6) == 0x7C00 and numerics.float_to_fp16(-1e6) == 0xFC00
    for bad in (-1, 0x10000, True, 1.0):
        with pytest.raises(ValueError):
            numerics.fp16_to_float(bad)


def test_fp16_rounding_ties_to_even():
    assert numerics.float_to_fp16(1.0 + 2.0 ** -11) == 0x3C00          # tie between 0x3C00/0x3C01 -> even
    assert numerics.float_to_fp16(1.0 + 3 * 2.0 ** -11) == 0x3C02      # tie between 0x3C01/0x3C02 -> even
    assert numerics.float_to_fp16(1.0 + 2.0 ** -11 + 2.0 ** -30) == 0x3C01  # just above the tie
    assert numerics.float_to_fp16(2.0 ** -25) == 0x0000                # half the smallest subnormal -> 0
    assert numerics.float_to_fp16(3 * 2.0 ** -25) == 0x0002            # subnormal tie 1.5 ulp -> even (2)
    assert numerics.float_to_fp16(2.0 ** -25 * (1 + 2.0 ** -20)) == 0x0001
    assert numerics.float_to_fp16(-(1.0 + 2.0 ** -11)) == 0xBC00


def _manual_fp16(bits):
    sign = -1.0 if bits & 0x8000 else 1.0
    exp, man = (bits >> 10) & 0x1F, bits & 0x3FF
    if exp == 0:
        return sign * man * 2.0 ** -24
    return sign * (1 + man / 1024.0) * 2.0 ** (exp - 15)


def test_fp16_exhaustive_decode_and_round_trip():
    for bits in range(0x10000):
        exp, man = (bits >> 10) & 0x1F, bits & 0x3FF
        v = numerics.fp16_to_float(bits)
        if exp == 0x1F:
            assert (math.isnan(v) if man else math.isinf(v)), hex(bits)
            continue
        assert v == _manual_fp16(bits), hex(bits)
        assert numerics.float_to_fp16(v) == bits, hex(bits)


def test_round_fp32():
    assert numerics.round_fp32(1.0 / 3.0) == struct.unpack("<f", struct.pack("<f", 1.0 / 3.0))[0]
    assert numerics.round_fp32(1.0 + 2.0 ** -24) == 1.0                    # tie -> even
    assert numerics.round_fp32(1.0 + 3 * 2.0 ** -24) == 1.0 + 2.0 ** -22   # tie -> even (up)
    assert numerics.round_fp32(1e39) == math.inf and numerics.round_fp32(-1e39) == -math.inf
    assert numerics.round_fp32(0.1) != 0.1 and abs(numerics.round_fp32(0.1) - 0.1) < 2.0 ** -27


# ------------------------------------------------------------------------------------------------
# Deterministic generator
# ------------------------------------------------------------------------------------------------

def test_splitmix64_reference_vector():
    # Published SplitMix64 output for state 0 (Vigna's splitmix64.c test vector).
    state, z = numerics.splitmix64(0)
    assert z == 0xE220A8397B1DCDAF and state == 0x9E3779B97F4A7C15


def _documented_gen(seed, n, lo, hi):
    """The algorithm exactly as written in the gen_fp16 docstring."""
    m = (1 << 64) - 1
    state, out = seed % (1 << 64), []
    for _ in range(n):
        state = (state + 0x9E3779B97F4A7C15) % (1 << 64)
        z = state
        z = ((z ^ (z >> 30)) * 0xBF58476D1CE4E5B9) & m
        z = ((z ^ (z >> 27)) * 0x94D049BB133111EB) & m
        z = z ^ (z >> 31)
        x = lo + (hi - lo) * ((z >> 11) * 2.0 ** -53)
        out.append(struct.unpack("<H", struct.pack("<e", x))[0])
    return out


def test_gen_fp16_deterministic_finite_in_range():
    for op in ("gemm", "attention"):
        lo, hi = TOL["input_ranges"][op]
        a = numerics.gen_fp16(7, 2000, lo, hi)
        assert a == numerics.gen_fp16(7, 2000, lo, hi)
        assert a != numerics.gen_fp16(8, 2000, lo, hi)
        assert a == _documented_gen(7, 2000, lo, hi)
        vals = [numerics.fp16_to_float(b) for b in a]
        assert all(math.isfinite(v) and lo <= v <= hi for v in vals)
        assert min(vals) < lo / 2 and max(vals) > hi / 2  # actually spans the range
    assert numerics.gen_fp16(-1, 4, -0.25, 0.25) == _documented_gen((1 << 64) - 1, 4, -0.25, 0.25)
    with pytest.raises(ValueError):
        numerics.gen_fp16(1, 4, -0.1, 0.1)  # 0.1 is not representable in FP16
    with pytest.raises(ValueError):
        numerics.gen_fp16(1, 4, 0.25, -0.25)


def test_input_helpers_use_registry_ranges():
    A, B = numerics.gemm_inputs(3, 5, 7, 9)
    assert len(A) == 5 * 9 and len(B) == 9 * 7
    lo, hi = TOL["input_ranges"]["gemm"]
    assert A + B == numerics.gen_fp16(3, 5 * 9 + 9 * 7, lo, hi)
    Q, K, V = numerics.attention_inputs(4, 6, 2, 3)
    lo, hi = TOL["input_ranges"]["attention"]
    assert Q + K + V == numerics.gen_fp16(4, 3 * 36, lo, hi)
    assert all(lo <= numerics.fp16_to_float(b) <= hi for b in Q + K + V)


def test_canonical_single_stream_order_spe155():
    """VERIFICATION_SPEC section 1: one splitmix64(seed) stream, row-major A -> B (GEMM), Q -> K -> V
    (attention).  The first draw is pinned to the published SplitMix64 vector for state 0, and the
    second operand continues the stream instead of restarting it."""
    lo, hi = TOL["input_ranges"]["gemm"]
    x0 = lo + (hi - lo) * ((0xE220A8397B1DCDAF >> 11) * 2.0 ** -53)
    A, B = numerics.gemm_inputs(0, 2, 3, 4)
    assert A[0] == struct.unpack("<H", struct.pack("<e", x0))[0]
    draws = _documented_gen(0, 2 * 4 + 4 * 3, lo, hi)
    assert A == draws[:8] and B == draws[8:]                     # A[0][0..3], A[1][0..3], then B[0][0..2] ...
    assert B[:3] != _documented_gen(0, 3, lo, hi)                 # B is not a re-seeded stream
    lo, hi = TOL["input_ranges"]["attention"]
    n = 2 * 3 * 4                                                 # heads * tokens * head_dim
    Q, K, V = numerics.attention_inputs(9, 3, 2, 4)
    draws = _documented_gen(9, 3 * n, lo, hi)
    assert (Q, K, V) == (draws[:n], draws[n:2 * n], draws[2 * n:])


def test_attention_definition_literal_spe155():
    """softmax(Q K^T / sqrt(head_dim)) V in FP64, non-causal by default, [heads][tokens][head_dim]."""
    one, zero, two, four = 0x3C00, 0x0000, 0x4000, 0x4400
    # head_dim 4 -> scale 1/2; head 0: q0 = k0 = [1,1,1,1], k1 = 0 -> scores [2, 0]; q1 = 0 -> scores [0, 0]
    # head 1 (second [tokens][head_dim] block): all-zero q -> uniform weights
    Q = [one] * 4 + [zero] * 4 + [zero] * 8
    K = [one] * 4 + [zero] * 4 + [one] * 8
    V = [two] * 4 + [four] * 4 + [two] * 4 + [four] * 4
    out = numerics.attention_ref(Q, K, V, tokens=2, heads=2, head_dim=4)
    e2 = math.exp(2.0)
    exp = [(2 * e2 + 4) / (e2 + 1)] * 4 + [3.0] * 4 + [3.0] * 8
    assert out == pytest.approx(exp, rel=1e-15, abs=0)
    causal = numerics.attention_ref(Q, K, V, tokens=2, heads=2, head_dim=4, causal=True)
    assert causal[:4] == [2.0] * 4 and causal[8:12] == [2.0] * 4  # query 0 sees only key 0 when causal


# ------------------------------------------------------------------------------------------------
# GEMM reference
# ------------------------------------------------------------------------------------------------

def test_gemm_2x2x2_hand_calculated():
    # A = [[0.5, -0.25], [0.125, 1.0]], B = [[2.0, 0.5], [-1.0, 0.25]]
    # C00 = 0.5*2 + (-0.25)(-1) = 1.25        C01 = 0.5*0.5 + (-0.25)(0.25) = 0.1875
    # C10 = 0.125*2 + 1*(-1)    = -0.75       C11 = 0.125*0.5 + 1*0.25      = 0.3125
    A = f16s([0.5, -0.25, 0.125, 1.0])
    B = f16s([2.0, 0.5, -1.0, 0.25])
    assert numerics.gemm_ref(A, B, 2, 2, 2) == [1.25, 0.1875, -0.75, 0.3125]
    assert numerics.gemm_ref_fp32(A, B, 2, 2, 2) == [1.25, 0.1875, -0.75, 0.3125]
    assert numerics.gemm_ref_fp16_accum(A, B, 2, 2, 2) == [1.25, 0.1875, -0.75, 0.3125]
    # leading dimensions with NaN padding that must never be read
    pad = 0x7E00
    A_ld = [A[0], A[1], pad, A[2], A[3], pad]                  # lda = 3
    B_ld = [B[0], B[1], pad, pad, B[2], B[3], pad, pad]        # ldb = 4
    assert numerics.gemm_ref(A_ld, B_ld, 2, 2, 2, lda=3, ldb=4) == [1.25, 0.1875, -0.75, 0.3125]
    with pytest.raises(ValueError):
        numerics.gemm_ref(A, B, 2, 2, 2, lda=1)
    with pytest.raises(ValueError):
        numerics.gemm_ref(A[:3], B, 2, 2, 2)
    with pytest.raises(ValueError):
        numerics.gemm_ref(A, B, 0, 2, 2)


def test_gemm_edge_shapes():
    A, B = numerics.gemm_inputs(11, 1, 1, 1)
    assert numerics.gemm_ref(A, B, 1, 1, 1) == [numerics.fp16_to_float(A[0]) * numerics.fp16_to_float(B[0])]
    A, B = numerics.gemm_inputs(12, 3, 5, 7)
    assert len(numerics.gemm_ref(A, B, 3, 5, 7)) == 15


def _exact_gemm(A, B, M, N, K):
    a = [Fraction(numerics.fp16_to_float(x)) for x in A]
    b = [Fraction(numerics.fp16_to_float(x)) for x in B]
    return [sum((a[i * K + p] * b[p * N + j] for p in range(K)), Fraction(0)) for i in range(M) for j in range(N)]


@pytest.mark.parametrize("seed,M,N,K", [(1, 3, 4, 5), (2, 2, 3, 17), (3, 4, 2, 64), (4, 1, 7, 129)])
def test_gemm_ref_is_correctly_rounded_exact_dot(seed, M, N, K):
    A, B = numerics.gemm_inputs(seed, M, N, K)
    exact = _exact_gemm(A, B, M, N, K)
    assert numerics.gemm_ref(A, B, M, N, K) == [float(x) for x in exact]  # float(Fraction) rounds correctly


def test_gemm_ref_survives_catastrophic_cancellation():
    # products 2^30, 2^-40, -2^30: naive FP64 left-to-right summation returns 0, the exact value is 2^-40
    A = f16s([32768.0, 2.0 ** -20, 32768.0])
    B = f16s([32768.0, 2.0 ** -20, -32768.0])
    assert (2.0 ** 30 + 2.0 ** -40) - 2.0 ** 30 == 0.0
    assert numerics.gemm_ref(A, B, 1, 1, 3) == [2.0 ** -40]
    assert _exact_gemm(A, B, 1, 1, 3) == [Fraction(1, 2 ** 40)]


def test_simulated_accumulators_round_every_step():
    A, B = numerics.gemm_inputs(21, 3, 3, 40)
    f32 = numerics.gemm_ref_fp32(A, B, 3, 3, 40)
    f16acc = numerics.gemm_ref_fp16_accum(A, B, 3, 3, 40)
    assert all(numerics.round_fp32(x) == x for x in f32)
    assert all(numerics.round_fp16(x) == x for x in f16acc)
    # independent step-by-step check with exact rational rounding of every fused multiply-add
    a = [numerics.fp16_to_float(x) for x in A]
    b = [numerics.fp16_to_float(x) for x in B]
    acc = 0.0
    for p in range(40):
        exact = Fraction(acc) + Fraction(a[p]) * Fraction(b[p * 3])
        acc = numerics.round_fp16(float(exact))  # float(exact) is exact here (|spread| small), then RNE16
    assert f16acc[0] == acc


def test_fused_round_single_rounding_at_a_tie():
    # a*b = 0.75 * (683 * 2^-9) = 2049 * 2^-11 = 1 + 2^-11 is exactly the FP16 tie between 1.0 and 1 + 2^-10.
    # With acc = +/-2^-60, fl64(acc + a*b) drops acc and lands on the tie (RNE -> 1.0); the single rounding
    # of the exact value must go up for +2^-60 and down for -2^-60.
    a, b = 0.75, 683 * 2.0 ** -9
    assert numerics.round_fp16(a) == a and numerics.round_fp16(b) == b
    assert a * b == 1.0 + 2.0 ** -11 and numerics.round_fp16(2.0 ** -60 + a * b) == 1.0  # naive double rounding
    assert numerics._fused_round(2.0 ** -60, a, b, numerics.round_fp16) == 1.0 + 2.0 ** -10
    assert numerics._fused_round(-2.0 ** -60, a, b, numerics.round_fp16) == 1.0
    assert numerics._fused_round(0.0, a, b, numerics.round_fp16) == 1.0  # exact tie -> even


# ------------------------------------------------------------------------------------------------
# Attention reference
# ------------------------------------------------------------------------------------------------

def test_attention_uniform_scores_give_mean_of_v():
    # tokens=2, head_dim=1, K == 0 -> all scores 0 -> uniform softmax -> mean(V) = (0.25 - 0.75) / 2
    Q, K, V = f16s([1.0, 0.5]), f16s([0.0, 0.0]), f16s([0.25, -0.75])
    assert numerics.attention_ref(Q, K, V, 2, 1, 1) == [-0.25, -0.25]
    # causal: token 0 sees only itself
    assert numerics.attention_ref(Q, K, V, 2, 1, 1, causal=True) == [0.25, -0.25]


def test_attention_hand_weights():
    # scores [0, ln 3] -> weights [1/4, 3/4] -> out = 0.25*1 + 0.75*(-1) = -0.5
    Q, K, V = f16s([1.0, 1.0]), f16s([0.0, 1.0]), f16s([1.0, -1.0])
    out = numerics.attention_ref(Q, K, V, 2, 1, 1, scale=math.log(3.0))
    assert out == pytest.approx([-0.5, -0.5], abs=1e-15)
    out = numerics.attention_ref(Q, K, V, 2, 1, 1, causal=True, scale=math.log(3.0))
    assert out == pytest.approx([1.0, -0.5], abs=1e-15)
    # two heads: [heads][tokens][head_dim] layout; head 1 has K == 0 (uniform)
    Q2, K2, V2 = Q + f16s([1.0, 1.0]), K + f16s([0.0, 0.0]), V + f16s([0.5, 0.25])
    out = numerics.attention_ref(Q2, K2, V2, 2, 2, 1, scale=math.log(3.0))
    assert out == pytest.approx([-0.5, -0.5, 0.375, 0.375], abs=1e-15)


def _naive_attention(Q, K, V, tokens, heads, d, causal):
    q = [numerics.fp16_to_float(x) for x in Q]
    k = [numerics.fp16_to_float(x) for x in K]
    v = [numerics.fp16_to_float(x) for x in V]
    out = []
    for h in range(heads):
        o = h * tokens * d
        for i in range(tokens):
            js = range(i + 1) if causal else range(tokens)
            s = [sum(q[o + i * d + c] * k[o + j * d + c] for c in range(d)) / math.sqrt(d) for j in js]
            e = [math.exp(x) for x in s]
            out += [sum(e[n] * v[o + j * d + c] for n, j in enumerate(js)) / sum(e) for c in range(d)]
    return out


@pytest.mark.parametrize("causal", [False, True])
def test_attention_matches_naive_formula(causal):
    tokens, heads, d = 5, 2, 3
    Q, K, V = numerics.attention_inputs(9, tokens, heads, d)
    ref = numerics.attention_ref(Q, K, V, tokens, heads, d, causal=causal)
    assert ref == pytest.approx(_naive_attention(Q, K, V, tokens, heads, d, causal), abs=1e-14)
    with pytest.raises(ValueError):
        numerics.attention_ref(Q[:-1], K, V, tokens, heads, d)


# ------------------------------------------------------------------------------------------------
# Policies and thresholds
# ------------------------------------------------------------------------------------------------

def test_policy_selection_by_k():
    assert numerics.select_policy(1, False) == FIXED
    assert numerics.select_policy(K_REF, False) == FIXED            # K = 64 -> small-K policy
    assert numerics.select_policy(K_REF + 1, False) == SCALED
    assert numerics.select_policy(4096, True) == FIXED              # FP32 widening at any K
    assert numerics.exact_policy() == EXACT
    with pytest.raises(ValueError):
        numerics.select_policy(0, False)
    assert numerics.policy_for_shape(numerics.gemm_shape(64, 64, 128), False) == SCALED
    assert numerics.policy_for_shape(numerics.attention_shape(32, 8, 64), False) == FIXED


def test_thresholds_from_registry():
    for name in (FIXED, EXACT):
        p = POL[name]
        assert numerics.thresholds(name) == {"atol": p["atol"], "rtol": p["rtol"],
                                             "frobenius_rel_max": p["frobenius_rel_max"]}
    p = POL[SCALED]
    th = numerics.thresholds(SCALED, 128)
    assert th["atol"] == p["atol_coefficient"] * math.sqrt(128 / p["atol_k_ref"])
    assert th["atol"] == pytest.approx(0.01 * math.sqrt(2))   # SW-009: 1e-2 * sqrt(K / 64)
    assert th["rtol"] == p["rtol"] and th["frobenius_rel_max"] == p["frobenius_rel_max"]
    assert numerics.thresholds(SCALED, 256)["atol"] == 2 * p["atol_coefficient"]
    for bad in (None, K_REF, 1, 128.0, True):
        with pytest.raises(ValueError):
            numerics.thresholds(SCALED, bad)
    with pytest.raises(KeyError):
        numerics.thresholds("loose")


def test_thresholds_agree_with_cfcontracts():
    for name, p in POL.items():
        ks = [None, 1, 64, 4096] if not numerics.is_k_scaled(name) else [K_REF + 1, 128, 256, 1000, 4096, 11008]
        for k in ks:
            mine = numerics.thresholds(name, k)
            atol, rtol = cf_tolerance.thresholds(REG, name, k)
            assert (mine["atol"], mine["rtol"]) == (atol, rtol), (name, k)
            assert mine["frobenius_rel_max"] == float(cf_tolerance.policy(REG, name)["frobenius_rel_max"])
    for k in (1, 64, 65, 4096):
        for widening in (False, True):
            assert numerics.select_policy(k, widening) == cf_tolerance.select_policy(REG, k, widening)


# ------------------------------------------------------------------------------------------------
# Metrics
# ------------------------------------------------------------------------------------------------

def test_guarded_relative_error_near_zero():
    ref = [0.0, 1e-6] + [1.0] * 998
    out = [5e-5, 1e-6 + 5e-5] + [1.0] * 998
    rep = numerics.compare(out, ref, FIXED)
    # |d| / max(|ref|, 1e-4): 5e-5 / 1e-4 = 0.5, not 5e-5 / 1e-6 = 50 (or inf at ref == 0)
    assert rep["max_rel_err"] == pytest.approx(5e-5 / GUARD) and rep["rel_guard"] == GUARD
    assert rep["failing_elements"] == 0 and rep["verdict"] == "PASS"
    th = numerics.thresholds(FIXED)
    bound = th["atol"] + th["rtol"] * GUARD     # largest passing |d| at ref == 0
    assert numerics.compare([bound] + [1.0] * 999, [0.0] + [1.0] * 999, FIXED)["failing_elements"] == 0
    rep = numerics.compare([bound * (1 + 1e-9)] + [1.0] * 999, [0.0] + [1.0] * 999, FIXED)
    assert rep["failing_elements"] == 1 and rep["verdict"] == "FAIL"
    # exact policy: any difference fails, identical values pass
    assert numerics.compare([1.0, 2.0], [1.0, 2.0], EXACT)["verdict"] == "PASS"
    assert numerics.compare([1.0, 2.0 + 2.0 ** -40], [1.0, 2.0], EXACT)["verdict"] == "FAIL"


def test_frobenius_metric_hand_calculated():
    ref = [3.0, 4.0]                       # ||ref||_F = 5
    rep = numerics.compare([3.0, 4.005], ref, FIXED)
    assert rep["frobenius_rel_err"] == pytest.approx(0.005 / 5) and rep["verdict"] == "PASS"
    # every element inside atol + rtol*|ref| but the Frobenius error (~0.00208) exceeds 0.002 -> FAIL
    out = [3.006, 4.0085]
    rep = numerics.compare(out, ref, FIXED)
    assert rep["failing_elements"] == 0
    assert rep["frobenius_rel_err"] == pytest.approx(math.hypot(out[0] - 3.0, out[1] - 4.0) / 5)
    assert rep["frobenius_rel_err"] > POL[FIXED]["frobenius_rel_max"] and rep["verdict"] == "FAIL"
    # all-zero reference: denominator is the guard
    rep = numerics.compare([1e-5] * 4, [0.0] * 4, FIXED)
    assert rep["frobenius_rel_err"] == pytest.approx(math.sqrt(4 * 1e-10) / GUARD)
    assert rep["max_abs_err"] == pytest.approx(1e-5)


def test_nan_inf_counted_and_failing():
    ref = [1.0, 2.0, 3.0, 4.0]
    rep = numerics.compare([1.0, math.nan, math.inf, 4.0], ref, FIXED)
    assert rep["nan_inf_count"] == 2 and rep["failing_elements"] == 2 and rep["verdict"] == "FAIL"
    assert math.isfinite(rep["frobenius_rel_err"]) and math.isfinite(rep["max_abs_err"])
    rep = numerics.compare(f16s([1.0, 2.0, 3.0]) + [0x7E00], ref, FIXED, out_is_fp16_bits=True)
    assert rep["nan_inf_count"] == 1 and rep["verdict"] == "FAIL"
    rep = numerics.compare([1.0, 2.0, 3.0, -math.inf], ref, FIXED)
    assert rep["nan_inf_count"] == 1 and rep["verdict"] == "FAIL"


def test_length_mismatch_and_empty_fail_with_errors():
    rep = numerics.compare([1.0], [1.0, 2.0], FIXED)
    assert rep["verdict"] == "FAIL" and rep["errors"] and rep["failing_elements"] == 1
    rep = numerics.compare([1.0, 2.0, 3.0], [1.0, 2.0], FIXED)
    assert rep["verdict"] == "FAIL" and rep["errors"]
    rep = numerics.compare([], [], FIXED)
    assert rep["verdict"] == "FAIL" and rep["errors"]
    rep = numerics.compare([1.0], [math.nan], FIXED)
    assert rep["verdict"] == "FAIL" and rep["errors"]


def test_compare_agrees_with_cfcontracts_evaluate():
    for seed, M, N, K in ((31, 4, 4, 32), (32, 4, 4, 256), (33, 2, 8, 100)):
        A, B = numerics.gemm_inputs(seed, M, N, K)
        ref = numerics.gemm_ref(A, B, M, N, K)
        candidates = [numerics.gemm_ref_fp32(A, B, M, N, K), numerics.gemm_ref_fp16_accum(A, B, M, N, K),
                      [x * 1.01 for x in ref], [x + 0.003 for x in ref]]
        for out in candidates:
            for name in POL:
                k = K if numerics.is_k_scaled(name) else None
                if k is not None and k <= K_REF:
                    continue
                mine = numerics.compare(out, ref, name, k=k)
                theirs = cf_tolerance.evaluate(REG, out, ref, name, k)
                assert mine["verdict"] == theirs["verdict"], (seed, name)
                assert mine["failing_elements"] == theirs["failing_elements"]
                assert mine["nan_inf_count"] == theirs["nan_inf_count"]
                assert mine["max_abs_err"] == theirs["abs_err"] and mine["max_rel_err"] == theirs["rel_err"]
                assert mine["frobenius_rel_err"] == pytest.approx(theirs["frobenius_rel_err"], rel=1e-12)


# ------------------------------------------------------------------------------------------------
# Accumulation styles vs policies (SW-009) and injected errors (SW-T08)
# ------------------------------------------------------------------------------------------------

def test_fp32_widening_small_gemm_passes_fixed_policy():
    M, N, K = 8, 8, 64
    A, B = numerics.gemm_inputs(1, M, N, K)
    ref = numerics.gemm_ref(A, B, M, N, K)
    out = f16s(numerics.gemm_ref_fp32(A, B, M, N, K))  # FP32 accumulation, FP16 storage
    name = numerics.select_policy(K, fp32_widening=True)
    assert name == FIXED
    rep = numerics.compare(out, ref, name, out_is_fp16_bits=True)
    assert rep["verdict"] == "PASS" and rep["failing_elements"] == 0 and rep["nan_inf_count"] == 0
    assert numerics.compare(out, ref, EXACT, out_is_fp16_bits=True)["verdict"] == "FAIL"


def test_pure_fp16_accumulation_large_k_policy():
    M, N, K = 4, 4, 1024
    A, B = numerics.gemm_inputs(3, M, N, K)
    ref = numerics.gemm_ref(A, B, M, N, K)
    out = f16s(numerics.gemm_ref_fp16_accum(A, B, M, N, K))
    name = numerics.select_policy(K, fp32_widening=False)
    assert name == SCALED
    rep = numerics.compare(out, ref, name, k=K, out_is_fp16_bits=True)
    assert rep["verdict"] == "PASS" and rep["atol"] == numerics.thresholds(SCALED, K)["atol"]
    # the same pure-FP16 result is too inaccurate for the FP32-widening policy
    assert numerics.compare(out, ref, FIXED, out_is_fp16_bits=True)["verdict"] == "FAIL"
    # FP32 widening passes both
    out32 = f16s(numerics.gemm_ref_fp32(A, B, M, N, K))
    assert numerics.compare(out32, ref, FIXED, out_is_fp16_bits=True)["verdict"] == "PASS"
    # grossly wrong outputs fail
    for wrong in ([-x for x in ref], [x * 1.5 for x in ref], [0.0] * len(ref), ref[1:] + ref[:1]):
        assert numerics.compare(f16s(wrong), ref, name, k=K, out_is_fp16_bits=True)["verdict"] == "FAIL"


def test_injected_single_element_error_fails_sw_t08():
    M, N, K = 8, 8, 32
    A, B = numerics.gemm_inputs(5, M, N, K)
    ref = numerics.gemm_ref(A, B, M, N, K)
    good = f16s(numerics.gemm_ref_fp32(A, B, M, N, K))
    rep = numerics.compare(good, ref, FIXED, out_is_fp16_bits=True)
    assert rep["verdict"] == "PASS"
    bad = list(good)
    bad[13] ^= 0x0200  # flip a high mantissa bit of one element
    rep_bad = numerics.compare(bad, ref, FIXED, out_is_fp16_bits=True)
    assert rep_bad["verdict"] == "FAIL" and rep_bad["failing_elements"] == 1
    assert rep_bad["output_sha256"] != rep["output_sha256"]


# ------------------------------------------------------------------------------------------------
# Checksums, shapes and the receipt correctness block
# ------------------------------------------------------------------------------------------------

def test_sha256_of_fp16_little_endian_bytes():
    bits = [0x3C00, 0xC000, 0x0001]
    raw = b"\x00\x3c\x00\xc0\x01\x00"
    assert numerics.sha256_fp16(bits) == hashlib.sha256(raw).hexdigest()
    rep = numerics.compare(bits, [1.0, -2.0, 2.0 ** -24], EXACT, out_is_fp16_bits=True)
    assert rep["output_sha256"] == hashlib.sha256(raw).hexdigest() and rep["verdict"] == "PASS"
    floats = [1.0, -2.0]
    assert numerics.compare(floats, floats, EXACT)["output_sha256"] == \
        hashlib.sha256(struct.pack("<2d", 1.0, -2.0)).hexdigest()
    with pytest.raises(ValueError):
        numerics.sha256_fp16([0x10000])


def test_shapes_and_reduction_length():
    assert numerics.gemm_shape(64, 32, 128) == {"op": "gemm", "dims": {"M": 64, "N": 32, "K": 128}}
    assert numerics.attention_shape(256, 8, 64) == {"op": "attention",
                                                    "dims": {"tokens": 256, "heads": 8, "head_dim": 64}}
    assert numerics.reduction_length(numerics.gemm_shape(64, 32, 128)) == 128
    assert numerics.reduction_length(numerics.attention_shape(256, 8, 64)) == 256   # max(head_dim, tokens)
    assert numerics.reduction_length(numerics.attention_shape(16, 8, 64)) == 64
    assert numerics.reduction_length({"op": "elementwise", "dims": {"n": 4096}}) == 1
    assert numerics.reduction_length({"op": "data_movement", "dims": {}}) == 1
    for bad in ([64, 64, 64], {"op": "conv", "dims": {}}, {"op": "gemm", "dims": {"M": 1, "N": 1}},
                {"op": "gemm", "dims": {"M": 0, "N": 1, "K": 1}}, {"op": "gemm", "dims": {"M": 1, "N": 1, "K": 1.5}}):
        with pytest.raises(ValueError):
            numerics.reduction_length(bad)
    with pytest.raises(ValueError):
        numerics.gemm_shape(0, 1, 1)


def test_to_receipt_correctness_block():
    M, N, K = 4, 4, 256
    A, B = numerics.gemm_inputs(2, M, N, K)
    ref = numerics.gemm_ref(A, B, M, N, K)
    out = f16s(numerics.gemm_ref_fp16_accum(A, B, M, N, K))
    rep = numerics.compare(out, ref, SCALED, k=K, out_is_fp16_bits=True)
    corr = numerics.to_receipt_correctness(rep)
    keys = set(REG["result_schema"]["object_keys"]["correctness"])
    assert keys <= set(corr)
    assert corr["tolerances"] == SCALED and corr["k"] == K and corr["verdict"] == "PASS"
    assert corr["atol"] == numerics.thresholds(SCALED, K)["atol"] and corr["rtol"] == POL[SCALED]["rtol"]
    assert corr["norm_error"] == rep["frobenius_rel_err"] and corr["checksums"]["output_sha256"] == numerics.sha256_fp16(out)
    assert corr["nan_inf_count"] == 0 and corr["failing_elements"] == 0
    assert corr["max_abs_err"] == rep["max_abs_err"] and corr["oracle"] == numerics.ORACLE_NAME
    json.dumps(corr, allow_nan=False)  # strict JSON
    small = numerics.to_receipt_correctness(numerics.compare([1.0], [1.0], FIXED))
    assert "k" not in small
    assert numerics.to_receipt_correctness(numerics.compare([1.0], [1.0], FIXED, k=64))["k"] == 64
