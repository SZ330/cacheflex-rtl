/*
 * u50_oracle.c - independent host oracle (HOST-ORACLE-01, SW-009): regenerates the operands of a guest
 * run from the canonical seed, recomputes every exported section on the host and compares the raw bytes the
 * guest left in the HBM result buffer.
 *
 * It shares no arithmetic with the guest: FP16 conversion works on scaled integers and rint(), the fused
 * multiply-add on 128-bit integers, GEMM and attention accumulate in FP64.  Tolerances and input ranges come
 * from the registry (u50_registry_gen.h).
 */
#include <math.h>
#include <stdlib.h>
#include <string.h>

#include "u50_oracle.h"
#include "u50_registry_gen.h"
#include "u50_result_fmt.h"

typedef unsigned __int128 u128;
typedef __int128 i128;

/* ---- FP16 ---------------------------------------------------------------------------------------- */
#define F16_NAN 0x7E00u /* canonical NaN */
#define F16_INF 0x7C00u

/* |h| as a multiple of 2^-24 (finite h) */
static uint64_t f16_units(uint16_t h) {
    unsigned e = (h >> 10) & 31u, m = h & 0x3FFu;
    return e ? (uint64_t)(m | 0x400u) << (e - 1u) : m;
}

double u50_oracle_f16_value(uint16_t h) {
    double v;
    if ((h & 0x7C00u) == 0x7C00u) v = (h & 0x3FFu) ? NAN : INFINITY;
    else v = ldexp((double)f16_units(h), -24);
    return (h & 0x8000u) ? -v : v;
}

/* RNE of mag * 2^-48 */
static uint16_t round_units48(u128 mag) {
    unsigned p = 0, shift, exp;
    if (!mag) return 0;
    for (u128 t = mag; t >>= 1;) p++;
    shift = p > 34u ? p - 10u : 24u; /* keep 11 bits, but nothing below the subnormal quantum 2^-24 */
    u128 r = mag >> shift, rem = mag & (((u128)1 << shift) - 1u), half = (u128)1 << (shift - 1u);
    if (rem > half || (rem == half && (r & 1u))) r++;
    if (r < 1024u) return (uint16_t)r;
    exp = shift - 24u + 1u;
    uint64_t bits = ((uint64_t)exp << 10) + (uint64_t)r - 1024u; /* r == 2048 carries into the exponent */
    return bits >= F16_INF ? F16_INF : (uint16_t)bits;
}

uint16_t u50_oracle_fma16(unsigned op, uint16_t a, uint16_t b, uint16_t c) {
    const int inf_a = (a & 0x7FFFu) == F16_INF, inf_b = (b & 0x7FFFu) == F16_INF, inf_c = (c & 0x7FFFu) == F16_INF;
    /* sign of the product and of the addend after the negations of the operation */
    unsigned sp = ((a ^ b) >> 15) & 1u, sc = (c >> 15) & 1u;
    if (op == U50_FMA_NMACC || op == U50_FMA_NMSAC) sp ^= 1u;
    if (op == U50_FMA_NMACC || op == U50_FMA_MSAC) sc ^= 1u;
    if ((a & 0x7FFFu) > F16_INF || (b & 0x7FFFu) > F16_INF || (c & 0x7FFFu) > F16_INF) return F16_NAN;
    if ((inf_a && !(b & 0x7FFFu)) || (inf_b && !(a & 0x7FFFu))) return F16_NAN;
    if (inf_a || inf_b) return inf_c && sc != sp ? F16_NAN : (uint16_t)(sp << 15 | F16_INF);
    if (inf_c) return (uint16_t)(sc << 15 | F16_INF);
    i128 p = (i128)((u128)f16_units(a) * f16_units(b)), q = (i128)((u128)f16_units(c) << 24);
    i128 s = (sp ? -p : p) + (sc ? -q : q);
    if (s == 0) return (uint16_t)((sp & sc) << 15); /* an exact zero is +0 unless both terms are negative */
    return s < 0 ? (uint16_t)(0x8000u | round_units48((u128)-s)) : round_units48((u128)s);
}

