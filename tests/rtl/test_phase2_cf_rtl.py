"""Phase-2 CacheFlex RTL qualification (experiments/phase2_cf_rtl, results/phase2, the rtl-cf-<w> flow).

* the oracles of the qualification: the workload generator (p2workloads: W1-W7 ROI shapes stay distinct, CD-012;
  the canonical stream equals cforacle.numerics.gen_fp16) and the numerical judge of the GEMM/attention images
  (p2numeric: FP64 oracle, stale-image shape words, RVV_BL == RVV_CF, the CacheFlex counter rule, V-018 idle rule,
  BL-simulator vs CF-simulator pairing) on synthetic result buffers;
* the catalog covers V-001..V-025, O-01..O-12 and the RTL SIM-T* ids;
* the rtl-cf-<w> flow runs order check -> build -> invalidate -> images -> runs -> receipts and refuses bad
  arguments without touching results/phase2;
* results/phase2 (must be published; an empty / invalidated tree fails): all five width receipts (TT-07) are PASS and
  the summary is present, every receipt and aggregate is accepted by the landed validator, the details documents bind
  their aggregates, widths are published in ascending order, a width receipt is PASS only when every cell is PASS, and
  a PASS CF workload receipt carries a passing BL-simulator pairing;
* no gate is credited without its RTL evidence: O-10 / O-12 / V-016 / ISA-10 are BLOCKED (with RTL citations that must
  still hold) while the simulated RTL has no register that could show it, the canonical workload runs are explicit
  NOT_RUN rows, workload receipts claim scoped credit only, and G3 is PASS only when every row is;
* the shared kernels keep every strided / indexed vector access within 256 elements (HW-SAFE-01 item 5);
* V-022 / HW-SAFE-01 item 3 on regular RVV stores (scripts/vstart_rvv.py): the judge tells every kind of wrong restart
  apart and insists on restarts after the first register of a 64 B beat; the published runs pass on both simulators;
* HW-011 / ISA_ABI_SPEC section 3 on OP-V words (scripts/opv_decode.py): the legality model agrees with the pinned
  binutils on every encoding class and with the VPU's issue check (tt_vec_illegal.sv under Verilator) on every class,
  vtype and register choice; the judge tells every kind of wrong trap or leftover apart; the published runs pass.
"""
import glob
import json
import os
import shutil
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
    assert sorted(shapes) == ["A2048"] + ["W%d" % i for i in range(1, 8)]
    gemm = {w: s for w, s in shapes.items() if w.startswith("W")}
    assert len(set(gemm.values())) == 7
    for wid, (m, n, k) in gemm.items():
        assert m * n * k <= p2workloads.ROI_MACS


