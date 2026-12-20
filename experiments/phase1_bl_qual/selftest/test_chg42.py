"""One regression test per CHG-42 finding, named after it.

  python3 -m pytest experiments/phase1_bl_qual/selftest -q

CHG-42.1  run_suite.py --tests <t> kept the old run_results.json record of <t> published while
          run_once() deleted its hashed dump and run_oracle() its verdict: a rerun interrupted
          right after either deletion left a PASS record bound to missing evidence (SPE-150).
          Now retract_runs() drops the selected tests' records (atomically) before any of their
          files is removed or rewritten, and run_results.json is replaced atomically.
CHG-42.2  A --tests run makes the other tests' receipts NOT_RUN, which check_results.py rejected
          for having no run record, and make_receipts.py ignored the checker's exit status. A
          NOT_RUN receipt that credits no execution is now valid without a record, and a
          reissue whose tree the checker rejects exits non-zero.
CHG-42.3  The readiness matrix's CPU-03 note claimed every config built and read vlenb ==
          VLEN/8 even with every width NOT_RUN, and the checker rebuilt the same claim. The
          note and the per-width evidence now come from the receipts, the checker compares the
          evidence with the receipt files itself, and the full-run narratives (G1 gap text,
          confirmed gaps, gap triggers, run and root-cause notes) appear only with the complete
          five-width receipt set (check_results.narrative_problems).
"""
import glob
import json
import os
import shutil
import sys

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPTS = os.path.join(os.path.dirname(HERE), "scripts")
sys.path.insert(0, SCRIPTS)

import check_results  # noqa: E402
import make_receipts  # noqa: E402
import make_report  # noqa: E402
import run_suite  # noqa: E402

RES = os.path.join(check_results.ROOT, "results", "phase1")
WIDER = (256, 512, 1024, 2048)


@pytest.fixture(scope="module")
def tree(tmp_path_factory):
    dst = tmp_path_factory.mktemp("p1c42") / "phase1"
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


# --- CHG-42.1 -------------------------------------------------------------------------
class Killed(BaseException):
    """A kill: not caught by the runner's `except Exception`."""