uint16_t u50_oracle_round_f16(double v) {
    int e;
    double m = fabs(v), q;
    uint16_t s = signbit(v) ? 0x8000u : 0u;
    if (m == 0) return s;
    frexp(m, &e); /* 2^(e-1) <= m < 2^e */
    q = ldexp(1.0, e - 11 > -24 ? e - 11 : -24);
    m = rint(m / q) * q; /* RNE: the host runs in the default rounding mode */
    if (m >= 65536.0) return (uint16_t)(s | F16_INF);
    if (m < 0x1p-14) return (uint16_t)(s | (uint16_t)(m * 0x1p24));
    frexp(m, &e);
    return (uint16_t)(s | (unsigned)(e + 14) << 10 | ((unsigned)ldexp(m, 11 - e) - 1024u));
}

/* ---- canonical operands ----------------------------------------------------------------------------- */
#define GAMMA 0x9E3779B97F4A7C15ull
static uint64_t stream(uint64_t i) { /* element i of SplitMix64(seed) */
    uint64_t z = U50_RB_SEED + (i + 1u) * GAMMA;
    z = (z ^ (z >> 30)) * 0xBF58476D1CE4E5B9ull;
    z = (z ^ (z >> 27)) * 0x94D049BB133111EBull;
    return z ^ (z >> 31);
}

static uint16_t *gen_f16(uint64_t base, size_t n, double lo, double hi) {
    uint16_t *p = (uint16_t *)malloc(n * 2u);
    for (size_t i = 0; p && i < n; i++) p[i] = u50_oracle_round_f16(lo + (hi - lo) * ((double)(stream(base + i) >> 11) * 0x1p-53));
    return p;
}

/* ---- one checked section ------------------------------------------------------------------------------ */
typedef struct {
    int exact;
    uint64_t n, failing, nan_inf, first_bad;
    double abs_err, rel_err, diff_sq, ref_sq, norm;
} check_t;

typedef struct {
    u50_rb_section_t s;
    const uint8_t *data;
    char name[U50_RB_NAME_BYTES + 1];
    const char *op;      /* shape_ops key */
    const char *why;     /* reason the section was rejected before any comparison */
    char in_sha[65];
    check_t ck;
    uint64_t k;          /* reduction length */
    int pass;
} sec_t;

static void fail_at(check_t *c, uint64_t i) {
    if (!c->failing++) c->first_bad = i;
}

static void cmp_exact(check_t *c, uint64_t i, uint64_t got, uint64_t want) {
    c->exact = 1;
    c->n++;
    if (got != want) fail_at(c, i);
}

static void cmp_f16(check_t *c, uint64_t i, uint16_t got, double ref) {
    double v = u50_oracle_f16_value(got), diff, mag;
    c->n++;
    if (!isfinite(v)) {
        c->nan_inf++;
        fail_at(c, i);
        return;
    }
    diff = fabs(v - ref);
    mag = fmax(fabs(ref), U50_GEN_TOL_REL_GUARD);
    c->abs_err = fmax(c->abs_err, diff);
    c->rel_err = fmax(c->rel_err, diff / mag);
    c->diff_sq += diff * diff;
    c->ref_sq += ref * ref;
    if (!(diff <= U50_GEN_TOL_FP32_ATOL + U50_GEN_TOL_FP32_RTOL * mag)) fail_at(c, i);
}

static uint16_t rd16(const uint8_t *p, uint64_t i) { return (uint16_t)(p[2u * i] | p[2u * i + 1u] << 8); }

static void sha_two(char out[65], const uint16_t *a, size_t na, const uint16_t *b, size_t nb) {
    char h[2][65], cat[129];
    u50_sha256_hex(a, na * 2u, h[0]);
    u50_sha256_hex(b, nb * 2u, h[1]);
    snprintf(cat, sizeof(cat), "%s%s", h[0], h[1]);
    u50_sha256_hex(cat, 128, out);
}

static double *f16_table(void) {
    double *t = (double *)malloc(65536u * sizeof(double));
    for (unsigned i = 0; t && i < 65536u; i++) t[i] = u50_oracle_f16_value((uint16_t)i);
    return t;
}

