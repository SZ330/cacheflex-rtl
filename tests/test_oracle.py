"""End-to-end oracle gate (VERIFICATION_SPEC.md sections 1-3 and 6).

Runs tests/oracle/cforacle/runner.py over every width (ascending 128 -> 2048): the directed V-001..V-025 suite
(isa_model receipts) and the SIM-006 scoreboard self-qualification over O-01..O-12.  Every emitted receipt
must be accepted by BOTH the independent oracle validator (cforacle.receipts) and contracts/cfcontracts
(differential), the qualification summary must account for all 185 required cells with their receipt SHA-256,
and tampering / partial reruns must be caught or invalidated."""

import json
import os
import pathlib
import shutil
import sys

import pytest

ORACLE = pathlib.Path(__file__).resolve().parent / "oracle"
if str(ORACLE) not in sys.path:
    sys.path.insert(0, str(ORACLE))

from cfcontracts.receipt import validate_receipt as cf_validate  # noqa: E402  (tests/conftest.py path)
from cforacle import receipts, runner, vsuite  # noqa: E402
from cforacle.registry import VLENS  # noqa: E402

N_CELLS = len(VLENS) * (25 + 12)


@pytest.fixture(scope="module")
def published(tmp_path_factory):
    root = tmp_path_factory.mktemp("pub")
    out = root / "oracle"
    r = runner.run(str(out), VLENS)
    return root, out, r


def _receipt_paths(out):
    return sorted(p for p in out.glob("vlen_*/*.json"))


def test_full_run_passes_every_cell(published):
    _, out, r = published
    assert r["failed"] == []
    assert len(r["receipts"]) == N_CELLS == len(runner.required_scope())
    assert r["aggregate"]["totals"]["PASS"] == N_CELLS
    order = [json.load(open(p))["vector"]["VLEN_bits"] for p in r["receipts"]]
    assert order == sorted(order), "cells must run in ascending VLEN order"


def test_receipts_accepted_by_both_validators(published):
    _, out, _ = published
    paths = _receipt_paths(out)
    assert len(paths) == N_CELLS
    for p in paths:
        rec = json.loads(p.read_text())
        mine = receipts.validate_receipt_file(str(p), expected_environment="isa_model")
        theirs = cf_validate(rec, base_dir=str(p.parent), expected_environment="isa_model")
        assert mine == [] and theirs == [], (p.name, mine, theirs)
        assert rec["status"] == "PASS" and rec["correctness"]["verdict"] == "PASS"
        if rec["test_id"] == "SIM-006":   # section 3: model O-rule qualification, never an O-xx test_id
            assert rec["cell_id"] == "%s/tlm/vlen%d" % (p.stem.split("_")[1], rec["vector"]["VLEN_bits"])
        assert rec["test_id"] in vsuite.SUITE or rec["test_id"] == "SIM-006"
        assert rec["vector"]["vlenb"] * 8 == rec["vector"]["VLEN_bits"]
        assert rec["classification"] == ("DIAGNOSTIC_BRINGUP" if rec["vector"]["VLEN_bits"] in (128, 256)
                                         else "FUNCTIONAL_SUBSET")
        c = rec["measurements"]["counters"]
        if rec["variant"] == "CF-OFF":
            assert rec["test_id"] == "V-018" and rec["config"]["spm_ways"] == 0
            assert c["spm_reads"] + c["spm_writes"] + c["spm_bridge_ops"] + c["spm_lsq_ops"] == 0
        else:
            assert 1 <= rec["config"]["spm_ways"] <= 7
            assert c["spm_reads"] + c["spm_writes"] + c["spm_bridge_ops"] > 0


def test_assertion_logs_record_every_check(published):
    _, out, _ = published
    log = (out / "vlen_512" / "logs" / "V-023.assertion.log").read_text().splitlines()
    checks = int([l for l in log if l.startswith("checks: ")][0].split()[1])
    assert checks > 20
    assert sum(1 for l in log if l.startswith("PASS ")) == checks
    sb = (out / "vlen_2048" / "logs" / "SIM-006_O-11.assertion.log").read_text()
    assert "injected o11_squash_leak flagged as O-11" in sb


def test_summary_accounts_for_every_cell(published):
    _, out, r = published
    summary = out / "summary.json"
    assert receipts.validate_aggregate_file(str(summary), runner.required_scope()) == []
    agg = json.loads(summary.read_text())
    assert len(agg["entries"]) == len(agg["source_receipts"]) == N_CELLS
    ids = {(e["test_id"], e["cell_id"]) for e in agg["entries"]}
    assert ("V-025", "vlen2048") in ids and ("SIM-006", "O-12/tlm/vlen128") in ids


