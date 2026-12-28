"""What the console of one guest Linux boot shows (OS_LINUX_SPEC.md section 3, VERIFICATION_SPEC.md U50-LNX-01..05).

The guest's /init and test programs print one marker per line (linux/rootfs/init, linux/rvv/rootfs/cf-run-tests):

  @@CF PID1 pid=1 ...                       /init runs
  @@CF BOOTMODE linux_cf_enabled            the mode the guest read from its device tree
  @@CF STAGE <program> uptime=<s>           a program starts; its CHECK and RESULT lines follow
  @@CF CHECK <test> <check> PASS|FAIL ...
  @@CF RESULT <test> PASS|FAIL checks=<n> failed=<n>
  @@CF EXIT <program> rc=<n>                it ended
  @@CF DONE / @@CF POWEROFF                 the list ran to its end / clean power-off follows

RESULT names repeat (kern_bl and its negative run both report U50-LNX-04/bl), so results belong to the program around them.

A boot is reported in six separate completion categories (LNX-023..026); none stands for another:

  kernel_banner         the kernel printed its version line
  PID1                  /init runs as process 1
  LINUX_SCALAR_ONLY     a kernel without user RVV ran the scalar system tests
  LINUX_RVV             a kernel with user RVV kept the vector state across preemption, fork, exec and signals, and ran the
                        baseline kernels
  LINUX_CF_SINGLE_TASK  one process used the CacheFlex hardware through the driver, faults and kernels included
  LINUX_CF_PREEMPTIVE   two window owners preempted each other, and owners died in the middle of bridge traffic

The last four also need an orderly end: the list ran to its end, power-off, no kernel oops, warning or panic.

    python3 linux_console.py [--mode MODE] [--vlen N] [--program NAME ...] CONSOLE

board_session.py judges on-card boots with this file; the same rules apply to a boot in RTL simulation.  Python 3.6, standard
library only.
"""
import argparse
import json
import re
import sys
from collections import OrderedDict

CATEGORIES = ("kernel_banner", "PID1", "LINUX_SCALAR_ONLY", "LINUX_RVV", "LINUX_CF_SINGLE_TASK", "LINUX_CF_PREEMPTIVE")
MODES = ("linux_bl", "linux_cf_disabled", "linux_cf_enabled")
# programs that print a RESULT line; the others (hello, the scalar guest's benchmarks) report by exit code only
REPORTING = ("lnx_sys", "rvv_ctx", "kern_bl", "module_load", "dev", "kern_cf", "spm_ctx", "module_unload", "uapi")
NEGATIVE = "kern_bl_negative"            # corrupts one element of each result on purpose: only the numeric oracle may object
SYSTEM = ("lnx_sys",)
RVV = ("rvv_ctx", "kern_bl")
SINGLE = ("module_load", "dev", "kern_cf")
PREEMPTIVE = ("rvv_ctx", "spm_ctx")

BANNER = re.compile(r"^\[ *\d+\.\d+\] Linux version \S+", re.M)
KERNEL_BAD = re.compile(r"Oops|Kernel panic|\bBUG: |WARNING: CPU|Unable to handle kernel|kernel BUG at|Call Trace:|"
                        r"stack-protector|general protection|rcu: INFO|blocked for more than")
FIELD = re.compile(r'(\w+)=("[^"]*"|\S+)')


def parse(text):
    """The facts of a console.  A program that never printed its EXIT line has rc None."""
    f = dict(banner=bool(BANNER.search(text)), pid1=False, boot_mode=None, features={}, programs=OrderedDict(), counters={},
             kernel_bad=[], done=False, poweroff=False)
    program, features = None, False
    for line in text.replace("\r", "").split("\n"):
        if KERNEL_BAD.search(line):
            f["kernel_bad"].append(line[:200])
        if not line.startswith("@@CF "):
            if features and line.startswith("boot_mode="):
                f["features"] = {k: v.strip('"') for k, v in FIELD.findall(line)}
            continue
        w = line.split()
        what, args = (w[1] if len(w) > 1 else ""), w[2:]
        if what == "PID1":
            f["pid1"] = "pid=1" in args
        elif what == "BOOTMODE" and args:
            f["boot_mode"] = args[0]
        elif what in ("BEGIN", "END"):
            features = what == "BEGIN" and args[:1] == ["cacheflex_features"]
        elif what == "STAGE" and args:
            program = dict(rc=None, results=[], failed_checks=[])
            f["programs"][args[0]] = program
        elif what == "CHECK" and program is not None and len(args) > 2 and args[2] != "PASS":
            program["failed_checks"].append(args[0] + " " + args[1])
        elif what == "RESULT" and program is not None and args:
            n = dict(FIELD.findall(line))
            program["results"].append(dict(test=args[0], verdict=args[1] if len(args) > 1 else "",
                                           checks=number(n.get("checks")), failed=number(n.get("failed"))))
        elif what == "EXIT" and args:
            rc = dict(FIELD.findall(line)).get("rc")
            f["programs"].setdefault(args[0], dict(rc=None, results=[], failed_checks=[]))["rc"] = number(rc)
            program = None
        elif what == "KCOUNTER":
            f["counters"].update((k, number(v)) for k, v in FIELD.findall(line))
        elif what == "DONE":
            f["done"] = True
        elif what == "POWEROFF":
            f["poweroff"] = True
    # STAGE also marks the steps of /init itself; a program is a stage that ended or reported something
    f["programs"] = OrderedDict((k, p) for k, p in f["programs"].items()
                                if p["rc"] is not None or p["results"] or p["failed_checks"] or k == unfinished(f))
    return f