/* C[M][N] = A[M][K] * B[K][N] in FP64, blocked so that the B block stays in the L2 cache */
static double *ref_gemm(const double *f16, const uint16_t *A, const uint16_t *B, size_t M, size_t N, size_t K) {
    enum { KB = 256, JB = 512 };
    double *C = (double *)calloc(M * N, sizeof(double)), *b = (double *)malloc((size_t)KB * JB * sizeof(double));
    if (!C || !b) {
        free(C);
        free(b);
        return NULL;
    }
    for (size_t k0 = 0; k0 < K; k0 += KB)
        for (size_t j0 = 0; j0 < N; j0 += JB) {
            const size_t kn = K - k0 < KB ? K - k0 : KB, jn = N - j0 < JB ? N - j0 : JB;
            for (size_t k = 0; k < kn; k++)
                for (size_t j = 0; j < jn; j++) b[k * jn + j] = f16[B[(k0 + k) * N + j0 + j]];
            for (size_t i = 0; i < M; i++) {
                double *restrict c = C + i * N + j0;
                for (size_t k = 0; k < kn; k++) {
                    const double a = f16[A[i * K + k0 + k]];
                    const double *restrict bk = b + k * jn;
                    for (size_t j = 0; j < jn; j++) c[j] += a * bk[j];
                }
            }
        }
    free(b);
    return C;
}

static const char *check_gemm_values(sec_t *x, const uint16_t *A, const uint16_t *B, size_t M, size_t N, size_t K) {
    const char *why = NULL;
    double *f16 = f16_table(), *C = f16 && A && B ? ref_gemm(f16, A, B, M, N, K) : NULL;
    if (!C) why = "out of memory";
    else {
        sha_two(x->in_sha, A, M * K, B, K * N);
        for (size_t i = 0; i < M * N; i++) cmp_f16(&x->ck, i, rd16(x->data, i), C[i]);
    }
    free(C);
    free(f16);
    x->op = "gemm";
    x->k = K;
    return why;
}

static const char *check_gemm(sec_t *x) {
    const uint64_t *d = x->s.dims;
    if (d[0] != d[3] || d[1] != d[4] || d[2] != d[5]) return "sampled region: only a complete matrix is accepted";
    uint16_t *A = gen_f16(0, d[0] * d[2], U50_GEN_RANGE_GEMM_LO, U50_GEN_RANGE_GEMM_HI);
    uint16_t *B = gen_f16(d[0] * d[2], d[2] * d[1], U50_GEN_RANGE_GEMM_LO, U50_GEN_RANGE_GEMM_HI);
    const char *why = check_gemm_values(x, A, B, d[0], d[1], d[2]);
    free(A);
    free(B);
    return why;
}

static const char *check_attention(sec_t *x) {
    const size_t T = x->s.dims[0], H = x->s.dims[1], D = x->s.dims[2], n = T * H * D;
    const char *why = "out of memory";
    if (x->s.dims[4]) return "sampled query blocks: only a complete output is accepted";
    uint16_t *Q = gen_f16(0, 3u * n, U50_GEN_RANGE_ATTENTION_LO, U50_GEN_RANGE_ATTENTION_HI);
    double *f16 = f16_table(), *q = (double *)malloc(3u * T * D * sizeof(double)), *p = (double *)malloc(T * sizeof(double));
    double *o = (double *)malloc(D * sizeof(double));
    if (Q && f16 && q && p && o) {
        const double *k = q + T * D, *v = k + T * D, scale = 1.0 / sqrt((double)D);
        sha_two(x->in_sha, Q, n, Q + n, 2u * n);
        for (size_t h = 0; h < H; h++) {
            for (size_t m = 0; m < 3u; m++)
                for (size_t i = 0; i < T * D; i++) q[m * T * D + i] = f16[Q[m * n + h * T * D + i]];
            for (size_t i = 0; i < T; i++) {
                double mx = -INFINITY, sum = 0;
                for (size_t t = 0; t < T; t++) {
                    double s = 0;
                    for (size_t e = 0; e < D; e++) s += q[i * D + e] * k[t * D + e];
                    p[t] = s * scale;
                    mx = fmax(mx, p[t]);
                }
                memset(o, 0, D * sizeof(double));
                for (size_t t = 0; t < T; t++) {
                    p[t] = exp(p[t] - mx);
                    sum += p[t];
                    for (size_t e = 0; e < D; e++) o[e] += p[t] * v[t * D + e];
                }
                for (size_t e = 0; e < D; e++) {
                    const uint64_t at = (h * T + i) * D + e;
                    cmp_f16(&x->ck, at, rd16(x->data, at), o[e] / sum);
                }
            }
        }
        why = NULL;
    }
    free(Q);
    free(f16);
    free(q);
    free(p);
    free(o);
    x->op = "attention";
    x->k = T > D ? T : D;
    return why;
}

