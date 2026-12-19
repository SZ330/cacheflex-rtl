"""Phase-1 BL qualification: shared generator/oracle library.

Independent numerical oracle (VERIFICATION_SPEC.md §1, layer 2): every FP
result is computed exactly with fractions.Fraction and rounded once to the
destination format (round-to-nearest-even, IEEE 754 subnormals/overflow,
RISC-V canonical NaN). Integer results use Python's unbounded ints masked to
SEW. Nothing here is derived from the RTL under test.
"""
from fractions import Fraction
import math
import struct

MASK64 = (1 << 64) - 1


class SplitMix64:
    def __init__(self, seed):
        self.s = seed & MASK64

    def next(self):
        self.s = (self.s + 0x9E3779B97F4A7C15) & MASK64
        z = self.s
        z = ((z ^ (z >> 30)) * 0xBF58476D1CE4E5B9) & MASK64
        z = ((z ^ (z >> 27)) * 0x94D049BB133111EB) & MASK64
        return z ^ (z >> 31)

    def below(self, n):
        return self.next() % n

    def bytes(self, n):
        out = bytearray()
        while len(out) < n:
            out += self.next().to_bytes(8, "little")
        return bytes(out[:n])

    def choice(self, seq):
        return seq[self.below(len(seq))]


# ---------------------------------------------------------------------------
# IEEE binary formats
# ---------------------------------------------------------------------------
class Fmt:
    def __init__(self, name, ebits, mbits):
        self.name, self.e, self.m = name, ebits, mbits
        self.width = 1 + ebits + mbits
        self.bias = (1 << (ebits - 1)) - 1
        self.emax = self.bias
        self.emin = 1 - self.bias
        self.expmask = (1 << ebits) - 1
        self.qnan = (self.expmask << mbits) | (1 << (mbits - 1))  # canonical NaN

    def fields(self, b):
        return b >> (self.width - 1), (b >> self.m) & self.expmask, b & ((1 << self.m) - 1)

    def is_nan(self, b):
        s, e, f = self.fields(b)
        return e == self.expmask and f != 0

    def is_snan(self, b):
        return self.is_nan(b) and not (b >> (self.m - 1)) & 1

    def is_inf(self, b):
        s, e, f = self.fields(b)
        return e == self.expmask and f == 0

    def is_zero(self, b):
        return (b & ((1 << (self.width - 1)) - 1)) == 0

    def sign(self, b):
        return b >> (self.width - 1)

    def value(self, b):
        """Exact Fraction value of a finite encoding."""
        s, e, f = self.fields(b)
        if e == 0:
            v = Fraction(f, 1 << self.m) * Fraction(2) ** self.emin
        else:
            v = Fraction((1 << self.m) | f, 1 << self.m) * Fraction(2) ** (e - self.bias)
        return -v if s else v

    def inf(self, sign):
        return (sign << (self.width - 1)) | (self.expmask << self.m)

    def zero(self, sign):
        return sign << (self.width - 1)

    def round(self, v, zero_sign=0):
        """Round exact Fraction v to this format (RNE). Returns bits."""
        if v == 0:
            return self.zero(zero_sign)
        sign = 1 if v < 0 else 0
        a = -v if sign else v
        n, d = a.numerator, a.denominator
        E = n.bit_length() - d.bit_length()
        if a < Fraction(2) ** E:
            E -= 1
        elif a >= Fraction(2) ** (E + 1):
            E += 1
        if E < self.emin:
            E = self.emin
        scaled = a / (Fraction(2) ** (E - self.m))
        q = scaled.numerator // scaled.denominator
        rem = scaled - q
        if rem > Fraction(1, 2) or (rem == Fraction(1, 2) and (q & 1)):
            q += 1
        if q == (1 << (self.m + 1)):
            q >>= 1
            E += 1
        if E > self.emax:
            return self.inf(sign)
        if q < (1 << self.m):  # subnormal (E == emin)
            return (sign << (self.width - 1)) | q
        return (sign << (self.width - 1)) | ((E + self.bias) << self.m) | (q - (1 << self.m))


F16 = Fmt("f16", 5, 10)
F32 = Fmt("f32", 8, 23)
F64 = Fmt("f64", 11, 52)
FMT_BY_SEW = {16: F16, 32: F32, 64: F64}


