"""RESULT_SCHEMA receipts: BLOCKED / PASS / FAIL generation and the strict arm_reference_gem5 validator."""

import copy
import json
import re
import shutil

import pytest

from armref_testlib import (  # noqa: F401 (pytest fixtures)
    FAILED_LOG, FakeSteps, manifest, needs_ae, receipt_ctx, run_fake)
from armref import grid, paths, receipts

pytestmark = needs_ae


def _contracts_errors(r, base_dir):
    minischema, receipt_mod, registry = paths.import_contracts()
    schema = json.loads((registry.GENERATED_DIR / "result_receipt.schema.json").read_text())
    return minischema.errors(schema, r) + receipt_mod.validate_receipt(
        r, base_dir=str(base_dir), expected_environment="arm_reference_gem5")


def _blocker():
    return [{"reason": "aarch64_gcc: missing", "prerequisite": "AArch64 GCC 15.2", "evidence": "probe_logs/x.log",
             "next_action": "provision it"}]


def test_blocked_cell_receipt_is_valid_and_cannot_be_relabelled(tmp_path, manifest, receipt_ctx):
    cell = manifest["cells"][0]
    r = receipts.blocked_cell(receipt_ctx, cell, _blocker(), [])
    assert _contracts_errors(r, tmp_path) == []
    assert receipts.validate_arm_receipt(r, tmp_path, manifest) == []
    assert (r["environment"], r["runtime_mode"], r["classification"]) == \
        ("arm_reference_gem5", "arm_reference", "REFERENCE_REPRODUCTION")
    assert r["source_revisions"]["cacheflex_ae"] == paths.source_lock_pin()
    forged = dict(copy.deepcopy(r), status="PASS", blockers=[])
    forged["correctness"]["verdict"] = "PASS"
    errs = receipts.validate_arm_receipt(forged, tmp_path, manifest)
    assert any("comparator" in e for e in errs) and any("config_ini" in e for e in errs)
    assert receipts.validate_arm_receipt(dict(r, blockers=[]), tmp_path, manifest)


@pytest.mark.parametrize("edit, needle", [
    (lambda r: r.update(environment="rtl_sim"), "environment"),
    (lambda r: r.update(runtime_mode="bare_metal"), "runtime_mode"),
    (lambda r: r.update(classification="PROJECT_EXTENSION"), "classification"),
    (lambda r: r.update(architecture="riscv64"), "architecture"),
    (lambda r: r.update(build_profile="none"), "build_profile"),
    (lambda r: r["source_revisions"].update(cacheflex_ae="1" * 40), "pinned"),
    (lambda r: r["config"].update(manifest_sha256="0" * 64), "manifest"),
    (lambda r: r.update(cell_id="ARMREF-LAYER-1024-llama_T256_unfused"), "not one of the 191"),
    (lambda r: r["vector"].update(VLEN_bits=1024, vlenb=128), "VLEN"),
    (lambda r: r.update(variant="ARM-CF"), "variant"),
    (lambda r: r.update(test_id="SIM-T99"), "test_id"),
    (lambda r: r["measurements"].update(cycles=123), "measurements"),
    (lambda r: r["artifacts"].append({"path": "../experiments/vl_length/results/reference/results_headh0/W1_v1_vl4/stats.txt",
                                      "sha256": "0" * 64, "kind": "stats_txt", "description": "x"}), "shipped reference"),
])
def test_blocked_receipt_mutations_rejected(tmp_path, manifest, receipt_ctx, edit, needle):
    cell = next(c for c in manifest["cells"] if c["cell_id"] == "ARMREF-GEMM-512-W1_v1_vl4")
    r = receipts.blocked_cell(receipt_ctx, cell, _blocker(), [])
    edit(r)
    errs = receipts.validate_arm_receipt(r, tmp_path, manifest)
    assert errs and any(needle in e for e in errs), errs


@pytest.fixture(scope="module")
def pass_run(tmp_path_factory, manifest):
    tmp = tmp_path_factory.mktemp("passrun")
    steps = FakeSteps(manifest)
    rc, run_dir, lines = run_fake(tmp, manifest, steps)
    return rc, run_dir, lines, steps


