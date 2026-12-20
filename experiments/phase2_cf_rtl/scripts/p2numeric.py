#!/usr/bin/env python3
"""Numerical oracle of the Phase-2 GEMM / attention RTL images (tests/cf_gemm.c, tests/cf_attn.c).

Every CF_REC_WORKLOAD record of a run (one per kernel invocation: mode RVV_BL / RVV_CF, unfused / fused attention)
carries the image's shape / tiling / kernel-statistics words and every computed output element (FP16 bits).  This
module regenerates the image's inputs from scripts/p2workloads.py (the same generator the image header came from),
computes the independent FP64 reference (cforacle.numerics.gemm_ref / attention_ref) and judges each record under
the registry SW-009 policy (numerics.policy_for_shape; the kernels accumulate in FP32, vfwmacc, one narrowing), and
checks
  * the record set and the shape words against the catalog workload (a stale image cannot pass),
  * kernel return codes and the stray-write counts the image measured,
  * RVV_BL == RVV_CF bitwise within a CF run (SIM-T11: identical operation order),
  * the image's own P1_CHECKs (REC_CASE check / failure counts),
  * the CacheFlex counter rule (registry cf_counter_rule): CF runs spm_reads + spm_writes + spm_bridge_ops > 0, BL
    runs (Phase-1 BL simulator, no CacheFlex hardware) all zero; an `idle` image (V-018: BL build on the CacheFlex
    simulator) reports every CacheFlex counter and all are zero.
pair() compares the BL simulator's RVV_BL outputs with the CF simulator's RVV_BL and RVV_CF outputs (bitwise)."""
import functools
import math
import operator
import os
import re
import struct
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import p2lib  # noqa: E402
import p2workloads  # noqa: E402
from p2workloads import numerics  # noqa: E402
from cfcheck import REC_CASE  # noqa: E402


def _defines(path, names):
    txt = open(path).read()
    out = {}
    for n in names:
        m = re.search(r"#define\s+%s\s+(0x[0-9A-Fa-f]+|\d+)u?\b" % n, txt)
        if not m:
            raise RuntimeError("%s: no #define %s" % (path, n))
        out[n] = int(m.group(1), 0)
    return out


_P = _defines(os.path.join(p2lib.ROOT, "experiments", "phase2_cf_rtl", "tests", "common", "cf_sw_platform.h"),
              ["CF_REC_WORKLOAD", "CF_WL_GEMM", "CF_WL_ATTN", "CF_WL_INFO_WORDS"])
_A = _defines(os.path.join(p2lib.ROOT, "sw", "kernels", "cf_kernels.h"), ["CF_ALGO_RVV_BL", "CF_ALGO_RVV_CF"])
REC_WORKLOAD, WL_GEMM, WL_ATTN, INFO_WORDS = (_P[k] for k in ("CF_REC_WORKLOAD", "CF_WL_GEMM", "CF_WL_ATTN",
                                                                "CF_WL_INFO_WORDS"))
MODE_NAME = {_A["CF_ALGO_RVV_BL"]: "RVV_BL", _A["CF_ALGO_RVV_CF"]: "RVV_CF"}
ATTN_NAME = {0: "UNFUSED_ATTN", 1: "FUSED_FLASH_ATTN"}

# info-word layouts of the records (the `info` arrays of tests/cf_gemm.c / tests/cf_attn.c, in order)
GEMM_INFO = ["M", "N", "K", "RM", "RN", "RK", "DIV", "lda", "ldb", "ldc", "mc", "nc", "kc", "mr", "nr",
             "spm_ways_used", "cyc_total", "cyc_pack_a", "cyc_stage_b", "blocks", "ukr_calls", "a_pack_elems",
             "b_pack_rows", "b_stage_rows_vec", "b_stage_slots_bridge", "fences", "vlenb"]
ATTN_INFO = ["T", "H", "d", "BR", "QBLOCKS", "NSEL", "br", "bc", "kv_blocks", "pinned_blocks", "pinned_block_uses",
             "streamed_block_uses", "bridge_slots", "ukr_calls", "fences", "cyc_total", "cyc_pack", "cyc_stage",
             "kv_bytes_per_head", "spm_bytes", "spm_ways_used", "vlenb"]


def records(run):
    """[dict(kind, mode, fused, rc, cycles, instret, stray, info, bits)] of a run's result buffer, plus the
    image self-check totals (checks, failures) of its last case boundary."""
    hdr, recs = p2lib.parse_outbuf(run["dump"])
    out, checks = [], (0, 0)
    for rid, meta, data in recs:
        if rid == REC_CASE:
            checks = (meta[1], meta[2])
        if rid != REC_WORKLOAD:
            continue
        kind = meta[0] & 0xFF
        names = GEMM_INFO if kind == WL_GEMM else ATTN_INFO
        words = struct.unpack_from("<%dQ" % INFO_WORDS, data, 0)
        nout = (len(data) - 8 * INFO_WORDS) // 2
        out.append(dict(kind="gemm" if kind == WL_GEMM else "attention" if kind == WL_ATTN else kind,
                        mode=MODE_NAME.get((meta[0] >> 8) & 0xFF, "mode%d" % ((meta[0] >> 8) & 0xFF)),
                        fused=(meta[0] >> 16) & 0xFF, rc=struct.unpack("<b", bytes([(meta[0] >> 24) & 0xFF]))[0],
                        cycles=meta[1], instret=meta[2], stray=meta[3], info=dict(zip(names, words)),
                        bits=list(struct.unpack_from("<%dH" % nout, data, 8 * INFO_WORDS))))
    return hdr, out, checks