def unfinished(f):
    """The last stage of a boot that stopped in the middle of its list: the program that hung or killed the guest."""
    last = next(reversed(f["programs"]), None)
    return last if last is not None and not f["done"] and f["programs"][last]["rc"] is None and last != "pid1" else None


def number(s):
    return int(s) if s is not None and re.match(r"-?\d+$", s) else None


def program_problem(f, name):
    """Why the program did not do what it should, or None."""
    p = f["programs"].get(name)
    if p is None:
        return "%s did not run" % name
    if p["rc"] is None:
        return "%s did not end" % name
    if name == NEGATIVE:
        other = [c for c in p["failed_checks"] if not c.endswith("/oracle")]
        if p["rc"] != 1 or not p["failed_checks"] or other or [r["verdict"] for r in p["results"]] != ["FAIL"]:
            return "%s: the numeric oracle alone must reject the corrupted results (exit code %s%s)" % (
                name, p["rc"], "; also failed: " + ", ".join(other) if other else "")
        return None
    bad = [r for r in p["results"] if r["verdict"] != "PASS" or r["failed"] != 0 or not r["checks"]]
    if p["rc"] != 0 or p["failed_checks"] or bad:
        what = p["failed_checks"] or ["%s %s" % (r["test"], r["verdict"]) for r in bad]
        return "%s failed: exit code %d%s" % (name, p["rc"], "; " + ", ".join(what[:6]) if what else "")
    if not p["results"] and name in REPORTING:
        return "%s reported no result" % name
    return None


def end_problems(f):
    out = ["kernel: " + line for line in f["kernel_bad"][:3]]
    if not f["done"]:
        out.append("the test list did not run to its end")
    if not f["poweroff"]:
        out.append("no orderly power-off")
    return out


def categories(f):
    """Category -> reached, each judged on its own evidence."""
    label, end = f["features"].get("linux_label"), not end_problems(f)

    def ran(names):
        return end and not any(program_problem(f, n) for n in names)
    rvv = label == "LINUX_RVV"
    cf = rvv and f["boot_mode"] == "linux_cf_enabled" and f["features"].get("hw_present") == "1"
    single = cf and ran(SINGLE)
    return OrderedDict(zip(CATEGORIES, (f["banner"], f["pid1"], label == "LINUX_SCALAR_ONLY" and ran(SYSTEM), rvv and ran(RVV),
                                        single, single and ran(PREEMPTIVE))))


def problems(f, mode, vlen, programs, reached):
    """Why the boot is not what a test needs: `mode` and `vlen` it was started with, the `programs` that must have passed and
    the categories that must have been `reached`.  Failures of other programs of the list are the business of other tests."""
    out = []
    if not f["banner"]:
        out.append("no kernel version line")
    if not f["pid1"]:
        out.append("/init did not run as process 1")
    if f["boot_mode"] != mode:
        out.append("the guest booted as %s, not %s" % (f["boot_mode"], mode))
    if f["features"].get("hw_vlenb") != str(vlen // 8):
        out.append("the guest measured vlenb=%s, VLEN %d has %d" % (f["features"].get("hw_vlenb"), vlen, vlen // 8))
    present = {"linux_cf_enabled": "1"}.get(mode, "0")
    if f["features"].get("hw_present") != present:
        out.append("the kernel reports hw_present=%s in %s" % (f["features"].get("hw_present"), mode))
    out += end_problems(f)
    out += [p for p in (program_problem(f, n) for n in programs) if p]
    got = categories(f)
    out += ["%s not reached" % c for c in reached if not got[c]]
    return out


def summary(f):
    """What a receipt records of a console: the categories one by one, never a single verdict for all of them."""
    return OrderedDict([("boot_mode", f["boot_mode"]), ("categories", categories(f)),
                        ("programs", OrderedDict((n, program_problem(f, n) or "passed") for n in f["programs"])),
                        ("counters", f["counters"])])


def read(path):
    with open(str(path), "rb") as f:
        return parse(f.read().decode("utf-8", "replace"))


def main(argv=None):
    ap = argparse.ArgumentParser(description="Completion categories and program verdicts of a guest Linux console")
    ap.add_argument("console")
    ap.add_argument("--mode", choices=MODES, help="the boot mode it was started with (default: what the guest says)")
    ap.add_argument("--vlen", type=int, help="VLEN of the hardware (default: what the guest measured)")
    ap.add_argument("--program", action="append", default=[], help="a program that must have passed (default: all that ran)")
    a = ap.parse_args(argv)
    f = read(a.console)
    vlen = a.vlen or 8 * (number(f["features"].get("hw_vlenb")) or 0)
    bad = problems(f, a.mode or f["boot_mode"], vlen, a.program or list(f["programs"]), ())
    print(json.dumps(OrderedDict([("vlen", vlen)] + list(summary(f).items()) + [("problems", bad)]), indent=1))
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
