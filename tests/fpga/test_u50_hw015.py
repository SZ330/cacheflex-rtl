"""HW-015: the lane-decoupling evaluation reads measured netlists, only ever estimates a lower bound, and its
committed document says what its data says."""
import gzip
import json
import sys

import pytest

import fpga_harness as h

sys.path.insert(0, str(h.SCRIPTS))
import hw015_eval as ev  # noqa: E402
import run_u50_soc as soc  # noqa: E402

R1 = h.EVIDENCE / "2026-12-23" / "20261223T090000Z-u50-soc"
COMMITTED = pytest.mark.skipif(not soc.HW015.is_file(), reason="no evaluation is committed yet")


def test_modules_of_the_vector_unit_come_from_the_hierarchy_report():
    text = gzip.decompress((R1 / "U50CacheFlexVLEN128" / "BUILD-06" / "reports" / "utilization_hier_synth.rpt.gz").read_bytes()).decode()
    m = ev.vpu_modules(text)
    assert (m["vecu"], m["regfile"], m["scoreboard"], m["store_buffer"], m["mask_fsm"], m["lq_fifo"]) == \
        (52374, 6702, 19593, 18238, 6461, 5061)
    assert m["vpu"] > sum(m[k] for k in (*ev.OPTIONS["lanes_and_memory"], *ev.KEEP))
    assert ev.vpu_modules("no table") == {}


def _measured(vlen, luts, routed=True):
    mods = {k: 100 * vlen for k in ("vecu", "lq_fifo", "store_buffer", "mask_fsm", "regfile", "scoreboard")}
    return {"luts_after_synth": 2 * luts, "luts_after_opt": luts, "fits_base_5": luts <= ev.REGION, "fits_whole_chip": True,
            "routed": routed, "vpu_luts": mods}


def test_estimates_shrink_only_what_a_narrower_datapath_shrinks():
    meas = {128: _measured(128, 100_000), 256: _measured(256, 200_000), 1024: _measured(1024, ev.REGION + 40_000, False)}
    rows = ev.evaluate(meas, 1024)
    assert list(rows) == ["lanes@256", "lanes@128", "lanes_and_memory@256", "lanes_and_memory@128"]
    # one module of 100 LUTs per bit goes from 1024 to 256 bits, and opt_design halves the design
    assert rows["lanes@256"]["estimated_luts_after_opt"] == ev.REGION + 40_000 - 100 * 768 // 2
    assert rows["lanes_and_memory@256"]["estimated_luts_after_opt"] == ev.REGION + 40_000 - 4 * 100 * 768 // 2
    assert (rows["lanes@256"]["lane_count"], rows["lanes@256"]["beats_per_register"]) == (4, 4)
    assert not rows["lanes@256"]["fits_base_5"] and rows["lanes_and_memory@256"]["fits_base_5"]
    text = ev.conclude(1024, meas[1024], rows, 200_000)
    assert "alone fit from DLEN 128" in text and "no DLEN reaches the largest size that has routed here (200000)" in text
    assert ev.conclude(256, meas[256], {}, 200_000).startswith("not needed")
    meas[1024]["luts_after_opt"] = 4 * ev.REGION
    assert "do not fit at any DLEN" in ev.conclude(1024, meas[1024], ev.evaluate(meas, 1024), 200_000)


@COMMITTED
def test_committed_evaluation_matches_its_document_and_the_receipts():
    d = json.loads(soc.HW015.read_text())
    assert ev.DOC.read_text() == ev.document(d)
    assert set(d["profiles"]) == set(ev.flow.profile_by_id(ev.flow.load_registry()))
    for pid, p in d["profiles"].items():
        m = p["measured"]
        assert bool(p["options"]) == (not m["fits_base_5"]) and p["conclusion"], pid
        r = [x for x in map(h.load, h.EVIDENCE.rglob("BUILD-06/manifest.json"))
             if x["build_profile"] == pid and x["config"].get("build_scope")]
        cap = max(r, key=lambda x: x["timestamp_utc"])["measurements"]["fpga"]["capacity"]
        assert (m["luts_after_synth"], m["luts_after_opt"]) == (cap["after_synth_design"]["LUT"], cap["after_opt_design"]["LUT"]), pid