def fadd(fm, a, b, negate_b=False):
    if negate_b:
        b ^= 1 << (fm.width - 1)
    if fm.is_nan(a) or fm.is_nan(b):
        return fm.qnan
    if fm.is_inf(a) or fm.is_inf(b):
        if fm.is_inf(a) and fm.is_inf(b) and fm.sign(a) != fm.sign(b):
            return fm.qnan
        return a if fm.is_inf(a) else b
    s = fm.value(a) + fm.value(b)
    if s == 0:
        zs = 1 if (fm.is_zero(a) and fm.is_zero(b) and fm.sign(a) and fm.sign(b)) else 0
        return fm.zero(zs)
    return fm.round(s)


def fmul(fm, a, b):
    if fm.is_nan(a) or fm.is_nan(b):
        return fm.qnan
    sg = fm.sign(a) ^ fm.sign(b)
    if fm.is_inf(a) or fm.is_inf(b):
        if fm.is_zero(a) or fm.is_zero(b):
            return fm.qnan
        return fm.inf(sg)
    p = fm.value(a) * fm.value(b)
    return fm.round(p, zero_sign=sg)


def ffma(fm, a, b, c, neg_prod=False, neg_c=False):
    """round(+-(a*b) +- c) with a single rounding."""
    if fm.is_nan(a) or fm.is_nan(b) or fm.is_nan(c):
        return fm.qnan
    ps = fm.sign(a) ^ fm.sign(b) ^ (1 if neg_prod else 0)
    cs = fm.sign(c) ^ (1 if neg_c else 0)
    if fm.is_inf(a) or fm.is_inf(b):
        if fm.is_zero(a) or fm.is_zero(b):
            return fm.qnan
        if fm.is_inf(c) and cs != ps:
            return fm.qnan
        return fm.inf(ps)
    if fm.is_inf(c):
        return fm.inf(cs)
    p = fm.value(a) * fm.value(b)
    if neg_prod:
        p = -p
    cv = fm.value(c)
    if neg_c:
        cv = -cv
    s = p + cv
    if s == 0:
        prod_zero = fm.is_zero(a) or fm.is_zero(b)
        if prod_zero and fm.is_zero(c):
            zs = 1 if (ps and cs) else 0
        else:
            zs = 0
        return fm.zero(zs)
    return fm.round(s)


def fdiv(fm, a, b):
    if fm.is_nan(a) or fm.is_nan(b):
        return fm.qnan
    sg = fm.sign(a) ^ fm.sign(b)
    if fm.is_inf(a):
        return fm.qnan if fm.is_inf(b) else fm.inf(sg)
    if fm.is_inf(b):
        return fm.zero(sg)
    if fm.is_zero(b):
        return fm.qnan if fm.is_zero(a) else fm.inf(sg)
    return fm.round(fm.value(a) / fm.value(b), zero_sign=sg)


