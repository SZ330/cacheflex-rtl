#!/usr/bin/env python3
"""Run the Gate G5 on-card tests from an unpacked deployment bundle, on the host that has the Alveo U50.

  board_session.py check                         hash every file of the bundle against INDEX.json
  board_session.py plan   [selection]            print the exact commands, run nothing
  board_session.py build                         compile the host tools against the installed XRT
  board_session.py attest --out FILE             write the form of U50-B03 for the .xclbin files of the bundle; a person fills it in
  board_session.py run    --device BDF --mgmt BDF --out DIR [selection] [--attest U50-B03=FILE] [--continue-after-fail]

  selection: --tests ID[,ID...]  --vlens 128,256,...  --modes bl,cf

Rules it enforces (U50_FPGA_HOST_SPEC.md, VERIFICATION_SPEC.md section 5):
  * nothing runs from a bundle whose hashes do not match;
  * the preflight U50-B01..B08 is a hard gate; U50-B03 is the first and no command runs without it.  It needs FILE, in which a
    person confirms pin J18 per .xclbin digest against the audit record of the bundle (evidence/link_cattrip.json) and the UG1371
    master XDC installed on this host; cattrip_gate.py has the rules, and one wrong or empty field voids the whole statement;
  * every .xclbin is hashed right before a command that names it, and refused unless that digest is in the audit and in FILE;
  * a session never writes over an earlier one: DIR must not hold a session.json;
  * a guest Linux boot is judged on its console (linux_console.py), one completion category at a time: a kernel banner or a process 1
    is never taken for a kernel with RVV or CacheFlex.  The receipt of the u50 tool stays BLOCKED, the host has no oracle for it;
  * U50-LNX-04 and 05 (RVV under demand paging) run only after U50-V09b passed on BL and on CF at every width up to theirs,
    so they come after the other tests of both variants of their width;
  * ascending VLEN, BL before CF; a width with a failed test stops the session unless --continue-after-fail;
  * the card is only ever programmed through `u50-run|u50-load|u50-info --program X.xclbin` (volatile); xbutil and
    xbmgmt are used read-only and any other sub-command is refused, so the golden QSPI image cannot be touched;
  * every u50-* command polls power (75 W) and temperature during the run; a telemetry or thermal error halts the
    guest and ends the session at once;
  * a profile without an .xclbin or without its guest Linux images, and a test without a board program, are recorded as BLOCKED, never skipped silently.
Needs Python 3.6 or later and nothing outside the standard library.  Results: DIR/session.json plus one directory per
step with the command, its output and the u50 tool's RESULT_SCHEMA receipt.  Exit code: 0 all selected tests passed,
1 a test failed, 2 something was blocked, 3 stopped by telemetry.
"""
import argparse
import json
import os
import shlex
import signal
import subprocess
import sys
import time
from collections import OrderedDict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import board_plan as plan  # noqa: E402
import cattrip_gate as gate  # noqa: E402
import linux_console  # noqa: E402

ROOT = Path(__file__).resolve().parent
READ_ONLY = {"xbutil": ("examine", "validate"), "xbmgmt": ("examine",)}
NOT_A_REJECTION = ("OK", "BLOCKED", "NODEV", "LOCKED", "TELEMETRY", "THERMAL", "IO", "DEVICE_LOST", "TIMEOUT")


class Stop(Exception):
    """The session must end now (telemetry)."""


class NotCovered(Exception):
    """An .xclbin that the audit of J18 and the attestation U50-B03 do not both cover; it is not loaded."""


sha256 = gate.digest


