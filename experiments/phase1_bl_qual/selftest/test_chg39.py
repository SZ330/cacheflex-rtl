"""One regression test per CHG-39 finding, named after it.

  python3 -m pytest experiments/phase1_bl_qual/selftest -q

CHG-39.1  make_receipts.py removed width N's manifest.json before the wider widths' receipts
          (and run_suite.invalidate went narrowest width first): a process killed in between
          left vlen_256/manifest.json bound to a removed vlen_128/manifest.json (SPE-150, SYS-22).
          Now every removal goes widest width first and removes a file only after every file
          that names it; make_receipts.py also refuses a run record made after another
          previous-width manifest than the current one.
CHG-39.2  test_receipt() made a run on another simulator, or one that read the wrong vlenb, a
          FAIL receipt but returned full_status=PASS to the width receipts.
CHG-39.3  check_results.py did not compare the summary's other per-width fields with the
          receipts: widths.128.build_status edited to FAIL passed. The summary and readiness
          matrix are now rebuilt from the receipts and compared field for field.
"""
import hashlib
import json
import os
import re
import shutil
import signal
import subprocess
import sys

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPTS = os.path.join(os.path.dirname(HERE), "scripts")
sys.path.insert(0, SCRIPTS)

import check_results  # noqa: E402
import make_receipts  # noqa: E402
import run_suite  # noqa: E402

RES = os.path.join(check_results.ROOT, "results", "phase1")
WIDER = (256, 512, 1024, 2048)
HEX64 = re.compile(r"[0-9a-f]{64}")


@pytest.fixture(scope="module")
def tree(tmp_path_factory):
    dst = tmp_path_factory.mktemp("p1c39") / "phase1"
    shutil.copytree(RES, dst)
    return str(dst)


@pytest.fixture()
def res(tree, tmp_path):
    dst = tmp_path / "phase1"
    shutil.copytree(tree, dst)
    return str(dst)


def jload(*p):
    return json.load(open(os.path.join(*p)))


def jsave(doc, *p):
    json.dump(doc, open(os.path.join(*p), "w"), indent=1)


def has(res, vl, n):
    return os.path.exists(os.path.join(res, f"vlen_{vl}", n))


# --- CHG-39.1 -------------------------------------------------------------------------
class Bindings:
    """Which file names which: a receipt, record or aggregate (.json/.md) names a file when it holds
    that file's SHA-256 and its name. Narrower widths never name wider ones (SYS-22 points back)."""
    def __init__(self, res):
        self.res = res
        self.sha = {os.path.join(r, f): run_suite.sha256(os.path.join(r, f)) for r, _, fs in os.walk(res) for f in fs}
        self.text = {p: open(p, errors="replace").read() for p in self.sha if p.endswith((".json", ".md"))}
        self.hexes = {p: set(HEX64.findall(t)) for p, t in self.text.items()}

    @staticmethod
    def width(p):
        m = re.search(r"/vlen_(\d+)/", p)
        return int(m.group(1)) if m else None

    def namers(self, f, skip=()):
        """Existing files (outside skip) that name f."""
        h, base, wf = self.sha[f], os.path.basename(f), self.width(f)
        return [n for n in self.text if n != f and n not in skip and os.path.exists(n) and h in self.hexes[n]
                and base in self.text[n] and not (wf and self.width(n) and self.width(n) < wf)]

    def dangling(self):
        """(namer, removed file) pairs: a file still present names one that is gone."""
        return sorted((os.path.relpath(n, self.res), os.path.relpath(f, self.res))
                      for f in self.sha if not os.path.exists(f) for n in self.namers(f))


@pytest.mark.parametrize("vlen,kw", [
    (128, {}),                        # make_receipts.py reissue / firtool_recheck.py of VLEN 128
    (128, dict(runs=True)),           # full rerun (qualify_width.sh, build_tests.sh)
    (512, dict(build=True)),          # simulator rebuild (build_sim.sh)
    (256, dict(runs=False)),          # partial --tests rerun
    (2048, dict(wider=False)),
])
def test_chg39_1_every_removal_follows_the_files_that_name_it(res, monkeypatch, vlen, kw):
    b, rm, violations = Bindings(res), run_suite._rm, []

    def checked_rm(p, removed):       # a kill right before this removal leaves the tree as it is now
        victims = [p] if os.path.isfile(p) else [f for f in b.sha if f.startswith(p + os.sep)]
        violations.extend((os.path.relpath(n, res), os.path.relpath(f, res))
                          for f in victims for n in b.namers(f, skip=victims))
        rm(p, removed)
    monkeypatch.setattr(run_suite, "_rm", checked_rm)
    removed = run_suite.invalidate(vlen, res=res, **kw)
    assert removed and violations == []
    assert b.dangling() == []


