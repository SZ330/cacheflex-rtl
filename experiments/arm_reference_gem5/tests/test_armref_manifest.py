"""The frozen 191-cell manifest: spec invariants, pin agreement, re-derivation, fail-closed negatives."""

import collections
import copy
import json

import pytest

from armref_testlib import fresh_manifest, manifest, needs_ae  # noqa: F401 (pytest fixtures)
from armref import CLASSIFICATION, ENVIRONMENT, RUNTIME_MODE, grid, paths

SPEC_COUNTS = {"capacity": 21, "gemm": 42, "alternatives": 12, "layer": 108, "attention": 8}
SPEC_WIDTHS = {"capacity": {512, 1024, 2048}, "gemm": {512, 1024, 2048}, "alternatives": {2048},
               "layer": {512, 2048}, "attention": {512, 2048}}


def _redigest(m):
    m["cells_sha256"] = grid.cells_digest(m["cells"])
    return m


def test_frozen_manifest_is_valid_and_pinned(manifest):
    pin = paths.source_lock_pin()
    assert grid.validate_manifest(manifest, expected_ae_sha=pin) == []
    assert manifest["cacheflex_ae"] == {"path": "3rdparty/cacheflex-ae", "sha": pin}
    assert (manifest["environment"], manifest["runtime_mode"], manifest["classification"]) == \
        (ENVIRONMENT, RUNTIME_MODE, CLASSIFICATION) == ("arm_reference_gem5", "arm_reference", "REFERENCE_REPRODUCTION")
    assert manifest["rerun_command"] == ["bash", "run_all.sh", "-j", "8"]
    assert manifest["comparator"]["limit_percent"] == 5.0 and manifest["comparator"]["checksum_tolerance_percent"] == 1.5


def test_grid_counts_and_reference_widths_match_spec(manifest):
    cells = manifest["cells"]
    assert len(cells) == 191 == sum(SPEC_COUNTS.values())
    assert collections.Counter(c["suite"] for c in cells) == SPEC_COUNTS
    for suite, widths in SPEC_WIDTHS.items():
        assert {c["vlen_bits"] for c in cells if c["suite"] == suite} == widths
    # SYS-06: no 1024-bit Alternatives / Layer / Attention cell ever enters the reference grid
    assert not [c for c in cells if c["suite"] in ("alternatives", "layer", "attention") and c["vlen_bits"] == 1024]
    assert len({c["cell_id"] for c in cells}) == 191


def test_cell_semantics(manifest):
    by_id = grid.cells_by_id(manifest)
    w5 = by_id["ARMREF-GEMM-2048-W5_v3_vl16"]
    assert (w5["variant"], w5["uses_spm"], w5["sve_vl_quadwords"]) == ("ARM-CF", True, 16)
    assert w5["workload"]["dims"] == {"M": 2048, "N": 2048, "K": 2048}
    w1 = by_id["ARMREF-GEMM-512-W1_v1_vl4"]
    assert (w1["variant"], w1["uses_spm"], w1["checksum_group"]) == ("ARM-BL", False, "gemm/W1/vl4")
    gemm = [c for c in manifest["cells"] if c["suite"] == "gemm"]
    assert {c["workload"]["workload_id"] for c in gemm} == {"W%d" % i for i in range(1, 8)}
    assert collections.Counter(c["variant"] for c in gemm) == {"ARM-BL": 21, "ARM-CF": 21}
    alt = [c for c in manifest["cells"] if c["suite"] == "alternatives"]
    assert collections.Counter(c["workload"]["workload_id"] for c in alt) == {"W3": 6, "W5": 6}
    assert sum(c["uses_spm"] for c in alt) == 4
    cap = [c for c in manifest["cells"] if c["suite"] == "capacity"]
    assert sum(c["variant"] == "ARM-CF" for c in cap) == 3
    assert all(c["workload"]["workload_id"] == "W3" for c in cap)
    attn = [c for c in manifest["cells"] if c["suite"] == "attention"]
    assert {c["workload"]["tokens"] for c in attn} == {1024, 2048}
    layer = [c for c in manifest["cells"] if c["suite"] == "layer"]
    assert {c["workload"]["tokens"] for c in layer} == {256, 4096}
    assert {c["workload"]["model"] for c in layer} == {"LLaMA-3.2-1B", "BERT-Base"}
    # every SPM-using cell is a CacheFlex variant and vice versa; results always land in fresh generated dirs
    for c in manifest["cells"]:
        assert c["uses_spm"] is ("-CF" in c["variant"])
        assert "/results/generated/" in c["result_dir"] and "/results/reference/" in c["reference_dir"]
    assert sum(c["uses_spm"] for c in manifest["cells"]) == 76
    assert sum(bool(c["checksum_keys"]) for c in manifest["cells"]) == 79


