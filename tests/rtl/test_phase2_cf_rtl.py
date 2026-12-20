"""Phase-2 CacheFlex RTL qualification (experiments/phase2_cf_rtl, results/phase2, the rtl-cf-<w> flow).

* the oracles of the qualification: the workload generator (p2workloads: W1-W7 ROI shapes stay distinct, CD-012;
  the canonical stream equals cforacle.numerics.gen_fp16) and the numerical judge of the GEMM/attention images
  (p2numeric: FP64 oracle, stale-image shape words, RVV_BL == RVV_CF, the CacheFlex counter rule, V-018 idle rule,
  BL-simulator vs CF-simulator pairing) on synthetic result buffers;
* the catalog covers V-001..V-025, O-01..O-12 and the RTL SIM-T* ids;
* the rtl-cf-<w> flow runs order check -> build -> invalidate -> images -> runs -> receipts and refuses bad
  arguments without touching results/phase2;
* results/phase2 (once published): every receipt and aggregate is accepted by the landed validator, the details
  documents bind their aggregates, widths are published in ascending order, a width receipt is PASS only when every
  cell is PASS, and a PASS CF workload receipt carries a passing BL-simulator pairing.
"""
import glob
import json
import os
import struct
import subprocess
import sys

import pytest

from conftest import REPO_ROOT

P2 = REPO_ROOT / "experiments" / "phase2_cf_rtl"
RES = REPO_ROOT / "results" / "phase2"
FLOW = REPO_ROOT / "scripts" / "flows" / "rtl_cf.sh"
sys.path.insert(0, str(P2 / "scripts"))
sys.path.insert(0, str(REPO_ROOT / "tests" / "oracle"))
import p2catalog  # noqa: E402
import p2lib  # noqa: E402
import p2numeric  # noqa: E402
import p2workloads  # noqa: E402
from cforacle import numerics  # noqa: E402
from cforacle import receipts as CR  # noqa: E402


# ---- oracles ---------------------------------------------------------------------------------------------------
def test_workload_generator_selftest():
    shapes = p2workloads.self_test()
    assert sorted(shapes) == ["W%d" % i for i in range(1, 8)]
    assert len(set(shapes.values())) == 7
    for wid, (m, n, k) in shapes.items():
        assert m * n * k <= p2workloads.ROI_MACS


def _buf(path, recs, vlenb=16, test_id=24):
    body = b""
    for rid, meta, data in recs:
        meta = list(meta) + [0] * (7 - len(meta))
        body += struct.pack("<II7Q", rid, len(data), *meta) + data + b"\0" * (-len(data) % 64)
    used = 64 + len(body)
    hdr = struct.pack("<5Q", p2lib.OUT_MAGIC, used, len(recs), vlenb, test_id)
    path.write_bytes(hdr + b"\0" * (64 - len(hdr)) + body)
    return str(path)


def _gemm_rec(test, mode, bits=None, **over):
    _, expect, _, ref = p2numeric.case(test)
    info = dict.fromkeys(p2numeric.GEMM_INFO, 0)
    info.update(expect, spm_ways_used=2 if mode == "RVV_CF" else 0, vlenb=16)
    info.update(over)
    out = bits if bits is not None else [numerics.float_to_fp16(x) for x in ref]
    m = {"RVV_BL": 1, "RVV_CF": 2}[mode]
    words = [info[k] for k in p2numeric.GEMM_INFO] + [0] * (p2numeric.INFO_WORDS - len(p2numeric.GEMM_INFO))
    data = struct.pack("<%dQ" % p2numeric.INFO_WORDS, *words) + struct.pack("<%dH" % len(out), *out)
    return (p2numeric.REC_WORKLOAD, [p2numeric.WL_GEMM | m << 8, 1000, 900, 0], data), out


def _case(name, checks, fails=0):
    return (p2numeric.REC_CASE, [0, checks, fails], name.encode() + b"\0")


def _run(tmp_path, recs, counters, name="r.bin"):
    return dict(dump=_buf(tmp_path / name, recs), verdict="PASS", counters=counters)


CF_COUNTERS = {"x.cfunit.cnt_spm_ld": 10, "x.cfunit.cnt_spm_st": 4, "x.cfunit.cnt_spm_cp": 2}
IDLE_COUNTERS = {"x.cfunit.cnt_spm_ld": 0, "x.engine.cnt_bank_stalls": 0}


@pytest.fixture(scope="module")
def w4():
    return {t["name"]: t for t in p2catalog.TESTS if t.get("workload") == "W4"}


def test_numeric_judge_accepts_a_correct_cf_run(tmp_path, w4):
    t = w4["gemm_w4"]
    bl, _ = _gemm_rec(t, "RVV_BL")
    cf, _ = _gemm_rec(t, "RVV_CF")
    chk = p2numeric.check(_run(tmp_path, [_case("a", 3), bl, cf, _case("(end)", 4)], CF_COUNTERS), t, 128, "CF")
    assert chk["verdict"] == "PASS", chk["failures"]
    assert chk["cases"]["SIM-T11/gemm_W4/GEMM/bl_cf_bitwise"]["verdict"] == "PASS"


