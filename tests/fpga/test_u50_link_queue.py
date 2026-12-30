"""link_queue.py: concurrent links that share nothing, jobs of others that are counted and left alone, and what a finished link saves.
The tools are the stand-ins of link_standins.py; the steps that the queue starts as processes run in this one."""
from __future__ import annotations

import json
import os
import sys

import pytest

import link_standins as si

import audit_link_cattrip  # noqa: E402  (link_standins put the scripts directory on sys.path)
import link_queue  # noqa: E402
import link_signoff  # noqa: E402
import link_u50  # noqa: E402

CF, BL = "U50CacheFlexVLEN128", "OcelotReference128"
FLOW = si.flow


@pytest.fixture
def queue(tmp_path, monkeypatch):
    """a control directory with packaged kernels of both VLEN 128 profiles, and an IP cache of earlier links"""
    si.make(tmp_path, monkeypatch, (BL, CF))
    for pid, name in ((BL, "bl_128"), (CF, "cf_128")):
        k = tmp_path / "kernels" / pid
        (tmp_path / "staged" / name).mkdir(parents=True)
        (tmp_path / "staged" / name / "soc.json").write_text(json.dumps({"export_sha256": name}))
        (k / "xo.json").write_text(json.dumps({"export_sha256": name, "sha256": FLOW.sha256_file(k / "cacheflex_top.xo"),
                                               "link_cfg_sha256": FLOW.sha256_file(k / "link.cfg")}))
    for f in ("a/ulp_clock_0.dcp", "b/ulp_cacheflex_top_0.dcp"):
        (tmp_path / "seed" / f).parent.mkdir(parents=True)
        (tmp_path / "seed" / f).write_text(f)
    root = tmp_path / "ctl"
    root.mkdir()
    (tmp_path / "out").mkdir()
    (root / "config.json").write_text(json.dumps({
        "out": str(tmp_path / "out"), "kernels": str(tmp_path / "kernels"), "staged": str(tmp_path / "staged"),
        "xpfm": str(FLOW.u50_platform()), "vitis": str(tmp_path / "tools/Vitis"), "seed_cache": str(tmp_path / "seed"), "keep_gib": 0}))
    q = link_queue.Queue(root)

    def audit(argv):
        """audit_link_cattrip.py with the facts of a real link instead of a Vivado that reads the checkpoint"""
        links, out = (argv[argv.index(x) + 1] for x in ("--links", "--out"))
        monkeypatch.setattr(link_queue.flow, "run_vivado", lambda tcl, a, wd, log, t: (
            wd.mkdir(parents=True, exist_ok=True), (wd / "link_cattrip_facts.json").write_text(json.dumps(si.CATTRIP_FACTS)), (0, [], "", ""))[-1])
        with monkeypatch.context() as m:
            m.setattr(audit_link_cattrip, "link_inputs", lambda d, link: ([], []))      # the kernels here are no zip files
            return audit_link_cattrip.main(["--links", links, "--out", out])
    mains = {"link_u50.py": link_u50.main, "audit_link_cattrip.py": audit}
    real = FLOW.run_vivado
    q.ran = []

    def step(pid, name, script, *argv):
        q.ran.append((pid, script))
        monkeypatch.setattr(link_queue.flow, "run_vivado", real)
        return mains[script](list(map(str, argv)))
    q.step = step
    return q


def test_each_link_has_its_own_directories_and_no_kernel_from_a_cache(queue, tmp_path):
    out = tmp_path / "out"
    (out / "ip_cache/x").mkdir(parents=True)         # of a link that somebody else runs into OUT right now
    (out / "ip_cache/x/ulp_cacheflex_top_0.dcp").write_text("in use")
    assert queue.link(BL) == 0 and queue.link(CF) == 0
    assert (out / "ip_cache/x/ulp_cacheflex_top_0.dcp").read_text() == "in use" and not (out / "platform_ip").exists()
    for pid in (BL, CF):
        own = out / "links" / pid
        assert (own / "ip_cache/a/ulp_clock_0.dcp").is_file() and not list((own / "ip_cache").rglob("*cacheflex_top*"))
        rec = json.loads((own / f"{pid}.link/link.json").read_text())
        assert all(str(own) in rec["argv"][rec["argv"].index(o) + 1] for o in ("--temp_dir", "--remote_ip_cache", "-o"))
    assert (tmp_path / "seed/b/ulp_cacheflex_top_0.dcp").is_file()


