#!/usr/bin/env python3
"""Detached build queue of the U50 bitstreams: several v++ links at a time, each isolated, with one STATUS.md.

  link_queue.py driver ROOT            run the queue until it is empty
  link_queue.py link   ROOT PROFILE    package (unless the kernel of the staged RTL is there) -> link -> sign-off -> pin-J18 audit -> save
  link_queue.py adopt  ROOT PROFILE    the same from the sign-off on, for a link that another process ran to its end
  link_queue.py ooc    ROOT PROFILE    out-of-context build of run_u50_soc.py (BUILD-06 / BUILD-07a evidence)
  link_queue.py status ROOT            write STATUS.md once

link_u50.py links one kernel after another: at the start of a link it removes kernel netlists from OUT/ip_cache and rewrites
OUT/platform_ip, which would pull files from under a second link into the same OUT.  Here every link has an --out, a TMPDIR and an
IP cache of its own (OUT/links/<profile>), and what a finished link leaves is hard-linked to the top of OUT.

ROOT/config.json: out, kernels, staged, xpfm, vitis; optional seed_cache (platform IP of earlier links; kernel netlists are left out),
  adopt ({profile: pid of a link that somebody else runs into OUT}), max_jobs (3), keep_gib (200), job_gib (10), threads (8)
ROOT/queue.json:  [["link" | "adopt" | "ooc", profile], ...], read again in every round
ROOT/HOLD:        while this file exists nothing new is started
ROOT/header.md, notes.md: text above and below the table of OUT/STATUS.md; ROOT/events.log: one line per start and end

FPGA jobs of this user that the queue did not start count toward max_jobs, are never killed, and a profile that one of them builds
is not started.  A failed job is recorded with its reason and is not repeated.  Nothing is deleted here.
Every stage starts in the order of the queue, so an out-of-context build waits until the one before it is through synthesis: the
faster one would else be placed first.  This is the order of the starts only.  SPEC.md section 4 also says to advance to the next
width after the one before has passed the same stage; with max_jobs above 1 a wider link starts while a narrower one still runs, and
with max_jobs 1 the queue goes on after a failed one.  Whether that is allowed for FPGA builds is not settled in the spec.
"""
import fcntl
import json
import os
import re
import shutil
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent
sys.path[:0] = [str(SCRIPTS), str(SCRIPTS.parent / "board")]
import board_plan as plan  # noqa: E402
import link_signoff  # noqa: E402
import run_u50_flow as flow  # noqa: E402

PROFILES = {pid: (mode, vlen) for vlen, mode, pid in plan.order((128, 256, 512), ("bl", "cf"))}
ENDED = ("done", "blocked", "failed")
MEASURED = ("wns_ns", "tns_ns", "whs_ns", "ths_ns", "kernel_wns_ns", "stated_clock_mhz", "lowest_xclbin_clock_mhz")


def now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


# ---------------------------------------------------------------------------------------------- processes of this user
def processes() -> dict:
    """{pid: (parent pid, argv, working directory)}"""
    out = {}
    for d in Path("/proc").iterdir():
        if d.name.isdigit():
            try:
                if d.stat().st_uid == os.getuid():
                    argv = (d / "cmdline").read_bytes().decode(errors="replace").split("\0")
                    out[int(d.name)] = (int((d / "stat").read_text().rsplit(")", 1)[1].split()[1]), argv, os.readlink(d / "cwd"))
            except (OSError, IndexError, ValueError):
                pass        # it ended meanwhile
    return out


def is_fpga_job(argv: list) -> bool:
    exe = Path(argv[0]).name if argv else ""
    if exe.startswith("python"):
        return any(Path(x).name in ("link_u50.py", "run_u50_soc.py") for x in argv[1:3])
    return "/unwrapped/" in argv[0] and exe in ("v++", "vivado", "vpl", "vrs")


