#!/usr/bin/env python3
"""Phase-2 CacheFlex RTL test catalog (single source for build_tests.sh, run_tests.py and the receipts).

Each image: name, numeric id, sources (relative to experiments/phase2_cf_rtl), extra -D flags, the simulator
variants it runs on ("CF" = U50CacheFlexVLEN<N>Config, "BL" = Phase-1 supplied BL simulator), the cycle budget
(+max-cycles), the stall watchdog, harness plusargs (DRAM bus-fault injection, DRAM line watch) and the VERIFICATION_SPEC ids
whose cases it carries (case names in the image are "<ID>/<detail>")."""
import argparse
import hashlib
import json
import os
import subprocess
import sys

TESTS = [
    dict(name="cf_smoke", id=1, srcs=["tests/cf_smoke.c"], variants=["CF"], budget=4_000_000, stall=1_000_000,
         ids=["SIM-T04"]),
    dict(name="cf_isa", id=2, srcs=["tests/cf_isa.c"], variants=["CF"], budget=40_000_000, stall=4_000_000,
         ids=["V-001", "V-003", "V-013", "V-017", "V-020", "V-022", "V-023", "SIM-T07", "SIM-T08"]),
    dict(name="cf_vec", id=3, srcs=["tests/cf_vec.c"], variants=["CF"], budget=60_000_000, stall=4_000_000,
         ids=["V-002", "V-004", "V-005", "V-006", "V-007", "V-022", "SIM-T04", "SIM-T05"]),
    dict(name="cf_bridge", id=4, srcs=["tests/cf_bridge.c"], variants=["CF"], budget=40_000_000,
         stall=4_000_000, ids=["V-008", "V-009", "V-011", "V-012", "V-021", "SIM-T06"] +
         ["O-%02d" % i for i in range(1, 13)],
         plusargs=["+cf_dram_watch=81900000", "+cf_dram_watch=81910040"],    # tests/cf_bridge.c DW_X, DW_Y
         # O-06: an spm_wb install replayed younger loads that had already read the line; O-09: younger loads
         # completed while a bridge was in flight (bridges do not serialize the pipeline)
         expect_counters={"cnt_bridge_ld_replays": "nonzero", "cnt_bridge_overlap_loads": "nonzero"}),
    dict(name="cf_vm", id=5, srcs=["tests/cf_vm.c"], variants=["CF"], budget=40_000_000, stall=4_000_000,
         ids=["V-010", "V-011", "V-016", "V-019", "V-023", "V-002", "V-024"]),
    dict(name="cf_faults", id=6, srcs=["tests/cf_faults.c"], variants=["CF"], budget=40_000_000, stall=4_000_000,
         ids=["V-020"],
         plusargs=["+cf_bus_fault=81800000:denied:get+put", "+cf_bus_fault=81800040:corrupt:get+put",
                   "+cf_bus_fault=81810000:denied:probe", "+cf_bus_fault=81820080:denied:put:1"]),
    dict(name="cf_fuzz", id=7, srcs=["tests/cf_fuzz.c"], variants=["CF"], budget=120_000_000, stall=4_000_000,
         defs=["-DCF_FUZZ_OPS=160", "-DCF_FUZZ_SEED0=0xC0FFEE01ull"], ids=["V-025", "V-024", "V-014"]),
    # V-015: SPM-port vs normal-port BankedStore arbitration; the SPM port must have lost arbitration cycles
    dict(name="cf_bank", id=8, srcs=["tests/cf_bank.c"], variants=["CF"], budget=60_000_000, stall=4_000_000,
         ids=["V-015"], expect_counters={"cnt_bank_stalls": "nonzero"}),
    # SIM-T09 / V-014: the seeded differential fuzzer under randomized AXI backpressure and response latency
    dict(name="cf_fuzz_bp", id=9, srcs=["tests/cf_fuzz.c"], variants=["CF"], budget=200_000_000, stall=8_000_000,
         defs=["-DCF_FUZZ_OPS=160", "-DCF_FUZZ_SEED0=0xBACC0FF5ull"], ids=["SIM-T09", "V-014", "V-025"],
         plusargs=["+cf_dram_jitter=5eedf00d:300"]),
]