def test_attention_is_canonical_and_reuses_kv_beyond_the_normal_l2():
    """BENCHMARK_PERF_SPEC.md section 2 CD-012: the RTL attention workload is a canonical CF_ATTN_CONFIGS entry with
    T >= 2048 whose K/V bytes per head exceed the normal L2 left beside the SPM ways, reused by >= 2 query blocks;
    both algorithms run, each in a CF image (RVV_CF) paired with a BL image (RVV_BL on the BL simulator)."""
    canon = {a[0]: a[1:] for a in p2workloads.attn_workloads()}
    att = [t for t in p2catalog.TESTS if t.get("kind") == "attention"]
    assert {t["workload"] for t in att} == {"A2048"}
    c = p2workloads.attn_case("A2048")
    assert (c["tokens"], c["heads"], c["head_dim"]) == canon["A2048"] and c["tokens"] >= 2048
    assert c["kv_bytes_per_head"] > c["normal_l2_bytes"] and c["qblocks"] >= 2
    assert len({i // c["br"] for i in c["rows"]}) == c["qblocks"]
    for algo in (0, 1):
        pair = [t for t in att if t["algos"] == [algo]]
        assert sorted(t["variants"][0] for t in pair) == ["BL", "CF"] and len({t["pair"] for t in pair}) == 1
        assert all(t["cf_modes"] == ["RVV_CF"] for t in pair)


def test_attention_rows_equal_the_oracle_reference():
    Q, K, V = numerics.attention_inputs(0x1234, 40, 2, 8)
    full = numerics.attention_ref(Q, K, V, 40, 2, 8)
    rows = [0, 1, 17, 39]
    want = [full[(h * 40 + i) * 8 + k] for h in range(2) for i in rows for k in range(8)]
    assert p2numeric.attention_rows(Q, K, V, 40, 2, 8, rows) == want


def _attn_rec(test, mode, fused):
    _, expect, _, ref = p2numeric.case(test)
    info = dict.fromkeys(p2numeric.ATTN_INFO, 0)
    info.update(expect)
    out = [numerics.float_to_fp16(x) for x in ref]
    m = {"RVV_BL": 1, "RVV_CF": 2}[mode]
    words = [info[k] for k in p2numeric.ATTN_INFO] + [0] * (p2numeric.INFO_WORDS - len(p2numeric.ATTN_INFO))
    data = struct.pack("<%dQ" % p2numeric.INFO_WORDS, *words) + struct.pack("<%dH" % len(out), *out)
    return (p2numeric.REC_WORKLOAD, [p2numeric.WL_ATTN | m << 8 | fused << 16, 1000, 900, 0], data)


def test_numeric_judge_split_attention_images(tmp_path):
    cf_t, bl_t = (p2catalog.by_name([n])[0] for n in ("attn_a2048_fused", "attn_a2048_fused_bl"))
    cf_run = _run(tmp_path, [_case("a", 3), _attn_rec(cf_t, "RVV_CF", 1), _case("(end)", 4)], CF_COUNTERS, "cf.bin")
    bl_run = _run(tmp_path, [_case("a", 2), _attn_rec(bl_t, "RVV_BL", 1), _case("(end)", 3)], None, "bl.bin")
    chk = p2numeric.check(cf_run, cf_t, 128, "CF")
    assert chk["verdict"] == "PASS", chk["failures"]
    assert p2numeric.check(bl_run, bl_t, 128, "BL")["verdict"] == "PASS"
    assert p2numeric.pair(cf_run, bl_run, tuple(cf_t["cf_modes"]))["verdict"] == "PASS"
    # an unfused record in the fused image, or a missing RVV_CF record, is a FAIL
    wrong = _run(tmp_path, [_case("a", 3), _attn_rec(cf_t, "RVV_CF", 0), _case("(end)", 4)], CF_COUNTERS, "w.bin")
    assert p2numeric.check(wrong, cf_t, 128, "CF")["verdict"] == "FAIL"
    assert p2numeric.check(bl_run, cf_t, 128, "CF")["verdict"] == "FAIL"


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


@pytest.mark.parametrize("prev", [None, "FAIL", "BLOCKED"])
def test_qualify_width_refuses_unless_the_predecessor_width_passed(tmp_path, prev):
    """SPEC.md sections 4 / 7 ascending order: VLEN 256 is refused (exit 2, before anything is touched) when the
    VLEN 128 width receipt is missing or not PASS; run in a sandbox copy so the real results are never read."""
    for rel in ("experiments/phase1_bl_qual/env.sh", "experiments/phase2_cf_rtl/env.sh",
                "experiments/phase2_cf_rtl/scripts/qualify_width.sh"):
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(REPO_ROOT / rel, tmp_path / rel)
    if prev:
        (tmp_path / "results/phase2/vlen_128").mkdir(parents=True)
        (tmp_path / "results/phase2/vlen_128/manifest.json").write_text(json.dumps(dict(status=prev)))
    env = dict(os.environ, P1_OUT=str(tmp_path / "out1"), P2_OUT=str(tmp_path / "out2"))
    r = subprocess.run(["bash", str(tmp_path / "experiments/phase2_cf_rtl/scripts/qualify_width.sh"), "256",
                        "--order-check-only"], capture_output=True, text=True, env=env)
    assert r.returncode == 2, r.stdout + r.stderr
    assert ("not PASS" if prev else "has no width receipt") in r.stderr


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


def test_every_width_and_the_summary_are_published():
    """No silent pass on an empty / invalidated results/phase2: the five width receipts (TT-07, PASS), their gate cells
    (TT-08, V-016, ISA-10; whatever their status) and the cross-width summary must be published."""
    MR = _make_receipts()
    assert _widths() == list(p2lib.VLENS), "published widths %s" % _widths()
    for v in p2lib.VLENS:
        d = RES / ("vlen_%d" % v)
        assert (d / "qualification.json").is_file(), d
        assert _load(d / "manifest.json")["status"] == "PASS", v
        for c in MR.GATE_CELLS.values():
            assert _load(d / c["file"])["status"] in ("PASS", "BLOCKED"), (v, c["file"])
    assert (RES / "cf_qualification_summary.json").is_file()
    assert subprocess.run([sys.executable, str(P2 / "scripts" / "make_receipts.py"), "--status"],
                          capture_output=True).returncode == 0


class _FakeWidth:
    """The two members make_receipts.judge_gate uses, over synthetic runs."""

    def __init__(self, tmp_path, cases, counters):
        self.res = str(tmp_path)
        (tmp_path / "verdicts").mkdir()
        for image, cs in cases.items():
            (tmp_path / "verdicts" / (image + ".json")).write_text(json.dumps(dict(
                cases={k: dict(verdict=v, compared=1) for k, v in cs.items()})))
        self.counters = counters

    def run(self, t):
        return dict(counters={"top.cfunit." + k: v for k, v in self.counters.items()})


@pytest.mark.parametrize("case,counters,want", [
    ("PASS", {}, "BLOCKED"),                                      # the RTL has no such register
    ("PASS", {"cnt_bridge_max_outstanding": 1}, "FAIL"),          # it has, and one bridge at a time is what it shows
    ("PASS", {"cnt_bridge_max_outstanding": 2}, "PASS"),
    ("FAIL", {"cnt_bridge_max_outstanding": 2}, "FAIL"),
    ("FAIL", {}, "FAIL"),
    (None, {}, "NOT_RUN")])
def test_a_gate_is_pass_only_on_cases_and_rtl_evidence(tmp_path, case, counters, want):
    MR = _make_receipts()
    W = _FakeWidth(tmp_path, {"cf_bridge": {"O-12/x": case} if case else {}}, counters)
    j = MR.judge_gate(W, [dict(name="cf_bridge", status="PASS")], "O-12")
    assert j["status"] == want
    blockers = MR.gate_blockers({"O-12": j}, want)
    assert bool(blockers) == (want != "PASS")
    if want == "BLOCKED":
        assert "cnt_bridge_max_outstanding" in blockers[0]["reason"]
        assert "decode.scala:545-563" in blockers[0]["evidence"]


def test_blocker_citations_point_at_the_rtl():
    for path, lo, hi, text, _ in _make_receipts().BLOCKER_CITATIONS:
        assert text in "\n".join((REPO_ROOT / path).read_text().splitlines()[lo - 1:hi]), (path, lo, hi)


def test_published_gates_are_credited_only_with_their_evidence():
    """Re-derived from the published register reports: a gate whose register is absent is BLOCKED in its cell and never
    listed as a credited gate of an image, a width or a gate cell."""
    MR = _make_receipts()
    for v in _widths():
        d = RES / ("vlen_%d" % v)
        blocked = set()
        for spec in MR.GATE_CELLS.values():
            rec = _load(d / spec["file"])
            for g, j in rec["correctness"]["orderings"].items():
                for image, reg, minimum, _ in MR.GATE_EVIDENCE.get(g, []):
                    vals = [x for k, x in _load(d / "counters" / (image + ".json")).items() if k.endswith("." + reg)]
                    ev = next(e for e in j["rtl_evidence"] if e["counter"] == reg)
                    assert ev["value"] == (sum(vals) if vals else None), (v, g, reg)
                    assert j["status"] != "PASS" or sum(vals) >= minimum, (v, g, reg)
                if j["status"] == "BLOCKED":
                    blocked.add(g)
                    assert any(b["reason"].startswith(g + ":") for b in rec["blockers"]), (v, g)
        det = _load(d / "qualification.details.json")
        assert blocked == {g for c in det["gate_cells"].values() for g, x in c["gates"].items() if x == "BLOCKED"}
        not_credited = blocked | set(MR.SCOPED_GATES)
        for p in [d / "manifest.json"] + [d / f for f in MR.cell_files().values()]:
            r = _load(p)
            assert not not_credited & set(r.get("gates") or []), p
        for t in p2catalog.TESTS:
            st = _load(d / "receipts" / (t["name"] + ".json"))["gate_status"]
            assert {g for g in t["ids"] if g in not_credited} == set(st), (v, t["name"])


def test_o09_credit_carries_its_raw_evidence():
    """O-09 is credited (cf_bridge image, TT-08 cell) only with the raw rounds and the live overlap count next to it:
    >= 8 rounds, hidden time >= half the shorter phase (recomputed here in integers), counter > 0."""
    for v in _widths():
        for f in ("cf_bridge", "ordering"):
            r = _load(RES / ("vlen_%d" % v) / "receipts" / (f + ".json"))
            assert "O-09" in r["gates"], (v, f)
            ev = r["correctness"]["orderings"]["O-09"]
            rounds = ev["progress"]["rounds"]
            b, l, bl = (sum(x[k] for x in rounds) for k in ("bridge", "loads", "bridge_then_loads"))
            assert len(rounds) >= 8 and all(type(x[k]) is int and x[k] > 0 for x in rounds for k in x), (v, f)
            assert 2 * (b + l - bl) >= min(b, l), (v, f)
            hw = ev["hardware_evidence"]
            assert hw["counter"] == "cnt_bridge_overlap_loads" and type(hw["value"]) is int and hw["value"] > 0
            assert hw["value"] == sum(x for k, x in _load(RES / ("vlen_%d" % v) / "counters" / "cf_bridge.json").items()
                                      if k.endswith("." + hw["counter"]))


@pytest.mark.parametrize("overlap,then,want", [(5, 120, "credited"), (0, 120, "FAIL"), (5, 190, "FAIL"),
                                               (None, 120, "BLOCKED")])
def test_an_image_is_not_credited_with_a_gate_its_evidence_fails(tmp_path, overlap, then, want):
    MR = _make_receipts()
    W = _FakeWidth(tmp_path, {}, {} if overlap is None else {"cnt_bridge_overlap_loads": overlap})
    (tmp_path / "verdicts" / "cf_bridge.json").write_text(json.dumps(dict(o09_timing=dict(
        rounds=[dict(bridge=50, loads=150, bridge_then_loads=then)] * 8, bridge_cycles=400, loads_cycles=1200,
        bridge_then_loads_cycles=8 * then, hidden_cycles=8 * (200 - then)))))
    credited, open_ = MR.image_gates(W, dict(name="cf_bridge", ids=["O-09"]), "PASS")
    assert (credited, {g: x["status"] for g, x in open_.items()}) == (
        (["O-09"], {}) if want == "credited" else ([], {"O-09": want}))


def test_g3_is_open_while_any_row_is_not_pass():
    """SPEC.md section 7 G3 / VERIFICATION_SPEC.md section 6: the canonical workload runs are explicit rows of every
    aggregate, and one row that is not PASS keeps G3 open."""
    MR = _make_receipts()
    summ, det = _load(RES / "cf_qualification_summary.json"), _load(RES / "cf_qualification_summary.details.json")
    rows = {(e["test_id"], e["cell_id"]): e["status"] for e in summ["entries"]}
    for v in p2lib.VLENS:
        canon = MR.canonical_rows(v)
        assert len(canon) == 26 and {(r["test_id"], r["cell_id"]) for r in canon} == {
            ("IT-113" if w[0] == "W" else "IT-114", "%s/%s/vlen%d" % (w, var, v)) for var in ("BL", "CF")
            for w in ["W%d" % i for i in range(1, 8)] + [a + s for a in ("A2048", "A4096", "A256H2")
                                                        for s in ("", "-unfused")]}
        assert {r["variant"] for r in canon} == {"BL", "CF"}
        for r in canon:
            assert rows[(r["test_id"], r["cell_id"])] == "NOT_RUN", r     # until a catalog image runs it
    not_pass = [e for e in summ["entries"] if e["status"] != "PASS"]
    assert det["g3_status"] == ("OPEN" if not_pass else "PASS")
    assert sum(len(x) for st in det["g3_open"].values() for x in st.values()) == len(not_pass)
    assert det["totals"] == summ["totals"]
    orderings = [w["gates"][o] for w in det["widths"].values() for o in MR.ORDERING_IDS]
    assert (det["cacheflex_mechanism_equivalent"]["status"] == "PASS") == all(x == "PASS" for x in orderings)


def test_workload_receipts_claim_scoped_credit_only():
    """BENCHMARK_PERF_SPEC.md section 2 CD-012: PROJECT_EXTENSION, the exact sampling in the ROI metadata, BL streams
    every K/V block, fused CF pins a subset below 512 KiB and streams the rest."""
    for v in _widths():
        for t in (t for t in p2catalog.TESTS if t.get("kind")):
            r = _load(RES / ("vlen_%d" % v) / "receipts" / (t["name"] + ".json"))
            roi = r["workload"]["roi"]
            assert r["classification"] == "PROJECT_EXTENSION" and roi["credit"], t["name"]
            # no workload-level gate is credited outright; the idle run's V-018 does not depend on the shape
            assert set(r["gates"]) == ({"V-018"} if t.get("idle") else set()), t["name"]
            if t["kind"] == "gemm":
                assert roi["M"] * roi["N"] * roi["K"] < roi["full"]["M"] * roi["full"]["N"] * roi["full"]["K"]
                continue
            kv = roi["kv"]
            assert roi["query_rows"] < roi["full"]["query_rows"] and roi["kv_tokens"] == roi["full"]["tokens"]
            assert roi["query_blocks"] >= 2 and roi["br"] >= p2workloads.kernel_param("CF_UKR_MR")
            if t["variants"] == ["BL"]:
                assert kv["pinned_blocks"] == 0
            elif t["algos"] == [1]:
                assert 0 < kv["pinned_bytes"] < 512 * 1024 and kv["streamed_block_uses"] > 0


def test_shared_kernels_keep_strided_accesses_short():
    """MICROARCH_HW_SPEC.md section 3 HW-SAFE-01 item 5: strided / indexed / strided-segment regular vector memory ops
    of the shared kernels touch <= 256 lines each: the capped vlse16 of cf_vec_gather_u16, and the aligned e32/m1 accesses of
    the U50 acceptance program (VLMAX = 64 at VLEN 2048)."""
    import re
    op = re.compile(r"\bv[ls](?:s|ux|ox)(?:seg\d)?(?:e|ei)\d+(?:_v|\.v)|__riscv_v[ls](?:s|ux|ox)\w*")
    # the escapes of an asm string would hide the start of a mnemonic: "\\tvlse32.v"
    text = {p: re.sub(r"\\[nt]", "  ", p.read_text()) for ext in ("*.c", "*.h", "*.S") for p in sorted((REPO_ROOT / "sw").rglob(ext))}
    hits = [(p.name, m.group(0)) for p, t in text.items() for m in op.finditer(t)]
    assert hits == [("u50_accept.c", "vlse32.v"), ("u50_accept.c", "vluxei32.v"), ("u50_accept.c", "vsuxei32.v"),
                    ("cf_vec.c", "vlse16.v")]
    accept = text[REPO_ROOT / "sw" / "apps" / "u50_accept.c"]
    for m in op.finditer(accept):
        stmt = accept[accept.rindex("__asm__", 0, m.start()):m.start()]
        assert re.findall(r"vsetvli[^\n]*?, (e\d+, mf?\d)", stmt) == ["e32, m1"], m.group(0)
    # BEAT_EEW appends the width, so the pattern above does not see the stores of U50-V09b.  Their stride is the element size and
    # index k is the offset of element k: each stays inside one register group of 8, which is 32 lines at VLEN 2048
    split = re.compile(r"\b(v[ls](?:s|ux|ox)(?:seg\d)?(?:e|ei))\"")
    assert [(p.name, m) for p, t in text.items() for m in split.findall(t)] == [("u50_accept.c", "vsse"), ("u50_accept.c", "vsuxei")]
    assert '[st] "r"((size_t)1 << e)' in accept and "idx[i] = i & (((size_t)1 << e) - 1u) ? 0u : (uint8_t)i;" in accept
    src = (REPO_ROOT / "sw" / "kernels" / "cf_vec.c").read_text()
    assert int(re.search(r"#define CF_VEC_STRIDED_MAX_VL (\d+)u", src).group(1)) <= 256
    gather = src[src.index("void cf_vec_gather_u16("):]
    gather = gather[:gather.index("vlse16.v")]
    assert "cap = CF_VEC_STRIDED_MAX_VL" in gather and "mv t2, %[cap]" in gather and "vsetvli t0, t2" in gather


def test_long_strided_load_receipts():
    """The HW-SAFE-01 item 5 evidence, BL and CacheFlex simulator alike: with the RTL assertions on, the 256-element cap
    passes and longer loads trip BoomCore's no-commit watchdog; with them off the longer loads complete correctly."""
    d = RES / "known_limitations" / "long_strided_load"
    agg = _load(d / "repro.json")
    assert CR.validate_aggregate_file(str(d / "repro.json")) == []
    got = {}
    for e in agg["entries"]:
        r = _load(d / e["receipt"]["path"])
        assert CR.validate_receipt_file(str(d / e["receipt"]["path"])) == []
        key = (r["variant"], r["workload"]["shape"]["dims"]["elements"], r["rtl_assertions_enabled"])
        got[key] = r["status"]
        assert r["correctness"]["watchdog_fired"] == (r["status"] == "FAIL")
    want = {(sim, vl, on): "FAIL" if on and vl > 256 else "PASS" for sim in ("BL", "CF-OFF")
            for vl in (256, 384, 416, 448) for on in (True, False) if on or vl > 256}
    assert got == want


# ---- V-022 / HW-SAFE-01 item 3: regular RVV stores restarted at vstart != 0 ---------------------------------------
def _vst_record(V, vlenb, idx, vstart, vl, vm, edit=None, done=True, meta5=0, paged=0, base=64, op="vse", lmul=3,
                stride=0):
    """One record as tests/cf_vstart.c logs it: vse8.v e8,m8 (or another e8 store of 8 registers in all) with the
    reference memory image, then edit(bytearray)."""
    nf, vlmax = 8 >> lmul, vlenb << lmul
    base += (vlmax - 1) * -stride if stride < 0 else 0
    win = 4096 if paged else base + 8 * vlenb + 64
    meta = [V.OPS.index(op) | 0 << 4 | lmul << 8 | vm << 12 | nf << 16 | paged << 28 | idx << 40,
            vstart | vl << 16 | vlmax << 32, base | win << 32, stride % (1 << 64), vl << 32, meta5, 0]
    src, follow = V.gen_bytes(8 * vlenb, V.SEED_DATA), V.gen_bytes(2 * vlenb, V.SEED_FOLLOW)
    c = V.decode(meta)
    data = bytearray([V.BG]) * win
    for i in range(vstart, vl):
        if V.mask_bit(c, vlenb, i):
            for f in range(nf):
                data[base + i * (stride or nf) + f] = src[(f * vlenb << lmul) + i]
    data += follow + bytes([V.BG]) * 64
    if edit:
        edit(data)
    data += bytes(-len(data) % 64)
    return struct.pack("<II7Q", V.REC_DONE if done else V.REC_VST, len(data), *meta) + bytes(data)


def _vst_descending(V, vlenb, idx, masks=(1, 0)):
    """vsse8.v e8,m8 with stride -1, restarted: a full run must contain it unmasked and masked."""
    return [_vst_record(V, vlenb, idx + i, 1, 8 * vlenb, vm, op="vsse", stride=-1) for i, vm in enumerate(masks)]


def _vst_verdict(tmp_path, V, vlen, records, hung=(), total=None):
    total = len(records) if total is None else total
    body = b"".join(records) + struct.pack("<II7Q", V.REC_END, 0, total, 0, total, 0, 0, 0, 0)
    f = tmp_path / "slice.out.bin"
    f.write_bytes(struct.pack("<5Q", p2lib.OUT_MAGIC, 64 + len(body), len(records) + 1, vlen // 8, V.TEST_ID)
                  + bytes(24) + body)
    return V.judge([str(f)], set(hung), vlen, total)


def test_vstart_judge_finds_every_kind_of_wrong_restart(tmp_path):
    """vse8.v e8,m8 vstart=32 vl>32 (the spec's example: register 2 of a 4-register beat at VLEN 128)."""
    import vstart_rvv as V

    def poke(at, val):
        return lambda d: d.__setitem__(at, val)

    def outcome(**kw):
        rec = _vst_record(V, 16, 0, 32, 100, kw.pop("vm", 1), **kw)
        return _vst_verdict(tmp_path, V, 128, [rec])["case_outcomes"]["0"]
    follow_at = 64 + 128 + 64
    for vm in (1, 0):
        assert outcome(vm=vm) == "OK"
        assert outcome(vm=vm, edit=poke(64 + 31, 0)) == "PRE_VSTART"
        assert outcome(vm=vm, edit=poke(64 + 100, 0)) == "OUTSIDE"                  # tail element
        assert outcome(vm=vm, edit=poke(63, 0)) == "OUTSIDE"                        # guard
        assert outcome(vm=vm, edit=poke(follow_at, 0)) == "FOLLOW_ON"
    assert outcome(edit=poke(64 + 32, V.BG)) == "WRONG_DATA"                        # first resumed element missing
    v = _vst_verdict(tmp_path, V, 128, [_vst_record(V, 16, 0, 32, 100, 1, done=False)], hung=[0])
    assert v["case_outcomes"] == {"0": "HANG"} and v["verdict"] == "FAIL"
    assert outcome(paged=1, base=2048 - 48, meta5=1 | 48 << 8) == "OK"              # one fault, at the page boundary
    assert outcome(paged=1, base=2048 - 48, meta5=1 | 32 << 8) == "TRAP"            # reported a register too low
    assert outcome(paged=1, base=2048 - 48, meta5=2 | 48 << 8) == "TRAP"


def test_vstart_verdict_needs_the_mid_beat_restarts(tmp_path):
    """MICROARCH_HW_SPEC.md section 3 HW-SAFE-01 item 3: a run is a PASS at VLEN 128 / 256 only if stores restarted
    after the first register of their 64 B beat, unmasked and masked, by a written vstart and by a page fault."""
    import vstart_rvv as V
    for vlen, first in ((128, 32), (256, 32)):
        vb = vlen // 8

        def recs(keep=lambda vm, paged: True, start=first, desc=(1, 0)):
            rows = [(vm, paged) for vm in (1, 0) for paged in (0, 1) if keep(vm, paged)]
            out = []
            for i, (vm, paged) in enumerate(rows):
                probe = V.decode(struct.unpack_from("<7Q", _vst_record(V, vb, i, 0, 8 * vb, vm, paged=paged), 8))
                hit = next(e for e in range(vb, 8 * vb) if V.mask_bit(probe, vb, e))
                out.append(_vst_record(V, vb, i, 0, 8 * vb, vm, paged=1, base=2048 - hit, meta5=1 | hit << 8) if paged
                           else _vst_record(V, vb, i, start, 8 * vb, vm))
            return out + _vst_descending(V, vb, len(out), desc)
        ok = _vst_verdict(tmp_path, V, vlen, recs())
        assert (ok["verdict"], ok["problems"]) == ("PASS", [])
        for drop in ((1, 0), (0, 0), (1, 1), (0, 1)):
            v = _vst_verdict(tmp_path, V, vlen, recs(lambda *k, d=drop: k != d))
            assert v["verdict"] == "FAIL" and set(v["counts"]) == {"OK"} and v["problems"], drop
        for desc in ((1,), (0,)):
            v = _vst_verdict(tmp_path, V, vlen, recs(desc=desc))
            assert v["verdict"] == "FAIL" and any("stride -EEW" in p for p in v["problems"]), desc
        # an unaligned element offset inside a register that starts a beat does not count
        v = _vst_verdict(tmp_path, V, vlen, recs(start=vb // 2))
        assert v["verdict"] == "FAIL" and any("vstart=32" in p for p in v["problems"])


def test_vstart_verdict_needs_the_long_segment_and_descending_restarts(tmp_path):
    """VERIFICATION_SPEC.md section 2 V-022 at VLEN >= 512: a run is a PASS only if segment stores, descending adjacent
    segment stores (stride -nf*EEW/8) and descending adjacent stores (stride -EEW/8) of more than 256 fields were
    restarted, unmasked and masked; a gapped negative stride does not count."""
    import vstart_rvv as V
    shapes = [(vm, op, lmul, stride) for vm in (1, 0) for op, lmul, stride in (
        ("vsseg", 2, 0), ("vssseg", 2, -2), ("vsse", 3, -1))]

    def verdict(rows, vl=lambda lmul: (64 << lmul) - 1):
        return _vst_verdict(tmp_path, V, 512, [_vst_record(V, 64, i, 65, vl(lmul), vm, op=op, lmul=lmul, stride=stride)
                                               for i, (vm, op, lmul, stride) in enumerate(rows)])
    ok = verdict(shapes)
    assert (ok["verdict"], ok["problems"]) == ("PASS", [])
    for drop in shapes:
        v = verdict([x for x in shapes if x != drop])
        assert v["verdict"] == "FAIL" and set(v["counts"]) == {"OK"}, drop
        assert len(v["problems"]) == 1 + (drop[1] == "vsse"), drop                  # vsse: also the only stride -EEW
    for op, gapped in (("vssseg", -3), ("vsse", -2)):                               # descending, but not adjacent
        v = verdict([(vm, o, lmul, gapped if o == op else stride) for vm, o, lmul, stride in shapes])
        assert v["verdict"] == "FAIL" and set(v["counts"]) == {"OK"} and len(v["problems"]) == (4 if op == "vsse" else 2), op
    v = verdict(shapes, vl=lambda lmul: (64 << lmul) // 2)                          # 256 fields: not past the mask
    assert v["verdict"] == "FAIL" and set(v["counts"]) == {"OK"} and len(v["problems"]) == 6


def test_vstart_rvv_receipts(monkeypatch):
    """The published V-022 regression of regular RVV stores: every case of both simulators OK at every width, repeated
    here from the published result buffers."""
    import vstart_rvv as V
    d = RES / "vstart_rvv"
    decode, cases = V.decode, []
    monkeypatch.setattr(V, "decode", lambda meta: cases.append(decode(meta)) or decode(meta))    # what rejudge() reads
    agg = _load(d / "vstart_rvv.json")
    assert CR.validate_aggregate_file(str(d / "vstart_rvv.json")) == []
    seen = set()
    for e in agg["entries"]:
        path = d / e["receipt"]["path"]
        r = _load(path)
        assert CR.validate_receipt_file(str(path)) == []
        vlen, stem = r["vector"]["VLEN_bits"], str(path)[:-len(".json")]
        seen.add((vlen, r["variant"]))
        v = _load(stem + ".verdict.json")
        assert (r["status"], v["verdict"], v["problems"], v["hung_cases"]) == ("PASS", "PASS", [], []), path
        assert not v["git"]["inputs_dirty"] and r["rtl_assertions_enabled"] and not v["rtl_asserts"]
        cases.clear()
        again = V.rejudge(stem + ".dumps.gz", [], vlen, v["total"])
        assert (again["verdict"], again["groups"]) == ("PASS", v["groups"]), path
        for vm in (1, 0):       # V-022: vstart*SEW >= 32 B at every width (the verdict itself needs the other shapes)
            assert any(c["op"] == "vse" and c["vm"] == vm and not c["paged"] and c["vstart"] < c["vl"] and
                       c["vstart"] << c["sewl"] >= 32 for c in cases), (path, vm)
        if vlen < 512:
            for vm in ("unmasked", "masked"):
                for kind in ("restart", "paged"):
                    assert again["groups"]["vse/%s/%s/mid-beat" % (vm, kind)]["OK"] > 0
    assert seen == {(v, s) for v in p2lib.VLENS for s in ("BL", "CF-OFF")}


# ---- HW-011: reserved OP-V words trap at decode, killed vector instructions release what they hold ---------------
@pytest.fixture(scope="module")
def p2env():
    """experiments/phase2_cf_rtl/env.sh: the pinned GCC / binutils and Verilator."""
    out = subprocess.run(["bash", "-c", 'source "$1" >/dev/null 2>&1 && env -0', "-", str(P2 / "env.sh")], check=True,
                         capture_output=True, text=True).stdout
    return dict(x.split("=", 1) for x in out.split("\0") if "=" in x)


def test_opv_model_agrees_with_binutils(p2env):
    """rvv_opv.static_name on every funct3 / funct6 / vm / vs1 class of opcode 0x57, reserved and defined alike."""
    import rvv_opv as R
    words = R.static_words()
    names = R.objdump_names(words, "rv64gcv_zvfh", dict(gcc=p2env["RV_GCC"], objdump=p2env["RV_OBJDUMP"]))
    differ = [(hex(w), R.static_name(w), n) for w, n in zip(words, names) if (n is None) != (R.static_name(w) is None)]
    assert differ == [] and len(words) > 1500 and 500 < names.count(None) < 1000


def test_opv_issue_check_equals_the_model(p2env, tmp_path, monkeypatch):
    """The pinned tt_vec_illegal.sv: every class with several register choices under every vtype; an edit is noticed."""
    import opv_decode as D
    monkeypatch.setenv("PATH", p2env["PATH"])
    monkeypatch.setenv("CXX", p2env["CXX"])
    inputs, differ = D.unit_check(str(tmp_path / "pinned"))
    assert differ == [] and len(inputs) > 400_000
    src = (REPO_ROOT / "3rdparty/chipyard/generators/boom/src/main/resources/vsrc/vpu/tt_vec_illegal.sv").read_text()
    check = "if (!opv_defined(i_inst)) il = 1'b1;"
    assert src.count(check) == 1
    (tmp_path / "vpu").mkdir()
    (tmp_path / "vpu" / "tt_vec_illegal.sv").write_text(src.replace(check, ""))
    assert D.unit_check(str(tmp_path / "edited"), str(tmp_path / "vpu"))[1]


def _opv_meta(D, i, c, **edit):
    """The record tests/cf_opv.c writes for a case that went as the specification says, then edited."""
    why, vl = D.expected_reason(c), 64
    xcpt = c.how == D.XCPT
    trap = xcpt or c.how == D.EXEC and why is not None
    f = dict(word=c.word, traps=int(trap), cause=(4 if xcpt else 2) if trap else 0,
             to=(1 if c.priv in (0, 1) else 3) if trap else 0, where=(2 if xcpt else 1) if trap else 0, mem_ok=1, x8=0, f8=0,
             csr_bad=0, priv=c.priv & 3, tval=int(xcpt), regs=0, vs=D.VS_CLEAN if trap else 0, fcsr=0, vcsr=0, vl0=vl,
             vl_trap=vl if trap else 0, vl_after=vl, vstart_trap=c.vstart if trap else 0, vtype0=c.vtype, vtype_diff=0)
    f.update(edit)
    return [i | f["word"] << 32, f["traps"] | f["cause"] << 8 | f["to"] << 16 | f["where"] << 24 | f["mem_ok"] << 32 |
            f["x8"] << 33 | f["f8"] << 34 | f["csr_bad"] << 35 | f["priv"] << 40, f["tval"],
            f["regs"] | f["vs"] << 32 | f["fcsr"] << 40 | f["vcsr"] << 48,
            f["vl0"] | f["vl_trap"] << 16 | f["vl_after"] << 32 | f["vstart_trap"] << 48, f["vtype0"], f["vtype_diff"]]


def _opv_record(D, i, c, **edit):
    if c.how != D.DATA:
        return struct.pack("<II7Q", D.REC_CASE, 0, *_opv_meta(D, i, c, **edit))
    f = dict(word=c.word, wrong=0, first=0, traps=0, vl=64, vl0=64, rid=D.REC_DATA)
    f.update(edit)
    return struct.pack("<II7Q", f["rid"], 0, i | f["word"] << 32, f["wrong"], f["first"], f["traps"],
                       f["vl"] | f["vl0"] << 16, 0, 0)


def _opv_verdict(tmp_path, D, cs, edits=None, drop=(), hung=(), total=None):
    recs = [_opv_record(D, i, c, **(edits or {}).get(i, {}))
            for i, c in enumerate(cs) if i not in drop and i not in hung]
    body = b"".join(recs) + struct.pack("<II7Q", D.REC_END, 0, len(cs) if total is None else total, *[0] * 6)
    f = tmp_path / "slice.out.bin"
    f.write_bytes(struct.pack("<5Q", p2lib.OUT_MAGIC, 64 + len(body), len(recs) + 1, 128 // 8, D.TEST_ID) + bytes(24) +
                  body)
    return D.judge([str(f)], set(hung), 128, cs)


def test_opv_judge_finds_every_kind_of_wrong_outcome(tmp_path):
    import opv_decode as D
    add, bad = D.R.encode(0, D.R.OPIVV), D.REPORTED[0]                             # vadd.vv v8,v16,v24; reserved
    assert D.R.static_name(add) == "vadd.vv" and D.R.static_name(bad) is None
    mk = lambda w, how, priv: D.Case(w, 2 << 3, how, priv, 0, 0, 1, 0, 0)          # noqa: E731
    cs = [mk(bad, D.EXEC, 3), mk(bad, D.EXEC, 1), mk(bad, D.EXEC, 16), mk(bad, D.RET, 0), mk(bad, D.XCPT, 0),
          mk(add, D.EXEC, 3), mk(add, D.BR, 1), D.data_cases()[0]]
    v = _opv_verdict(tmp_path, D, cs)
    assert (v["verdict"], v["counts"], v["problems"]) == ("PASS", {"OK": len(cs)}, [])
    for i, edit, want in ((0, dict(traps=0), "NO_TRAP"), (0, dict(cause=4), "WRONG_TRAP"), (0, dict(where=0), "WRONG_TRAP"),
                          (0, dict(tval=bad), "WRONG_TRAP"), (1, dict(to=3), "WRONG_TRAP"), (2, dict(to=1), "WRONG_TRAP"),
                          (0, dict(vs=3), "STATE"), (1, dict(vl_trap=0), "STATE"), (0, dict(vtype_diff=1), "STATE"),
                          (0, dict(fcsr=1), "STATE"), (0, dict(regs=1 << 8), "STATE"), (3, dict(traps=1), "FALSE_TRAP"),
                          (4, dict(traps=2), "FALSE_TRAP"), (4, dict(cause=2, tval=0), "WRONG_TRAP"),
                          (5, dict(traps=1), "FALSE_TRAP"), (5, dict(regs=1 << 9), "STATE"), (5, dict(x8=1), "STATE"),
                          (6, dict(regs=1 << 8), "STATE"), (6, dict(mem_ok=0), "FOLLOW_ON"),
                          (3, dict(csr_bad=1), "FOLLOW_ON"), (1, dict(vl_after=1), "FOLLOW_ON"),
                          (2, dict(priv=3), "STATE"), (7, dict(wrong=1), "WRONG_DATA"), (7, dict(vl=32), "WRONG_DATA"),
                          (7, dict(vl=0, vl0=0), "WRONG_DATA"), (7, dict(traps=1), "FALSE_TRAP"),
                          (7, dict(word=add), "STATE"), (7, dict(rid=D.REC_CASE), "STATE")):
        v = _opv_verdict(tmp_path, D, cs, {i: edit})
        assert v["verdict"] == "FAIL" and [(f["idx"], f["outcome"]) for f in v["failures"]] == [(i, want)], (i, edit)
    assert _opv_verdict(tmp_path, D, cs, {5: dict(regs=1 << 8)})["verdict"] == "PASS"                # vadd's own vd
    v = _opv_verdict(tmp_path, D, cs, hung=(3,))
    assert v["verdict"] == "FAIL" and v["counts"] == {"OK": len(cs) - 1, "HANG": 1}
    for kw in (dict(drop=(2,)), dict(total=len(cs) - 1)):                                        # lost case, other table
        v = _opv_verdict(tmp_path, D, cs, **kw)
        assert v["verdict"] == "FAIL" and set(v["counts"]) == {"OK"} and v["problems"]


@pytest.mark.parametrize("vlen", p2lib.VLENS)
def test_opv_case_table_covers_every_class(vlen):
    """Each reserved class executed and killed, each defined class executed and killed, at M, S and U, with every
    follow-on; the two words that stopped guest Linux run in every way."""
    import opv_decode as D
    cs, R = [c for c in D.cases(vlen) if c.how != D.DATA], D.R
    data = [c for c in D.cases(vlen) if c.how == D.DATA]                             # element loops of 16 .. VLEN steps
    assert data == D.data_cases() and {R.static_name(c.word).split(".")[0] for c in data} == {
        "vredsum", "vredminu", "vredmax", "vwredsumu", "vcompress", "vrgather", "vrgatherei16", "vslideup", "vslidedown",
        "vslide1up", "vslide1down"} and all(R.illegal_reason(c.word, c.vtype) is None and c.follow != 2 for c in data)
    assert {(R.static_name(c.word), c.vtype) for c in data if c.vlsel == 0} >= {
        (n, 3) for n in ("vredsum.vv", "vcompress.vv", "vslideup.vi", "vslidedown.vi")}
    cls = lambda w: (w >> 26, w >> 12 & 7, w >> 25 & 1) + (                                    # noqa: E731
        (w >> 15 & 31,) if (w >> 12 & 7, w >> 26) in R.UNARY or (w >> 12 & 7, w >> 26) == (R.OPIVI, 0x27) else ())
    for reserved in (True, False):
        words = {cls(w) for w in R.static_words() if w >> 12 & 7 != R.OPCFG and (R.static_name(w) is None) == reserved}
        ran = [c for c in cs if c.word >> 12 & 7 != R.OPCFG and (R.static_name(c.word) is None) == reserved]
        for killed in (False, True):
            assert words == {cls(c.word) for c in ran if (c.how != D.EXEC) == killed}, (reserved, killed)
        assert {(c.how, c.priv, c.follow) for c in ran} == {(h, p, f) for h in range(4) for p in D.PRIVS for f in range(4)}
    assert {(c.word, c.how) for c in cs} >= {(w, h) for w in D.REPORTED for h in range(4)}


def test_opv_decode_receipts():
    """The published HW-011 regression: every case of both simulators OK at every width, repeated here from the published
    result buffers."""
    import opv_decode as D
    d = RES / "opv_decode"
    agg = _load(d / "opv_decode.json")
    assert CR.validate_aggregate_file(str(d / "opv_decode.json")) == []
    seen = set()
    for e in agg["entries"]:
        path = d / e["receipt"]["path"]
        r = _load(path)
        assert CR.validate_receipt_file(str(path)) == []
        vlen, stem = r["vector"]["VLEN_bits"], str(path)[:-len(".json")]
        seen.add((vlen, r["variant"]))
        v = _load(stem + ".verdict.json")
        assert (r["status"], v["verdict"], v["problems"], v["hung_cases"]) == ("PASS", "PASS", [], []), path
        assert v["range"] == [0, len(D.cases(vlen))] and v["only"] is None and set(v["counts"]) == {"OK"}
        assert not v["git"]["inputs_dirty"] and r["rtl_assertions_enabled"] and not v["rtl_asserts"]
        again = D.rejudge(stem + ".dumps.gz", [], vlen)
        assert (again["verdict"], again["groups"]) == ("PASS", v["groups"]), path
    assert seen == {(v, s) for v in p2lib.VLENS for s in ("BL", "CF-OFF")}


def test_opv_fix_breaks_no_published_image():
    """Every image and case of the Phase-1 RVV suite and of the CacheFlex qualification that passed on the simulators
    before the fix passes on the simulators of the receipts above, for as many cycles.  Images that take hours may be listed as
    not run: attention, but at no width all variants except at 2048; and at 2048 others whose halves (split_image.py) pass
    every case that the image passed between them."""
    d = RES / "opv_decode"
    reg = _load(d / "regression.json")
    assert (reg["verdict"], reg["broken"], reg["errors"]) == ("PASS", 0, [])
    assert set(reg["widths"]) == {str(v) for v in p2lib.VLENS}
    skipped = {(str(x["vlen"]), x["image"]) for x in reg["not_run"]}
    assert all(x["reason"] for x in reg["not_run"])
    for x in reg["not_run"]:
        if not x["image"].startswith("attn_"):
            h, old = x["halves"], _load(RES / "vlen_2048" / "verdicts" / (x["image"] + ".json"))
            assert x["vlen"] == 2048 and set(h["programs"]) == {x["image"] + "_a", x["image"] + "_b"}, x["image"]
            assert (h["published"], h["now"], h["broken"]) == (old["verdict"], "PASS", []), x["image"]
            assert all((p["now"], p["simulator"]) == ("PASS", "PASS") for p in h["programs"].values()), x["image"]
            assert {c for p in h["programs"].values() for c in p["cases"]} >= set(old["cases"]) - {"(prologue)"}, x["image"]
    assert all(any(t.startswith("attn_") for t in w["suites"]["cacheflex"]) for v, w in reg["widths"].items() if v != "2048")
    for v, w in reg["widths"].items():
        for name, sim in (("bl", "BL"), ("cf_off", "CF")):
            assert _load(d / ("vlen_" + v) / (name + ".json"))["workload"]["simulator_sha256"] == w["simulators"][sim]
        for suite, res in (("rvv", REPO_ROOT / "results" / "phase1"), ("cacheflex", RES)):
            published = {f.stem for f in (res / ("vlen_" + v) / "verdicts").glob("*.json")}
            gone = {t for n, t in skipped if n == v and suite == "cacheflex"}
            assert set(w["suites"][suite]) == published - gone and gone <= published, (v, suite)
            for t, r in w["suites"][suite].items():
                old = _load(res / ("vlen_" + v) / "verdicts" / (t + ".json"))
                assert r["published"] == old.get("verdict", old.get("status")) and r["broken"] == [], (v, t)
                assert r["passing"]["now"] >= r["passing"]["published"] and r["now"] in (r["published"], "PASS"), (v, t)
                if suite == "cacheflex":
                    assert abs(r["cycles"] / r["cycles_published"] - 1) < 0.01, (v, t)


def test_the_halves_of_a_long_image_share_its_work():
    """split_image.py: the edits apply to the sources as they are, and together the halves do what the image does."""
    import split_image as S
    for image, src, var, bounds in (("cf_vm", "cf_vm.c", "i", (("0", "256"), ("0", "128"), ("128", "256"))),
                                    ("cf_fuzz", "cf_fuzz.c", "s", (("0", "CF_FUZZ_NSEEDS"), ("0", "1"), ("1", "CF_FUZZ_NSEEDS"))),
                                    ("cf_fuzz_bp", "cf_fuzz.c", "s", (("0", "CF_FUZZ_NSEEDS"), ("0", "1"), ("1", "CF_FUZZ_NSEEDS")))):
        whole = (P2 / "tests" / src).read_text().splitlines()
        a, b = (S.source(image, h).splitlines() for h in "ab")
        changed = [(w.strip(), x.strip(), y.strip()) for w, x, y in zip(whole, a, b, strict=True) if not w == x == y]
        assert changed == [tuple("for (int {0} = {1}; {0} < {2}; {0}++) {{".format(var, *r) for r in bounds)], image
    assert "#define CF_FUZZ_NSEEDS 2" in whole


def test_the_halves_are_compared_as_one_program():
    import opv_regression as O

    def v(image="PASS", **cases):
        return dict(verdict=image, cases={k: dict(verdict=x) for k, x in cases.items()})
    old = v(x="PASS", y="PASS", z="PASS")
    assert O.compare(old, [v(x="PASS", y="PASS"), v(x="PASS", z="PASS")])["broken"] == []
    assert O.compare(old, [v(x="PASS"), v(x="PASS", z="PASS")])["broken"] == ["y"]
    for a, b in ((v(x="PASS", y="PASS"), v("FAIL", x="FAIL", z="PASS")), (v("FAIL", x="FAIL", y="PASS"), v(x="PASS", z="PASS"))):
        assert O.compare(old, [a, b])["broken"] == ["x", "the image"]


def test_widths_published_in_ascending_order():
    ws = _widths()
    assert ws == list(p2lib.VLENS[:len(ws)]), ws
    for v in ws:
        det = _load(RES / ("vlen_%d" % v) / "qualification.details.json")
        man = _load(RES / ("vlen_%d" % v) / "manifest.json")
        if man["status"] == "PASS":
            assert det["run_order"]["problems"] == [], det["run_order"]


def test_every_phase2_receipt_and_aggregate_is_accepted_by_the_landed_validator():
    MR = _make_receipts()
    for v in _widths():
        d = RES / ("vlen_%d" % v)
        files = MR.cell_files()
        for cell, rel in files.items():
            p = d / rel
            assert p.is_file(), p
            assert CR.validate_receipt_file(str(p)) == [], p
        assert CR.validate_aggregate_file(str(d / "qualification.json"), required_scope=MR.scope([v])) == []
        det = _load(d / "qualification.details.json")
        assert det["aggregate"]["sha256"] == p2lib.sha256(str(d / det["aggregate"]["path"]))
    summ = RES / "cf_qualification_summary.json"
    assert summ.is_file(), summ
    assert CR.validate_aggregate_file(str(summ), required_scope=MR.scope(p2lib.VLENS)) == []
    det = _load(RES / "cf_qualification_summary.details.json")
    assert det["aggregate"]["sha256"] == p2lib.sha256(str(summ))


def test_width_receipts_follow_their_cells():
    for v in _widths():
        d = RES / ("vlen_%d" % v)
        man = _load(d / "manifest.json")
        receipts = [_load(p) for p in sorted(glob.glob(str(d / "receipts" / "*.json")))]
        # the gate cells (TT-08 O-01..O-12, V-016, ISA-10) are their own claims; the width receipt (TT-07) covers the
        # build and the image cells
        own = {c["test_id"] for c in _make_receipts().GATE_CELLS.values()}
        assert {c["test_id"] for c in receipts} >= own
        cells = [_load(d / "build_receipt.json")] + [c for c in receipts if c["test_id"] not in own]
        assert man["status"] == ("PASS" if all(c["status"] == "PASS" for c in cells) else "FAIL")
        for c in cells:
            if c["status"] != "PASS" or c["environment"] != "rtl_sim":
                continue
            assert c["vector"]["vlenb"] == v // 8
            if c["variant"] == "CF" and c["workload"]["shape"]["op"] in ("gemm", "attention"):
                assert c["correctness"]["cross_simulator"]["verdict"] == "PASS", c["test_id"]
            if c["variant"].startswith("BL") or c["variant"] == "CF-OFF":
                assert not any(c["measurements"]["counters"].values()), c["test_id"]