def utc():
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def check_bundle(root):
    """Problems of the unpacked bundle; an .xclbin that arrived later must be listed in INDEX.json as well."""
    index = json.loads((root / "INDEX.json").read_text())
    bad = []
    for f in index["files"]:
        if not f["transfer"]:
            continue
        p = root / f["path"]
        if not p.is_file():
            bad.append("missing " + f["path"])
        elif sha256(p) != f["sha256"]:
            bad.append("hash mismatch " + f["path"])
    known = {f["path"] for f in index["files"]}
    for p in sorted((root / "xclbin").glob("*.xclbin")) if (root / "xclbin").is_dir() else []:
        if str(p.relative_to(root)) not in known:
            bad.append("not in INDEX.json: " + str(p.relative_to(root)))
    return bad


def selection(a):
    tests = a.tests.split(",") if a.tests else list(plan.T)
    unknown = [t for t in tests if t not in plan.T]
    if unknown:
        raise SystemExit("unknown test " + ", ".join(unknown))
    vlens = tuple(int(v) for v in a.vlens.split(","))
    return tests, plan.order(vlens, tuple(a.modes.split(",")))


def jobs(tests, profiles):
    """(test, vlen, mode, profile) in execution order: preflight, then per-card tests, then profile by profile.  U50-B03 is the
    first: pin J18 is confirmed before any image is loaded (U50_FPGA_HOST_SPEC section 1), and U50-B01 loads one.  Tests that need
    others (`needs` in board_plan.py) come last in their width, BL before CF again: what they need covers both variants."""
    out = [(t,) + profiles[0] for t in sorted(tests, key=lambda t: t != "U50-B03") if t in plan.PREFLIGHT] if profiles else []
    for vlen, late in ((v, late) for v in dict.fromkeys(p[0] for p in profiles) for late in (False, True)):
        for prof in (p for p in profiles if p[0] == vlen):
            for t in tests:
                if t in plan.PREFLIGHT or not plan.applies(t, prof[0], prof[1]) or bool(plan.T[t]["needs"]) != late:
                    continue
                if plan.T[t]["scope"] == plan.PER_WIDTH or prof == profiles[0]:
                    out.append((t,) + prof)
    return out


