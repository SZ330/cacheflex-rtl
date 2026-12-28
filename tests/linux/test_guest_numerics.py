"""Guest numerics on the host (LNX-T04 oracle path): the exact C the RV64 user ELFs run.

* cf_fp16_inline.h FP16 conversions are bit-exact with cforacle (RNE ties, subnormals, overflow, NaN).
* cf_gemm / cf_attention (libcacheflex scalar engine) compiled natively, their "@@CF" output parsed
  by experiments/phase3_linux/scripts/parse_boot_log.py and judged by oracle_check.py exactly as a
  guest console log is: GEMM bit-exact vs fp16(gemm_ref_fp32), attention within the registry policy.
"""
import math
import struct

import pytest
from conftest import run_exe

from cforacle import numerics as N
import oracle_check
import parse_boot_log

WORKLOAD_SRCS = ["sw/linux/common/cf_lnx.c", "sw/linux/lib/cf_compute.c", "sw/linux/lib/libcacheflex.c"]


def _f64_bits(x):
    return struct.unpack("<Q", struct.pack("<d", x))[0]


@pytest.fixture(scope="module")
def fp16_conv(host_build):
    return host_build("fp16_conv", ["tests/linux/fp16_conv.c"])


def test_fp16_from_f64_matches_oracle(fp16_conv, tmp_path):
    vals = [0.0, -0.0, math.inf, -math.inf, math.nan, -math.nan, 65504.0, 65519.99, 65520.0, -65520.0, 1e300,
            5e-324, -5e-324, 2.0 ** -25, 2.0 ** -25 * (1 + 2 ** -40), 2.0 ** -24 * 1.5, 2.0 ** -24 * 2.5,
            2.0 ** -14 * (1 - 2 ** -11), 2.0 ** -26, 0.1, -0.25, 1 / 3]
    for h in range(0, 0x7c00, 3):          # every third positive finite pattern, its tie points and neighbours
        v, nxt = N.fp16_to_float(h), N.fp16_to_float(h + 1)
        mid = (v + nxt) / 2
        vals += [v, mid, math.nextafter(mid, 0.0), math.nextafter(mid, math.inf), -mid]
    inp = tmp_path / "in.txt"
    inp.write_text("".join("%016x\n" % _f64_bits(x) for x in vals))
    with open(inp) as f:
        import subprocess
        r = subprocess.run([str(fp16_conv), "d2h"], stdin=f, capture_output=True, text=True, timeout=120)
    assert r.returncode == 0, r.stderr
    got = [int(x, 16) for x in r.stdout.split()]
    assert len(got) == len(vals)
    bad = [(x, hex(g), hex(N.float_to_fp16(x))) for x, g in zip(vals, got) if g != N.float_to_fp16(x)]
    assert not bad, bad[:10]


def test_fp16_to_f32_matches_oracle(fp16_conv):
    r = run_exe([fp16_conv, "h2f"])
    assert r.returncode == 0, r.stderr
    got = [int(x, 16) for x in r.stdout.split()]
    assert len(got) == 0x10000
    for h, u in enumerate(got):
        ref = N.fp16_to_float(h)
        if math.isnan(ref):
            assert (u & 0x7f800000) == 0x7f800000 and (u & 0x7fffff), hex(h)
        else:
            assert u == struct.unpack("<I", struct.pack("<f", ref))[0], hex(h)


@pytest.fixture(scope="module")
def gemm_exe(host_build):
    return host_build("cf_gemm", ["sw/linux/workloads/cf_gemm.c", *WORKLOAD_SRCS])


@pytest.fixture(scope="module")
def attn_exe(host_build):
    return host_build("cf_attention", ["sw/linux/workloads/cf_attention.c", *WORKLOAD_SRCS])


def test_gemm_scalar_engine_bit_exact(gemm_exe):
    # the same invocations as linux/rootfs/cf-run-tests (gemm_t04, gemm_w_scaled), plus a dumped C
    out = ""
    for argv in (["--shape", "16", "16", "64", "--seed", "0xCF04"], ["--w", "all", "--scale", "64"],
                 ["--shape", "8", "24", "32", "--seed", "7", "--dump"]):
        r = run_exe([gemm_exe, *argv])
        assert r.returncode == 0, r.stdout[-2000:] + r.stderr[-2000:]
        out += r.stdout
    ev = parse_boot_log.parse_console(out)
    assert len(ev["gemm"]) == 9, ev["gemm"]
    assert {g["name"] for g in ev["gemm"]} >= {"W%d" % i for i in range(1, 8)}
    res = oracle_check.check(ev)
    assert res["verdict"] == "PASS", [(g["name"], g["verdict"], g["guest_sha256"], g["expected_sha256"])
                                      for g in res["gemm"]]
    assert all(g["bit_exact"] and g["fp64_compare"]["verdict"] == "PASS" for g in res["gemm"])
    dumped = [g for g in res["gemm"] if g["fp64_compare"]["source"] == "guest_dump"]
    assert len(dumped) == 1 and dumped[0]["dump_matches_sha"]


def test_gemm_oracle_rejects_a_wrong_result(gemm_exe):
    r = run_exe([gemm_exe, "--shape", "4", "8", "16", "--seed", "3", "--dump"])
    ev = parse_boot_log.parse_console(r.stdout)
    assert oracle_check.check(ev)["verdict"] == "PASS"
    tag = ev["gemm"][0]["name"]
    ev["hex"][tag][5] ^= 1                                   # one ULP in one element of the dump
    assert oracle_check.check(ev)["verdict"] == "FAIL"
    ev = parse_boot_log.parse_console(r.stdout)
    ev["gemm"][0]["sha256"] = "0" * 64                       # reported SHA no longer the reference's
    assert oracle_check.check(ev)["verdict"] == "FAIL"


def test_gemm_rejects_vector_modes_on_linux(gemm_exe):
    r = run_exe([gemm_exe, "--shape", "4", "4", "4", "--algo", "1"])
    ev = parse_boot_log.parse_console(r.stdout)
    assert ev["gemm"] and all(int(g["rc"]) != 0 for g in ev["gemm"]), r.stdout


def test_attention_scalar_engine_within_policy(attn_exe):
    out = ""
    base = ["--tokens", "16", "--heads", "2", "--head-dim", "16", "--seed", "0xA704"]
    for extra in (["--dump"], ["--fused", "--dump"]):
        r = run_exe([attn_exe, *base, *extra])
        assert r.returncode == 0, r.stdout[-2000:] + r.stderr[-2000:]
        out += r.stdout
    ev = parse_boot_log.parse_console(out)
    res = oracle_check.check(ev)
    assert len(res["attention"]) == 2
    assert all(a["verdict"] == "PASS" for a in res["attention"]), res["attention"]
    assert res["attention_fused_equals_unfused"]