def test_spe133_checksum_and_spm_partitions(manifest):
    """BENCHMARK_PERF_SPEC.md section 4 / SPE-133: 79 checksum-emitting cells (21 Capacity, 42 GEMM, 12 Alternatives
    with _L1/_WEIGHTED_L1, 4 BERT LayerNorm) vs 112 Layer/Attention cells without; 76 SPM vs 115 cache-only cells."""
    cells = manifest["cells"]
    ck = [c for c in cells if c["checksum_keys"]]
    assert collections.Counter(c["suite"] for c in ck) == {"capacity": 21, "gemm": 42, "alternatives": 12, "layer": 4}
    assert all(c["workload"]["model"] == "BERT-Base" and "layernorm" in c["name"].lower()
               for c in ck if c["suite"] == "layer")
    assert {tuple(sorted(c["checksum_keys"])) for c in ck if c["suite"] == "alternatives"} == \
        {("CHECKSUM_LOGICAL_L1", "CHECKSUM_LOGICAL_WEIGHTED_L1")}
    assert collections.Counter(c["suite"] for c in cells if not c["checksum_keys"]) == {"layer": 104, "attention": 8}
    assert (sum(c["uses_spm"] for c in cells), sum(not c["uses_spm"] for c in cells)) == (76, 115)


@needs_ae
def test_frozen_manifest_equals_rederivation_from_pinned_submodule(manifest):
    assert grid.check_manifest(manifest) == []
    rebuilt = grid.build_manifest(paths.source_lock_pin())
    assert grid.dumps(rebuilt) == grid.dumps(manifest)
    assert paths.ae_head() == paths.source_lock_pin() == paths.gitlink(paths.AE_REL)


@needs_ae
def test_unmodified_file_digests_are_the_pinned_blobs(manifest):
    pin = manifest["cacheflex_ae"]["sha"]
    for f in manifest["unmodified_files"]:
        assert paths.sha256_bytes(paths.ae_blob(f["path"], pin)) == f["sha256"], f["path"]
    for s in manifest["sources"]:
        assert paths.sha256_bytes(paths.ae_blob(s["path"], pin)) == s["sha256"]


@pytest.mark.parametrize("edit, needle", [
    (lambda m: m.update(environment="rtl_sim"), "environment"),
    (lambda m: m.update(runtime_mode="bare_metal"), "runtime_mode"),
    (lambda m: m.update(classification="PROJECT_EXTENSION"), "classification"),
    (lambda m: m.update(rerun_command=["bash", "reproduce.sh"]), "rerun_command"),
    (lambda m: m["comparator"].update(limit_percent=10.0), "comparator"),
    (lambda m: m["comparator"].update(checksum_tolerance_percent=5.0), "checksum tolerance"),
    (lambda m: m["cacheflex_ae"].update(sha="0" * 40), "pinned"),
    (lambda m: m.update(total_cells=190), "total_cells"),
    (lambda m: m["cells"][0].update(variant="ARM-CF"), "cells_sha256"),
])
def test_manifest_edits_fail_closed(fresh_manifest, edit, needle):
    edit(fresh_manifest)
    errs = grid.validate_manifest(fresh_manifest, expected_ae_sha=paths.source_lock_pin())
    assert errs and any(needle in e for e in errs), errs


