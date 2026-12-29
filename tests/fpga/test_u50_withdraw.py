"""withdraw_link_receipts.py: a landed BUILD-07b PASS whose .xo / .xclbin are gone (VERIFICATION_SPEC.md section 6 rejects a PASS with
a missing artifact)."""
import hashlib
import json

import pytest

import fpga_harness as h
from cfcontracts.registry import load_registry

withdraw = h.load_script("withdraw_link_receipts")
PID = "OcelotReference128"


@pytest.fixture
def landed(tmp_path):
    """a receipt as TASK-24 landed it (the bytes kept in results/phase4), and a store with other files of the same names"""
    src = next(h.PHASE4.glob(f"*/*-u50-soc-r6/{PID}/BUILD-07b"))
    keep = src / withdraw.LANDED
    d, store = tmp_path / "run" / PID / "BUILD-07b", tmp_path / "store"
    (d / "reports").mkdir(parents=True)
    (d / "manifest.json").write_bytes((keep if keep.is_file() else src / "manifest.json").read_bytes())
    r = h.load(d / "manifest.json")
    for a in r["artifacts"]:
        if a["path"].startswith("reports/"):
            (d / a["path"]).write_bytes((src / a["path"]).read_bytes())
    for name in ("cacheflex_top.xo", "link.cfg", f"{PID}.xclbin"):
        (store / PID).mkdir(parents=True, exist_ok=True)
        (store / PID / name).write_text("another file named " + name)
    return d / "manifest.json", store


def give(manifest, store, kind, text):
    """put the file of this artifact into the store: the receipt gets the digest of a stand-in"""
    r = h.load(manifest)
    a = next(a for a in r["artifacts"] if a["kind"] == kind)
    manifest.write_text(json.dumps(r).replace(a["sha256"], hashlib.sha256(text.encode()).hexdigest()))
    (store / PID / a["path"].rsplit("/", 1)[-1]).write_text(text)


def run(manifest, store):
    return withdraw.main([str(manifest), "--search", str(store)])


def test_lost_files_make_the_receipt_blocked(landed):
    manifest, store = landed
    before = manifest.read_bytes()
    assert h.flow.validate_file(load_registry(), manifest)      # the PASS as it landed: its files are missing
    give(manifest, store, "link_config", "freqhz=50000000\n")
    before = manifest.read_bytes()
    assert run(manifest, store) == 0
    r, old = h.load(manifest), json.loads(before)
    assert (manifest.parent / withdraw.LANDED).read_bytes() == before
    assert h.flow.validate_file(load_registry(), manifest) == []
    assert r["status"] == "BLOCKED" and "no finished v++ --link" in r["blockers"][0]["reason"]
    assert [x["kind"] for x in r["config"]["withdrawn"]["lost"]] == ["kernel_object", "bitstream"]
    cfg = next(a for a in r["artifacts"] if a["kind"] == "link_config")
    assert cfg["path"] == "reports/link.cfg" and (manifest.parent / cfg["path"]).read_text() == "freqhz=50000000\n"
    assert r["measurements"]["fpga"]["wns_ns"] == old["measurements"]["fpga"]["wns_ns"]
    assert not any("worktrees" in a["path"] for a in r["artifacts"])


def test_a_file_of_the_same_name_is_not_the_lost_file(landed):
    manifest, store = landed
    assert run(manifest, store) == 0
    r = h.load(manifest)
    assert [x["kind"] for x in r["config"]["withdrawn"]["lost"]] == ["kernel_object", "link_config", "bitstream"]
    assert not any(str(store) in a["path"] for a in r["artifacts"])


def test_found_files_keep_the_pass(landed):
    manifest, store = landed
    for kind, text in (("kernel_object", "xo"), ("link_config", "cfg"), ("bitstream", "xclbin")):
        give(manifest, store, kind, text)
    assert run(manifest, store) == 0
    r = h.load(manifest)
    assert r["status"] == "PASS" and r["blockers"] == [] and "withdrawn" not in r["config"]
    assert h.flow.validate_file(load_registry(), manifest) == []
    assert r["measurements"]["fpga"]["bitstream"]["path"] == str(store / PID / f"{PID}.xclbin")


def test_refuses_what_it_must_not_touch(landed):
    manifest, store = landed
    (manifest.parent / "reports/link.json").write_text("{}")      # a report of the run changed: not a matter of lost files
    before = manifest.read_bytes()
    with pytest.raises(SystemExit, match="link.json"):
        run(manifest, store)
    assert manifest.read_bytes() == before and not (manifest.parent / withdraw.LANDED).exists()


def test_a_withdrawn_receipt_is_final(landed):
    manifest, store = landed
    assert run(manifest, store) == 0
    now = {p: p.read_bytes() for p in manifest.parent.rglob("*") if p.is_file()}
    with pytest.raises(SystemExit, match="not a PASS"):
        run(manifest, store)
    assert {p: p.read_bytes() for p in manifest.parent.rglob("*") if p.is_file()} == now


def test_the_six_withdrawn_receipts_name_what_was_lost():
    """contracts/decision_log.md R14 item 1: the lost paths and digests are in blockers[], and the landed manifest is a committed
    artifact of the receipt, byte for byte."""
    found = sorted(h.PHASE4.glob("*/*-u50-soc-r6/*/BUILD-07b/" + withdraw.LANDED))
    assert len(found) == 6
    for keep in found:
        r, landed = h.load(keep.parent / "manifest.json"), h.load(keep)
        assert (r["status"], landed["status"]) == ("BLOCKED", "PASS")
        now = {a["path"]: a["sha256"] for a in r["artifacts"]}
        assert now[withdraw.LANDED] == hashlib.sha256(keep.read_bytes()).hexdigest()
        lost = [a for a in landed["artifacts"] if a["sha256"] not in now.values()]
        assert sorted(a["kind"] for a in lost) == ["bitstream", "kernel_object"]
        for a in lost:
            assert a["path"] in r["blockers"][0]["evidence"] and a["sha256"] in r["blockers"][0]["evidence"]
        # what is left outside git is the installed platform, which is in no work tree
        outside = [a for a in r["artifacts"] if a["path"].startswith("/")]
        assert {a["kind"] for a in outside} == {"platform"} and not any("/worktrees/" in a["path"] for a in outside)
