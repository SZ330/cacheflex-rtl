#!/usr/bin/env python3
"""Host oracle for the guest's scalar FP16 outputs (LNX-T04): recompute every GEMM / attention
the guest ran from the same seeds with tests/oracle/cforacle and compare.

    oracle_check.py BOOT_EVIDENCE_JSON [--out ORACLE_JSON]

GEMM (libcacheflex scalar engine = sequential FP32 fused multiply-add over k, rounded once to
FP16) must match fp16(gemm_ref_fp32) bit for bit (policy exact_bitwise on the SHA-256 of C); C
(the dumped C, or the expected bits it equals by SHA-256) is additionally judged against the
FP64 gemm_ref under the registry tolerance policy.
Attention (FP32 scalar softmax) is judged from its dumped output against the FP64
attention_ref under the registry policy for its shape.
"""
import argparse
import json
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "tests/oracle"))
from cforacle import numerics as N  # noqa: E402


def gemm_case(g: dict, hexdumps: dict) -> dict:
    M, Nn, K, seed = int(g["M"]), int(g["N"]), int(g["K"]), int(g["seed"])
    A, B = N.gemm_inputs(seed, M, Nn, K)
    ref32 = N.gemm_ref_fp32(A, B, M, Nn, K)
    expect_bits = [N.float_to_fp16(x) for x in ref32]
    expect_sha = N.sha256_fp16(expect_bits)
    res = {"name": g.get("name"), "scale": int(g.get("scale", 1)), "M": M, "N": Nn, "K": K, "seed": seed,
           "guest_rc": int(g.get("rc", -1)), "guest_sha256": g.get("sha256"), "expected_sha256": expect_sha,
           "policy": N.exact_policy(), "guest_ns": int(g.get("ns", 0))}
    res["bit_exact"] = res["guest_rc"] == 0 and g.get("sha256") == expect_sha
    dump = hexdumps.get(g.get("name"))
    if dump is not None and len(dump) != M * Nn:
        dump = None
    if dump is not None:
        res["dump_matches_sha"] = N.sha256_fp16(dump) == g.get("sha256")
    # FP64 judgement: of the dumped C, else (bit-exact by SHA-256) of the identical expected bits
    out_bits = dump if dump is not None else (expect_bits if res["bit_exact"] else None)
    if out_bits is not None:
        cmp = N.compare(out_bits, N.gemm_ref(A, B, M, Nn, K), N.policy_for_shape(N.gemm_shape(M, Nn, K), True), k=K,
                        out_is_fp16_bits=True)
        res["fp64_compare"] = {k: cmp.get(k) for k in ("verdict", "policy", "max_abs_err", "max_rel_err",
                                                        "frobenius_rel_err", "failing_elements", "nan_inf_count",
                                                        "output_sha256", "reference_sha256", "atol", "rtol")}
        res["fp64_compare"]["source"] = "guest_dump" if dump is not None else "expected_bits_equal_by_sha256"
        res["fp64_correctness"] = N.to_receipt_correctness(cmp, oracle_name="cforacle.numerics gemm_ref (FP64)")
        # receipt correctness: exact_bitwise against fp16(gemm_ref_fp32), the engine's defined arithmetic
        exact = N.compare(out_bits, [N.fp16_to_float(b) for b in expect_bits], N.exact_policy(), k=K,
                          out_is_fp16_bits=True)
        if not res["bit_exact"]:
            exact["verdict"] = "FAIL"
        res["correctness"] = N.to_receipt_correctness(
            exact, oracle_name="cforacle.numerics gemm_ref_fp32 (sequential FP32 FMA over k, RNE to FP16)")
        res["correctness"]["checksums"]["guest_sha256"] = g.get("sha256")
    res["verdict"] = "PASS" if res["bit_exact"] and res.get("fp64_compare", {}).get("verdict", "PASS") == "PASS" \
        and res.get("dump_matches_sha", True) else "FAIL"
    return res


def attn_case(a: dict, hexdumps: dict) -> dict:
    T, H, D, seed = int(a["tokens"]), int(a["heads"]), int(a["head_dim"]), int(a["seed"])
    fused = a.get("fused") == "1"
    res = {"tokens": T, "heads": H, "head_dim": D, "seed": seed, "fused": fused, "guest_rc": int(a.get("rc", -1)),
           "guest_sha256": a.get("sha256"), "guest_ns": int(a.get("ns", 0))}
    dump = hexdumps.get("ATTN_FUSED" if fused else "ATTN")
    if dump is None:
        res["verdict"] = "NO_DUMP"
        return res
    Q, K, V = N.attention_inputs(seed, T, H, D)
    ref = N.attention_ref(Q, K, V, T, H, D)
    pol = N.policy_for_shape(N.attention_shape(T, H, D), True)
    cmp = N.compare(dump, ref, pol, k=N.reduction_length(N.attention_shape(T, H, D)), out_is_fp16_bits=True)
    res["compare"] = {k: cmp.get(k) for k in ("verdict", "policy", "max_abs_err", "max_rel_err", "frobenius_rel_err",
                                               "failing_elements", "nan_inf_count", "output_sha256",
                                               "reference_sha256", "atol", "rtol")}
    res["dump_matches_sha"] = N.sha256_fp16(dump) == a.get("sha256")
    res["correctness"] = N.to_receipt_correctness(cmp, oracle_name="cforacle.numerics attention_ref (FP64)")
    res["correctness"]["checksums"]["guest_sha256"] = a.get("sha256")
    res["verdict"] = "PASS" if res["guest_rc"] == 0 and cmp.get("verdict") == "PASS" and res["dump_matches_sha"] \
        else "FAIL"
    return res


def check(ev: dict) -> dict:
    out = {"gemm": [gemm_case(g, ev.get("hex", {})) for g in ev.get("gemm", [])],
           "attention": [attn_case(a, ev.get("hex", {})) for a in ev.get("attn", [])]}
    # unfused and fused attention requests use the same scalar arithmetic: identical SHA expected
    shas = {(x["tokens"], x["heads"], x["head_dim"], x["seed"]): set() for x in out["attention"]}
    for x in out["attention"]:
        shas[(x["tokens"], x["heads"], x["head_dim"], x["seed"])].add(x["guest_sha256"])
    out["attention_fused_equals_unfused"] = all(len(v) == 1 for v in shas.values())
    cases = out["gemm"] + [x for x in out["attention"] if x["verdict"] != "NO_DUMP"]
    out["verdict"] = "PASS" if cases and all(c["verdict"] == "PASS" for c in cases) and \
        out["attention_fused_equals_unfused"] else "FAIL"
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("evidence")
    ap.add_argument("--out")
    a = ap.parse_args()
    ev = json.loads(pathlib.Path(a.evidence).read_text())
    res = check(ev)
    out = pathlib.Path(a.out) if a.out else pathlib.Path(a.evidence).with_name("oracle.json")
    out.write_text(json.dumps(res, indent=1, sort_keys=True))
    print(json.dumps({"verdict": res["verdict"], "gemm": [(g["name"], g["verdict"]) for g in res["gemm"]],
                      "attention": [(x["fused"], x["verdict"]) for x in res["attention"]]}))
    return 0 if res["verdict"] == "PASS" else 1


if __name__ == "__main__":
    sys.exit(main())