/* dense layer on the attention output the guest exported: its input is the guest's own section, already checked */
static const char *check_layer(sec_t *x, const sec_t *all, size_t self) {
    const uint64_t T = x->s.dims[0], W = x->s.dims[1], N = x->s.dims[2], src = x->s.dims[3];
    if (src >= self || all[src].s.kind != U50_RB_ATTENTION_FP16) return "input section is not an earlier attention output";
    const sec_t *a = &all[src];
    const uint64_t H = a->s.dims[1], D = a->s.dims[2];
    if (a->s.dims[0] != T || H * D != W) return "shape differs from the attention output it uses";
    if (!a->pass) return "the attention output it uses failed";
    uint16_t *A = (uint16_t *)malloc(T * W * 2u), *B = gen_f16(0, W * N, U50_GEN_RANGE_GEMM_LO, U50_GEN_RANGE_GEMM_HI);
    if (A)
        for (uint64_t h = 0; h < H; h++)
            for (uint64_t t = 0; t < T; t++)
                for (uint64_t e = 0; e < D; e++) A[t * W + h * D + e] = rd16(a->data, (h * T + t) * D + e);
    const char *why = check_gemm_values(x, A, B, T, N, W);
    free(A);
    free(B);
    return why;
}

static const char *check_fma(sec_t *x) {
    const uint64_t n = x->s.dims[0];
    for (uint64_t op = 0; op < U50_FMA_OPS; op++)
        for (uint64_t i = 0; i < n; i++) {
            const uint16_t want = u50_oracle_fma16((unsigned)op, (uint16_t)stream(3u * i), (uint16_t)stream(3u * i + 1u),
                                                   (uint16_t)stream(3u * i + 2u));
            cmp_exact(&x->ck, op * n + i, rd16(x->data, op * n + i), want);
        }
    x->op = "elementwise";
    return NULL;
}

static uint64_t bits_of(double d) {
    uint64_t u;
    memcpy(&u, &d, 8);
    return u;
}

static const char *check_scalar(sec_t *x) {
    for (uint64_t i = 0; i < x->s.dims[0]; i++) {
        const uint64_t a = stream(2u * i), b = stream(2u * i + 1u), y = b >> 40;
        const int64_t sa = (int32_t)a, sb = (int32_t)b;
        uint64_t want;
        switch (i % U50_SCALAR_OPS) {
        case U50_SCALAR_ADD: want = a + b; break;
        case U50_SCALAR_SUB: want = a - b; break;
        case U50_SCALAR_MUL: want = a * b; break;
        case U50_SCALAR_MULHU: want = (uint64_t)((u128)a * b >> 64); break;
        case U50_SCALAR_DIVU: want = y ? a / y : ~0ull; break;
        case U50_SCALAR_REMU: want = y ? a % y : a; break;
        case U50_SCALAR_FMADD_D: want = bits_of((double)(sa * sb + sa)); break; /* exact in int64, rounded once */
        default: want = bits_of((double)sa / (double)(llabs(sb) + 1)); break;
        }
        cmp_exact(&x->ck, i, u50_rd64le(x->data + 8u * i), want);
    }
    x->op = "elementwise";
    return NULL;
}

static const char *check_copy(sec_t *x) {
    for (uint64_t i = 0; i < x->s.dims[0]; i++) cmp_exact(&x->ck, i, u50_rd64le(x->data + 8u * i), stream(x->s.dims[1] + i));
    x->op = "data_movement";
    return NULL;
}

static const char *check_vec(sec_t *x, uint32_t vlen_bits) {
    const uint64_t n = x->s.dims[0], m = vlen_bits / 32u;
    for (uint64_t op = 0; op < U50_VEC_CASES; op++)
        for (uint64_t i = 0; i < n; i++) {
            const uint64_t s = stream(i), rev = stream(n - 1u - i);
            const uint32_t a = (uint32_t)s, b = (uint32_t)(s >> 32), old = ~a;
            uint32_t want = a + b;
            switch (op) {
            case U50_VEC_MASKED: want = a < b ? a + b : old; break;
            case U50_VEC_TAIL: want = i % m < m / 2u + 1u ? a + b : old; break;
            case U50_VEC_STRIDED: want = b; break;
            case U50_VEC_INDEXED: want = (uint32_t)rev; break;
            case U50_VEC_SCATTER: want = (uint32_t)(rev >> 32); break;
            case U50_VEC_MSTORE: want = a < b ? a : old; break;
            default: break;
            }
            cmp_exact(&x->ck, op * n + i, u50_rd32le(x->data + 4u * (op * n + i)), want);
        }
    x->op = "elementwise";
    return NULL;
}

