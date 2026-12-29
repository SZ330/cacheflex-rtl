"""What the console of one guest Linux boot shows (OS_LINUX_SPEC.md section 3, VERIFICATION_SPEC.md U50-LNX-01..05).

The guest's /init and test programs print one marker per line (linux/rootfs/init, linux/rvv/rootfs/cf-run-tests):

  @@CF PID1 pid=1 ...                       /init runs
  @@CF BOOTMODE linux_cf_enabled            the mode the guest read from its device tree
  @@CF STAGE <program> uptime=<s>           a program starts; its CHECK and RESULT lines follow
  @@CF CHECK <test> <check> PASS|FAIL ...
  @@CF RESULT <test> PASS|FAIL checks=<n> failed=<n>
  @@CF GEMM|ATTN|L2 ... sha256=|checksum=   output of a scalar workload, the same at every VLEN
  @@CF EXIT <program> rc=<n>                it ended
  @@CF DONE / @@CF POWEROFF                 the list ran to its end / clean power-off follows

RESULT names repeat (kern_bl and its negative run both report U50-LNX-04/bl), so results belong to the program around them.

Linux is reported in six separate completion categories (LNX-023..026); none stands for another:

  kernel_banner         the kernel printed its version line
  PID1                  /init runs as process 1
  LINUX_SCALAR_ONLY     a kernel without user RVV ran the scalar system tests
  LINUX_RVV             a kernel with user RVV kept the vector state across preemption, fork, exec and signals, and ran the
                        baseline kernels
  LINUX_CF_SINGLE_TASK  U50-LNX-01..04 passed with all of LNX-T01..T07, T10..T13, T15 and T16
  LINUX_CF_PREEMPTIVE   the former, U50-LNX-05, and LNX-T07b, T08, T09 and T14

The first four are facts of one boot; LINUX_SCALAR_ONLY and LINUX_RVV also need an orderly end: the list ran to its end, power-off,
no kernel oops, warning or panic.  The last two are the owner's definitions (contracts/decision_log.md R14).  No boot shows all they
ask for, so qualify() judges them from all boots of one VLEN and names what is missing.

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
MODES = BL, OFF, ON = ("linux_bl", "linux_cf_disabled", "linux_cf_enabled")
# programs that print a RESULT line; the others (hello, the scalar guest's benchmarks) report by exit code only
REPORTING = ("lnx_sys", "rvv_ctx", "kern_bl", "module_load", "dev", "kern_cf", "spm_ctx", "module_unload", "uapi", "handoff")
NEGATIVE = "kern_bl_negative"            # corrupts one element of each result on purpose: only the numeric oracle may object
SYSTEM = ("lnx_sys",)
RVV = ("rvv_ctx", "kern_bl")
# LNX-T04: scalar program -> cell -> its output.  The FP16 results are those of the oracle (tests/oracle/cforacle)
WORKLOADS = OrderedDict([
    ("gemm_t04", OrderedDict([("gemm_16x16x64", "ed3ee129a0614e8c8499b52b39af24b2ceedd8a12828b8fa2037a4210b3b757a")])),
    ("gemm_w_scaled", OrderedDict([
        ("gemm_W1_s64", "aae34cce698f5c3ce7989b4660b4757b02913ad6b0a5e6002d7f74753489a333"),
        ("gemm_W2_s64", "677256113d8231307d6fbeaf47b6713d90f61b457f8831756279a3d8b22a915d"),
        ("gemm_W3_s64", "1b0ff175df639dcde27193848f17f32e3573aea06f6091675ec1eb783ea4327a"),
        ("gemm_W4_s64", "f41df9e58860611188ccd4fd147d98fc78e9a0907150fae54aa58170642d4ac4"),
        ("gemm_W5_s64", "1410528d51c17731363f43b666f1f8bfe796034d2529793dd5258e88cdadeec0"),
        ("gemm_W6_s64", "2012d87f2badafe33eb70d9fab7cd0fb4d0c98fd674c20302f92fb5d5d4d0460"),
        ("gemm_W7_s64", "7c5a27934c8b3e0da40c4d39a81519341e2818271b949a9e7a757a1a35b62a5e")])),
    ("attn_t04", OrderedDict([("attention", "c3bb6563898efedc956b592c904934708edad32c0706c5e2e740858e694b141c")])),
    ("attn_t04_fused", OrderedDict([("attention_fused", "c3bb6563898efedc956b592c904934708edad32c0706c5e2e740858e694b141c")])),
    ("l2bench", OrderedDict([("l2bench", "4177920,67384384,279570368")]))])


def need(modes, program, checks=(), spm=False):
    """A boot in each of `modes` in which `program` passed, `checks` among what it checked.  Without a program the checks are categories
    of the boot.  With `spm` the kernel counted SPM operations in linux_cf_enabled and none in the other modes."""
    return dict(modes=modes, program=program, checks=checks, spm=spm)


def paired(works):
    """The same inputs for the baseline and for CacheFlex, both against the oracle, and equal results."""
    bl = tuple("%s/RVV_BL/%s" % (w, c) for w in works for c in ("cold", "warm", "oracle"))
    cf = tuple(c.replace("BL", "CF") for c in bl) + tuple(w + "/bl_equals_cf" for w in works)
    return [need((BL,), "kern_bl", bl, spm=True), need((ON,), "kern_cf", bl + cf, spm=True)]


# what shows each row of the OS_LINUX_SPEC.md section 3 matrix; LNX-T13 and T14 are tests of their own in board_plan.py
EVIDENCE = OrderedDict([
    ("LNX-T01", [need(MODES, None, ("kernel_banner",))]),
    ("LNX-T02", [need(MODES, None, ("PID1",)), need(MODES, "hello")]),
    ("LNX-T03", [need(MODES, "lnx_sys", ("uname", "itimer_sigalrm", "demand_paging", "kernel_va_load_sigsegv", "fork_cow_wait",
                                         "fork_exec_wait", "preemption"))]),
    ("LNX-T04", [need((BL, OFF), p) for p in WORKLOADS]),
    ("LNX-T05", [need((ON,), "module_load", ("insmod", "bound_to_hardware")), need((ON,), "dev", ("query_caps",))]),
    ("LNX-T06", [need((ON,), "dev", ("alloc_window", "copy_in_out", "user_ops_and_driver_agree", "release"), spm=True),
                 need((ON,), "kern_cf", spm=True), need((ON,), "module_unload", ("rmmod",))]),
    ("LNX-T07", [need((ON,), "dev", ("error_codes", "quota", "other_process_refused", "umode_privilege"))]),
    ("LNX-T07b", [need((ON,), "dev", ("precise_faults",))]),
    ("LNX-T08", [need((ON,), "rvv_ctx", ("yield_switch", "forced_preemption")),
                 need((ON,), "spm_ctx", ("all_ways_two_owners", "forced_preemption", "vector_state_with_spm", "windows_isolated",
                                         "kernel_switched_spm_context"), spm=True)]),
    ("LNX-T09", [need((ON,), "rvv_ctx", ("fork_copies_state", "exec_drops_state", "signal_frame")),
                 need((ON,), "spm_ctx", ("fork_has_no_window", "sigkill_in_spm_cp", "sigkill_in_copy_in", "exit_without_fence",
                                         "fault_in_spm_cp", "exec_in_spm_cp", "ways_free_after_exit"))]),
    ("LNX-T10", [need((BL, ON), "rvv_ops", ("vlenb", "numeric", "mask", "tail"))]),
    ("LNX-T11", paired(["gemm_W%d" % i for i in range(1, 8)])),
    ("LNX-T12", paired(["attn_A256H2", "attn_A256H2_fused", "attn_A2048_fused"])),
    # without the vector programs, which U50-LNX-05 runs with CacheFlex off: this row belongs to U50-LNX-03, which needs no user RVV
    ("LNX-T15", [need((OFF,), p, spm=True) for p in ("hello", "lnx_sys", "uapi") + tuple(WORKLOADS)]),
    ("LNX-T16", [need((BL, OFF), "uapi")])])
SINGLE_NEEDS = ("U50-LNX-01", "U50-LNX-02", "U50-LNX-03", "U50-LNX-04", "LNX-T01", "LNX-T02", "LNX-T03", "LNX-T04", "LNX-T05",
                "LNX-T06", "LNX-T07", "LNX-T10", "LNX-T11", "LNX-T12", "LNX-T13", "LNX-T15", "LNX-T16")
PREEMPTIVE_NEEDS = ("U50-LNX-05", "LNX-T07b", "LNX-T08", "LNX-T09", "LNX-T14")

BANNER = re.compile(r"^\[ *\d+\.\d+\] Linux version \S+", re.M)
KERNEL_BAD = re.compile(r"Oops|Kernel panic|\bBUG: |WARNING: CPU|Unable to handle kernel|kernel BUG at|Call Trace:|"
                        r"stack-protector|general protection|rcu: INFO|blocked for more than")
INIT = re.compile(r"^\[ *\d+\.\d+\] Run (\S+) as init process")
STOPS = {"panic": "/bin/false", "hang": "/bin/sleep"}      # the init of the boots that are made to end (LNX-T14)
FIELD = re.compile(r'(\w+)=("[^"]*"|\S+)')


def parse(text):
    """The facts of a console.  A program that never printed its EXIT line has rc None."""
    f = dict(banner=bool(BANNER.search(text)), pid1=False, boot_mode=None, features={}, programs=OrderedDict(), counters={},
             lines={}, outputs=OrderedDict(), kernel_bad=[], done=False, poweroff=False, init=None)
    program, features = None, False
    for line in text.replace("\r", "").split("\n"):
        if KERNEL_BAD.search(line):
            f["kernel_bad"].append(line[:200])
        if INIT.search(line):
            f["init"] = INIT.search(line).group(1)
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
            program = f["programs"][args[0]] = new_program()
        elif what == "CHECK" and program is not None and len(args) > 2:
            if args[2] == "PASS":
                program["passed_checks"].append(args[1])
            else:
                program["failed_checks"].append(args[0] + " " + args[1])
        elif what in ("GEMM", "ATTN", "L2"):
            x = dict(FIELD.findall(line))
            f["lines"].setdefault(what, []).append(x)
            if what == "L2":
                f["outputs"]["l2bench"] = ",".join(y.get("checksum", "") for y in f["lines"][what])
            elif what == "ATTN":
                f["outputs"]["attention" + ("_fused" if x.get("fused") == "1" else "")] = x.get("sha256", "")
            else:
                cell = "%sx%sx%s" % (x.get("M"), x.get("N"), x.get("K")) if x.get("name") == "custom" else "%s_s%s" % (
                    x.get("name"), x.get("scale"))
                f["outputs"]["gemm_" + cell] = x.get("sha256", "")
        elif what == "RESULT" and program is not None and args:
            n = dict(FIELD.findall(line))
            program["results"].append(dict(test=args[0], verdict=args[1] if len(args) > 1 else "",
                                           checks=number(n.get("checks")), failed=number(n.get("failed"))))
        elif what == "EXIT" and args:
            rc = dict(FIELD.findall(line)).get("rc")
            f["programs"].setdefault(args[0], new_program())["rc"] = number(rc)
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


def new_program():
    return dict(rc=None, results=[], passed_checks=[], failed_checks=[])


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
    for cell, want in WORKLOADS.get(name, {}).items():
        got = f["outputs"].get(cell)
        if got != want:
            return "%s: %s gave %s, not %s" % (name, cell, got, want) if got else "%s: no output of %s" % (name, cell)
    return None


def end_problems(f):
    out = ["kernel: " + line for line in f["kernel_bad"][:3]]
    if not f["done"]:
        out.append("the test list did not run to its end")
    if not f["poweroff"]:
        out.append("no orderly power-off")
    return out


def categories(f):
    """The categories one boot can show -> reached, each judged on its own evidence."""
    label, end = f["features"].get("linux_label"), not end_problems(f)

    def ran(names):
        return end and not any(program_problem(f, n) for n in names)
    return OrderedDict(zip(CATEGORIES, (f["banner"], f["pid1"], label == "LINUX_SCALAR_ONLY" and ran(SYSTEM),
                                        label == "LINUX_RVV" and ran(RVV))))


def lacking(boots, n, mode):
    """Why no boot of the list in `mode` shows what need() describes, or None.  Of several boots the best one speaks."""
    out, name = [], n["program"]
    for f in boots:
        if f["boot_mode"] != mode or (name is not None and name not in f["programs"]):
            continue
        ops, bad = f["counters"].get("spm_ops"), program_problem(f, name) if name else None
        shown = f["programs"][name]["passed_checks"] if name else [c for c, on in categories(f).items() if on]
        absent = [c for c in n["checks"] if c not in shown]
        if bad:
            out.append((1 + len(n["checks"]), "%s in %s" % (bad, mode)))
        elif absent:
            more = " and %d more" % (len(absent) - 1) if len(absent) > 1 else ""
            out.append((len(absent), "%s in %s: %s%s not passed" % (name or "a boot", mode, absent[0], more)))
        elif n["spm"] and (ops is None or (ops > 0) != (mode == ON)):
            out.append((1, "%s boot with %s counted %s SPM operations" % (mode, name, "no" if ops is None else ops)))
        else:
            return None
    return min(out)[1] if out else "%s did not run in %s" % (name or "a boot", mode)


def qualify(boots, vlen, passed):
    """The six categories of one VLEN from the facts of all its test boots and the ids of the tests that `passed` in every profile of
    it, and for the two of CacheFlex what is missing.  A category of single boots needs every boot of its kind."""
    def every(category, label=None):
        kind = [f for f in boots if label is None or f["features"].get("linux_label") == label]
        return bool(kind) and all(categories(f)[category] for f in kind)

    def absent(ids):
        out = []
        for i in ids:
            if i in EVIDENCE:
                out += ["%s: %s" % (i, w) for w in (lacking(usable, n, m) for n in EVIDENCE[i] for m in n["modes"]) if w]
            elif i not in passed:
                out.append("%s has not passed in this session" % i)
        return out
    usable = [f for f in boots if not end_problems(f) and f["features"].get("hw_vlenb") == str(vlen // 8)]
    got = OrderedDict((c, every(c, c if c.startswith("LINUX") else None)) for c in CATEGORIES[:4])
    missing = OrderedDict()
    for category, ids in zip(CATEGORIES[4:], (SINGLE_NEEDS, PREEMPTIVE_NEEDS)):
        why = ["%s is not reached" % c for c, on in got.items() if not on] + absent(ids)
        got[category] = not why
        if why:
            missing[category] = why
    return OrderedDict([("categories", got), ("missing", missing)])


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


def stopped_problems(f, how):
    """Why the console is not that of a boot made to end by a `panic` (init ends) or a `hang` (init sleeps), or []."""
    out = [] if f["banner"] else ["no kernel version line"]
    if f["init"] != STOPS[how] or f["pid1"]:
        out.append("the kernel started %s as init, not %s" % (f["init"], STOPS[how]))
    panics = [x for x in f["kernel_bad"] if "Kernel panic - not syncing: Attempted to kill init" in x]
    if how == "panic" and not panics:
        out.append("no kernel panic after the end of init")
    if how == "hang":
        out += ["kernel: " + x for x in f["kernel_bad"][:3]]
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