DRIVER = """
import os, signal, sys
sys.path.insert(0, {scripts!r})
import make_receipts, run_suite
class W:
    def __init__(s, vlen, out, res_root):
        s.vlen, s.res = vlen, os.path.join(res_root, "vlen_%d" % vlen)
    def missing_inputs(s):
        return []
make_receipts.Width = W
kill_at, n, rm = {kill_at}, [0], run_suite._rm
def counting_rm(p, removed):
    n[0] += 1
    if n[0] == kill_at:
        os.kill(os.getpid(), signal.SIGKILL)
    rm(p, removed)
run_suite._rm = counting_rm
make_receipts.reissue = lambda W, a: os.kill(os.getpid(), signal.SIGKILL)
sys.exit(make_receipts.main(["--vlen", "128", "--out", "unused", "--res", {res!r}]))
"""


@pytest.mark.parametrize("kill_at", [2, 4, 9, 25, 60, 120, None])   # n-th removal; None: as the reissue starts
def test_chg39_1_killed_reissue_leaves_no_receipt_naming_a_removed_file(res, tmp_path, kill_at):
    b = Bindings(res)
    drv = tmp_path / "driver.py"
    drv.write_text(DRIVER.format(scripts=SCRIPTS, res=res, kill_at=kill_at or -1))
    p = subprocess.run([sys.executable, str(drv)], capture_output=True, text=True)
    assert p.returncode == -signal.SIGKILL, p.stderr
    assert b.dangling() == []
    assert has(res, 128, "run_results.json")
    if kill_at is None or kill_at > len(run_suite.AGGREGATES):     # the aggregates go first
        assert not any(os.path.exists(os.path.join(res, n)) for n in run_suite.AGGREGATES)
    if kill_at is None:               # every wider receipt and run record went before VLEN 128's manifest
        assert not has(res, 128, "manifest.json")
        assert not any(has(res, vl, n) for vl in WIDER for n in ("manifest.json", "run_results.json"))


class RecordWidth:
    def __init__(self, vlen, out, res_root):
        self.vlen, self.res = vlen, os.path.join(res_root, f"vlen_{vlen}")
        self.runs = jload(self.res, "run_results.json")

    def missing_inputs(self):
        return []


def snapshot(d):
    return {os.path.relpath(os.path.join(r, f), d): hashlib.sha256(open(os.path.join(r, f), "rb").read()).hexdigest()
            for r, _, fs in os.walk(d) for f in fs}


def test_chg39_1_reissue_refuses_a_run_record_made_after_another_manifest(res, monkeypatch):
    monkeypatch.setattr(make_receipts, "Width", RecordWidth)
    assert make_receipts.run_order_problems(RecordWidth(256, None, res)) == []
    with open(os.path.join(res, "vlen_128", "manifest.json"), "a") as f:
        f.write("\n")                                                  # VLEN 128 reissued since 256 ran
    assert "SYS-22" in make_receipts.run_order_problems(RecordWidth(256, None, res))[0]
    before = snapshot(res)
    assert make_receipts.main(["--vlen", "256", "--out", "unused", "--res", res]) == 2
    assert snapshot(res) == before


# --- CHG-39.2 -------------------------------------------------------------------------
SIM = "5" * 64


class ReceiptWidth:
    art = make_receipts.Width.art

    def __init__(self, res):
        self.vlen, self.res, self.w = 512, res, res
        self.prof = make_receipts.PROFILE[512]
        self.man = dict(tests={"vcfg": {}}, seed=1)


def passing_run(res, vlenb):
    for d in ("receipts", "logs", "coverage", "verdicts"):
        os.makedirs(os.path.join(res, d), exist_ok=True)
    vf, log = os.path.join(res, "verdicts", "vcfg.json"), os.path.join(res, "logs", "vcfg.log")
    jsave(dict(cases=[dict(id="vlenb", tier="core", status="PASS", desc="vlenb == VLEN/8", observed=dict(vlenb=vlenb))],
               core_total=1, core_fail=0, ext_total=0, ext_fail=0), vf)
    open(log, "w").write("[p1] RESULT verdict=PASS exit_code=0\n")
    t0, t1 = "2026-12-20T00:00:00Z", "2026-12-20T00:00:01Z"
    return dict(attempts=[dict(argv=["simulator", "+loadmem=vcfg.hex"], cwd=res, timeout_s=60, exit_code=0,
                               timeout_cycles=10_000, stall_cycles=1_000, start_utc=t0, end_utc=t1, verdict="PASS",
                               cycles=100, rtl_errors=0, pokes=0, log=log, khz=1.0)],
                status="PASS", full_status="PASS", core_status="PASS", verdict_file=vf, verdict_sha256=run_suite.sha256(vf),
                simulator_sha256=SIM, start_utc=t0, end_utc=t1, sim_verdict="PASS", oracle_exit_code=0,
                elf_sha256="e" * 64, image_sha256="1" * 64, bin_sha256="b" * 64)