@pytest.mark.parametrize("fault", ["element", "counters", "shape", "selfcheck", "missing"])
def test_numeric_judge_rejects(tmp_path, w4, fault):
    t = w4["gemm_w4"]
    bl, good = _gemm_rec(t, "RVV_BL")
    bits = list(good)
    if fault == "element":
        bits[5] ^= 0x0400                                   # one exponent bit: far outside the policy
    cf, _ = _gemm_rec(t, "RVV_CF", bits=bits, **({"RK": 1} if fault == "shape" else {}))
    recs = [_case("a", 3), bl] + ([] if fault == "missing" else [cf]) + [_case("(end)", 4, 1 if fault ==
                                                                               "selfcheck" else 0)]
    chk = p2numeric.check(_run(tmp_path, recs, {} if fault == "counters" else CF_COUNTERS), t, 128, "CF")
    assert chk["verdict"] == "FAIL"


def test_numeric_judge_bl_counter_rule(tmp_path, w4):
    t = w4["gemm_w4_bl"]
    bl, _ = _gemm_rec(t, "RVV_BL")
    recs = [_case("a", 2), bl, _case("(end)", 3)]
    assert p2numeric.check(_run(tmp_path, recs, None), t, 128, "BL")["verdict"] == "PASS"
    assert p2numeric.check(_run(tmp_path, recs, CF_COUNTERS), t, 128, "BL")["verdict"] == "FAIL"


def test_numeric_judge_idle_rule(tmp_path, w4):
    t = next(x for x in p2catalog.TESTS if x.get("idle"))
    assert t["receipt_variant"] == "CF-OFF" and "V-018" in t["ids"] and t["sw"] == 0
    bl, _ = _gemm_rec(t, "RVV_BL")
    recs = [_case("a", 2), bl, _case("(end)", 3)]
    assert p2numeric.check(_run(tmp_path, recs, IDLE_COUNTERS), t, 128, "CF")["verdict"] == "PASS"
    assert p2numeric.check(_run(tmp_path, recs, None), t, 128, "CF")["verdict"] == "FAIL"   # counters unreported
    busy = dict(IDLE_COUNTERS, **{"x.engine.cnt_bank_stalls": 3})
    assert p2numeric.check(_run(tmp_path, recs, busy), t, 128, "CF")["verdict"] == "FAIL"


def test_cross_simulator_pairing(tmp_path, w4):
    t = w4["gemm_w4"]
    bl, good = _gemm_rec(t, "RVV_BL")
    cf, _ = _gemm_rec(t, "RVV_CF")
    cf_run = _run(tmp_path, [bl, cf], CF_COUNTERS, "cf.bin")
    assert p2numeric.pair(cf_run, _run(tmp_path, [bl], None, "bl.bin"))["verdict"] == "PASS"
    bad = list(good)
    bad[0] ^= 1
    other, _ = _gemm_rec(t, "RVV_BL", bits=bad)
    assert p2numeric.pair(cf_run, _run(tmp_path, [other], None, "bl2.bin"))["verdict"] == "FAIL"


def test_catalog_covers_the_spec_ids():
    import re
    ids = set()
    for t in p2catalog.TESTS:
        ids |= set(t.get("ids", []))
    for f in glob.glob(str(P2 / "tests" / "*.c")):
        ids |= set(re.findall(r'"((?:V|O|SIM)-[A-Z0-9]+)/', open(f).read()))
    want = ["V-%03d" % i for i in range(1, 26)] + ["O-%02d" % i for i in range(1, 13)] + \
        ["SIM-T%02d" % i for i in (4, 5, 6, 7, 8, 9, 11, 12)]
    assert [w for w in want if w not in ids] == []
    names = [t["name"] for t in p2catalog.TESTS]
    assert len(names) == len(set(names))
    for t in p2catalog.TESTS:
        if t.get("kind") and not t.get("idle"):
            assert {x["variants"][0] for x in p2catalog.TESTS if x.get("pair") == t["pair"] and not x.get("idle")} \
                == {"CF", "BL"}, t["name"]


# ---- flow ------------------------------------------------------------------------------------------------------
def _code(path):
    return [x for x in path.read_text().splitlines() if not x.lstrip().startswith("#")]


def test_rtl_cf_flow_runs_the_qualification_in_order():
    assert os.access(FLOW, os.X_OK)
    lines = _code(FLOW)
    idx = lambda s: next(i for i, x in enumerate(lines) if s in x)  # noqa: E731
    last = max(i for i, x in enumerate(lines) if "qualify_width.sh" in x)
    assert idx("--order-check-only") < idx("build_sim.sh") < last
    q = _code(P2 / "scripts" / "qualify_width.sh")
    qi = lambda s: next(i for i, x in enumerate(q) if s in x)  # noqa: E731
    assert qi("manifest.json") < qi("--invalidate") < qi("build_tests.sh") < qi("run_tests.py") \
        < qi("make_receipts.py\" --vlen")
    text = (REPO_ROOT / "scripts" / "run_rtl.sh").read_text()
    assert 'flow="scripts/flows/rtl_${kind}.sh"' in text and 'exec bash "$flow" "$width" "$profile"' in text
    mk = (REPO_ROOT / "Makefile").read_text()
    assert "RTL_CF := $(addprefix rtl-cf-,$(WIDTHS))" in mk and "bash scripts/run_rtl.sh cf $*" in mk