def write(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    open(path, "w").write(text)
    return run_suite.sha256(path)


def recorded(res_dir, out_runs, t):
    """A PASS run record of test t whose dump, verdict and log exist with the hashes it records."""
    dump, verdict, log = (os.path.join(out_runs, f"{t}.dump"), os.path.join(res_dir, "verdicts", f"{t}.json"),
                          os.path.join(res_dir, "logs", f"{t}.log"))
    ds = write(dump, f"{t} dump\n")
    write(log, f"{t} log\n")
    vs = write(verdict, json.dumps(dict(test=t, status="PASS", inputs=dict(dumps=[dict(path=dump, sha256=ds)]))))
    write(os.path.join(res_dir, "logs", f"{t}.oracle.log"), "oracle\n")
    return dict(test=t, status="PASS", full_status="PASS", core_status="PASS", verdict_file=verdict,
                verdict_sha256=vs, attempts=[dict(dump=dump, dump_sha256=ds, log=log)])


def evidence_problems(res_dir):
    """(test, path) of every file a published run record names that is missing or differs from its hash."""
    p = os.path.join(res_dir, "run_results.json")
    if not os.path.isfile(p):
        return []
    out = []
    for t, r in json.load(open(p))["tests"].items():
        named = [(a["dump"], a["dump_sha256"]) for a in r["attempts"]] + [(r["verdict_file"], r["verdict_sha256"])]
        out += [(t, f) for f, h in named if not os.path.isfile(f) or run_suite.sha256(f) != h]
        out += [(t, a["log"]) for a in r["attempts"] if not os.path.isfile(a["log"])]
    return out


@pytest.fixture()
def rerun(tmp_path, monkeypatch):
    """A VLEN 128 width whose run record holds scalar and vcfg, and a build cache to rerun scalar on."""
    res, out = str(tmp_path / "phase1"), str(tmp_path / "p1_out")
    res_dir, w = os.path.join(res, "vlen_128"), os.path.join(out, "vlen_128")
    runs = os.path.join(w, "runs")
    sim = os.path.join(w, f"simulator-{run_suite.CONFIGS[128]}")
    write(sim, "#!/bin/sh\nexit 0\n")
    os.chmod(sim, 0o755)
    hx = write(os.path.join(w, "tests", "scalar.hex"), "00\n")
    elf = write(os.path.join(w, "tests", "scalar.elf"), "elf")
    syms = dict(tohost=0x80001000, fromhost=0x80001040, p1_progress=0x80002000, p1_outbuf=0x80003000)
    man = dict(tests=dict(scalar=dict(test_id=1, syms=syms, hex=os.path.join(w, "tests", "scalar.hex"),
                                      elf=os.path.join(w, "tests", "scalar.elf"), image_sha256=hx, elf_sha256=elf,
                                      bin_sha256=elf)))
    write(os.path.join(w, "tests", "tests_manifest.json"), json.dumps(man))
    doc = dict(vlen=128, invocations=[dict(tests=["scalar", "vcfg"], started_utc="2026-12-20T00:00:00Z",
                                           finished_utc="2026-12-20T00:01:00Z", previous_width_receipt=None)],
               tests={t: dict(recorded(res_dir, runs, t), image_sha256=hx, simulator_sha256=run_suite.sha256(sim))
                      for t in ("scalar", "vcfg")})
    write(os.path.join(res_dir, "run_results.json"), json.dumps(doc))
    published = []
    monkeypatch.setattr(run_suite, "publish_aggregates", lambda tag="run_suite", res=None: published.append(res) or 0)
    assert evidence_problems(res_dir) == []
    return res, out, res_dir, runs, published


@pytest.mark.parametrize("kill_at", ["dump", "verdict"])
def test_chg42_1_rerun_killed_after_deleting_old_evidence_leaves_no_record_naming_it(rerun, monkeypatch, kill_at):
    res, out, res_dir, runs, _ = rerun
    target = (os.path.join(runs, "scalar.dump") if kill_at == "dump" else
              os.path.join(res_dir, "verdicts", "scalar.json"))
    remove = os.remove

    def remove_then_kill(p, *a, **kw):        # the run_suite.py:131 / :173 deletions, or the retraction's
        remove(p, *a, **kw)
        if os.path.abspath(p) == target:
            raise Killed(p)
    monkeypatch.setattr(os, "remove", remove_then_kill)
    with pytest.raises(Killed):
        run_suite.main(["--vlen", "128", "--tests", "scalar", "--out", out, "--res", res, "--jobs", "1"])
    assert not os.path.exists(target)
    assert evidence_problems(res_dir) == []                      # no published record names the removed file
    assert set(jload(res_dir, "run_results.json")["tests"]) == {"vcfg"}   # the other record is kept, intact
    assert not glob.glob(os.path.join(res_dir, "*.partial"))


def test_chg42_1_rerun_retracts_the_selected_records_before_running_and_merges_atomically(rerun, monkeypatch):
    res, out, res_dir, runs, published = rerun
    seen = {}

    def fake_run_test(a, test, man, sim, logdir, rundir, verdir, gendir):
        seen["records"] = set(jload(res_dir, "run_results.json")["tests"])
        seen["old_files"] = sorted(os.path.relpath(p, res_dir)
                                   for p in glob.glob(os.path.join(res_dir, "*", "scalar*")))
        seen["published"] = list(published)
        return dict(recorded(res_dir, runs, test), image_sha256=man["tests"][test]["image_sha256"])
    monkeypatch.setattr(run_suite, "run_test", fake_run_test)
    assert run_suite.main(["--vlen", "128", "--tests", "scalar", "--out", out, "--res", res, "--jobs", "1"]) == 0
    assert seen == dict(records={"vcfg"}, old_files=[], published=[res])   # retracted before the run
    doc = jload(res_dir, "run_results.json")
    assert set(doc["tests"]) == {"scalar", "vcfg"} and evidence_problems(res_dir) == []
    assert [i["tests"] for i in doc["invocations"]] == [["scalar", "vcfg"], ["scalar"]]
    assert not glob.glob(os.path.join(res_dir, "*.partial"))


def test_chg42_1_retracting_every_record_removes_the_run_record(rerun):
    _, _, res_dir, runs, _ = rerun
    gone = run_suite.retract_runs(res_dir, ["scalar", "vcfg"], runs)
    assert not os.path.exists(os.path.join(res_dir, "run_results.json"))
    assert gone[0].endswith("run_results.json")                  # the record goes before what it names
    assert not os.listdir(os.path.join(res_dir, "verdicts")) and not os.listdir(runs)
    assert not os.listdir(os.path.join(res_dir, "logs"))


# --- CHG-42.2 -------------------------------------------------------------------------
class ReceiptWidth:
    art = make_receipts.Width.art

    def __init__(self, res, vlen=512):
        self.vlen, self.res, self.w = vlen, res, res
        self.prof = make_receipts.PROFILE[vlen]
        self.man = dict(tests={"vcfg": {}}, seed=1)


def base_of(vl):
    rec0 = jload(RES, f"vlen_{vl}", "receipts", "vcfg.json")
    return {k: rec0[k] for k in ("schema_version", "classification", "architecture", "backend_id", "build_profile",
                                 "variant", "source_revisions", "spec_revisions", "tools", "vector", "config")}


def test_chg42_2_not_run_receipt_without_a_run_record_is_valid_only_if_it_credits_nothing(tmp_path):
    d = str(tmp_path / "vlen_512")
    os.makedirs(os.path.join(d, "receipts"))
    out = make_receipts.test_receipt(ReceiptWidth(d), base_of(512), "vcfg", None, "5" * 64, [])
    assert out["status"] == "NOT_RUN"
    assert check_results.run_binding_problems(d, "vlen_512", dict(tests={})) == []
    p = os.path.join(d, "receipts", "vcfg.json")
    rec = json.load(open(p))
    rec["workload"]["binary_sha256"] = "e" * 64                     # a NOT_RUN receipt crediting an ELF
    json.dump(rec, open(p, "w"))
    assert any("NOT_RUN without a run record but it credits an execution (workload.binary_sha256)" in x
               for x in check_results.run_binding_problems(d, "vlen_512", dict(tests={})))
    rec["status"], rec["workload"]["binary_sha256"] = "PASS", None  # any other status still needs its record
    json.dump(rec, open(p, "w"))
    assert any("no run record in run_results.json (PASS receipt" in x
               for x in check_results.run_binding_problems(d, "vlen_512", dict(tests={})))


class ReadyWidth:
    def __init__(self, vlen, out, res_root):
        self.vlen, self.res = vlen, os.path.join(res_root, f"vlen_{vlen}")

    def missing_inputs(self):
        return []


@pytest.mark.parametrize("reissue_rc,check_rc,want", [(0, 0, 0), (0, 1, 1), (1, 0, 1), (1, 1, 1)])
def test_chg42_2_reissue_exits_non_zero_when_the_checker_rejects_the_tree(res, monkeypatch, reissue_rc, check_rc, want):
    monkeypatch.setattr(make_receipts, "Width", ReadyWidth)
    monkeypatch.setattr(make_receipts, "reissue", lambda W, a: reissue_rc)
    monkeypatch.setattr(make_receipts, "publish_aggregates", lambda tag, r: check_rc)
    assert make_receipts.main(["--vlen", "128", "--out", "unused", "--res", res]) == want


def build_cache():
    sim = jload(RES, "vlen_128", "run_results.json")["simulator"]
    out = os.path.dirname(os.path.dirname(sim))
    return out if os.path.isfile(sim) else None


def partial_run(res, kept):
    """VLEN 128's run record cut down to the tests a `--tests <kept>` run would have recorded."""
    p = os.path.join(res, "vlen_128", "run_results.json")
    doc = jload(p)
    old = doc["tests"]["scalar"]["verdict_file"].split("/vlen_128/")[0]       # the results tree the run wrote
    doc = json.loads(json.dumps(doc).replace(old + "/", res + "/"))
    doc["tests"] = {t: doc["tests"][t] for t in kept}
    for i in doc["invocations"]:
        i["tests"] = list(kept)
    jsave(doc, p)


@pytest.mark.skipif(build_cache() is None, reason="host-local Phase-1 build cache ($P1_OUT) not present")
@pytest.mark.parametrize("kept", [["scalar"],                                       # the cited case
                                  [t for t in run_suite.ALL_TESTS if t not in ("vstart", "arith_div")]])
def test_chg42_2_receipts_of_a_partial_run_pass_the_checker_end_to_end(res, kept):
    """A fresh VLEN 128 run of `--tests <kept>`, then make_receipts.py. Owner ruling (SYS-08, SYS-22): the
    unrun tests stay NOT_RUN (never BLOCKED), and the width is FAIL in manifest.json and core_subset.json
    (incomplete qualification, even when only tests without core checks were left out), naming them."""
    partial_run(res, kept)
    assert make_receipts.main(["--vlen", "128", "--out", build_cache(), "--res", res]) == 0
    assert check_results.check(res, allow_partial=True) == []
    nr = [t for t in run_suite.ALL_TESTS if t not in kept]
    q = jload(res, "vlen_128", "qualification.details.json")
    q0 = jload(RES, "vlen_128", "qualification.details.json")                  # the run tests keep their verdicts
    assert {t: q["tests"][t]["status"] for t in kept} == {t: q0["tests"][t]["status"] for t in kept}
    assert {q["tests"][t]["status"] for t in nr} == {"NOT_RUN"}
    assert (q["full_rvv"], q["core_subset"]) == ("FAIL", "FAIL")
    for n in ("manifest.json", "core_subset.json"):
        w = jload(res, "vlen_128", n)
        assert w["status"] == "FAIL" and w["qualification"]["not_run_tests"] == nr
        assert all(t in w["qualification"]["incomplete_note"] for t in nr)
        assert {b["reason"].split(":")[0] for b in w["blockers"] if "NOT_RUN" in b["reason"]} == set(nr)
    assert all(jload(res, "vlen_128", "receipts", f"{t}.json")["blockers"] == [] for t in nr)
    report = open(os.path.join(res, "bl_qualification_report.md")).read()
    assert "Incomplete qualification at VLEN 128: " + ", ".join(f"`{t}`" for t in nr) + " NOT_RUN" in report
    cpu = {i["id"]: i for i in jload(res, "readiness_matrix.details.json")["items"]}
    assert cpu["CPU-01"]["per_width"]["128"]["full_rvv"] == "PASS"
    if "vcfg" not in kept:
        assert cpu["CPU-03"]["per_width"]["128"]["full_rvv"] == "NOT_RUN"   # vcfg not run: no FAIL, no PASS
        assert cpu["CPU-03"]["per_width"]["128"]["vlenb_observed"] is None


@pytest.mark.parametrize("n", ["manifest.json", "core_subset.json"])
def test_chg42_2_width_receipt_must_fail_and_name_its_not_run_tests(res, n):
    rec = jload(res, "vlen_2048", "receipts", "arith_div.json")
    rec["status"] = "NOT_RUN"                                          # arith_div left out of the run
    jsave(rec, res, "vlen_2048", "receipts", "arith_div.json")
    st = jload(res, "vlen_2048", n)["status"]                         # the core subset is PASS at 2048
    assert any(f"vlen_2048/{n}: {st} naming NOT_RUN tests [], but its test receipts give ['arith_div'] NOT_RUN" in p
               for p in check_results.check(res))
    w = jload(res, "vlen_512", n)
    w["qualification"]["not_run_tests"] = ["vcfg"]                     # names a test that ran
    jsave(w, res, "vlen_512", n)
    assert any(f"vlen_512/{n}: {w['status']} naming NOT_RUN tests ['vcfg'], but its test receipts give []" in p
               for p in check_results.check(res))


# --- CHG-42.3 -------------------------------------------------------------------------
def cpu03(res):
    return next(i for i in jload(res, "readiness_matrix.details.json")["items"] if i["id"] == "CPU-03")


@pytest.mark.parametrize("vlen", [128, 512])
def test_chg42_3_invalidated_widths_get_no_scaling_evidence_or_full_run_narrative(res, vlen):
    run_suite.invalidate(vlen, res=res)
    assert make_report.generate(res, allow_partial=True) == 0
    item, kept = cpu03(res), [vl for vl in run_suite.WIDTHS if vl < vlen]
    for vl in run_suite.WIDTHS:
        e = item["per_width"][str(vl)]
        want = ("PASS", vl // 8) if vl in kept else ("NOT_RUN", None)
        assert (e["build_status"], e["vlenb_observed"]) == want
    assert "all five" not in item["notes"]
    assert (f"vlenb == VLEN/8 at VLEN {', '.join(map(str, kept))}" in item["notes"]) == bool(kept)
    S = jload(res, "bl_qualification_summary.details.json")
    assert make_report.G1_STATUS not in S["g1_status"] and S["known_bl_gaps"] == []
    report = open(os.path.join(res, "bl_qualification_report.md")).read()
    assert "Run notes: published with the complete five-width receipt set" in report
    assert make_report.LMUL8_NOTE.splitlines()[0] not in report and make_report.ELAB_NOTE not in report


def set_notes(res, notes=None, **evidence):
    rm = jload(res, "readiness_matrix.details.json")
    item = next(i for i in rm["items"] if i["id"] == "CPU-03")
    if notes is not None:
        item["notes"] = notes
    for vl, e in evidence.items():
        item["per_width"][vl.lstrip("v")].update(e)
    jsave(rm, res, "readiness_matrix.details.json")


def test_chg42_3_scaling_claim_for_not_run_widths_is_reported(res):
    """The cited contradiction: every width NOT_RUN while the note says all five configs built and read vlenb."""
    run_suite.invalidate(128, res=res)
    assert make_report.generate(res, allow_partial=True) == 0
    set_notes(res, "all five supplied configs elaborate, build and report vlenb == VLEN/8")
    problems = check_results.check(res, allow_partial=True)
    assert any("CPU-03 notes" in p and "claim VLEN [128, 256, 512, 1024, 2048]" in p for p in problems), problems


@pytest.mark.parametrize("evidence", [dict(v512=dict(vlenb_observed=32)), dict(v128=dict(build_status="FAIL")),
                                      dict(v2048=dict(vlenb_observed=None))])
def test_chg42_3_scaling_evidence_differing_from_the_receipt_files_is_reported(res, evidence):
    set_notes(res, **evidence)
    vl = next(iter(evidence)).lstrip("v")
    assert any(p.startswith(f"readiness_matrix.details.json CPU-03 VLEN={vl}: evidence") and "but its receipts give" in p
               for p in check_results.check(res)), check_results.check(res)


def test_chg42_3_scaling_note_names_only_widths_its_receipts_back(res, monkeypatch):
    run_suite.invalidate(512, res=res)
    assert make_report.generate(res, allow_partial=True) == 0
    set_notes(res, "build and report vlenb == VLEN/8 at VLEN 128, 256, 512")
    assert any("claim VLEN [512]" in p for p in check_results.check(res, allow_partial=True))


@pytest.mark.parametrize("edit", ["g1_status", "known_bl_gaps", "baseline_trigger", "report_run_notes"])
def test_chg42_3_full_run_narrative_without_the_complete_receipt_set_is_reported(res, edit):
    run_suite.invalidate(1024, res=res)
    assert make_report.generate(res, allow_partial=True) == 0
    assert check_results.check(res, allow_partial=True) == []
    S = jload(res, "bl_qualification_summary.details.json")
    if edit == "g1_status":
        S["g1_status"] = make_report.G1_STATUS
    elif edit == "known_bl_gaps":
        S["known_bl_gaps"] = make_report.KNOWN_BL_GAPS
    elif edit == "baseline_trigger":
        S["baseline_gaps"] = make_report.BASELINE_GAPS
    jsave(S, res, "bl_qualification_summary.details.json")
    if edit == "report_run_notes":
        with open(os.path.join(res, "bl_qualification_report.md"), "a") as f:
            f.write(make_report.RUN_NOTES)
    problems = check_results.check(res, allow_partial=True)
    assert any("without receipts at VLEN [1024, 2048]" in p for p in problems), problems
