#!/usr/bin/env python3
"""Phase-2 RTL GEMM / attention workloads (BENCHMARK_PERF_SPEC.md section 2, CD-012) for the RTL images.

Single source for the image build (generated input headers) and the numerical checker (scripts/p2numeric.py):

* GEMM W1-W7: the true shapes of sw/kernels/cf_workloads.h (parsed, never restated) reduced to the rtl_sim
  sampled ROI exactly as sw/apps/gemm_bench.c gemm_roi() does - the workload scaled by the smallest power-of-two
  divisor d with (M/d)(N/d)(K/d) <= ROI_MACS, aspect-proportional, on the TRUE lda/ldb/ldc strides, tiled
  independently for its own shape (so distinct workloads keep distinct shapes, CD-012).  Input values are the
  top-left corner of the full workload's canonical stream (A at row*K + col, B at M*K + row*N + col), as in
  gemm_bench.
* Attention: the canonical configurations of sw/kernels/cf_workloads.h CF_ATTN_CONFIGS (parsed) that ATTN_RTL
  samples for rtl_sim: query-block sampling (`qblocks` blocks of `br` rows spread over T, every K/V block streamed
  or pinned for each), Q/K/V from the canonical attention stream (cforacle.numerics.attention_inputs layout).
  CD-012: at T >= 2048 the K/V bytes of a head exceed the normal L2 left beside the SPM partition and >= 2 query
  blocks reuse them (self_test checks both).

The canonical stream is the SplitMix64 counter stream of cforacle.numerics.gen_fp16 / sw cf_gen_f16: element i is
mix(seed + (i + 1) * gamma); stream_at() computes it directly and self_test() checks it against gen_fp16."""
import json
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import p2lib  # noqa: E402

sys.path.insert(0, os.path.join(p2lib.ROOT, "tests", "oracle"))
from cforacle import numerics  # noqa: E402

GAMMA = 0x9E3779B97F4A7C15
MASK64 = (1 << 64) - 1
ROI_MACS = 1 << 18                    # rtl_sim sampled-ROI MAC budget (gemm_bench CF_GEMM_ROI_MACS)
ROI_MACS_MIN = 1 << 16                # gemm_bench CF_GEMM_ROI_MACS_MIN
GEMM_SPM_WAYS = 2                     # gemm_bench CF_SPM_WAYS (the CF/2 profile)
# rtl_sim sampling of the canonical attention configurations: br = 8 query rows per block (the kernel's query tile
# at rtl_sim: the smallest legal tile, attention_fp16.c geometry() needs br % CF_UKR_MR == 0 with CF_UKR_MR = 8;
# CF_ATTN_BR_DEFAULT = 64 on the board), qblocks = 2 blocks (the full 512 KiB K/V of the head reused once)
ATTN_RTL = {"A2048": dict(br=8, qblocks=2)}


def _sw(path):
    return open(os.path.join(p2lib.ROOT, "sw", path)).read()


def seed():
    """CF_SEED of the SW applications (sw/apps/cf_app.h)."""
    return int(re.search(r"#define\s+CF_SEED\s+(0x[0-9A-Fa-f]+)", _sw("apps/cf_app.h")).group(1), 16)


def gemm_workloads():
    """[(id, operator, M, K, N)] from sw/kernels/cf_workloads.h CF_GEMM_WORKLOADS."""
    txt = _sw("kernels/cf_workloads.h")
    body = txt[txt.index("#define CF_GEMM_WORKLOADS"):txt.index("#define CF_ATTN_CONFIGS")]
    rows = re.findall(r'X\((W\d), "([^"]*)", (\d+), (\d+), (\d+)\)', body)
    if [r[0] for r in rows] != ["W%d" % i for i in range(1, 8)]:
        raise RuntimeError("cf_workloads.h: unexpected W1-W7 table %s" % rows)
    return [(r[0], r[1], int(r[2]), int(r[3]), int(r[4])) for r in rows]