static uint8_t stream_byte(uint64_t i) { return (uint8_t)(stream(i / 8u) >> (8u * (i % 8u))); }

static const char *check_vstart(sec_t *x, uint32_t vlen_bits) {
    const uint64_t n = x->s.dims[0], vlenb = vlen_bits / 8u, group = 8u * vlenb;
    if (n % (group * U50_VSTART_GROUPS)) return "not a whole number of register groups";
    for (uint64_t e = 0; e < 4u; e++) {
        for (uint64_t i = 0; i < n; i++) {
            const uint64_t g = i / group, at = i % group, k = at >> e; /* element k of group g */
            const uint8_t s = stream_byte(i), mask = stream_byte(g * group + k / 8u);
            const int active = at >= U50_VSTART_BYTE(g, vlenb) + ((uint64_t)U50_VSTART_ELEM << e) &&
                               (g % U50_VSTART_GROUPS < 2u || (mask >> (k % 8u) & 1u));
            cmp_exact(&x->ck, e * n + i, x->data[e * n + i], active ? s : (uint8_t)~s);
        }
    }
    x->op = "data_movement";
    return NULL;
}

/* U50-V09b: stores that restart at a register after the first of a group, most of them inside a 64-byte store beat */
static const char *check_vstart_beat(sec_t *x, uint32_t vlen_bits) {
    const uint64_t vlenb = vlen_bits / 8u, slot = 8u * vlenb;
    uint64_t c = 0;
    if (vlenb > U50_BEAT_MAX_VLENB) return "at this VLEN no register comes after the first of a 64-byte store beat";
    if (x->s.dims[1] != slot) return "a slot is not eight registers";
    for (unsigned op = 0; op < U50_BEAT_OPS; op++)
        for (unsigned e = 0; e < 4u; e++)
            for (unsigned lm = op == U50_BEAT_UNIT ? 1u : 3u; lm <= 3u; lm++)
                for (unsigned q = 1; q < 1u << lm; q++)
                    for (unsigned v = 0; v < 4u; v++) {
                        const uint64_t m = vlenb >> e, at = c * slot;
                        const uint64_t first = q * m + (v & 1u), end = (m << lm) - (v & 1u ? m / 4u : 0u);
                        if (op != U50_BEAT_UNIT && v != q % 4u) continue;
                        for (uint64_t i = 0; i < slot; i++) {
                            const uint64_t k = i >> e;
                            const uint8_t s = stream_byte(at + i);
                            const int active = k >= first && k < end && (!(v & 2u) || (stream_byte(at + k / 8u) >> (k % 8u) & 1u));
                            cmp_exact(&x->ck, at + i, x->data[at + i], active ? s : (uint8_t)~s);
                        }
                        c++;
                    }
    x->op = "data_movement";
    return c == x->s.dims[0] ? NULL : "not the cases of this kind";
}

/* bytes a section of this kind and shape has; 0 for a shape that is not acceptable */
static uint64_t shape_bytes(const u50_rb_section_t *s) {
    const uint64_t *d = s->dims, cap = 1ull << 20;
    unsigned used = s->kind == U50_RB_GEMM_FP16 ? 3u : s->kind == U50_RB_ATTENTION_FP16 || s->kind == U50_RB_LAYER_FP16 ? 3u : 1u;
    for (unsigned i = 0; i < used; i++)
        if (d[i] == 0 || d[i] > cap) return 0;
    switch (s->kind) {
    case U50_RB_GEMM_FP16: return d[0] * d[2] > 1ull << 28 || d[1] * d[2] > 1ull << 28 ? 0 : 2u * d[0] * d[1];
    case U50_RB_ATTENTION_FP16: return d[0] * d[1] > cap || d[2] > 4096u ? 0 : 2u * d[0] * d[1] * d[2];
    case U50_RB_FP16_FMA: return d[1] == U50_FMA_OPS ? 2u * d[0] * d[1] : 0;
    case U50_RB_SCALAR_U64: return 8u * d[0];
    case U50_RB_COPY_U64: return d[1] <= 1ull << 32 ? 8u * d[0] : 0;
    case U50_RB_VEC_U32: return d[1] == U50_VEC_CASES ? 4u * d[0] * d[1] : 0;
    case U50_RB_VSTART: return 4u * d[0];
    case U50_RB_LAYER_FP16: return 2u * d[0] * d[2];
    case U50_RB_VSTART_BEAT: return d[0] == U50_BEAT_CASES && d[1] <= 8u * U50_BEAT_MAX_VLENB ? d[0] * d[1] : 0;
    default: return 0;
    }
}