# Workload images (BENCHMARK_PERF_SPEC.md section 2, SIM-T11/T12, IT-113/114): the shared SW kernels on the rtl_sim
# sampled ROI (scripts/p2workloads.py).  "<base>" is the CF build (CacheFlex simulator), "<base>_bl" the BL build
# (RVV_BL only, Phase-1 BL simulator); scripts/p2numeric.py pairs them.  GEMM CF images run RVV_BL + RVV_CF.
# Attention is the canonical A2048 (CD-012: K/V of 512 KiB > the 256 KiB normal L2 beside the 4-way SPM partition,
# reused by 2 query blocks), one algorithm per image (UNFUSED_ATTN / FUSED_FLASH_ATTN run in parallel) and RVV_CF
# only in the CF image (`algos`, `cf_modes`): SIM-T11 is its bitwise equality with the BL simulator's RVV_BL.
ATTN_ALGOS = {0: "unfused", 1: "fused"}
WORKLOADS = [("gemm", "W%d" % i, None) for i in range(1, 8)] + [("attention", "A2048", a) for a in sorted(ATTN_ALGOS)]
for _n, (_kind, _wid, _algo) in enumerate(WORKLOADS):
    _base = "gemm_" + _wid.lower() if _kind == "gemm" else "attn_%s_%s" % (_wid.lower(), ATTN_ALGOS[_algo])
    _src = "tests/cf_gemm.c" if _kind == "gemm" else "tests/cf_attn.c"
    _ids = ["SIM-T12", "SIM-T11", "IT-113" if _kind == "gemm" else "IT-114"]
    for _v, _sw, _sfx, _id0 in (("CF", 1, "", 20), ("BL", 0, "_bl", 40)):
        _t = dict(name=_base + _sfx, id=_id0 + _n, srcs=["tests/common/cf_sw_platform.c", _src],
                  variants=[_v], budget=200_000_000, stall=50_000_000, ids=_ids, sw=_sw,
                  gen="%s:%s" % (_kind, _wid), kind=_kind, workload=_wid, pair=_base)
        if _kind == "attention":
            _t.update(algos=[_algo], cf_modes=["RVV_CF"],
                      defs=["-DWL_ALGOS=%d" % (1 << _algo)] + (["-DWL_CF_MODES=2"] if _v == "CF" else []))
        TESTS.append(_t)
# V-018: a non-SPM workload with CacheFlex idle - the BL build of W4 (no CacheFlex instruction) on the CacheFlex
# simulator: outputs bitwise equal to the BL simulator's, every CacheFlex counter zero (receipt variant CF-OFF)
TESTS.append(dict(name="idle_gemm_w4", id=60, srcs=["tests/common/cf_sw_platform.c", "tests/cf_gemm.c"],
                  variants=["CF"], budget=200_000_000, stall=50_000_000, ids=["V-018", "SIM-T11"], sw=0,
                  gen="gemm:W4", kind="gemm", workload="W4", pair="gemm_w4", idle=True, receipt_variant="CF-OFF"))


def by_name(names):
    sel = [t for t in TESTS if not names or t["name"] in names]
    missing = set(names or []) - {t["name"] for t in sel}
    if missing:
        sys.exit("unknown tests %s" % sorted(missing))
    return sel


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--build-rows", action="store_true")
    ap.add_argument("--manifest")
    ap.add_argument("--vlen", type=int)
    ap.add_argument("--gcc")
    ap.add_argument("--march")
    ap.add_argument("names", nargs="*")
    a = ap.parse_args(argv)
    if a.build_rows:
        for t in by_name(a.names):
            extra = (["+sw=%d" % t["sw"]] if "sw" in t else []) + (["+gen=" + t["gen"]] if "gen" in t else [])
            print(" ".join([t["name"], str(t["id"])] + t.get("defs", []) + extra + t["srcs"]))
        return 0
    if a.manifest:
        sha = lambda p: hashlib.sha256(open(p, "rb").read()).hexdigest()  # noqa: E731
        ver = subprocess.run([a.gcc, "--version"], capture_output=True, text=True).stdout.splitlines()[0]
        tests = {}
        for t in TESTS:
            base = os.path.join(a.manifest, t["name"])
            if not os.path.exists(base + ".elf"):
                continue
            tests[t["name"]] = dict(test_id=t["id"], elf=base + ".elf", bin=base + ".bin", hex=base + ".hex",
                                    elf_sha256=sha(base + ".elf"), bin_sha256=sha(base + ".bin"),
                                    image_sha256=sha(base + ".hex"),
                                    syms=json.load(open(base + ".syms.json")))
        json.dump(dict(vlen=a.vlen, gcc=ver, march=a.march, mabi="lp64d", tests=tests),
                  open(os.path.join(a.manifest, "tests_manifest.json"), "w"), indent=1, sort_keys=True)
        return 0
    ap.print_help()
    return 2


if __name__ == "__main__":
    sys.exit(main())