def _isqrt_round(fm, v):
    """Correctly rounded sqrt of positive Fraction v."""
    # Find E with 2^E <= sqrt(v) < 2^(E+1); compute sqrt scaled to m+3 bits, then
    # decide rounding with exact squares.
    n, d = v.numerator, v.denominator
    E = (n.bit_length() - d.bit_length()) // 2
    while Fraction(2) ** (2 * E) > v:
        E -= 1
    while Fraction(2) ** (2 * (E + 1)) <= v:
        E += 1
    if E < fm.emin:
        E = fm.emin
    scale = Fraction(2) ** (fm.m - E)       # result quantum is 2^(E-m)
    t = v * scale * scale                     # sqrt(v)*scale = sqrt(t)
    tn, td = t.numerator, t.denominator
    q = math.isqrt(tn // td)
    while (q + 1) * (q + 1) * td <= tn:
        q += 1
    while q * q * td > tn:
        q -= 1
    # compare t with (q+1/2)^2 = q^2+q+1/4
    hi = Fraction(4 * q * q + 4 * q + 1, 4)
    if t > hi or (t == hi and (q & 1)):
        q += 1
    E2 = E
    if q == (1 << (fm.m + 1)):
        q >>= 1
        E2 += 1
    if q < (1 << fm.m):
        return q
    return ((E2 + fm.bias) << fm.m) | (q - (1 << fm.m))


def fsqrt(fm, a):
    if fm.is_nan(a):
        return fm.qnan
    if fm.is_zero(a):
        return a
    if fm.sign(a):
        return fm.qnan
    if fm.is_inf(a):
        return a
    return _isqrt_round(fm, fm.value(a))


def _flt(fm, a, b):  # a < b for non-NaN, with -0 < +0 (min/max ordering)
    va, vb = fm.value(a), fm.value(b) if not fm.is_inf(b) else None
    def key(x):
        if fm.is_inf(x):
            return (Fraction(-1) if fm.sign(x) else Fraction(1)) * Fraction(10) ** 400, 0
        return fm.value(x), (0 if fm.sign(x) else 1)
    return key(a) < key(b)


def fmin(fm, a, b):
    na, nb = fm.is_nan(a), fm.is_nan(b)
    if na and nb:
        return fm.qnan
    if na:
        return b
    if nb:
        return a
    return a if _flt(fm, a, b) or a == b else b


def fmax(fm, a, b):
    na, nb = fm.is_nan(a), fm.is_nan(b)
    if na and nb:
        return fm.qnan
    if na:
        return b
    if nb:
        return a
    return b if _flt(fm, a, b) else a


def fcmp(fm, op, a, b):
    if fm.is_nan(a) or fm.is_nan(b):
        return 1 if op == "ne" else 0
    def key(x):
        if fm.is_inf(x):
            return (Fraction(-1) if fm.sign(x) else Fraction(1)) * Fraction(10) ** 400
        return fm.value(x)
    ka, kb = key(a), key(b)
    return int({"eq": ka == kb, "ne": ka != kb, "lt": ka < kb, "le": ka <= kb}[op])


def to_float(fm, b):
    if fm.is_nan(b):
        return float("nan")
    if fm.is_inf(b):
        return float("-inf") if fm.sign(b) else float("inf")
    return float(fm.value(b))


# ---------------------------------------------------------------------------
# element packing
# ---------------------------------------------------------------------------
def elems(buf, sew):
    eb = sew // 8
    return [int.from_bytes(buf[i:i + eb], "little") for i in range(0, len(buf) - eb + 1, eb)]


def pack(vals, sew):
    eb = sew // 8
    return b"".join((v & ((1 << sew) - 1)).to_bytes(eb, "little") for v in vals)


def sx(v, sew):
    v &= (1 << sew) - 1
    return v - (1 << sew) if v >> (sew - 1) else v


def mask_bit(mbuf, i):
    return (mbuf[i // 8] >> (i % 8)) & 1


LMUL_VAL = {"f8": Fraction(1, 8), "f4": Fraction(1, 4), "f2": Fraction(1, 2),
            "1": 1, "2": 2, "4": 4, "8": 8}
LMUL_ASM = {"f8": "mf8", "f4": "mf4", "f2": "mf2", "1": "m1", "2": "m2", "4": "m4", "8": "m8"}


def vlmax(vlen, sew, lmul):
    return int(Fraction(vlen, sew) * LMUL_VAL[lmul])


def nregs(lmul):
    v = LMUL_VAL[lmul]
    return 1 if v < 1 else int(v)


def tier_summary(results):
    """core/ext counts and verdicts (owner ruling SPE-113): core_status gates the
    width's kernel-required subset; full_status is the full-RVV verdict (core and
    ext). `status` is core_status, or full_status for an ext-only test."""
    core = [r for r in results if r["tier"] == "core"]
    ext = [r for r in results if r["tier"] == "ext"]
    core_fail = sum(r["status"] != "PASS" for r in core)
    ext_fail = sum(r["status"] != "PASS" for r in ext)
    out = dict(core_total=len(core), core_fail=core_fail, ext_total=len(ext), ext_fail=ext_fail,
               core_status=("PASS" if core_fail == 0 else "FAIL") if core else "N/A",
               full_status="PASS" if results and core_fail == 0 and ext_fail == 0 else "FAIL")
    out["status"] = out["core_status"] if core else out["full_status"]
    return out