def foreign_jobs(table: dict, ours: set, dirs: tuple = ()) -> dict:
    """{topmost pid: command line} of every FPGA job that is neither below one of our pids nor works in one of our directories: the
    Vivado of a link outlives its v++ for some seconds, without a parent"""
    roots = {}
    for pid, (_, argv, cwd) in table.items():
        if not is_fpga_job(argv) or any(Path(cwd).is_relative_to(d) for d in dirs):
            continue
        root, at, mine = pid, pid, False
        while at in table and not mine:
            mine = at in ours
            root = at if is_fpga_job(table[at][1]) else root
            at = table[at][0]
        if not mine:
            roots[root] = " ".join(table[root][1])
    return roots


def builds(cmd: str, pid: str) -> bool:
    """does this command line name the profile, by id, by --mode/--vlen, or by a work or staging directory"""
    mode, vlen = PROFILES[pid]
    return bool(re.search(rf"\b{pid}\b|--mode {mode} --vlen {vlen}\b|--vlens {vlen} --modes {mode}\b|/{mode}_?{vlen}\b", cmd))


def alive(pid) -> bool:
    try:
        return Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[0] != "Z"
    except (OSError, IndexError):
        return False


class Queue:
    def __init__(self, root: Path):
        self.root = root.resolve()
        c = json.loads((self.root / "config.json").read_text())
        self.out, self.kernels, self.staged = Path(c["out"]), Path(c["kernels"]), Path(c["staged"])
        self.xpfm, self.vitis, self.seed = c["xpfm"], c["vitis"], c.get("seed_cache")
        self.adopt = c.get("adopt", {})
        self.max_jobs, self.keep, self.per_job = c.get("max_jobs", 3), c.get("keep_gib", 200), c.get("job_gib", 10)
        self.threads = str(c.get("threads", 8))
        for d in ("state", "logs", "work", "audit"):
            (self.root / d).mkdir(exist_ok=True)

    # ------------------------------------------------------------------------------------------ records
    def load(self, pid: str, kind: str) -> dict:
        p = self.root / "state" / f"{pid}.{kind}.json"
        return json.loads(p.read_text()) if p.is_file() else {}

    def save(self, pid: str, kind: str, /, **kv) -> None:
        p = self.root / "state" / f"{pid}.{kind}.json"
        tmp = p.with_suffix(".tmp")
        tmp.write_text(json.dumps({**self.load(pid, kind), **kv}, indent=1) + "\n")
        tmp.replace(p)

    def event(self, text: str) -> None:
        with open(self.root / "events.log", "a") as f:
            f.write(f"{now()} {text}\n")

    def fail(self, pid: str, kind: str, why: str) -> int:
        self.save(pid, kind, state="failed", end=now(), reasons=[why])
        self.event(f"FAILED {pid} {kind}: {why}")
        return 1

    def link_out(self, pid: str) -> Path:
        """--out of the link of this profile"""
        own = self.out / "links" / pid
        return self.out if pid in self.adopt and not own.is_dir() else own

    def free_gib(self) -> float:
        return shutil.disk_usage(self.out).free / 2**30

    # ------------------------------------------------------------------------------------------ jobs
    def step(self, pid: str, name: str, script: str, *argv) -> int:
        work = self.root / "work" / pid
        work.mkdir(exist_ok=True)
        cmd = [sys.executable, str(SCRIPTS / script), *map(str, argv)]
        with open(self.root / "logs" / f"{pid}.{name}.log", "a") as f:
            f.write(f"== {now()} {' '.join(cmd)}\n")
            f.flush()
            return subprocess.run(cmd, env=dict(os.environ, TMPDIR=str(work), TMP=str(work), TEMP=str(work)), stdout=f,
                                  stderr=subprocess.STDOUT).returncode

    def soc(self, pid: str) -> Path:
        mode, vlen = PROFILES[pid]
        return self.staged / f"{mode}_{vlen}"

    def kernel_current(self, pid: str) -> bool:
        """the .xo has its recorded digest and was packaged from the staged RTL"""
        k = self.kernels / pid
        if not all((k / n).is_file() for n in ("cacheflex_top.xo", "link.cfg", "xo.json")):
            return False
        xo, soc = (json.loads(p.read_text()) for p in (k / "xo.json", self.soc(pid) / "soc.json"))
        return (xo["export_sha256"], xo["sha256"], xo["link_cfg_sha256"]) == (
            soc["export_sha256"], flow.sha256_file(k / "cacheflex_top.xo"), flow.sha256_file(k / "link.cfg"))

    def package(self, pid: str) -> bool:
        if self.kernel_current(pid):
            return True
        mode, vlen = PROFILES[pid]
        self.save(pid, "link", state="synth")
        rc = self.step(pid, "package", "run_u50_soc.py", "package", "--mode", mode, "--vlen", vlen, "--soc", self.soc(pid),
                       "--threads", self.threads)
        xo = self.root / "work" / pid / "cf_u50_soc" / f"{mode}{vlen}" / "xo"
        if rc or not (xo / "xo.json").is_file():
            return False
        (self.kernels / pid).mkdir(exist_ok=True)
        for n in ("cacheflex_top.xo", "link.cfg", "xo.json"):
            shutil.copy2(xo / n, self.kernels / pid / n)
        return self.kernel_current(pid)

    def seed_cache(self, dst: Path) -> None:
        if self.seed and Path(self.seed).is_dir() and not dst.exists():
            shutil.copytree(self.seed, dst)
            for d in {f.parent for f in dst.rglob("*cacheflex_top*")}:      # never the netlist of a kernel
                shutil.rmtree(d)

    def link(self, pid: str) -> int:
        mode, vlen = PROFILES[pid]
        out = self.out / "links" / pid
        out.mkdir(parents=True, exist_ok=True)
        self.save(pid, "link", start=now())
        if not self.package(pid):
            return self.fail(pid, "link", f"the kernel was not packaged, see {self.root}/logs/{pid}.package.log")
        self.seed_cache(out / "ip_cache")
        self.save(pid, "link", state="linking")
        self.step(pid, "link", "link_u50.py", "--kernels", self.kernels, "--out", out, "--vlens", vlen, "--modes", mode,
                  "--platform", self.xpfm, "--vitis", self.vitis, "--threads", self.threads)
        return self.finish(pid, "link")

    def take_over(self, pid: str) -> int:
        self.save(pid, "adopt", start=now(), state="signoff")
        d = self.link_out(pid) / f"{pid}.link"
        if (d / "link.json").is_file() and not (d / "signoff/signoff.json").is_file():
            self.step(pid, "signoff", "link_signoff.py", d, "--threads", self.threads)
        return self.finish(pid, "adopt")

    def audit(self, pid: str, d: Path) -> dict:
        """OUT/link_cattrip.json: the record of audit_link_cattrip.py about every link that has ended, this one included"""
        with open(self.root / "audit/lock", "w") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            view, new = self.root / "audit" / f"{pid}.link", self.root / "audit" / f"{pid}.json"
            for old in (view, new):
                old.unlink(missing_ok=True)
            view.symlink_to(d)
            self.step(pid, "audit", "audit_link_cattrip.py", "--links", self.root / "audit", "--out", new, "--threads", self.threads)
            if not new.is_file():
                return {}
            record = json.loads(new.read_text())
            new.replace(self.out / "link_cattrip.json")
        return next((e for e in record["links"] if e["profile"] == pid), {})

    def finish(self, pid: str, kind: str) -> int:
        top = self.link_out(pid)
        d, x = top / f"{pid}.link", top / f"{pid}.xclbin"
        rec = json.loads((d / "link.json").read_text()) if (d / "link.json").is_file() else {}
        if not rec.get("ok") or not x.is_file():
            return self.fail(pid, kind, f"v++ --link did not finish (exit code {rec.get('exit_code')}), see {d}/vpp_link.log")
        self.save(pid, kind, state="audit")
        pin, j = self.audit(pid, d), link_signoff.judge(d)
        reports = self.out / "reports" / pid
        reports.mkdir(parents=True, exist_ok=True)
        for f in (*(d / "signoff").glob("*.rpt"), *(d / "signoff").glob("*.json"), d / "link.json"):
            shutil.copy2(f, reports / f.name)
        if (d / "cattrip/facts.json").is_file():
            shutil.copy2(d / "cattrip/facts.json", reports / "cattrip_facts.json")
        if top != self.out:
            for f in top.glob(f"{pid}.*"):
                if f.is_file():
                    (self.out / f.name).unlink(missing_ok=True)
                    os.link(f, self.out / f.name)
            there = self.out / d.name           # make_bundle.py --xclbin and audit_link_cattrip.py --links look for it beside the .xclbin
            there.unlink(missing_ok=True)
            there.symlink_to(d)
        sha = rec["xclbin"]["sha256"]
        (self.out / f"{pid}.xclbin.sha256").write_text(f"{sha}  {pid}.xclbin\n")
        pin_ok = bool(pin.get("pass")) and pin.get("xclbin_sha256") == sha
        reasons = j["reasons"] + ([] if pin_ok else ["the audit of pin J18 did not pass"])
        self.save(pid, kind, state="blocked" if reasons else "done", end=now(), sha256=sha, reasons=reasons, pin_j18=pin_ok,
                  **{k: j["measured"].get(k) for k in MEASURED})
        self.event(f"{'NOT-SIGNED-OFF' if reasons else 'DONE'} {pid} WNS={j['measured'].get('wns_ns')} "
                   f"TNS={j['measured'].get('tns_ns')} J18={'PASS' if pin_ok else 'FAIL'} sha256={sha} {'; '.join(reasons)[:400]}")
        return 1 if reasons else 0

    def ooc(self, pid: str) -> int:
        mode, vlen = PROFILES[pid]
        self.save(pid, "ooc", state="building", start=now())
        rc = self.step(pid, "ooc", "run_u50_soc.py", "build", "--mode", mode, "--vlen", vlen, "--soc", self.soc(pid), "--threads",
                       self.threads, "--timeout", 21600, *(["--span"] if vlen >= 512 else []))
        self.save(pid, "ooc", state="failed" if rc else "done", end=now())
        self.event(f"{'FAILED' if rc else 'DONE'} {pid} ooc, see {self.root}/logs/{pid}.ooc.log")
        return rc

    # ------------------------------------------------------------------------------------------ driver
    def synthesized(self, pid: str) -> bool:
        """has the out-of-context build of this profile left synthesis, or ended"""
        steps = self.root / "work" / pid / "cf_u50_soc" / "{}{}".format(*PROFILES[pid]) / "steps.json"
        return self.load(pid, "ooc").get("state") in ENDED or (
            steps.is_file() and any(x["step"] == "synth" for x in json.loads(steps.read_text())))

    def foreign(self) -> dict:
        ours = {self.load(p, k).get("pid") for p in PROFILES for k in ("link", "adopt", "ooc")} - {None}
        return foreign_jobs(processes(), ours, (self.root, self.out / "links"))

    def status(self, ext: dict) -> None:
        text = lambda n: (self.root / n).read_text().rstrip() if (self.root / n).is_file() else ""  # noqa: E731
        rows = []
        for pid, (mode, vlen) in PROFILES.items():
            s = self.load(pid, "link") or self.load(pid, "adopt")
            if not s and alive(self.adopt.get(pid)):
                s = {"state": "linking (foreign)", "pid": self.adopt[pid]}
            d, state, log = self.link_out(pid) / f"{pid}.link", s.get("state", "pending"), ""
            if state.startswith("linking") and (d / "vpp_link.log").is_file():
                log = ((d / "vpp_link.log").read_text(errors="replace").rstrip().splitlines() or [""])[-1][:110]
            saved = f"`{pid}.xclbin`, `{pid}.xclbin.link_summary`, `reports/{pid}/`" if "sha256" in s else "-"
            pin = {True: "PASS", False: "FAIL"}.get(s.get("pin_j18"), "-")
            rows.append(f"| {mode}{vlen} | {pid} | {state} | {s.get('pid', '-')} | {s.get('start', '-')} | {s.get('end', '-')} | "
                        f"{s.get('wns_ns', '-')} / {s.get('tns_ns', '-')} | {pin} | {s.get('sha256', '-')} | {saved} | `{d}` | "
                        f"`{d}/vpp_link.log` | {log or '; '.join(s.get('reasons') or [])[:300]} |")
        ooc = [f"- {p}: {s['state']}, pid {s.get('pid')}, {s.get('start')} -> {s.get('end', '')}, `{self.root}/logs/{p}.ooc.log`"
               for p in PROFILES if (s := self.load(p, "ooc"))]
        tmp = self.root / "STATUS.md.new"
        tmp.write_text("\n".join([
            text("header.md"), "",
            f"Updated {now()}.  /data2: {self.free_gib():.0f} GiB free, limit {self.keep}.  Driver pid {self.load('driver', 'run').get('pid')}.  "
            f"FPGA jobs of others now: {'; '.join(f'{k} {v[:100]}' for k, v in ext.items()) or 'none'}", "",
            "| | profile | state | PID | start | end | WNS / TNS ns | pin J18 | .xclbin SHA-256 | saved here | build directory | log | last line / reasons |",
            "|---|---|---|---|---|---|---|---|---|---|---|---|---|", *rows, "",
            "Out-of-context builds (BUILD-06 / BUILD-07a), queued behind the links:", *(ooc or ["- none started"]), "", text("notes.md"), ""]))
        tmp.replace(self.out / "STATUS.md")

    def launch(self, pid: str, kind: str, busy: int) -> subprocess.Popen:
        with open(self.root / "logs" / f"{pid}.job.log", "a") as log:
            p = subprocess.Popen([sys.executable, str(Path(__file__).resolve()), kind, str(self.root), pid], stdin=subprocess.DEVNULL,
                                 stdout=log, stderr=subprocess.STDOUT, start_new_session=True)
        self.save(pid, kind, pid=p.pid, state="starting", start=now())
        self.event(f"START {pid} {kind} pid {p.pid}: job {busy + 1} of {self.max_jobs}, {self.free_gib():.0f} GiB free")
        return p

    def drive(self) -> int:
        self.save("driver", "run", pid=os.getpid(), start=now())
        kids, told = {}, set()

        def tell(key, text):
            if key not in told:
                told.add(key)
                self.event(text)
        while True:
            for (kind, pid), p in list(kids.items()):
                if p.poll() is not None:
                    del kids[kind, pid]
                    if self.load(pid, kind).get("state") not in ENDED:
                        self.fail(pid, kind, f"the job ended with exit code {p.returncode} and no result, see {self.root}/logs/{pid}.job.log")
            ext, queue = self.foreign(), json.loads((self.root / "queue.json").read_text())
            for pid, other in self.adopt.items():
                if not alive(other) and not any(builds(c, pid) for c in ext.values()) and not self.load(pid, "link"):
                    tell(pid, f"FOREIGN-ENDED {pid}: pid {other} is gone")
                    queue.insert(0, ["adopt", pid])
            busy = len(kids) + len(ext)
            for i, (kind, pid) in enumerate(queue):
                if self.load(pid, kind):
                    continue            # running or ended; an ended job is never repeated here
                if kind == "ooc" and not all(self.synthesized(p) for k, p in queue[:i] if k == "ooc"):
                    continue
                if other := [k for k, c in ext.items() if builds(c, pid)]:
                    tell((kind, pid), f"FOREIGN {pid}: pid {other} builds this profile, not started")
                    continue
                if busy >= self.max_jobs or (self.root / "HOLD").exists():
                    break
                if self.free_gib() < self.keep + self.per_job * (busy + 1):
                    tell("disk", f"DISK-HOLD {pid}: {self.free_gib():.0f} GiB free")
                    break
                kids[kind, pid] = self.launch(pid, kind, busy)
                busy += 1
            self.status(ext)
            waiting = [p for p in self.adopt if not any(self.load(p, k).get("state") in ENDED for k in ("adopt", "link"))]
            if not kids and not waiting and all(self.load(p, k).get("state") in ENDED for k, p in queue):
                self.event("QUEUE-EMPTY")
                return 0
            time.sleep(30)


def main(argv: list) -> int:
    if len(argv) < 2 or argv[0] not in ("driver", "status", "link", "adopt", "ooc") or (len(argv) == 3) != (argv[0] in ("link", "adopt", "ooc")):
        sys.exit(__doc__)
    q = Queue(Path(argv[1]))
    if argv[0] == "driver":
        return q.drive()
    if argv[0] == "status":
        q.status(q.foreign())
        return 0
    return {"link": q.link, "adopt": q.take_over, "ooc": q.ooc}[argv[0]](argv[2])


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