def test_dropped_duplicated_or_widened_cells_are_rejected(fresh_manifest):
    pin = paths.source_lock_pin()
    dropped = _redigest(copy.deepcopy(fresh_manifest))
    dropped["cells"].pop()
    assert any("expected 191 cells" in e for e in grid.validate_manifest(dropped, pin))
    dup = _redigest(copy.deepcopy(fresh_manifest))
    dup["cells"][1] = copy.deepcopy(dup["cells"][0])
    dup = _redigest(dup)
    assert any("duplicate cell_id" in e for e in grid.validate_manifest(dup, pin))
    wide = copy.deepcopy(fresh_manifest)
    layer = next(c for c in wide["cells"] if c["suite"] == "layer")
    layer.update(vlen_bits=1024, sve_vl_quadwords=8, cell_id=grid.cell_id("layer", 1024, layer["name"]))
    errs = grid.validate_manifest(_redigest(wide), pin)
    assert any("PROJECT_EXTENSION" in e for e in errs), errs
    relabel = copy.deepcopy(fresh_manifest)
    bl = next(c for c in relabel["cells"] if c["variant"] == "ARM-BL")
    bl["uses_spm"] = True
    assert any("uses_spm" in e for e in grid.validate_manifest(_redigest(relabel), pin))
    ref = copy.deepcopy(fresh_manifest)
    ref["cells"][0]["result_dir"] = ref["cells"][0]["reference_dir"]
    assert any("shipped reference" in e for e in grid.validate_manifest(_redigest(ref), pin))


@needs_ae
def test_derivation_rejects_unknown_or_inconsistent_cells():
    pin = paths.source_lock_pin()

    def blob(p):
        return paths.ae_blob(p, pin)

    best = {s[2]: json.loads(blob(s[2]).decode()) for s in grid.SUITES}
    assert len(grid.derive_cells(best, blob)) == 191

    def broken(path, i, **changes):
        b = copy.deepcopy(best)
        b[path]["cells"][i].update(changes)
        return b

    cases = [
        broken("experiments/vl_length/best.json", 0, name="W8_v1_vl4"),
        broken("experiments/vl_length/best.json", 0, args="999 4096 11008 1 1024 128"),
        broken("experiments/vl_length/best.json", 3, binary="kernels/gemm/cacheflex/bin/v1_fused"),
        broken("experiments/capacity_motivation/best.json", 0, gem5_extra="--l1d_size=64kB"),
        broken("experiments/software_alternatives/best.json", 0, spm=1),
        broken("experiments/end2end/best.json", 0, name="llama_T256_mystery_kernel"),
        broken("experiments/end2end/best.json", 0, binary="experiments/end2end/bin/bench_kernel_spm"),
        broken("experiments/end2end/table4_best.json", 0, pool="table4/vl16"),
    ]
    for b in cases:
        with pytest.raises(grid.ManifestError):
            grid.derive_cells(b, blob)

    def blob_no_vl16(p):
        data = blob(p)
        return data.replace(b"sve_vl_se=16", b"sve_vl_se=8") if p.endswith("headh0.sh") else data

    with pytest.raises(grid.ManifestError):
        grid.derive_cells(best, blob_no_vl16)
    # a 1024-bit layer block derives, but the spec invariants reject it
    b = copy.deepcopy(best)
    b["experiments/end2end/best.json"]["cells"][0]["block"] = "vl8"
    cells = grid.derive_cells(b, blob)
    m = grid.build_manifest(pin)
    m["cells"] = cells
    m["cells_sha256"] = grid.cells_digest(cells)
    assert any("PROJECT_EXTENSION" in e for e in grid.validate_manifest(m, pin))