def test_fake_full_rerun_emits_valid_pass(pass_run, manifest):
    rc, run_dir, lines, steps = pass_run
    assert rc == 0, lines
    assert receipts.validate_run_dir(run_dir, manifest) == []
    g = json.loads((run_dir / "manifest.json").read_text())
    assert g["status"] == "PASS" and g["measurements"]["counters"]["cells_pass"] == 191
    assert g["measurements"]["counters"]["spm_cells_with_reads"] == g["measurements"]["counters"]["spm_cells"] == 76
    assert _contracts_errors(g, run_dir) == []
    names = [n for n, _ in steps.calls]
    assert names == ["build_gem5", "build_m5op", "install_m5op", "smoke_qemu", "build_gemm_kernels", "smoke_gem5",
                     "run_all", "comparator"]
    assert dict(steps.calls)["run_all"] == ["bash", "run_all.sh", "-j", "8"]
    assert dict(steps.calls)["build_gem5"][-2:] == ["build/ARM/gem5.opt", "-j8"]
    assert g["tools"]["simulator"].startswith("gem5 build/ARM/gem5.opt sha256:")
    assert "reproduce.sh" not in json.dumps(steps.calls)


def test_pass_cell_receipts_carry_required_evidence(pass_run, manifest):
    _rc, run_dir, _lines, _steps = pass_run
    cf = json.loads((run_dir / "cells/gemm/ARMREF-GEMM-2048-W5_v3_vl16.json").read_text())
    kinds = sorted(a["kind"] for a in cf["artifacts"])
    assert kinds == sorted(["config_ini", "stats_txt", "gem5_log", "checksum_logical", "checksum_logical",
                            "comparator_log", "cell_manifest"])
    assert cf["measurements"]["counters"]["spmReads"] > 0 and cf["correctness"]["comparator"] == "PASSED"
    assert cf["correctness"]["checksums"]["CHECKSUM_LOGICAL_L1"] == 100.0
    base = run_dir / "cells" / "gemm"
    assert _contracts_errors(cf, base) == []
    for edit, needle in [
        (lambda r: r["correctness"].update(comparator_exit_code=1), "comparator_log"),
        (lambda r: r["correctness"].update(comparator="FAILED"), "comparator PASSED"),
        (lambda r: r["execution"].update(ae_command=["bash", "reproduce.sh"]), "reproduce.sh"),
        (lambda r: r["execution"].update(ae_exit_code=1), "exit 0"),
        (lambda r: r["measurements"]["counters"].update(spmReads=0), "disagrees"),
        (lambda r: r["correctness"]["checksums"].update(CHECKSUM_LOGICAL=1.0), "CHECKSUM_LOGICAL"),
        (lambda r: r.update(artifacts=[a for a in r["artifacts"] if a["kind"] != "comparator_log"]), "comparator_log"),
        (lambda r: r.update(artifacts=[a for a in r["artifacts"] if a["kind"] != "stats_txt"]), "stats_txt"),
    ]:
        bad = copy.deepcopy(cf)
        edit(bad)
        errs = receipts.validate_arm_receipt(bad, base, manifest)
        assert errs and any(needle in e for e in errs), (needle, errs)


def test_cells_without_pinned_checksums_are_never_labelled_checksum_receipts(pass_run, manifest):
    _rc, run_dir, _lines, _steps = pass_run
    cid = "ARMREF-LAYER-512-llama_T256_unfused"
    assert not grid.cells_by_id(manifest)[cid]["checksum_keys"]
    base = run_dir / "cells" / "layer"
    r = json.loads((base / ("%s.json" % cid)).read_text())
    assert r["status"] == "PASS" and not r["correctness"]["checksums"]
    assert [a["path"].rsplit("/", 1)[-1] for a in r["artifacts"] if a["kind"] == "checksum_logical"] == \
        [receipts.CHECKSUM_RECEIPTS]
    assert receipts.validate_arm_receipt(r, base, manifest) == []
    log = next(a for a in r["artifacts"] if a["kind"] == "gem5_log")
    for edit, needle in [
        (lambda b: b["artifacts"].append(dict(log, kind="checksum_logical")), "must not be a checksum_logical"),
        (lambda b: b["correctness"].update(checksums={"CHECKSUM_LOGICAL": 1.0}), "checksums must be empty"),
    ]:
        bad = copy.deepcopy(r)
        edit(bad)
        errs = receipts.validate_arm_receipt(bad, base, manifest)
        assert any(needle in e for e in errs), (needle, errs)


