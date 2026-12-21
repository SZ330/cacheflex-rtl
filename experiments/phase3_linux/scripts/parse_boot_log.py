#!/usr/bin/env python3
"""Parse one guest-Linux RTL boot (console.log + harness.log + run.json) into evidence JSON.

    parse_boot_log.py RUN_DIR [--out RUN_DIR/boot_evidence.json]

Console protocol: OpenSBI and kernel text as printed, plus "@@CF ..." markers from
linux/rootfs/init, linux/rootfs/cf-run-tests and the sw/linux programs (cf_lnx.h).  The
result is purely descriptive (what the log shows); make_receipts.py (classify) turns it
into per-test verdicts.  Verilator's RTL assertion messages share the console stream and are
collected apart (rtl_console) instead of being read as guest output.
"""
import argparse
import json
import pathlib
import re
import sys

KERNEL_BAD = re.compile(r"(Oops|Kernel panic|BUG: |WARNING: CPU|Unable to handle kernel|kernel BUG at|"
                        r"Call Trace:|stack-protector|general protection|segfault at .* in (?!cf_))")
RTL_MSG = re.compile(r"^(\[\d+\] )?%(Error|Warning|Fatal)(-\w+)?: |^-Info: .*\$stop|Assertion failed in TOP\.")


def parse_console(text: str) -> dict:
    lines = text.splitlines()
    ev = {"lines": len(lines), "markers": [], "checks": [], "results": {}, "exits": {}, "stages": [],
          "blocks": {}, "kv": [], "gemm": [], "attn": [], "hex": {}, "l2": [], "memcpy": [], "labels": {},
          "kcounters": {}, "elf": [], "libcaps": [], "kernel_bad": [], "opensbi": {}, "kernel": {},
          "rtl_console": []}
    # "@@CF BEGIN <name>" opens a raw block (init's show()) only when "@@CF END <name>" follows;
    # test sections ("BEGIN T03 pid=..", "BEGIN DIAG_SWMODEL") have no END and are not blocks
    ends = {ln[len("@@CF END "):].strip() for ln in lines if ln.startswith("@@CF END ")}
    block = None
    for ln in lines:
        # Verilator writes failed RTL assertions ("[<time>] %Error: X.sv:N: Assertion failed in ...")
        # and the $stop notes to stdout, i.e. into the console stream.
        if RTL_MSG.search(ln):
            ev["rtl_console"].append(ln[:400])
            continue
        if block is not None:
            if ln.startswith("@@CF END %s" % block):
                block = None
            else:
                ev["blocks"][block].append(ln)
            continue
        if KERNEL_BAD.search(ln):
            ev["kernel_bad"].append(ln)
        if ln.startswith("OpenSBI v"):
            ev["opensbi"]["version"] = ln.strip()
        m = re.match(r"^(Platform Name|Platform HART Count|Firmware Base|Firmware Size|Runtime SBI Version|"
                     r"Domain0 Next Address|Domain0 Next Arg1|Domain0 Next Mode|Boot HART ISA|"
                     r"Boot HART MEDELEG|Boot HART MIDELEG|Boot HART PMP Count)\s*:\s*(.*)$", ln)
        if m:
            ev["opensbi"][m.group(1)] = m.group(2).strip()
        if "CacheFlex spm_fault (cause 24) delegated to S-mode" in ln:
            ev["opensbi"]["medeleg24"] = ln.strip()
        m = re.search(r"Linux version (\S+)", ln)
        if m and "release" not in ev["kernel"]:
            ev["kernel"]["release"] = m.group(1)
            ev["kernel"]["banner"] = ln[ln.index("Linux version"):].strip()
        m = re.search(r"cacheflex: boot handoff hart=(\d+) a1=(0x[0-9a-f]+) satp=(0x[0-9a-f]+) sstatus=(0x[0-9a-f]+)", ln)
        if m:
            ev["kernel"]["handoff"] = {"hart": int(m.group(1)), "a1": m.group(2), "satp": m.group(3),
                                       "sstatus": m.group(4)}
        m = re.search(r"cacheflex: boot_mode=(\S+) hw=(\S+) \((.*)\) l2_ways=(\d+) l2_sets=(\d+) hw_vlenb=(\d+)", ln)
        if m:
            ev["kernel"]["cacheflex"] = {"boot_mode": m.group(1), "hw": m.group(2), "reason": m.group(3),
                                         "l2_ways": int(m.group(4)), "l2_sets": int(m.group(5)),
                                         "hw_vlenb": int(m.group(6))}
        m = re.search(r"cacheflex: errata (\w+): (.*)$", ln)
        if m:
            ev["kernel"].setdefault("errata", {})[m.group(1)] = m.group(2).strip()
        if "Linux RVV user context" in ln:
            ev["kernel"]["rvv"] = ln[ln.index("cacheflex:"):].strip()
        if "Run /init as init process" in ln:
            ev["kernel"]["run_init"] = True
        m = re.search(r"cacheflex: /dev/cacheflex UAPI (\S+) backend=(\S+)", ln)
        if m:
            ev["kernel"].setdefault("driver_loads", []).append({"uapi": m.group(1), "backend": m.group(2)})
        if "Freeing unused kernel" in ln:
            ev["kernel"]["freeing_init"] = True
        if "Reserved memory: failed" in ln or "Reserved memory: unsupported" in ln:
            ev["kernel"].setdefault("reserved_mem_failures", []).append(ln[ln.index("Reserved memory"):].strip())
        if not ln.startswith("@@CF "):
            continue
        body = ln[5:]
        ev["markers"].append(body[:200])
        kind, _, rest = body.partition(" ")
        if kind == "BEGIN" and rest.strip() in ends:
            block = rest.strip()
            ev["blocks"][block] = []
        elif kind == "CHECK":
            p = rest.split(" ", 3)
            if len(p) >= 3:
                ev["checks"].append({"test": p[0], "name": p[1], "status": p[2], "detail": p[3] if len(p) > 3 else ""})
        elif kind == "RESULT":
            p = rest.split()
            if len(p) >= 2:
                kv = dict(x.split("=", 1) for x in p[2:] if "=" in x)
                ev["results"][p[0]] = {"status": p[1], **{k: int(v) for k, v in kv.items() if v.isdigit()}}
        elif kind == "EXIT":
            m = re.match(r"(\S+) rc=(-?\d+)", rest)
            if m:
                ev["exits"][m.group(1)] = int(m.group(2))
        elif kind == "STAGE":
            m = re.match(r"(\S+) uptime=([\d.]+)", rest)
            if m:
                ev["stages"].append({"stage": m.group(1), "uptime_s": float(m.group(2))})
        elif kind in ("GEMM", "ATTN", "L2", "MEMCPY", "L2BENCH"):
            kv = dict(x.split("=", 1) for x in rest.split() if "=" in x)
            ev[{"GEMM": "gemm", "ATTN": "attn", "L2": "l2", "MEMCPY": "memcpy", "L2BENCH": "l2"}[kind]].append(kv)
        elif kind == "HEX":
            p = rest.split()
            ev["hex"].setdefault(p[0], {})[int(p[1])] = [int(x, 16) for x in p[2:]]
        elif kind == "LABEL":
            p = rest.split()
            if len(p) == 2:
                ev["labels"][p[0]] = p[1]
        elif kind == "KCOUNTER":
            k, _, v = rest.partition("=")
            ev["kcounters"][k] = int(v) if v.strip().lstrip("-").isdigit() else v
        elif kind == "KV":
            ev["kv"].append(rest)
        elif kind == "ELF":
            ev["elf"].append(dict(x.split("=", 1) for x in rest.split() if "=" in x))
        elif kind == "LIBCAPS":
            ev["libcaps"].append(rest)
        elif kind == "PID1":
            ev["pid1"] = rest
        elif kind == "UNAME":
            ev["uname"] = rest
        elif kind == "BOOTMODE":
            ev["bootmode"] = rest.strip()
        elif kind == "ISA":
            ev["isa"] = rest.strip()
        elif kind in ("DONE", "POWEROFF"):
            ev[kind.lower()] = True
    # flatten HEX dumps to ordered lists
    ev["hex"] = {tag: [v for off in sorted(chunks) for v in chunks[off]] for tag, chunks in ev["hex"].items()}
    return ev