class Session:
    erratum = False

    def __init__(self, a, root=ROOT):
        self.a, self.root, self.out = a, root, Path(a.out).resolve()
        self.bin = Path(a.tools).resolve() if a.tools else root / "build" / "bin"
        self.attest = dict(x.split("=", 1) for x in a.attest or []).get("U50-B03")
        self.covered = OrderedDict()     # {sha256: profile} that may be loaded; empty until U50-B03 passes
        self.passed = set()              # (test, profile)
        self.boots = OrderedDict()       # {vlen: the consoles of its guest Linux boots, linux_console.parse()}
        index = json.loads((root / "INDEX.json").read_text())
        self.erratum = plan.has_erratum(index)
        self.data = OrderedDict([("schema", "u50-board-session/1"), ("started_utc", utc()), ("host", os.uname().nodename),
                                 ("bundle", index["bundle_id"]),
                                 ("index_sha256", sha256(root / "INDEX.json")), ("device", a.device), ("tests", [])])
        self.kept = {}
        self.env = {k: v for k, v in os.environ.items() if k != "CF_ROOT"}   # receipts name the bundle's revisions

    def save(self):
        self.out.mkdir(parents=True, exist_ok=True)
        tmp = self.out / "session.json.tmp"
        tmp.write_text(json.dumps(self.data, indent=1) + "\n")
        os.replace(str(tmp), str(self.out / "session.json"))

    # ---- one step -----------------------------------------------------------------------------------------------------
    def words(self, vlen, mode, prof, out, prev=""):
        other = dict(plan.PROFILES[256 if vlen == 128 else 128])[mode]
        r = self.root
        return dict(dev="xrt:" + self.a.device, bdf=self.a.device, mgmt=self.a.mgmt or "", out=out,
                    xclbin=r / "xclbin" / (prof + ".xclbin"), guest=r / "guest" / prof, other=r / "guest" / other,
                    linux=r / "guest" / "linux" / prof, otherx=r / "xclbin" / (other + ".xclbin"), vlen=vlen, prev=prev)

    def confirm(self, out):
        """U50-B03: (status, reasons).  The statement and what it covers stay in the session directory."""
        audit = self.root / gate.AUDIT_FILE
        if not self.attest:
            return "BLOCKED", [plan.T["U50-B03"]["missing"]]
        if not audit.is_file():
            return "FAIL", ["the bundle has no %s: nothing says who drives J18 in its .xclbin files" % gate.AUDIT_FILE]
        try:
            said = Path(self.attest).read_bytes()
            ok, bad = gate.attested(json.loads(said.decode()), gate.load(audit), sha256(audit), os.uname().nodename)
        except (OSError, ValueError) as x:
            return "FAIL", ["cannot read the attestation %s: %s" % (self.attest, x)]
        out.mkdir(parents=True, exist_ok=True)
        (out / "attestation.json").write_bytes(said)
        self.data["u50_b03"] = OrderedDict([
            ("attestation", str((out / "attestation.json").relative_to(self.out))), ("sha256", sha256(out / "attestation.json")),
            ("audit_sha256", sha256(audit)), ("covers", OrderedDict() if bad else ok)])
        if bad:
            return "FAIL", ["the attestation is rejected: " + b for b in bad]
        self.covered = ok
        return "PASS", ["attested for " + ", ".join("%s %s" % (p, s) for s, p in ok.items())]

    def execute(self, tid, step, words, out):
        cmd = plan.fill(step["cmd"], **words)
        for w in cmd:                    # the only place where a command starts, so nothing is loaded around it
            if w.endswith(".xclbin"):
                sha = sha256(w)
                if self.covered.get(sha) != Path(w).name[:-len(".xclbin")]:
                    raise NotCovered("%s (sha256 %s) is not covered by the audit of J18 and the attestation U50-B03: not loaded"
                                     % (Path(w).name, sha))
        ours, replay = cmd[0].startswith("u50-"), tuple(cmd[:2]) == plan.REPLAY
        if replay:
            cmd = [sys.executable, "-I", str(self.root / cmd[1])] + cmd[2:]
        elif not ours and (cmd[0] not in READ_ONLY or cmd[1] not in READ_ONLY[cmd[0]]):
            raise RuntimeError("refused: %s is not a read-only board tool command" % " ".join(cmd[:2]))
        if ours:
            cmd = [str(self.bin / cmd[0])] + cmd[1:] + ["--test-id", tid, "--receipt", str(out / "receipt.json"), "--quiet"]
        out.mkdir(parents=True, exist_ok=True)
        (out / "command.txt").write_text(" ".join(shlex.quote(c) for c in cmd) + "\n")
        t0 = time.time()
        with open(str(out / "stdout.txt"), "w") as so, open(str(out / "stderr.txt"), "w") as se:
            p = subprocess.Popen(cmd, stdout=so, stderr=se, cwd=str(self.root), env=self.env)
            try:
                if step["expect"] == "interrupt":
                    try:
                        p.wait(step["after_s"])
                    except subprocess.TimeoutExpired:
                        p.send_signal(signal.SIGINT)
                p.wait(step["timeout_s"])
                hung = False
            except subprocess.TimeoutExpired:   # the tool's own watchdogs did not end it
                hung = True
                p.send_signal(signal.SIGINT)
                try:
                    p.wait(60)
                except subprocess.TimeoutExpired:
                    p.kill()
                    p.wait()
        rec = []
        if ours and (out / "receipt.json").is_file():
            rec = json.loads((out / "receipt.json").read_text())
            rec = rec if isinstance(rec, list) else [rec]
        return cmd, p.returncode, hung, rec, round(time.time() - t0, 1)

    def halt(self):
        subprocess.call([str(self.bin / "u50-reset"), "--device", "xrt:" + self.a.device, "--mode", "halt", "--quiet"],
                        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    # ---- judgement ----------------------------------------------------------------------------------------------------
    @staticmethod
    def telemetry(rec):
        for r in rec:
            h = r.get("host") or {}
            rc = (h.get("telemetry") or {}).get("rc")
            if h.get("outcome") in ("THERMAL", "TELEMETRY") or rc in ("THERMAL", "TELEMETRY"):
                return (r["blockers"][0]["reason"] if r.get("blockers") else h.get("error")) or rc or h.get("outcome")
        return None

    @staticmethod
    def console(out):
        """The facts of the console of a guest Linux boot; a boot without a console showed nothing."""
        log = out / "console.txt"
        return linux_console.read(log) if log.is_file() else linux_console.parse("")

    def linux_categories(self):
        """The six completion categories of every width with guest Linux boots, from all its boots and tests of this session."""
        for vlen, boots in self.boots.items():
            on = {t: [p for v, m, p in plan.order((vlen,)) if plan.applies(t, v, m)] for t in plan.T}
            passed = {t for t, profs in on.items() if profs and all((t, p) in self.passed for p in profs)}
            q = linux_console.qualify(boots, vlen, passed)
            self.data.setdefault("linux", OrderedDict())[str(vlen)] = q
            print("VLEN %d Linux: %s" % (vlen, ", ".join("%s %s" % (c, "yes" if y else "no") for c, y in q["categories"].items())))
            for c, why in q["missing"].items():
                print("  %s lacks: %s%s" % (c, "; ".join(why[:3]), " and %d more" % (len(why) - 3) if len(why) > 3 else ""))

    def judge(self, step, mode, vlen, code, hung, rec, out):
        """Problems of a finished step; an empty list means it showed what it must show."""
        want, bad = step["expect"], []
        if hung:
            return ["still running after %d s" % step["timeout_s"]]
        text = (out / "stdout.txt").read_text(errors="replace")
        if want == "tool":
            if rec:
                bad += ["%s: %s" % (r["host"].get("outcome"), r["host"].get("error")) for r in rec
                        if r["host"].get("outcome") != "OK"]
                if code not in (0, 2):
                    bad.append("exit code %d" % code)
            elif code != 0 or step["cmd"][0].startswith("u50-"):
                bad.append("exit code %d%s" % (code, "" if not step["cmd"][0].startswith("u50-") else ", no receipt"))
            need = step.get("stdout_has")
            if need:
                alts = (need,) if isinstance(need, str) else tuple(need)
                if not any(a in text for a in alts):
                    bad.append("output does not contain " + " or ".join(alts))
            if step.get("keep"):
                self.kept[step["keep"]] = text
            if step.get("same_as") and self.kept.get(step["same_as"]) != text:
                bad.append("the flash / platform report changed")
        elif want == "replay":
            if code != 0 or not text.startswith("PASS "):
                bad.append("replay exit code %d: %s" % (code, text.strip()[:300]))
        elif not rec:
            return ["no receipt (exit code %d)" % code]
        for r in rec if want not in ("tool", "replay") else []:
            h, run = r.get("host") or {}, (r.get("host") or {}).get("run") or {}
            mb, st = run.get("mailbox") or {}, r.get("status")
            if want == "pass":
                ok = st == "PASS" and code == 0
            elif want == "control":
                log = out / "console.txt"
                sums = [json.loads(x[6:]) for x in (log.read_text(errors="replace").splitlines() if log.is_file() else [])
                        if x.startswith("CFRES ") and '"kind":"summary"' in x]
                ok = h.get("outcome") == "OK" and mb.get("exit_code") == 0 and bool(sums) and all(
                    s.get("failed") == 0 and s.get("pass") for s in sums)
            elif want == "trap":
                ok = st == "FAIL" and run.get("device_error_code") == 4 and int(mb.get("mcause", "0"), 16) == step["mcause"]
            elif want == "timeout":
                ok = st == "FAIL" and run.get("timed_out") in ("device_watchdog", "host_wall_clock")
            elif want == "exit":
                ok = st == "FAIL" and mb.get("exit_code") == step["exit_code"]
            elif want == "reject":
                ok = st != "PASS" and not run.get("launched") and h.get("outcome") not in NOT_A_REJECTION
            elif want == "interrupt":
                ok = st != "PASS" and code == 130
            elif want == "linux":
                console = self.console(out)
                bad += linux_console.problems(console, step["boot_mode"], vlen, step["programs"], step["reached"])
                ok = st != "FAIL" and h.get("outcome") == "OK" and mb.get("exit_code") == 0
                if self.erratum and step["user_rvv"] and run.get("timed_out") in ("device_watchdog", "host_wall_clock", "heartbeat_stall"):
                    bad.append("the guest stopped while user programs may use RVV: erratum %s of this bitstream may be the cause "
                               "(board_plan.py)" % plan.ERRATUM["id"])
                if step.get("handoff"):                     # LNX-T13: what the host saw of the exchange
                    ho = h.get("handoff") or {}
                    if ho.get("verdict") != "PASS" or ho.get("rounds_done") != step["handoff"]:
                        bad.append("the host's side of the exchange: %s, %s of %d rounds: %s" % (
                            ho.get("verdict"), ho.get("rounds_done"), step["handoff"], ho.get("detail")))
                    if step["uses_spm"]:
                        checks = console["programs"].get("handoff", {}).get("passed_checks", [])
                        if checks.count("spm_pattern") != step["handoff"] + 1:
                            bad.append("handoff requires an SPM pattern check before DMA and after every round")
            elif want in ("linux_panic", "linux_hang"):
                bad += linux_console.stopped_problems(self.console(out), want[6:])
                panic, late = (run.get("console") or {}).get("panic_seen"), run.get("timed_out") in ("device_watchdog", "host_wall_clock", "heartbeat_stall")
                ok = st == "FAIL" and (panic, late) == (want == "linux_panic", want == "linux_hang") and (
                    run.get("recovery") == "soft_reset_ok")
            else:
                raise RuntimeError("unknown expectation " + want)
            if not ok:
                bad.append("expected %s, got status %s, outcome %s, exit code %d: %s" % (want, st, h.get("outcome"), code,
                                                                                        h.get("error")))
            if step.get("spm") or want.startswith("linux"):
                c = (r.get("measurements") or {}).get("counters") or {}
                reads, writes = c.get("spm_reads") or 0, c.get("spm_writes") or 0
                n = reads + writes
                if step.get("handoff") and step["uses_spm"]:
                    if not (reads > 0 and writes > 0):
                        bad.append("linux_cf_enabled handoff requires SPM reads and writes (got %d reads, %d writes)" % (reads, writes))
                elif (n > 0) != (step["uses_spm"] if want.startswith("linux") else mode == "cf"):
                    bad.append("%s run counted %d SPM accesses" % (step.get("boot_mode", mode.upper()), n))
        for r in rec if step.get("telemetry") else []:
            t = r["host"].get("telemetry") or {}
            if not t.get("valid") or t.get("board_power_w") is None or t.get("fpga_temp_c") is None:
                bad.append("no valid power and temperature reading in the receipt")
        return bad

    # ---- tests --------------------------------------------------------------------------------------------------------
    def run_test(self, tid, vlen, mode, prof):
        t = plan.T[tid]
        e = OrderedDict([("test_id", tid), ("profile", prof), ("vlen_bits", vlen), ("mode", mode), ("what", t["what"]),
                         ("status", "NOT_RUN"), ("reasons", []), ("steps", [])])
        self.data["tests"].append(e)
        if tid == "U50-B03":
            e["status"], e["reasons"] = self.confirm(self.out / prof / tid)
        elif [n for n in plan.needed(tid, vlen) if n not in self.passed]:
            e["status"] = "BLOCKED"
            e["reasons"] = ["%s has not passed on %s in this session" % n for n in plan.needed(tid, vlen) if n not in self.passed]
            e["reasons"] += [t["missing"]] if t["missing"] else []
        elif t["missing"]:
            e["status"], e["reasons"] = "BLOCKED", [t["missing"]]
        else:
            out = ""
            for i, step in enumerate(plan.steps(tid, mode), 1):
                prev, out = out, self.out / prof / tid / ("%02d" % i)
                words = self.words(vlen, mode, prof, out, prev)
                need = [str(words[k]) for k in ("xclbin", "otherx") if "{%s}" % k in " ".join(step["cmd"])]
                need += plan.fill([w for w in step["cmd"] if w.startswith("{linux}")], **words)
                gone = [n for n in need if not Path(n).is_file()]
                if gone:
                    e["status"] = "BLOCKED"
                    e["reasons"].append("no " + ", ".join(os.path.relpath(g, str(self.root)) for g in gone))
                    break
                try:
                    cmd, code, hung, rec, secs = self.execute(tid, step, words, out)
                except NotCovered as x:
                    e["status"] = "BLOCKED"
                    e["reasons"].append(str(x))
                    break
                bad = self.judge(step, mode, vlen, code, hung, rec, out)
                s = OrderedDict([("command", cmd), ("expect", step["expect"]), ("exit_code", code), ("seconds", secs),
                                 ("problems", bad)])
                if rec:
                    s["receipt"] = OrderedDict([("path", str((out / "receipt.json").relative_to(self.out))),
                                                ("sha256", sha256(out / "receipt.json")),
                                                ("status", [r.get("status") for r in rec])])
                if step["expect"].startswith("linux"):
                    facts = self.console(out)
                    s["linux"] = linux_console.summary(facts)
                    if step["expect"] == "linux":                   # not the boots that are made to end
                        self.boots.setdefault(vlen, []).append(facts)
                e["steps"].append(s)
                hot = self.telemetry(rec)
                if hot or hung:
                    self.halt()
                if hot:
                    e["status"], e["reasons"] = "FAIL", ["telemetry: " + str(hot)]
                    self.save()
                    raise Stop(str(hot))
                if bad:
                    e["status"] = "FAIL"
                    e["reasons"] += bad
                    break
            else:
                e["status"] = "PASS"
                self.passed.add((tid, prof))
        self.save()
        print("%-9s %-11s %-26s %s" % (e["status"], tid, prof, "; ".join(e["reasons"])[:200]), flush=True)
        return e["status"]

    def run(self, tests, profiles):
        todo, seen, failed_width = jobs(tests, profiles), [], None
        gate = jobs(list(plan.PREFLIGHT), profiles)
        try:
            for j in gate:
                seen.append(self.run_test(*j))
                if j[0] == "U50-B03" and seen[-1] != "PASS":
                    break
            if len(seen) < len(gate):
                self.data["stopped"] = ("the preflight ends at U50-B03: no valid statement of a person covers pin J18 of these .xclbin "
                                        "files (--attest), so nothing was loaded and no other test was started")
            elif any(s != "PASS" for s in seen):
                self.data["stopped"] = "the preflight U50-B01..B08 did not pass; no other test was started"
            else:
                for j in [x for x in todo if x[0] not in plan.PREFLIGHT]:
                    if failed_width is not None and j[1] > failed_width and not self.a.continue_after_fail:
                        self.data["stopped"] = "VLEN %d has failed tests; diagnose it before VLEN %d" % (failed_width, j[1])
                        break
                    seen.append(self.run_test(*j))
                    if seen[-1] == "FAIL":
                        failed_width = j[1]
        except Stop as x:
            self.data["stopped"] = "telemetry: " + str(x)
        self.linux_categories()
        self.data["finished_utc"] = utc()
        self.save()
        if self.data.get("stopped"):
            print("STOPPED: " + self.data["stopped"])
        print("%s: %s" % (self.out / "session.json", ", ".join("%d %s" % (seen.count(s), s) for s in sorted(set(seen)))))
        if str(self.data.get("stopped", "")).startswith("telemetry"):
            return 3
        return 1 if "FAIL" in seen else 2 if "BLOCKED" in seen or self.data.get("stopped") else 0


def main(argv=None, root=ROOT):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("action", choices=("check", "plan", "build", "attest", "run"))
    ap.add_argument("--device", default="$U50_BDF", help="PCIe address of the user function (xbutil examine)")
    ap.add_argument("--mgmt", default="$U50_MGMT_BDF", help="PCIe address of the management function (xbmgmt examine)")
    ap.add_argument("--out", default="$OUT")
    ap.add_argument("--tests")
    ap.add_argument("--vlens", default=",".join(map(str, plan.VLENS)))
    ap.add_argument("--modes", default="bl,cf")
    ap.add_argument("--attest", action="append", metavar="U50-B03=FILE", help="the filled-in form that `attest` writes")
    ap.add_argument("--continue-after-fail", action="store_true")
    ap.add_argument("--tools", help="directory of the u50-* tools (default: build/bin of the bundle)")
    a = ap.parse_args(argv)
    tests, profiles = selection(a)
    if a.action == "plan":
        for t, v, m, p in jobs(tests, profiles):
            print("# %s  %s  %s" % (t, p, plan.T[t]["what"]))
            if plan.T[t]["missing"]:
                print("#   not runnable: " + plan.T[t]["missing"])
            s = Session.__new__(Session)
            s.a, s.root = a, root
            for i, step in enumerate(plan.steps(t, m), 1):
                cmd = plan.fill(step["cmd"], **s.words(v, m, p, "%s/%s/%s/%02d" % (a.out, p, t, i)))
                print(" ".join(c if c.startswith("$") or "/$" in c or ":$" in c else shlex.quote(c) for c in cmd) + "   # expect "
                      + step["expect"])
        return 0
    bad = check_bundle(root)
    print("\n".join(bad) if bad else "every file of the bundle matches INDEX.json")
    if bad:
        return 1
    if a.action == "check":
        return 0
    if a.action == "build":
        if not os.environ.get("XILINX_XRT"):
            print("XILINX_XRT is not set: source /opt/xilinx/xrt/setup.sh first")
            return 2
        return subprocess.call(["make", "-C", str(root / "src" / "host"), "-j4", "U50_WITH_XRT=1",
                                "BUILD_DIR=" + str(root / "build"), "tools"])
    if a.action == "attest":
        if "$" in a.out or Path(a.out).exists():
            ap.error("attest needs --out FILE, and FILE must not exist")
        audit = root / gate.AUDIT_FILE
        there = [root / "xclbin" / (p + ".xclbin") for _, _, p in plan.order()]
        shas = [sha256(p) for p in there if p.is_file()]
        form = gate.template(gate.load(audit), sha256(audit), shas, os.uname().nodename) if audit.is_file() else {}
        if not form.get("xclbins"):
            print("no .xclbin of the bundle is covered by a passing audit of J18 (%s)" % gate.AUDIT_FILE)
            return 2
        Path(a.out).write_text(json.dumps(form, indent=1) + "\n")
        print("%s: %d .xclbin files; a person fills in every empty field" % (a.out, len(form["xclbins"])))
        return 0
    if "$" in a.device + a.mgmt + a.out:
        ap.error("run needs --device, --mgmt and --out")
    if len(a.attest or []) > 1 or [x for x in a.attest or [] if not x.startswith("U50-B03=") or not Path(x[8:]).is_file()]:
        ap.error("--attest takes one U50-B03=FILE, the form that `board_session.py attest --out FILE` writes, filled in by a person")
    if (Path(a.out) / "session.json").exists():
        ap.error("%s holds an earlier session, which is never written over: give a new --out" % a.out)
    return Session(a, root).run(tests, profiles)


if __name__ == "__main__":
    sys.exit(main())