def _copy(published, tmp_path):
    root, out, _ = published
    dst = tmp_path / "pub"
    shutil.copytree(str(root), str(dst))
    return dst, dst / out.name


def test_tampered_receipt_rejected(published, tmp_path):
    _, out = _copy(published, tmp_path)
    p = out / "vlen_1024" / "V-006.json"
    rec = json.loads(p.read_text())
    rec["measurements"]["counters"]["spm_writes"] += 1
    p.write_text(json.dumps(rec))
    errs = receipts.validate_aggregate_file(str(out / "summary.json"), runner.required_scope())
    assert any("V-006" in e and "SHA-256" in e for e in errs), errs


def test_missing_artifact_rejected(published, tmp_path):
    _, out = _copy(published, tmp_path)
    (out / "vlen_256" / "logs" / "V-017.coverage.json").unlink()
    p = out / "vlen_256" / "V-017.json"
    assert receipts.validate_receipt_file(str(p))
    assert cf_validate(json.loads(p.read_text()), base_dir=str(p.parent))
    assert receipts.validate_aggregate_file(str(out / "summary.json"), runner.required_scope())


def test_wrong_environment_rejected(published):
    _, out, _ = published
    p = out / "vlen_512" / "V-001.json"
    assert receipts.validate_receipt_file(str(p), expected_environment="rtl_sim")
    assert cf_validate(json.loads(p.read_text()), base_dir=str(p.parent), expected_environment="rtl_sim")


def test_partial_rerun_invalidates_dependents(published, tmp_path):
    root, out = _copy(published, tmp_path)
    parent = root / "phase_summary.json"           # a parent publication aggregate over the oracle receipts
    agg = receipts.build_aggregate([str(p) for p in _receipt_paths(out)], runner.required_scope(), str(root))
    parent.write_text(json.dumps(agg))
    before_128 = (out / "vlen_128" / "V-001.json").read_bytes()
    r = runner.run(str(out), [512], publication_root=str(root))
    assert str(parent.resolve()) in [os.path.realpath(p) for p in r["removed"]] and not parent.exists()
    assert any(p.endswith(os.path.join("vlen_512", "V-001.json")) for p in r["removed"])
    assert (out / "vlen_128" / "V-001.json").read_bytes() == before_128, "other widths untouched"
    assert receipts.validate_aggregate_file(str(out / "summary.json"), runner.required_scope()) == []
    assert r["aggregate"]["totals"]["PASS"] == N_CELLS


def test_missing_width_reported_not_run(published, tmp_path):
    _, out = _copy(published, tmp_path)
    shutil.rmtree(str(out / "vlen_2048"))
    r = runner.run(str(out), [128])
    t = r["aggregate"]["totals"]
    assert t["NOT_RUN"] == 37 and t["PASS"] == N_CELLS - 37
    assert receipts.validate_aggregate_file(r["summary"], runner.required_scope()) == []


def test_failing_check_emits_valid_fail_receipt(monkeypatch, tmp_path):
    def broken(vlen):
        k = vsuite.Checker("V-002", vlen)
        k.eq(1, 2, "synthetic mismatch")
        return k.result()
    monkeypatch.setitem(vsuite.SUITE, "V-002", broken)
    out = tmp_path / "o"
    assert runner.main(["--out", str(out), "--vlens", "128", "-q"]) == 1
    p = out / "vlen_128" / "V-002.json"
    rec = json.loads(p.read_text())
    assert rec["status"] == "FAIL" and rec["correctness"]["verdict"] == "FAIL"
    assert rec["correctness"]["failing_elements"] == 1 and rec["execution"]["exit_code"] == 1
    assert receipts.validate_receipt_file(str(p)) == []
    assert cf_validate(rec, base_dir=str(p.parent)) == []
    assert "FAIL synthetic mismatch" in (out / "vlen_128" / "logs" / "V-002.assertion.log").read_text()
    forged = dict(rec, status="PASS")
    forged["correctness"] = dict(rec["correctness"], verdict="PASS")
    assert receipts.validate_receipt(forged, base_dir=str(p.parent))
    agg = json.loads((out / "summary.json").read_text())
    assert agg["totals"]["FAIL"] == 1