/* "gemm_W1" matches gemm_W1 and gemm_W1_RVV_CF_C, not gemm_W10 */
static int name_matches(const char *name, const char *want, size_t n) {
    return strncmp(name, want, n) == 0 && (name[n] == 0 || name[n] == '_');
}

static u50_json_t *shape_json(const sec_t *x) {
    u50_json_t *o = u50_jobj(), *d = u50_jobj();
    const uint64_t *v = x->s.dims;
    u50_jset(o, "op", u50_jstr(x->op ? x->op : "data_movement"));
    if (x->s.kind == U50_RB_GEMM_FP16 || x->s.kind == U50_RB_LAYER_FP16) {
        const int layer = x->s.kind == U50_RB_LAYER_FP16;
        u50_jset(d, "M", u50_jint((int64_t)v[0]));
        u50_jset(d, "N", u50_jint((int64_t)v[layer ? 2 : 1]));
        u50_jset(d, "K", u50_jint((int64_t)v[layer ? 1 : 2]));
    } else if (x->s.kind == U50_RB_ATTENTION_FP16) {
        u50_jset(d, "tokens", u50_jint((int64_t)v[0]));
        u50_jset(d, "heads", u50_jint((int64_t)v[1]));
        u50_jset(d, "head_dim", u50_jint((int64_t)v[2]));
    } else {
        u50_jset(d, "elements", u50_jint((int64_t)(x->s.bytes / x->s.elem_bytes)));
    }
    u50_jset(o, "dims", d);
    return o;
}

static u50_json_t *section_json(const sec_t *x) {
    const check_t *c = &x->ck;
    char sha[65];
    u50_json_t *o = u50_jobj();
    u50_jset(o, "name", u50_jstr(x->name));
    u50_jset(o, "shape", shape_json(x));
    u50_jset(o, "bytes", u50_jint((int64_t)x->s.bytes));
    if (x->data) u50_sha256_hex(x->data, x->s.bytes, sha);
    u50_jset(o, "output_sha256", u50_jstr(x->data ? sha : NULL));
    u50_jset(o, "input_sha256", u50_jstr(x->in_sha[0] ? x->in_sha : NULL));
    u50_jset(o, "policy", u50_jstr(c->exact ? U50_GEN_TOL_EXACT_NAME : U50_GEN_TOL_FP32_NAME));
    u50_jset(o, "checked", u50_jint((int64_t)c->n));
    u50_jset(o, "failing_elements", u50_jint((int64_t)c->failing));
    u50_jset(o, "first_failing_element", c->failing ? u50_jint((int64_t)c->first_bad) : u50_jnull());
    u50_jset(o, "nan_inf_count", u50_jint((int64_t)c->nan_inf));
    u50_jset(o, "abs_err", u50_jnum(c->abs_err));
    u50_jset(o, "rel_err", u50_jnum(c->rel_err));
    u50_jset(o, "norm_error", u50_jnum(c->norm));
    u50_jset(o, "verdict", u50_jstr(x->pass ? "PASS" : "FAIL"));
    u50_jset(o, "rejected", u50_jstr(x->why));
    return o;
}

/* layout checks that need no arithmetic; fills x->s, x->name, x->data */
static const char *open_section(const u50_oracle_in_t *in, const u50_rb_header_t *h, size_t i, uint64_t *next, sec_t *x) {
    memcpy(&x->s, in->image + sizeof(*h) + i * sizeof(x->s), sizeof(x->s));
    memcpy(x->name, x->s.name, U50_RB_NAME_BYTES);
    x->name[U50_RB_NAME_BYTES] = 0;
    for (char *p = x->name; *p; p++)
        if (*p < 0x21 || *p > 0x7E || *p == '"' || *p == '\\') *p = '?';
    if (!x->name[0] || strlen(x->name) >= U50_RB_NAME_BYTES) return "bad section name";
    if (x->s.offset < *next || x->s.offset % U50_RB_ALIGN || x->s.offset > h->total_bytes ||
        x->s.bytes > h->total_bytes - x->s.offset)
        return "section outside the image or overlapping its predecessor";
    static const uint8_t elem[] = {0, 2, 2, 2, 8, 8, 4, 1, 2, 1};
    if (x->s.kind == 0 || x->s.kind >= sizeof(elem) || x->s.elem_bytes != elem[x->s.kind]) return "unknown section kind or element size";
    if (shape_bytes(&x->s) != x->s.bytes || x->s.bytes == 0) return "size does not match the shape";
    *next = x->s.offset + x->s.bytes;
    x->data = in->image + x->s.offset;
    return NULL;
}

