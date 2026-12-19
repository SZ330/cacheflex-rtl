"""Per-cell evidence parsers: validated on the shipped gem5 outputs (read-only), plus fail-closed negatives."""

import collections

import pytest

from armref_testlib import manifest, needs_ae, write_fake_cell  # noqa: F401 (pytest fixtures)
from armref import evidence, paths


@needs_ae
def test_parsers_accept_every_shipped_reference_cell(manifest):
    """The pinned artifact ships genuine gem5 outputs for all 191 cells: every parser must read them."""
    recs = collections.OrderedDict()
    for c in manifest["cells"]:
        rec = evidence.check_cell(c, paths.AE_DIR / c["reference_dir"], allow_reference=True)
        assert rec["ok"], (c["cell_id"], rec["problems"])
        assert rec["roi_blocks"] >= 2 and rec["sve_vl_se"] == str(c["sve_vl_quadwords"])
        assert (rec["spm_reads"][0] or 0) > 0 if c["uses_spm"] else not any(rec["spm_reads"])
        assert set(rec["checksums"]) == set(c["checksum_keys"])
        recs[c["cell_id"]] = rec
    assert evidence.audit_checksum_groups(manifest["cells"], recs) == []


@needs_ae
def test_shipped_reference_is_never_rerun_evidence(manifest):
    c = manifest["cells"][0]
    rec = evidence.check_cell(c, paths.AE_DIR / c["reference_dir"])
    assert not rec["ok"] and any("shipped reference" in p for p in rec["problems"])


def _cell(manifest, cell_id):
    return next(c for c in manifest["cells"] if c["cell_id"] == cell_id)


CF = "ARMREF-GEMM-2048-W5_v3_vl16"
BL = "ARMREF-GEMM-2048-W5_v1_vl16"
ALT = "ARMREF-ALTERNATIVES-2048-w3_cacheflex_kc256_mc32"
ATTN = "ARMREF-ATTENTION-512-llama_T1024_sflash_br64_bc576"


@pytest.mark.parametrize("cell_id", [CF, BL, ALT, ATTN])
def test_synthetic_cells_pass(tmp_path, manifest, cell_id):
    c = _cell(manifest, cell_id)
    d = write_fake_cell(tmp_path, c)
    rec = evidence.check_cell(c, d)
    assert rec["ok"], rec["problems"]
    assert rec["num_cycles"] == 2500000 and rec["sim_seconds"] == 0.001


@pytest.mark.parametrize("cell_id, kwargs, needle", [
    (CF, {"spm_reads": 0}, "spmReads > 0"),
    (ALT, {"spm_reads": 0}, "spmReads > 0"),
    (ATTN, {"spm_reads": 0}, "spmReads > 0"),
    (BL, {"spm_reads": 7}, "expected 0"),
    (CF, {"crash": True}, "crash marker"),
    (CF, {"exit_line": False}, "Exiting @ tick"),
    (CF, {"blocks": 1}, "ROI statistics block"),
    (CF, {"sve": 4}, "sve_vl_se"),
    (CF, {"extra_log": "  CHECKSUM_LOGICAL: 50.0\n"}, "exactly once"),
    (CF, {"extra_log": "[DBG] trace\n"}, "debug trace"),
])
def test_cell_problems_fail_closed(tmp_path, manifest, cell_id, kwargs, needle):
    c = _cell(manifest, cell_id)
    rec = evidence.check_cell(c, write_fake_cell(tmp_path, c, **kwargs))
    assert not rec["ok"] and any(needle in p for p in rec["problems"]), rec["problems"]


@pytest.mark.parametrize("victim", ["config.ini", "stats.txt", "stdout.log"])
def test_missing_or_empty_files_fail(tmp_path, manifest, victim):
    c = _cell(manifest, CF)
    d = write_fake_cell(tmp_path, c)
    (d / victim).write_text("")
    rec = evidence.check_cell(c, d)
    assert not rec["ok"] and any("missing or empty" in p for p in rec["problems"])


def test_checksum_value_rules():
    keys = ["CHECKSUM_LOGICAL", "CHECKSUM_LOGICAL_L1", "CHECKSUM_LOGICAL_WEIGHTED_L1"]
    good = "  CHECKSUM: 1\n  CHECKSUM_LOGICAL: 172.8\n  CHECKSUM_LOGICAL_L1: 63180.09\n  CHECKSUM_LOGICAL_WEIGHTED_L1: 94792.7\n"
    vals, probs = evidence.checksum_values(good, keys)
    assert probs == [] and vals["CHECKSUM_LOGICAL_L1"] == 63180.09
    for bad in (good.replace("172.8", "nan"), good.replace("172.8", "inf"), good.replace("172.8", "abc"),
                good.replace("94792.7", "200000.0"), good.replace("94792.7", "100.0"),
                good.replace("63180.09", "-1"), good.replace("  CHECKSUM_LOGICAL_L1: 63180.09\n", "")):
        assert evidence.checksum_values(bad, keys)[1], bad


def test_checksum_group_audit_at_1p5_percent(manifest):
    pair = [c for c in manifest["cells"] if c["checksum_group"] == "gemm/W5/vl16"]
    assert len(pair) == 2

    def recs(scale):
        return {pair[0]["cell_id"]: {"checksums": {"CHECKSUM_LOGICAL": 100.0, "CHECKSUM_LOGICAL_L1": 100.0,
                                                   "CHECKSUM_LOGICAL_WEIGHTED_L1": 150.0}},
                pair[1]["cell_id"]: {"checksums": {"CHECKSUM_LOGICAL": 100.0 * scale, "CHECKSUM_LOGICAL_L1": 100.0,
                                                   "CHECKSUM_LOGICAL_WEIGHTED_L1": 150.0}}}

    assert evidence.audit_checksum_groups(pair, recs(1.014)) == []
    assert any("1.5%" in p for p in evidence.audit_checksum_groups(pair, recs(1.02)))
    assert any("has no" in p for p in evidence.audit_checksum_groups(pair, {pair[0]["cell_id"]: recs(1.0)[pair[0]["cell_id"]]}))
    assert any("member" in p for p in evidence.audit_checksum_groups(pair[:1], recs(1.0)))


def test_log_discovery_prefers_completed_gem5_output(tmp_path):
    d = tmp_path / "cell"
    d.mkdir()
    (d / "stdout.log").write_text("[run ] wrapper output\n")
    (d / "stdout.txt").write_text("Exiting @ tick 1 because done\n")
    assert evidence.find_log(d).name == "stdout.txt"
    (d / "stdout.txt").unlink()
    (tmp_path / "cell.log").write_text("Exiting @ tick 1 because done\n")
    assert evidence.find_log(d).name == "cell.log"
