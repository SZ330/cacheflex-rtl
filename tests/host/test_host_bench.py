"""HOST-T12: per-width BL / CF receipts in ascending VLEN order 128 -> 2048 (BL before CF at each width),
each gated on telemetry and checked by an independent host oracle; never a PASS without hardware."""

import pytest

import u50_harness as h

ORDER = [p["id"] for p in sorted(h.PROFILES.values(), key=lambda p: p["order"])]


def test_t12_all_cells_ascending(tmp_path):
    rs = h.run("bench", "--device", "mock", "--size", "8192", "--reps", "2", tmp_path=tmp_path, expect=2).rs
    assert [r["build_profile"] for r in rs] == ORDER
    widths = [r["vector"]["VLEN_bits"] for r in rs]
    assert widths == sorted(widths) and widths[0] == 128 and widths[-1] == 2048
    for r in rs:
        p = h.PROFILES[r["build_profile"]]
        assert r["test_id"] == "HOST-T12" and r["vector"]["vlenb"] == p["vlenb"]
        assert r["variant"] == ("CF-ON" if p["mode"] == "CF" else "BL")
        assert r["cell_id"] == "%s/%s" % (p["id"], r["variant"])
        assert r["classification"] == "DIAGNOSTIC_BRINGUP"  # mock cells are bring-up only
        assert r["correctness"]["verdict"] == "PASS" and r["status"] == "BLOCKED"
        assert r["host"]["bench"]["passing_repetitions"] == 2 and r["host"]["bench"]["bytes"] == 8192
        assert r["host"]["device"]["hardware_profile_id"] == p["id"]
        assert r["host"]["telemetry"]["rc"] == "OK"
        assert (r["host"]["run"]["counters"]["spm_reads"] > 0) == (p["mode"] == "CF")
        assert r["measurements"]["repetition_index"] == 1
        assert r["workload"]["output_sha256"] and r["workload"]["input_sha256"]


def test_t12_subset_and_selector_options(tmp_path):
    rs = h.run("bench", "--device", "mock:temp=50", "--widths", "1024,256", "--variants", "cf", "--size", "4096",
               "--reps", "1", tmp_path=tmp_path, expect=2).rs
    assert [r["build_profile"] for r in rs] == ["U50CacheFlexVLEN256", "U50CacheFlexVLEN1024"]
    assert all(r["host"]["selector"].startswith("mock:vlen=") and "temp=50" in r["host"]["selector"] for r in rs)


def test_t12_hardware_cells_blocked_without_card(tmp_path):
    rs = h.run("bench", "--device", "xrt:0", "--widths", "128,2048", "--reps", "1", tmp_path=tmp_path, expect=2,
               environment="u50_board").rs
    assert [r["vector"]["VLEN_bits"] for r in rs] == [128, 128, 2048, 2048]
    for r in rs:
        assert r["status"] == "BLOCKED" and r["environment"] == "u50_board"
        assert r["correctness"]["verdict"] == "NOT_RUN" and r["blockers"]


@pytest.mark.parametrize("bad", ["0", "100", "4096", "x"])
def test_t12_rejects_unknown_widths(tmp_path, bad):
    assert h.run("bench", "--device", "mock", "--widths", bad, tmp_path=tmp_path).code == 64