static const char *header_error(const u50_oracle_in_t *in, const u50_rb_header_t *h) {
    if (in->bytes < U50_RB_PAGE_BYTES) return "result shorter than its header page";
    if (h->magic != U50_RB_MAGIC) return "no result image: the guest wrote nothing or into another buffer";
    if (h->version != U50_RB_VERSION) return "unknown result image version";
    if (h->state != U50_RB_STATE_COMPLETE) return "result image was never completed";
    if (h->dropped) return "sections did not fit into the result buffer";
    if (h->sections == 0 || h->sections > U50_RB_MAX_SECTIONS) return "bad section count";
    if (h->total_bytes > in->bytes || h->total_bytes < U50_RB_PAGE_BYTES) return "result image longer than the downloaded buffer";
    if (h->seed != U50_RB_SEED) return "result image of another input seed";
    if (h->vlen_bits < 128u || h->vlen_bits > 2048u || (h->vlen_bits & (h->vlen_bits - 1u))) return "bad VLEN in the result image";
    if (in->vlen_bits && h->vlen_bits != in->vlen_bits) return "result image of another VLEN";
    if (in->variant >= 0 && h->variant != (uint32_t)in->variant) return "result image of the other variant (BL / CF)";
    return NULL;
}

int u50_oracle_check(const u50_oracle_in_t *in, u50_json_t **report) {
    u50_rb_header_t h;
    sec_t *sec = NULL;
    const sec_t *lead = NULL; /* section that stands for the run in the receipt: longest reduction, then most elements */
    char err[256] = {0}, sha[65], cat[U50_RB_MAX_SECTIONS * 64u + 1u];
    size_t n = 0, ncat = 0;
    uint64_t next = U50_RB_PAGE_BYTES, failing = 0, nan_inf = 0;
    double norm = 0;
    int pass = 1, loose = 0;
    u50_json_t *r = u50_jobj(), *list = u50_jarr(), *cor = u50_jobj(), *wl = u50_jobj(), *sums = u50_jobj();

    memset(&h, 0, sizeof(h));
    if (in->bytes >= sizeof(h)) memcpy(&h, in->image, sizeof(h));
    const char *bad = header_error(in, &h);
    if (bad) u50_strlcpy(err, bad, sizeof(err));
    else if (!in->require || !*in->require) u50_strlcpy(err, "no required section was named", sizeof(err));
    if (!bad) {
        n = h.sections;
        sec = (sec_t *)calloc(n, sizeof(*sec));
        if (!sec) n = 0, u50_strlcpy(err, "out of memory", sizeof(err));
    }
    for (size_t i = 0; i < n; i++) {
        sec_t *x = &sec[i];
        x->why = open_section(in, &h, i, &next, x);
        for (size_t j = 0; j < i && !x->why; j++)
            if (!strcmp(sec[j].name, x->name)) x->why = "duplicate section name";
        if (!x->why) {
            switch (x->s.kind) {
            case U50_RB_GEMM_FP16: x->why = check_gemm(x); break;
            case U50_RB_ATTENTION_FP16: x->why = check_attention(x); break;
            case U50_RB_LAYER_FP16: x->why = check_layer(x, sec, i); break;
            case U50_RB_FP16_FMA: x->why = check_fma(x); break;
            case U50_RB_SCALAR_U64: x->why = check_scalar(x); break;
            case U50_RB_COPY_U64: x->why = check_copy(x); break;
            case U50_RB_VEC_U32: x->why = check_vec(x, h.vlen_bits); break;
            case U50_RB_VSTART_BEAT: x->why = check_vstart_beat(x, h.vlen_bits); break;
            default: x->why = check_vstart(x, h.vlen_bits); break;
            }
        }
        check_t *c = &x->ck;
        c->norm = sqrt(c->diff_sq) / fmax(sqrt(c->ref_sq), U50_GEN_TOL_REL_GUARD);
        x->pass = !x->why && c->n && !c->failing && !c->nan_inf && (c->exact || c->norm <= U50_GEN_TOL_FP32_FROB_MAX);
        pass &= x->pass;
        failing += c->failing;
        nan_inf += c->nan_inf;
        norm = fmax(norm, c->norm);
        if (!x->why && !c->exact) loose = 1;
        if (!lead || x->k > lead->k || (x->k == lead->k && c->n > lead->ck.n)) lead = x;
        if (x->in_sha[0]) memcpy(cat + ncat, x->in_sha, 64), ncat += 64;
        if (x->why && !err[0]) snprintf(err, sizeof(err), "section %s: %s", x->name, x->why);
        u50_jpush(list, section_json(x));
    }
    for (const char *p = in->require; !bad && p && *p;) {
        const size_t len = strcspn(p, ",");
        int found = 0;
        for (size_t i = 0; i < n; i++) found |= len && name_matches(sec[i].name, p, len);
        if (!found && !err[0]) snprintf(err, sizeof(err), "required section %.*s is missing", (int)(len < 100 ? len : 100), p);
        p += len;
        if (*p) p++;
    }
    pass = pass && n && !err[0];

    u50_jset(cor, "oracle", u50_jstr("independent host oracle (host/src/u50_oracle.c): operands regenerated from the seed, FP64 "
                                     "GEMM / attention references, exact integer FP16 and 64-bit references"));
    u50_jset(cor, "tolerances", u50_jstr(loose ? U50_GEN_TOL_FP32_NAME : U50_GEN_TOL_EXACT_NAME));
    u50_jset(cor, "atol", u50_jnum(loose ? U50_GEN_TOL_FP32_ATOL : U50_GEN_TOL_EXACT_ATOL));
    u50_jset(cor, "rtol", u50_jnum(loose ? U50_GEN_TOL_FP32_RTOL : U50_GEN_TOL_EXACT_RTOL));
    u50_jset(cor, "norm_error", n ? u50_jnum(norm) : u50_jnull());
    if (lead && lead->k) u50_jset(cor, "k", u50_jint((int64_t)lead->k));
    u50_jset(cor, "failing_elements", u50_jint((int64_t)failing));
    u50_jset(cor, "nan_inf_count", u50_jint((int64_t)nan_inf));
    if (!bad) {
        u50_sha256_hex(in->image, h.total_bytes, sha);
        u50_jset(sums, "output_sha256", u50_jstr(sha));
        u50_jset(sums, "output_bytes", u50_jint((int64_t)h.total_bytes));
        u50_jset(wl, "output_sha256", u50_jstr(sha));
    }
    u50_jset(cor, "checksums", sums);
    u50_jset(cor, "verdict", u50_jstr(pass ? "PASS" : "FAIL"));
    if (lead) {
        u50_jset(wl, "shape", shape_json(lead));
        u50_jset(wl, "layout", u50_jstr("row-major, dense sections of the CFRB result image"));
        u50_jset(wl, "precision", u50_jstr(loose || lead->s.kind == U50_RB_FP16_FMA ? "FP16" : "raw bits"));
    }
    u50_jset(wl, "seed", u50_jint((int64_t)U50_RB_SEED));
    if (ncat == 64u) cat[64] = 0, u50_jset(wl, "input_sha256", u50_jstr(cat));
    else if (n) { /* several or purely raw operands: the digest of the operand digests, or of the seed */
        char seed[32];
        snprintf(seed, sizeof(seed), "seed 0x%llx", (unsigned long long)U50_RB_SEED);
        if (ncat) u50_sha256_hex(cat, ncat, sha);
        else u50_sha256_hex(seed, strlen(seed), sha);
        u50_jset(wl, "input_sha256", u50_jstr(sha));
    }
    u50_jset(r, "correctness", cor);
    u50_jset(r, "workload", wl);
    u50_jset(r, "vlen_bits", bad ? u50_jnull() : u50_jint(h.vlen_bits));
    u50_jset(r, "variant", bad ? u50_jnull() : u50_jstr(h.variant ? "CF" : "BL"));
    u50_jset(r, "required", u50_jstr(in->require));
    u50_jset(r, "sections", list);
    u50_jset(r, "error", u50_jstr(err[0] ? err : NULL));
    free(sec);
    *report = r;
    return pass;
}