def gemm_roi(M, N, K, budget=ROI_MACS):
    """sw/apps/gemm_bench.c gemm_roi(): (M_roi, N_roi, K_roi, divisor)."""
    budget = max(budget, ROI_MACS_MIN)
    d, m, n, k = 1, M, N, K
    while m * n * k > budget:
        d *= 2
        m, n, k = max(M // d, 1), max(N // d, 1), max(K // d, 1)
    return m, n, k, d


def stream_at(sd, index, lo, hi):
    """FP16 bits of element `index` of the canonical stream (cf_gen_f16 / numerics.gen_fp16)."""
    _, z = numerics.splitmix64((sd + index * GAMMA) & MASK64)
    return numerics.float_to_fp16(lo + (hi - lo) * ((z >> 11) * 2.0 ** -53))


def gemm_case(wid):
    for w in gemm_workloads():
        if w[0] == wid:
            _, op, M, K, N = w
            m, n, k, d = gemm_roi(M, N, K)
            return dict(id=wid, operator=op, M=M, N=N, K=K, roi=dict(M=m, N=n, K=k, divisor=d),
                        lda=K, ldb=N, ldc=N, seed=seed(), spm_ways=GEMM_SPM_WAYS, roi_macs=ROI_MACS)
    raise KeyError(wid)


def gemm_inputs(c):
    """Dense ROI operands (A[m][k], B[k][n] FP16 bits) taken from the full workload's stream."""
    lo, hi = numerics.input_range("gemm")
    r, sd = c["roi"], c["seed"]
    A = [stream_at(sd, i * c["K"] + p, lo, hi) for i in range(r["M"]) for p in range(r["K"])]
    B = [stream_at(sd, c["M"] * c["K"] + p * c["N"] + j, lo, hi) for p in range(r["K"]) for j in range(r["N"])]
    return A, B


def attn_workloads():
    """[(id, tokens, heads, head_dim)] from sw/kernels/cf_workloads.h CF_ATTN_CONFIGS."""
    txt = _sw("kernels/cf_workloads.h")
    body = txt[txt.index("#define CF_ATTN_CONFIGS"):]
    rows = re.findall(r"X\((A\w+), (\d+), (\d+), (\d+)\)", body)
    if not rows:
        raise RuntimeError("cf_workloads.h: no CF_ATTN_CONFIGS rows")
    return [(r[0], int(r[1]), int(r[2]), int(r[3])) for r in rows]


def kernel_param(name):
    """An unsigned #define of sw/kernels/cf_kernels.h (e.g. CF_ATTN_DEFAULT_SPM_WAYS)."""
    m = re.search(r"#define\s+%s\s+(\d+)u?\b" % name, _sw("kernels/cf_kernels.h"))
    if not m:
        raise RuntimeError("cf_kernels.h: no %s" % name)
    return int(m.group(1))


def attn_case(wid):
    cfg = {a[0]: a for a in attn_workloads()}
    if wid not in cfg or wid not in ATTN_RTL:
        raise KeyError(wid)
    _, T, H, d = cfg[wid]
    with open(os.path.join(p2lib.ROOT, "contracts", "interface_registry.json")) as f:
        geo = json.load(f)["spm"]["geometry"]
    c = dict(id=wid, tokens=T, heads=H, head_dim=d, spm_ways=kernel_param("CF_ATTN_DEFAULT_SPM_WAYS"), **ATTN_RTL[wid])
    c["kv_bytes_per_head"] = 2 * T * d * 2            # K and V, FP16
    c["normal_l2_bytes"] = (geo["l2_ways"] - c["spm_ways"]) * geo["way_bytes"]
    c["seed"] = seed()
    # query-block sampling of tests/cf_attn.c row_selected() (cf_attn_args qb_first = 0, qb_step = nqb / qblocks)
    nqb = -(-c["tokens"] // c["br"])
    step = max(nqb // c["qblocks"], 1)
    c["rows"] = [i for i in range(c["tokens"]) if c["qblocks"] >= nqb or
                 ((i // c["br"]) % step == 0 and (i // c["br"]) // step < c["qblocks"])]
    return c


def attn_inputs(c):
    return numerics.attention_inputs(c["seed"], c["tokens"], c["heads"], c["head_dim"])


def _c_array(name, vals):
    out = ["static const uint16_t %s[%d] __attribute__((aligned(64))) = {" % (name, max(len(vals), 1))]
    for i in range(0, len(vals), 16):
        out.append("  " + ", ".join("0x%04x" % v for v in vals[i:i + 16]) + ",")
    out.append("};")
    return "\n".join(out)


def emit_header(kind, wid, path):
    """Generated input header of one image (included by tests/cf_gemm.c / tests/cf_attn.c)."""
    lines = ["/* generated by experiments/phase2_cf_rtl/scripts/p2workloads.py - do not edit */", "#include <stdint.h>"]
    if kind == "gemm":
        c = gemm_case(wid)
        A, B = gemm_inputs(c)
        r = c["roi"]
        lines += ['#define WL_ID "%s"' % wid, "#define WL_M %d" % c["M"], "#define WL_N %d" % c["N"],
                  "#define WL_K %d" % c["K"], "#define WL_RM %d" % r["M"], "#define WL_RN %d" % r["N"],
                  "#define WL_RK %d" % r["K"], "#define WL_DIV %d" % r["divisor"],
                  "#define WL_SPM_WAYS %d" % c["spm_ways"], _c_array("wl_A", A), _c_array("wl_B", B)]
    else:
        c = attn_case(wid)
        Q, K, V = attn_inputs(c)
        lines += ['#define WL_ID "%s"' % c["id"], "#define WL_T %d" % c["tokens"], "#define WL_H %d" % c["heads"],
                  "#define WL_D %d" % c["head_dim"], "#define WL_BR %d" % c["br"],
                  "#define WL_QBLOCKS %d" % c["qblocks"], "#define WL_SPM_WAYS %d" % c["spm_ways"],
                  _c_array("wl_Q", Q), _c_array("wl_K", K), _c_array("wl_V", V)]
    with open(path, "w") as f:
        f.write("\n".join(lines) + "\n")


def self_test():
    lo, hi = numerics.input_range("gemm")
    ref = numerics.gen_fp16(seed(), 300, lo, hi)
    assert [stream_at(seed(), i, lo, hi) for i in range(300)] == ref, "stream_at != numerics.gen_fp16"
    shapes = {}
    for w in gemm_workloads():
        r = gemm_roi(w[2], w[4], w[3])
        assert r[:3] not in shapes.values(), "CD-012: %s collapses onto %s" % (w[0], shapes)
        shapes[w[0]] = r[:3]
    for wid in ATTN_RTL:
        c = attn_case(wid)
        if c["tokens"] >= 2048:
            assert c["kv_bytes_per_head"] > c["normal_l2_bytes"] and c["qblocks"] >= 2, \
                "CD-012: %s K/V reuse does not exceed the normal L2 (%s)" % (wid, c)
        shapes[wid] = (c["tokens"], c["heads"], c["head_dim"])
    return shapes


if __name__ == "__main__":
    if len(sys.argv) == 4 and sys.argv[1] in ("gemm", "attention"):
        emit_header(sys.argv[1], sys.argv[2], sys.argv[3])
    elif len(sys.argv) == 2 and sys.argv[1] == "selftest":
        for k, v in self_test().items():
            print(k, "ROI M,N,K =", v)
    else:
        sys.exit("usage: p2workloads.py gemm <Wn> <out.h> | attention <id> <out.h> | selftest")