def test_a_finished_link_is_saved_audited_and_reported(queue, tmp_path):
    out = tmp_path / "out"
    assert queue.link(CF) == 0 and queue.link(BL) == 0
    record = json.loads((out / "link_cattrip.json").read_text())
    assert {e["profile"]: e["pass"] for e in record["links"]} == {BL: True, CF: True}
    for pid in (BL, CF):
        s, sha = queue.load(pid, "link"), FLOW.sha256_file(out / f"{pid}.xclbin")
        assert (s["state"], s["sha256"], s["pin_j18"], s["reasons"]) == ("done", sha, True, []) and s["wns_ns"] >= 0
        assert (out / f"{pid}.xclbin.sha256").read_text() == f"{sha}  {pid}.xclbin\n"
        assert (out / f"reports/{pid}/timing_summary_routed.rpt").stat().st_size and (out / f"reports/{pid}/utilization_routed.rpt").is_file()
        assert link_signoff.judge(out / f"{pid}.link")["reasons"] == []        # what make_bundle.py --xclbin OUT looks at
    queue.status({})
    text = (out / "STATUS.md").read_text()
    assert text.count("| done |") == 2 and text.count("| pending |") == 4
    assert [x.split()[2:4] for x in (queue.root / "events.log").read_text().splitlines()] == [["DONE", CF], ["DONE", BL]]


def test_a_link_that_misses_timing_or_the_pin_audit_is_not_done(queue, tmp_path, monkeypatch):
    rep = tmp_path / "tools/Vivado/bin/reports/facts_routed.json"
    rep.write_text(json.dumps(dict(si.FACTS, unrouted_nets=3)))
    assert queue.link(CF) == 1
    s = queue.load(CF, "link")
    assert s["state"] == "blocked" and s["pin_j18"] and "unrouted_nets = 3" in s["reasons"]
    rep.write_text(json.dumps(si.FACTS))
    monkeypatch.setitem(si.CATTRIP_FACTS, "pulltype", "PULLUP")
    assert queue.link(BL) == 1
    s = queue.load(BL, "link")
    assert s["state"] == "blocked" and not s["pin_j18"] and s["reasons"] == ["the audit of pin J18 did not pass"]


def test_a_failed_link_saves_nothing_and_is_not_repeated(queue, tmp_path):
    k = tmp_path / "kernels" / CF
    (k / "cacheflex_top.xo").write_text("BROKEN")
    x = json.loads((k / "xo.json").read_text())
    (k / "xo.json").write_text(json.dumps(dict(x, sha256=FLOW.sha256_file(k / "cacheflex_top.xo"))))
    assert queue.link(CF) == 1 and queue.load(CF, "link")["state"] == "failed"
    assert not (tmp_path / "out" / f"{CF}.xclbin").exists() and not (tmp_path / "out/link_cattrip.json").exists()
    (queue.root / "queue.json").write_text(json.dumps([["link", CF]]))
    queue.foreign, queue.launch = lambda: {}, lambda *a: pytest.fail("started again")
    assert queue.drive() == 0 and "QUEUE-EMPTY" in (queue.root / "events.log").read_text()


@pytest.mark.parametrize("change", ["xo", "export"])
def test_a_kernel_of_other_rtl_is_packaged_again(queue, tmp_path, change):
    assert queue.kernel_current(CF)
    if change == "xo":
        (tmp_path / "kernels" / CF / "cacheflex_top.xo").write_text("other")
    else:
        (tmp_path / "staged/cf_128/soc.json").write_text(json.dumps({"export_sha256": "new"}))
    assert not queue.kernel_current(CF)


def _drive(queue, monkeypatch, jobs, ext):
    """one round of the driver: what it starts next to the jobs `ext` of others"""
    started = []
    (queue.root / "queue.json").write_text(json.dumps(jobs))

    class Ends(Exception):
        pass

    def stop(_):
        raise Ends
    monkeypatch.setattr(queue, "foreign", lambda: ext)
    monkeypatch.setattr(queue, "launch", lambda pid, kind, busy: started.append((kind, pid)) or type("P", (), {"poll": lambda s: None})())
    monkeypatch.setattr(link_queue.time, "sleep", stop)
    with pytest.raises(Ends):
        queue.drive()
    return started


