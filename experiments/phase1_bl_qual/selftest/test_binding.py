"""Run/verdict/receipt binding regression tests (review of CHG-26).

  python3 -m pytest experiments/phase1_bl_qual/selftest -q

1. The runner never reports a verdict left by an earlier run: a failing oracle
   (e.g. arith_fp rerun with its generated cases JSON missing) gives FAIL even
   when a previous PASS verdict file exists.
2. A verdict computed from other dumps than this run's is FAIL.
3. A receipt cannot attribute an old execution to a rebuilt image: the binding
   check reports the mismatch, and a bound record reports none.
"""
import hashlib
import json
import os
import sys
import types

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPTS = os.path.join(os.path.dirname(HERE), "scripts")
sys.path.insert(0, SCRIPTS)

import run_suite  # noqa: E402


def sha(path):
    return hashlib.sha256(open(path, "rb").read()).hexdigest()


def stale_pass(out):
    json.dump(dict(test="arith_fp", status="PASS", core_status="PASS", full_status="PASS"), open(out, "w"))


def test_failing_oracle_never_reuses_previous_verdict(tmp_path):
    gen = tmp_path / "gen"                      # no arith_fp_cases.json: the oracle cannot run
    gen.mkdir()
    dump = tmp_path / "arith_fp.dump"
    dump.write_bytes(b"\0" * 64)
    out = str(tmp_path / "arith_fp.json")
    stale_pass(out)
    attempts = [dict(dump=str(dump), dump_sha256=sha(dump))]
    cmd = [sys.executable, os.path.join(SCRIPTS, "oracle.py"), "--test", "arith_fp", "--gen", str(gen),
           "--vlen", "128", "--out", out, "--dump", str(dump), "--run-status", "PASS"]
    verdict, orc = run_suite.run_oracle(cmd, out, attempts, str(tmp_path / "oracle.log"))
    assert orc["oracle_exit_code"] != 0
    assert verdict["status"] == verdict["core_status"] == verdict["full_status"] == "FAIL"
    assert json.load(open(out))["status"] == "FAIL"
    assert orc["verdict_sha256"] == sha(out)


def test_verdict_from_other_dumps_is_fail(tmp_path):
    out = str(tmp_path / "v.json")
    writer = ("import json,sys; json.dump(dict(status='PASS', core_status='PASS', full_status='PASS', "
              "inputs=dict(dumps=[dict(path='x', sha256='0'*64)], gen={})), open(sys.argv[1], 'w'))")
    attempts = [dict(dump="d", dump_sha256="1" * 64)]
    verdict, orc = run_suite.run_oracle([sys.executable, "-c", writer, out], out, attempts,
                                        str(tmp_path / "oracle.log"))
    assert orc["oracle_exit_code"] == 0 and "not this run's dumps" in orc["oracle_error"]
    assert verdict["status"] == "FAIL"


def test_bound_verdict_passes_through(tmp_path):
    out = str(tmp_path / "v.json")
    writer = ("import json,sys; json.dump(dict(status='PASS', core_status='PASS', full_status='PASS', "
              "inputs=dict(dumps=[dict(path='d', sha256='1'*64)], gen={})), open(sys.argv[1], 'w'))")
    attempts = [dict(dump="d", dump_sha256="1" * 64)]
    verdict, orc = run_suite.run_oracle([sys.executable, "-c", writer, out], out, attempts,
                                        str(tmp_path / "oracle.log"))
    assert orc["oracle_error"] is None and verdict["status"] == "PASS"


@pytest.fixture()
def bound_run(tmp_path):
    """A run record whose image, ELF, dump and verdict all still match."""
    mr = pytest.importorskip("make_receipts")
    w = tmp_path / "vlen_128"
    (w / "tests" / "gen").mkdir(parents=True)
    files = {}
    for k, ext in (("elf", "elf"), ("bin", "bin"), ("hex", "hex")):
        p = w / "tests" / f"vcfg.{ext}"
        p.write_bytes(f"{k} v1".encode())
        files[k] = str(p)
    dump = w / "vcfg.dump"
    dump.write_bytes(b"\1" * 64)
    vf = w / "vcfg.json"
    ver = dict(status="PASS", inputs=dict(dumps=[dict(path=str(dump), sha256=sha(dump))], gen={}))
    vf.write_text(json.dumps(ver))
    mt = dict(elf=files["elf"], bin=files["bin"], hex=files["hex"], elf_sha256=sha(files["elf"]),
              bin_sha256=sha(files["bin"]), image_sha256=sha(files["hex"]))
    r = dict(elf_sha256=mt["elf_sha256"], bin_sha256=mt["bin_sha256"], image_sha256=mt["image_sha256"],
             attempts=[dict(dump=str(dump), dump_sha256=sha(dump), loaded_image_sha256=mt["image_sha256"],
                            elf_sha256=mt["elf_sha256"])],
             oracle_exit_code=0, oracle_error=None, verdict_file=str(vf), verdict_sha256=sha(vf), image_errors=[])
    return mr, types.SimpleNamespace(w=str(w)), r, mt, ver


def test_bound_record_has_no_binding_errors(bound_run):
    mr, W, r, mt, ver = bound_run
    assert mr.binding_errors(W, "vcfg", r, mt, ver) == []


def test_rebuilt_image_after_run_is_reported(bound_run):
    mr, W, r, mt, ver = bound_run
    open(mt["hex"], "wb").write(b"hex v2")      # image rebuilt after the run ...
    mt = dict(mt, image_sha256=sha(mt["hex"]))  # ... and the manifest now names the new image
    errs = mr.binding_errors(W, "vcfg", r, mt, ver)
    assert any("image rebuilt after the run" in e for e in errs)


def test_changed_verdict_or_dump_is_reported(bound_run):
    mr, W, r, mt, ver = bound_run
    open(r["verdict_file"], "a").write(" ")
    open(r["attempts"][0]["dump"], "ab").write(b"\2")
    errs = mr.binding_errors(W, "vcfg", r, mt, ver)
    assert any("verdict file changed" in e for e in errs)
    assert any("changed or missing since the run" in e for e in errs)


def test_legacy_record_without_launch_hashes_is_reported(bound_run):
    mr, W, r, mt, ver = bound_run
    for k in ("loaded_image_sha256", "elf_sha256"):
        r["attempts"][0].pop(k)
    r.pop("verdict_sha256")
    errs = mr.binding_errors(W, "vcfg", r, mt, ver)
    assert any("launch 0: loaded image" in e for e in errs)
    assert any("verdict file changed" in e for e in errs)