@pytest.mark.parametrize("build_sha,vlenb,want", [
    (SIM, 64, "PASS"),                # bound run on the build's simulator that read vlenb = 512/8
    ("6" * 64, 64, "FAIL"),           # ran on another simulator than the build receipt's
    (SIM, 32, "FAIL"),                # read the wrong vlenb
])
def test_chg39_2_simulator_or_vlenb_mismatch_fails_the_cell_everywhere(tmp_path, monkeypatch, build_sha, vlenb, want):
    rec0 = jload(RES, "vlen_512", "receipts", "vcfg.json")
    base = {k: rec0[k] for k in ("schema_version", "classification", "architecture", "backend_id", "build_profile",
                                 "variant", "source_revisions", "spec_revisions", "tools", "vector", "config")}
    monkeypatch.setattr(make_receipts, "binding_errors", lambda *a: [])     # otherwise a fully bound run record
    res = str(tmp_path / "vlen_512")
    out = make_receipts.test_receipt(ReceiptWidth(res), base, "vcfg", passing_run(res, vlenb), build_sha, [])
    rec = jload(res, "receipts", "vcfg.json")
    assert (out["status"], out["full_status"], out["core_status"]) == (want, want, want)
    assert (rec["status"], rec["qualification"]["full_rvv_status"], rec["qualification"]["core_status"]) == \
        (want, want, want)


def test_chg39_2_receipt_whose_full_status_contradicts_its_status_is_reported(res):
    rec = jload(res, "vlen_512", "receipts", "vcfg.json")
    assert rec["status"] == "PASS"
    rec["status"], rec["correctness"]["verdict"] = "FAIL", "FAIL"     # FAIL receipt, full_rvv_status still PASS
    jsave(rec, res, "vlen_512", "receipts", "vcfg.json")
    q = jload(res, "vlen_512", "qualification.details.json")
    q["tests"]["vcfg"]["status"] = "FAIL"                              # aggregate copy: status FAIL, full PASS
    jsave(q, res, "vlen_512", "qualification.details.json")
    problems = check_results.check(res)
    assert any("vlen_512: receipts/vcfg.json status FAIL but full_rvv_status PASS" in p for p in problems), problems


# --- CHG-39.3 -------------------------------------------------------------------------
@pytest.mark.parametrize("doc,path,value", [
    ("bl_qualification_summary.details.json", ("widths", "128", "build_status"), "FAIL"),     # the cited counterexample
    ("bl_qualification_summary.details.json", ("widths", "512", "classification", "core_subset"), "PROJECT_EXTENSION"),
    ("bl_qualification_summary.details.json", ("widths", "1024", "g1_full_rvv_gate"), "PASS"),
    ("bl_qualification_summary.details.json", ("widths", "2048", "tests", "vmem", "core"), "88/88"),
    ("bl_qualification_summary.details.json", ("widths", "256", "run_mode"), "qualification"),
    ("bl_qualification_summary.details.json", ("sys22_ordering", 1, "run_after_previous_run"), False),
    ("readiness_matrix.details.json", ("items", 1, "per_width", "128", "core"), "FAIL"),
])
def test_chg39_3_any_summary_or_matrix_field_contradicting_the_receipts_is_reported(res, doc, path, value):
    d = jload(res, doc)
    x = d
    for k in path[:-1]:
        x = x[k]
    assert x[path[-1]] != value
    x[path[-1]] = value
    jsave(d, res, doc)
    problems = check_results.check(res)
    assert any(p.startswith(f"{doc} ") and "but the receipts give" in p and
               all(str(k) in p.split(":")[0] for k in path) for p in problems), problems
    assert check_results.main(["--res", res]) == 1


def test_chg39_3_qualification_build_status_must_be_its_build_receipts(res):
    q = jload(res, "vlen_128", "qualification.details.json")
    q["build_status"] = "FAIL"
    jsave(q, res, "vlen_128", "qualification.details.json")
    assert any("vlen_128: build_receipt.json status differs from qualification.details.json build_status=FAIL" in p
               for p in check_results.check(res))