GEMM_CF = "ARMREF-GEMM-2048-W5_v3_vl16"


@pytest.mark.parametrize("edit, needle", [
    (lambda ck: ck.update(verdict="FAIL"), "verdict PASS"),
    (lambda ck: ck["cells"].pop(GEMM_CF), "must cover exactly the 79"),
    (lambda ck: ck["cells"].update({"ARMREF-LAYER-512-llama_T256_unfused": {"CHECKSUM_LOGICAL": 1.0}}),
     "must cover exactly the 79"),
    (lambda ck: ck["cells"]["ARMREF-GEMM-512-W1_v1_vl4"].clear(), "must hold finite"),
    (lambda ck: ck["cells"]["ARMREF-GEMM-512-W1_v1_vl4"].update(CHECKSUM_LOGICAL_L1=None), "must hold finite"),
    (lambda ck: ck["cells"][GEMM_CF].update(CHECKSUM_LOGICAL_L1=101.0), "disagrees with correctness.checksums"),
])
def test_run_level_checksum_receipts_cover_exactly_the_79_cells(tmp_path, pass_run, manifest, edit, needle):
    _rc, run_dir, _lines, _steps = pass_run
    copy_dir = tmp_path / "run"
    shutil.copytree(run_dir, copy_dir)
    path = copy_dir / receipts.CHECKSUM_RECEIPTS
    ck = json.loads(path.read_text())
    edit(ck)
    path.write_text(json.dumps(ck))
    r = json.loads((copy_dir / "cells" / "gemm" / ("%s.json" % GEMM_CF)).read_text())
    errs = receipts.validate_arm_receipt(r, copy_dir / "cells" / "gemm", manifest)
    assert any(needle in e for e in errs), (needle, errs)
    if needle != "disagrees with correctness.checksums":
        g = json.loads((copy_dir / "manifest.json").read_text())
        errs = receipts.validate_arm_receipt(g, copy_dir, manifest)
        assert any(needle in e for e in errs), (needle, errs)


def test_gate_pass_cannot_be_forged(pass_run, manifest):
    _rc, run_dir, _lines, _steps = pass_run
    g = json.loads((run_dir / "manifest.json").read_text())
    for edit, needle in [
        (lambda r: r["measurements"]["counters"].update(cells_pass=190), "all 191 cells"),
        (lambda r: r["measurements"]["counters"].update(spm_cells_with_reads=75), "spmReads > 0"),
        (lambda r: r.update(artifacts=[a for a in r["artifacts"] if a["kind"] != "config_ini"]), "config_ini"),
        (lambda r: r.update(artifacts=[a for a in r["artifacts"] if a["kind"] != "checksum_logical"]), "checksum"),
        (lambda r: r.update(blockers=[{"reason": "x", "prerequisite": "x", "evidence": "x", "next_action": "x"}]), "blockers"),
    ]:
        bad = copy.deepcopy(g)
        edit(bad)
        errs = receipts.validate_arm_receipt(bad, run_dir, manifest)
        assert errs and any(needle in e for e in errs), (needle, errs)