@pytest.mark.parametrize("args", [["512", "U50CacheBaselineVLEN512"], ["4096"], []])
def test_rtl_cf_flow_refuses_bad_arguments_without_touching_results(args):
    before = {p: os.path.getmtime(p) for p in glob.glob(str(RES / "**" / "*.json"), recursive=True)}
    r = subprocess.run(["bash", str(FLOW), *args], capture_output=True, text=True, cwd=str(REPO_ROOT))
    assert r.returncode == 2, r.stdout + r.stderr
    assert before == {p: os.path.getmtime(p) for p in glob.glob(str(RES / "**" / "*.json"), recursive=True)}


# ---- published results -----------------------------------------------------------------------------------------
def _widths():
    return [v for v in p2lib.VLENS if (RES / ("vlen_%d" % v) / "manifest.json").is_file()]


def _load(p):
    with open(p) as f:
        return json.load(f)


def _make_receipts():
    """experiments/phase2_cf_rtl/scripts/make_receipts.py, loaded by path: tests/rtl/test_phase1_bl_qual.py imports
    Phase 1's module of the same name, which a plain `import make_receipts` would return from sys.modules."""
    import importlib.util
    spec = importlib.util.spec_from_file_location("p2_make_receipts", str(P2 / "scripts" / "make_receipts.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.mark.skipif(not RES.is_dir(), reason="results/phase2 not published yet")
def test_widths_published_in_ascending_order():
    ws = _widths()
    assert ws == list(p2lib.VLENS[:len(ws)]), ws
    for v in ws:
        det = _load(RES / ("vlen_%d" % v) / "qualification.details.json")
        man = _load(RES / ("vlen_%d" % v) / "manifest.json")
        if man["status"] == "PASS":
            assert det["run_order"]["problems"] == [], det["run_order"]


@pytest.mark.skipif(not RES.is_dir(), reason="results/phase2 not published yet")
def test_every_phase2_receipt_and_aggregate_is_accepted_by_the_landed_validator():
    MR = _make_receipts()
    for v in _widths():
        d = RES / ("vlen_%d" % v)
        files = MR.cell_files()
        for cell, rel in files.items():
            p = d / rel
            assert p.is_file(), p
            assert CR.validate_receipt_file(str(p)) == [], p
        scope = [MR.identity(v, c) for c in files]
        assert CR.validate_aggregate_file(str(d / "qualification.json"), required_scope=scope) == []
        det = _load(d / "qualification.details.json")
        assert det["aggregate"]["sha256"] == p2lib.sha256(str(d / det["aggregate"]["path"]))
    summ = RES / "cf_qualification_summary.json"
    if summ.is_file():
        scope = [MR.identity(v, c) for v in p2lib.VLENS for c in MR.cell_files()]
        assert CR.validate_aggregate_file(str(summ), required_scope=scope) == []
        det = _load(RES / "cf_qualification_summary.details.json")
        assert det["aggregate"]["sha256"] == p2lib.sha256(str(summ))


@pytest.mark.skipif(not RES.is_dir(), reason="results/phase2 not published yet")
def test_width_receipts_follow_their_cells():
    for v in _widths():
        d = RES / ("vlen_%d" % v)
        man = _load(d / "manifest.json")
        receipts = [_load(p) for p in sorted(glob.glob(str(d / "receipts" / "*.json")))]
        # the TT-08 ordering cell is its own claim (BLOCKED while O-09 is unmet); the width receipt (TT-07) covers the
        # build and the image cells
        ordering = [c for c in receipts if c["test_id"] == "TT-08"]
        assert len(ordering) == 1 and ordering[0]["status"] in ("PASS", "FAIL", "BLOCKED")
        if ordering[0]["status"] == "BLOCKED":
            assert any("O-09" in b["reason"] for b in ordering[0]["blockers"])
        cells = [_load(d / "build_receipt.json")] + [c for c in receipts if c["test_id"] != "TT-08"]
        assert man["status"] == ("PASS" if all(c["status"] == "PASS" for c in cells) else "FAIL")
        for c in cells:
            if c["status"] != "PASS" or c["environment"] != "rtl_sim":
                continue
            assert c["vector"]["vlenb"] == v // 8
            if c["variant"] == "CF" and c["workload"]["shape"]["op"] in ("gemm", "attention"):
                assert c["correctness"]["cross_simulator"]["verdict"] == "PASS", c["test_id"]
            if c["variant"].startswith("BL") or c["variant"] == "CF-OFF":
                assert not any(c["measurements"]["counters"].values()), c["test_id"]