# ---- the workload case: expected shape words, inputs and FP64 reference --------------------------------------
@functools.lru_cache(maxsize=None)
def _gemm(wid):
    c = p2workloads.gemm_case(wid)
    r = c["roi"]
    A, B = p2workloads.gemm_inputs(c)
    ref = numerics.gemm_ref(A, B, r["M"], r["N"], r["K"])
    expect = dict(M=c["M"], N=c["N"], K=c["K"], RM=r["M"], RN=r["N"], RK=r["K"], DIV=r["divisor"], lda=c["lda"],
                  ldb=c["ldb"], ldc=c["ldc"])
    shape = numerics.gemm_shape(r["M"], r["N"], r["K"])
    return c, expect, shape, ref


def attention_rows(Q, K, V, tokens, heads, head_dim, rows):
    """cforacle.numerics.attention_ref (non-causal, scale 1/sqrt(head_dim)) evaluated for the query rows `rows` of
    every head only, [heads][rows][head_dim]: the same expression term by term (the full T x T reference is
    impractical at T = 2048; tests/rtl checks this equals attention_ref element for element)."""
    scale = 1.0 / math.sqrt(head_dim)
    f = numerics.fp16_to_float
    out = []
    for h in range(heads):
        base = h * tokens * head_dim
        kr = [[f(b) for b in K[base + t * head_dim: base + (t + 1) * head_dim]] for t in range(tokens)]
        vc = [[f(V[base + t * head_dim + d]) for t in range(tokens)] for d in range(head_dim)]
        for i in rows:
            qi = [f(b) for b in Q[base + i * head_dim: base + (i + 1) * head_dim]]
            s = [scale * math.fsum(map(operator.mul, qi, kr[j])) for j in range(tokens)]
            m = max(s)
            w = [math.exp(x - m) for x in s]
            denom = math.fsum(w)
            for d in range(head_dim):
                out.append(math.fsum(map(operator.mul, w, vc[d])) / denom)
    return out


@functools.lru_cache(maxsize=None)
def _attn(wid):
    c = p2workloads.attn_case(wid)
    Q, K, V = p2workloads.attn_inputs(c)
    T, d = c["tokens"], c["head_dim"]
    ref = attention_rows(Q, K, V, T, c["heads"], d, c["rows"])
    expect = dict(T=T, H=c["heads"], d=d, BR=c["br"], QBLOCKS=c["qblocks"], NSEL=len(c["rows"]))
    shape = numerics.attention_shape(T, c["heads"], d)
    return c, expect, shape, ref


def case(test):
    """(workload case, expected shape words, receipt shape {op, dims}, FP64 reference of the logged elements)."""
    return _gemm(test["workload"]) if test["kind"] == "gemm" else _attn(test["workload"])


def judge(rec, test):
    """Correctness report of one record (numerics.compare under the SW-009 policy of the ROI shape) + checks."""
    c, expect, shape, ref = case(test)
    pol = numerics.policy_for_shape(shape, True)
    k = numerics.reduction_length(shape)
    rep = numerics.compare(rec["bits"], ref, pol, k=k, out_is_fp16_bits=True)
    fails = ["%s=%d (expected %d)" % (n, rec["info"].get(n), v) for n, v in expect.items() if rec["info"].get(n) != v]
    if rec["rc"] != 0:
        fails.append("kernel rc=%d" % rec["rc"])
    if rec["stray"]:
        fails.append("%d stray/missing writes outside the computed elements" % rec["stray"])
    if rep["verdict"] != "PASS":
        fails.append("numerics %s: failing=%d nan_inf=%d max_abs=%.3g fro=%.3g %s" % (
            rep["policy"], rep["failing_elements"], rep["nan_inf_count"], rep["max_abs_err"],
            rep["frobenius_rel_err"], "; ".join(rep["errors"])))
    return dict(verdict="FAIL" if fails else "PASS", failures=fails, correctness=rep, shape=shape)


def _key(r):
    return "%s/%s" % (ATTN_NAME[r["fused"]] if r["kind"] == "attention" else "GEMM", r["mode"])