def test_tampered_evidence_is_detected(tmp_path, manifest):
    rc, run_dir, lines = run_fake(tmp_path, manifest, FakeSteps(manifest), run_id="tamper")
    assert rc == 0, lines
    stats = run_dir / "evidence" / "gemm" / "2048" / "W5_v3_vl16" / "stats.txt"
    forged, n = re.subn(r"(system\.l2\.spmReads\s+)1000", r"\g<1>0", stats.read_text())
    assert n == 2
    stats.write_text(forged)
    errs = receipts.validate_run_dir(run_dir, manifest)
    assert any("hash mismatch" in e for e in errs) and any("SHA256SUMS mismatch" in e for e in errs)
    cell_receipt = run_dir / "cells" / "layer" / "ARMREF-LAYER-512-llama_T256_unfused.json"
    cell_receipt.unlink()
    errs = receipts.validate_run_dir(run_dir, manifest)
    assert any("exactly the 191 manifest cells" in e for e in errs)


@pytest.mark.parametrize("steps_kwargs, needle", [
    ({"comparator_text": "", "comparator_rc": 1}, "comparator"),
    ({"run_all_rc": None}, "timed out after launch"),
    ({"fail_step": "build_gem5"}, "build_gem5 exited 1"),
    ({"fail_step": "smoke_qemu"}, "smoke_qemu exited 1"),
])
def test_failures_after_launch_are_fail_never_pass(tmp_path, manifest, steps_kwargs, needle):
    rc, run_dir, lines = run_fake(tmp_path, manifest, FakeSteps(manifest, **steps_kwargs), run_id="fail")
    assert rc == 1, lines
    assert receipts.validate_run_dir(run_dir, manifest) == []
    g = json.loads((run_dir / "manifest.json").read_text())
    assert g["status"] == "FAIL" and any(needle in p for p in g["correctness"]["problems"]), g["correctness"]["problems"]
    statuses = {json.loads(p.read_text())["status"] for p in run_dir.glob("cells/*/*.json")}
    assert statuses == {"FAIL"}


def test_comparator_failed_log_fails_every_cell(tmp_path, manifest):
    rc, run_dir, lines = run_fake(tmp_path, manifest, FakeSteps(manifest, comparator_text=FAILED_LOG, comparator_rc=1),
                                  run_id="cmpfail")
    assert rc == 1
    g = json.loads((run_dir / "manifest.json").read_text())
    assert g["status"] == "FAIL" and g["correctness"]["comparator"] == "FAILED"
    assert {json.loads(p.read_text())["status"] for p in run_dir.glob("cells/*/*.json")} == {"FAIL"}


def test_single_bad_cell_fails_that_cell_and_the_gate(tmp_path, manifest):
    victim = "ARMREF-ATTENTION-2048-llama_T2048_sflash_br64_bc384"
    rc, run_dir, lines = run_fake(tmp_path, manifest, FakeSteps(manifest, mutate={victim: {"spm_reads": 0}}),
                                  run_id="onebad")
    assert rc == 1
    assert receipts.validate_run_dir(run_dir, manifest) == []
    g = json.loads((run_dir / "manifest.json").read_text())
    assert g["status"] == "FAIL" and g["measurements"]["counters"]["cells_pass"] == 190
    v = json.loads((run_dir / "cells" / "attention" / ("%s.json" % victim)).read_text())
    assert v["status"] == "FAIL" and any("spmReads > 0" in p for p in v["correctness"]["problems"])


def test_checksum_drift_beyond_1p5_percent_fails(tmp_path, manifest):
    victim = "ARMREF-GEMM-1024-W2_v3_vl8"
    rc, run_dir, _ = run_fake(tmp_path, manifest, FakeSteps(manifest, mutate={victim: {"checksum_scale": 1.02}}),
                              run_id="ckdrift")
    assert rc == 1
    ck = json.loads((run_dir / receipts.CHECKSUM_RECEIPTS).read_text())
    assert ck["verdict"] == "FAIL" and any("gemm/W2/vl8" in p for p in ck["groups_audit"])
    assert json.loads((run_dir / "manifest.json").read_text())["status"] == "FAIL"


def test_runner_never_touches_the_read_only_submodule(pass_run):
    assert paths.git(["status", "--porcelain", "--untracked-files=all"], cwd=paths.AE_DIR) == ""
    assert paths.ae_head() == paths.source_lock_pin()