def parse_run(run: pathlib.Path) -> dict:
    con = (run / "console.log").read_text(errors="replace") if (run / "console.log").exists() else ""
    ev = parse_console(con)
    rj = json.loads((run / "run.json").read_text()) if (run / "run.json").exists() else {}
    ev["run"] = {k: rj.get(k) for k in ("vlen", "config", "tag", "simulator", "simulator_sha256", "loadmem_sha256",
                                       "dram_bin_sha256", "bundle_manifest_sha256", "max_cycles", "start_utc",
                                       "end_utc", "wall_s", "exit_code", "wall_timeout_hit", "harness_result",
                                       "harness", "argv")}
    hl = (run / "harness.log").read_text(errors="replace") if (run / "harness.log").exists() else ""
    ev["harness_log_tail"] = hl.splitlines()[-12:]
    ev["harness_hang"] = any("HANG" in x for x in hl.splitlines())
    return ev


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("run_dir")
    ap.add_argument("--out")
    a = ap.parse_args()
    run = pathlib.Path(a.run_dir)
    ev = parse_run(run)
    out = pathlib.Path(a.out) if a.out else run / "boot_evidence.json"
    out.write_text(json.dumps(ev, indent=1, sort_keys=True))
    summ = {k: ev.get(k) for k in ("pid1", "done", "poweroff", "results", "exits", "labels", "kcounters")}
    summ["kernel_bad"] = len(ev["kernel_bad"])
    summ["exit_code"] = ev["run"].get("exit_code")
    print(json.dumps(summ, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