def check(run, test, vlen, variant):
    out = dict(kind="numeric", oracle=numerics.ORACLE_NAME + " (gemm_ref / attention_ref, SW-009 policy)",
               workload=test["workload"], cases={}, failures=[])
    if not run.get("dump"):
        out.update(verdict="FAIL", failures=["no result buffer dumped (sim verdict %s)" % run["verdict"]])
        return out
    hdr, recs, (nchk, nfail) = records(run)
    modes = list(test.get("cf_modes", ["RVV_BL", "RVV_CF"])) if variant == "CF" and not test.get("idle") else \
        ["RVV_BL"]
    fused = list(test.get("algos", [0, 1])) if test["kind"] == "attention" else [0]
    want = sorted("%s/%s" % (ATTN_NAME[f] if test["kind"] == "attention" else "GEMM", m) for f in fused for m in modes)
    got = sorted(_key(r) for r in recs)
    if got != want or any(r["kind"] != test["kind"] for r in recs):
        out["failures"].append("workload records %s != expected %s" % (got, want))
    if nfail or not nchk:
        out["failures"].append("image self-checks: %d of %d failed" % (nfail, nchk))
    out["self_checks"] = nchk
    for r in recs:
        if r["kind"] != test["kind"]:
            continue
        j = judge(r, test)
        name = "SIM-T12/%s_%s/%s" % (test["kind"], test["workload"], _key(r))
        out["cases"][name] = dict(verdict=j["verdict"], failures=j["failures"], cycles=r["cycles"],
                                  instret=r["instret"], compared=len(r["bits"]),
                                  correctness={k: j["correctness"][k] for k in (
                                      "policy", "k", "n", "atol", "rtol", "max_abs_err", "max_rel_err",
                                      "frobenius_rel_err", "failing_elements", "nan_inf_count", "output_sha256",
                                      "reference_sha256")})
        out["failures"] += ["%s: %s" % (name, f) for f in j["failures"]]
    # SIM-T11: RVV_BL and RVV_CF run the same operation order -> bitwise-identical outputs
    by = {_key(r): r for r in recs}
    for f in fused:
        pre = ATTN_NAME[f] if test["kind"] == "attention" else "GEMM"
        bl, cf = by.get(pre + "/RVV_BL"), by.get(pre + "/RVV_CF")
        if variant == "CF" and bl and cf:
            diff = sum(a != b for a, b in zip(bl["bits"], cf["bits"])) + abs(len(bl["bits"]) - len(cf["bits"]))
            name = "SIM-T11/%s_%s/%s/bl_cf_bitwise" % (test["kind"], test["workload"], pre)
            out["cases"][name] = dict(verdict="FAIL" if diff else "PASS", compared=len(bl["bits"]), differing=diff)
            if diff:
                out["failures"].append("%s: %d elements differ" % (name, diff))
    # registry cf_counter_rule; V-018 (idle): the CacheFlex simulator reports its counters and every one is zero
    sc = p2lib.schema_counters(run.get("counters"))
    spm = sc["spm_reads"] + sc["spm_writes"] + sc["spm_bridge_ops"]
    active = {k: v for k, v in sc.items() if k != "rtl_counter_registers" and v}
    if test.get("idle"):
        ok = run.get("counters") is not None and not active
    elif variant == "CF":
        ok = spm > 0
    else:
        ok = run.get("counters") is None or not active
    name = "V-018/zero_spurious_counters" if test.get("idle") else "cf_counter_rule"
    out["cases"][name] = dict(verdict="PASS" if ok else "FAIL", spm_reads=sc["spm_reads"],
                              spm_writes=sc["spm_writes"], spm_bridge_ops=sc["spm_bridge_ops"], nonzero=active,
                              counters_reported=run.get("counters") is not None)
    if not ok:
        out["failures"].append("%s (%s): spm_reads+spm_writes+spm_bridge_ops = %d, nonzero counters %s" % (
            name, variant, spm, sorted(active)))
    out["header"] = hdr
    out["verdict"] = "FAIL" if out["failures"] else "PASS"
    return out


def pair(cf_run, bl_run, modes=("RVV_BL", "RVV_CF")):
    """Cross-simulator check of one workload: the BL simulator's RVV_BL outputs vs the CF simulator's RVV_BL and
    RVV_CF outputs (`modes`), bitwise per algorithm (CF disabled == Phase-1 BL behaviour; CF enabled == same
    numbers)."""
    _, cf, _ = records(cf_run)
    _, bl, _ = records(bl_run)
    cfk = {_key(r): r for r in cf}
    out, fails = {}, []
    for r in bl:
        pre = _key(r).split("/")[0]
        for m in modes:
            o = cfk.get(pre + "/" + m)
            if o is None:
                fails.append("CF run has no %s/%s record" % (pre, m))
                continue
            diff = sum(a != b for a, b in zip(r["bits"], o["bits"])) + abs(len(r["bits"]) - len(o["bits"]))
            out["%s/BLsim_RVV_BL_vs_CFsim_%s" % (pre, m)] = dict(compared=len(r["bits"]), differing=diff)
            if diff:
                fails.append("%s: BL-sim RVV_BL vs CF-sim %s: %d elements differ" % (pre, m, diff))
    if not bl:
        fails.append("BL run has no workload records")
    return dict(verdict="FAIL" if fails else "PASS", failures=fails, comparisons=out)


if __name__ == "__main__":
    import json
    import p2catalog
    # p2numeric.py <name.run.json> : re-judge a finished run (the run record names its dump / counters / variant)
    rec = json.load(open(sys.argv[1]))
    t = p2catalog.by_name([rec["test"]])[0]
    print(json.dumps(check(rec, t, rec["vlen"], rec["variant"]), indent=1, sort_keys=True))