ALL = [["link", p] for p in link_queue.PROFILES]


def test_jobs_of_others_count_and_their_profile_is_left_to_them(queue, monkeypatch):
    ext = {4711: "python3 link_u50.py --kernels k --out o --vlens 128 --modes bl"}
    assert _drive(queue, monkeypatch, ALL, ext) == [("link", CF), ("link", "OcelotReference256")]
    assert f"FOREIGN {BL}: pid [4711]" in (queue.root / "events.log").read_text()


def test_an_out_of_context_build_is_not_placed_before_the_one_ahead_of_it(queue, monkeypatch):
    """each stage starts in the order of the queue: the next synthesis waits for the end of the one before, whichever is faster"""
    jobs = [["ooc", BL], ["ooc", CF], ["link", CF]]
    assert _drive(queue, monkeypatch, jobs, {}) == [("ooc", BL), ("link", CF)]
    queue.save(BL, "ooc", state="building")
    steps = queue.root / "work" / BL / "cf_u50_soc/bl128/steps.json"
    steps.parent.mkdir(parents=True)
    steps.write_text("[]")
    assert _drive(queue, monkeypatch, jobs, {}) == [("link", CF)]
    steps.write_text(json.dumps([{"step": "synth", "ok": True}]))
    assert _drive(queue, monkeypatch, jobs, {}) == [("ooc", CF), ("link", CF)]
    steps.unlink()
    queue.save(BL, "ooc", state="failed")
    assert _drive(queue, monkeypatch, jobs, {}) == [("ooc", CF), ("link", CF)]


def test_nothing_starts_when_the_disk_or_a_hold_forbids_it(queue, monkeypatch):
    (queue.root / "HOLD").write_text("")
    assert _drive(queue, monkeypatch, ALL, {}) == []
    (queue.root / "HOLD").unlink()
    queue.keep = 10**9
    assert _drive(queue, monkeypatch, ALL, {}) == [] and "DISK-HOLD" in (queue.root / "events.log").read_text()


def test_the_link_of_another_process_is_taken_over_when_it_has_ended(queue, monkeypatch):
    queue.adopt = {BL: os.getpid()}
    assert _drive(queue, monkeypatch, [], {}) == []                              # it runs
    queue.adopt = {BL: 2**22 + 1}                                                # above the largest pid
    assert _drive(queue, monkeypatch, [], {5: f"v++ --link -o {BL}.xclbin"}) == []     # its v++ still does
    assert _drive(queue, monkeypatch, [], {}) == [("adopt", BL)]


def test_which_processes_are_fpga_jobs_of_others():
    tool = "/x/Vitis/bin/unwrapped/lnx64.o/v++"
    table = {1: (0, ["init"]), 10: (1, ["python3", "a/link_u50.py", "--vlens", "128", "--modes", "bl"]), 11: (10, ["/bin/bash", "v++"]),
             12: (11, [tool, "--link"]), 20: (1, ["python3", "link_queue.py", "link"]), 21: (20, ["python3", "run_u50_soc.py"]),
             22: (21, ["/x/Vivado/bin/unwrapped/lnx64.o/vivado"]), 30: (1, [tool, "--link", "-o", "/o/U50CacheFlexVLEN256.xclbin"]),
             40: (1, ["bash", "-c", "python3 link_u50.py"]), 50: (1, [""]), 60: (1, ["/x/Vivado/bin/unwrapped/lnx64.o/vivado"])}
    table = {p: (*x, "/o/links/P/P.link/tmp" if p == 60 else "/w") for p, x in table.items()}
    assert set(link_queue.foreign_jobs(table, {20})) == {10, 30, 60}
    ext = link_queue.foreign_jobs(table, {20}, ("/ctl", "/o/links"))      # 60: what is left of a link of ours that just ended
    assert set(ext) == {10, 30}
    assert [p for p in link_queue.PROFILES if link_queue.builds(ext[10], p)] == [BL]
    assert [p for p in link_queue.PROFILES if link_queue.builds(ext[30], p)] == ["U50CacheFlexVLEN256"]
    assert link_queue.builds("vivado -source /w/cf_u50_soc/bl128/synth.tcl", BL) and not link_queue.alive(None)
    assert link_queue.alive(os.getpid()) and sys.executable
