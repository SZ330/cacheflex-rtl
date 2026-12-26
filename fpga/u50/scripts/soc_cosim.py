#!/usr/bin/env python3
"""Directed co-simulation cases of the U50 shell with the real Ocelot BL / CacheFlex SoC, judged by the host oracle.

  soc_cosim.py --soc-root DIR --images DIR --oracle-bin FILE --out DIR [--record JSON]
               [--profiles bl_128,cf_128,...] [--cases accept,...] [--parallel N] [--threads N]

  --soc-root    <mode>_<vlen> directories of soc_filelist.py stage: the sources the Vivado flow builds
  --images      elf/ directory of `make -C sw ENV=u50_board` (<mode>-<vlen>/O3/*.elf) and of `make -C experiments/u50_rvv`
                (cf-<vlen>/directed/*.elf, for the directed cases): the images of the bundle
  --oracle-bin  u50-oracle of host/ (`make -C host`)

The guest writes raw results into the host-configured result buffer.  The testbench reads them the way the host does,
from HBM only, after STATUS.DONE, and u50-oracle recomputes them.  So `accept` passing shows that the shell's
completion flush makes warm-cache results visible (U50-C03, HOST-T06), and `accept_no_flush`, where the shell is told
to flush another buffer, must find no result image.  --record merges the outcome into a summary: a diagnostic record
of the pre-synthesis check, not a RESULT_SCHEMA receipt.  Exit 1 when a case did not end the way it must.

  soc_cosim.py --carry-from OLD_IMAGES --soc-root DIR --images DIR --oracle-bin FILE --out DIR --record JSON

simulates nothing.  A rebuild from a newer commit changes the source commit and build ID in every image and nothing else
as long as the program is the same.  For each case of the record that ran an image of OLD_IMAGES this checks exactly that
against --images, and has the current oracle judge the raw results in --out again.  The case keeps the hash of the image
that ran; `same_program_as` names the image it stands for.  Exit 1, record untouched, when any case does not hold.
"""
from __future__ import annotations

import argparse
import fcntl
import json
import os
import struct
import subprocess
import sys
import time
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "board"))
import board_plan  # noqa: E402
import run_soc_sim  # noqa: E402
import run_tb  # noqa: E402
import soc_filelist  # noqa: E402

ALL = ("scalar", "fp16_fma", "vector_registers", "vector_ops", "load_store_stream", "vstart_store", "layer")
SMALL = ["--param", "CF_ACCEPT_N=200", "--param", "CF_ACCEPT_COPY_N=1536", "--result-size", "0x40000",
         "--max-cycles", "60000000"]


def accept(tests: int, sections=(), verdict="PASS", extra=(), runs=None, **kw) -> dict:
    """One u50_accept case; `runs` lists the required sections of every run when there is more than one."""
    return dict(elf="u50_accept.elf", args=[*SMALL, "--param", f"CF_ACCEPT_TESTS={tests:#x}", *extra],
                oracle=runs or ([sections] if sections else []), verdict=verdict, **kw)


def fault(kind: int, expect: str, **kw) -> dict:
    return accept(1, extra=["--param", f"CF_ACCEPT_FAULT={kind}", "--expect", expect], **kw)


CASES = OrderedDict([
    ("accept", accept(0x7F, ALL, spm=True)),
    ("accept_no_flush", accept(3, ALL[:2], "NO_IMAGE", ["--shell-result-gpa", "8fd00000"])),
    ("accept_injected", accept(3, ALL[:2], "FAIL", ["--param", "CF_INJECT_ERROR=2"])),
    ("accept_new_params", accept(3, extra=["--runs", "2", "--param2", "CF_ACCEPT_TESTS=1", "--param2", "CF_ACCEPT_N=333"],
                                 runs=[ALL[:2], ALL[:1]])),
    ("vstart", accept(0x20, ALL[5:6])),
    ("vstart_in_beat", accept(0x80, ("vstart_in_beat",), max_vlen=256)),
    ("fault_illegal", fault(1, "trap", mcause=2)),
    ("fault_access", fault(2, "trap", mcause=5)),
    ("fault_privilege", fault(3, "trap", mcause=2)),
    ("fault_hang", fault(4, "timeout")),
    ("fault_exit", fault(5, "exit", exit_code=7)),
    ("selftest", dict(elf="cf_selftest.elf", spm=True, args=[], oracle=[], verdict=None)),
    ("selftest_twice", dict(elf="cf_selftest.elf", spm=True, args=["--runs", "2"], oracle=[], verdict=None)),
    ("halt_then_selftest", dict(elf="cf_selftest.elf", spm=True, args=["--halt-at", "700000"], oracle=[], verdict=None)),
    # bridges=False: no row pitch of these cases is a multiple of 64 bytes, so gemm_fp16.c stages B with vector stores
    ("gemm_edges", dict(elf="gemm_bench.elf", spm=True, bridges=False, verdict="PASS",
                        args=["--param", "CF_GEMM_CASES=0x8780", "--result-size", "0x40000", "--max-cycles", "90000000"],
                        oracle=[("gemm_E-M1", "gemm_E-N1", "gemm_E-K1", "gemm_E-1x1x1", "gemm_E-misalign")])),
])
for _prog in ("cf_vec", "cf_bridge"):     # the cases every on-card test needs from this program
    CASES["directed_" + _prog] = dict(
        elf=f"{_prog}.elf", build="directed", spm=True, bridges=_prog == "cf_bridge", oracle=[], verdict=None, only="cf",
        args=["--result-gpa", board_plan.OPS_GPA, "--result-size", board_plan.OPS_BYTES, "--max-cycles", "8000000"],
        replay=[t["steps"][1]["cmd"] for t in board_plan.T.values() if len(t["steps"]) == 2 and _prog in t["steps"][1]["cmd"]])
CASES["fault_hang"]["args"] += ["--timeout", "1500000"]
DEFAULT = ("accept", "accept_no_flush", "fault_illegal", "selftest")


def spm_as_expected(mode: str, case: dict, rows: list[dict]) -> bool:
    """The counters of the shell and the operations the guest reports agree with the workload: a BL core and a program
    that does not use the SPM count nothing (such a run is CF-OFF), a program that does use it counts all of it."""
    keys = ("spm_reads", "spm_writes", "spm_bridge_ops", "spm_lsq_ops")
    if mode == "cf" and case.get("spm"):
        return all((r[k] > 0) == (k != "spm_bridge_ops" or case.get("bridges", True)) for r in rows if not r["halted"] for k in keys)
    return all(not r[k] for r in rows if r["telemetry"] for k in keys)


def judge(a, mode: str, vlen: int, case: dict, out: Path, name: str) -> list[dict]:
    """What the independent oracle says about the result image of every run."""
    got = []
    for i, sections in enumerate(case["oracle"]):
        img = out / (name + ".bin" + (f".{i}" if i else ""))
        r = subprocess.run([str(a.oracle_bin), "--image", str(img), "--oracle", ",".join(sections), "--vlen", str(vlen),
                            "--variants", mode], capture_output=True, text=True)
        try:
            rep = json.loads(r.stdout)
        except json.JSONDecodeError:
            rep = {"error": r.stderr.strip() or "no report", "sections": [], "correctness": {"verdict": "FAIL"}}
        verdict = rep["correctness"]["verdict"]
        if verdict == "FAIL" and not rep["sections"]:      # it judged nothing: no image, or an error of the tool itself
            verdict = "NO_IMAGE" if "guest wrote nothing" in (rep.get("error") or "") else "NO_VERDICT"
        got.append(OrderedDict([
            ("run", i), ("required", list(sections)), ("verdict", verdict), ("expected_verdict", case["verdict"]),
            ("error", rep.get("error")), ("norm_error", rep["correctness"].get("norm_error")),
            ("sections", [{k: s.get(k) for k in ("name", "verdict", "failing_elements", "sha256") if k in s}
                          for s in rep["sections"]])]))
    return got


def replay(case: dict, vlen: int, out: Path, name: str) -> list[dict]:
    """The replay step of every on-card test that runs this program, with the exact arguments of the board plan."""
    got, run = [], out / name           # laid out like the step directories of board_session.py
    run.mkdir(exist_ok=True)
    os.replace(out / f"{name}.bin", run / "ops.bin")
    (run / "console.txt").write_bytes((out / f"{name}.log").read_bytes())
    for i, cmd in enumerate(case["replay"]):
        rep = run / f"replay.{i}"
        rep.mkdir(exist_ok=True)
        words = board_plan.fill(cmd, vlen=vlen, prev=run, out=rep)
        r = subprocess.run([sys.executable, "-I", str(run_tb.REPO / words[1][len("src/"):]), *words[2:]], capture_output=True, text=True)
        j = json.loads((rep / "replay.json").read_text()) if (rep / "replay.json").is_file() else {}
        got.append(OrderedDict([("requested", j.get("requested")), ("exit", r.returncode), ("verdict", j.get("verdict", "FAIL")),
                                ("instructions", j.get("instructions")), ("cases", len(j.get("cases", ()))),
                                ("not_observable", j.get("not_observable")), ("failures", j.get("failures", [r.stderr[-300:]]))]))
    return got


def run_case(a, prof: str, name: str, exe: Path) -> dict:
    mode, vlen = prof.split("_")[0], int(prof.split("_")[1])
    case, soc = CASES[name], (a.soc_root / prof).resolve()
    elf = a.images / f"{mode}-{vlen}" / case.get("build", "O3") / case["elf"]
    out = a.out / prof
    out.mkdir(parents=True, exist_ok=True)
    for old in out.glob(name + ".bin*"):
        old.unlink()
    args = [*case["args"], *(["--result-file", str(out / f"{name}.bin")] if case["oracle"] or "replay" in case else [])]
    t0 = time.time()
    with open(out / f"{name}.out", "w") as fo, open(out / f"{name}.err", "w") as fe:
        rc = subprocess.run([str(exe), "--threads", str(a.threads), "--elf", str(elf), "--log", str(out / f"{name}.log"), *args],
                            env=run_tb.env(), stdout=fo, stderr=fe).returncode
    text = (out / f"{name}.out").read_text(errors="replace")
    rows = [json.loads(ln[len("RESULT "):]) for ln in text.splitlines() if ln.startswith("RESULT ")]
    for r in rows:
        if r["mailbox_state"] != 3:   # only the trap monitor writes these; otherwise it is uninitialised memory
            r["mcause"] = r["mepc"] = None
        if not r["telemetry"]:
            r["spm_bridge_ops"] = r["spm_lsq_ops"] = None
        if r["halted"]:
            r["vlen_bits"] = r["profile_code"] = r["log_bytes"] = None
    log = out / f"{name}.log"
    guest = log.read_text(errors="replace").splitlines() if log.is_file() else []
    checks = [json.loads(ln[len("CFRES "):]) for ln in guest if ln.startswith("CFRES ") and '"kind":"summary"' in ln]
    oracle = judge(a, mode, vlen, case, out, name)
    ok = rc == 0 and bool(rows) and all(r["ok"] for r in rows) and all(c.get("failed", 0) == 0 for c in checks)
    ok = ok and all(o["verdict"] == o["expected_verdict"] for o in oracle)
    ok = ok and spm_as_expected(mode, case, rows)
    replays = replay(case, vlen, out, name) if "replay" in case and (out / f"{name}.bin").is_file() else []
    ok = ok and [x["verdict"] for x in replays] == ["PASS"] * len(case.get("replay", ()))
    ok = ok and all(rows[-1][k] == case[k] for k in ("mcause", "exit_code") if k in case)
    man = soc_filelist.load_staged(soc)
    why = [ln for ln in (text + (out / f"{name}.err").read_text(errors="replace")).splitlines()
           if "Assertion failed" in ln or ln.startswith("FAIL ")][:3]
    return OrderedDict([
        ("case", name), ("mode", mode), ("vlen_bits", vlen), ("pass", ok), ("simulator_exit", rc),
        ("elf", elf.name), ("elf_sha256", soc_filelist.sha256(elf)), ("arguments", case["args"]),
        ("export_sha256", man["export_sha256"]),
        ("fixups", {Path(x["path"]).name: x["staged_sha256"] for x in man["export_files"] if x.get("fixups")}),
        ("simulator", exe.parent.name),
        ("adapter", {Path(x["path"]).name: x["sha256"] for x in man["adapter_files"]}),
        ("runs", rows), ("guest_summaries", checks), ("oracle", oracle), *([("replay", replays)] if "replay" in case else []), ("messages", why),
        ("wall_seconds", round(time.time() - t0))])


STAMP = slice(24, 96)     # IC-001 ABI stamp: source_sha[40] and build_id[32]


def program(elf: Path) -> tuple:
    """entry point and loaded segments of an ELF64 image, without the source commit and build ID of its ABI stamp"""
    b = elf.read_bytes()
    if b[:6] != b"\x7fELF\x02\x01":
        raise SystemExit(f"soc_cosim: {elf} is not a little-endian ELF64 image")
    entry, phoff = struct.unpack_from("<QQ", b, 24)
    size, num = struct.unpack_from("<HH", b, 54)
    segs, notes = [], 0
    for i in range(num):
        kind, flags, off, va, _, filesz, memsz, _ = struct.unpack_from("<IIQQQQQQ", b, phoff + i * size)
        if kind != 1:      # PT_LOAD
            continue
        data = bytearray(b[off:off + filesz])
        at = data.find(b"CFAB\x01\x00")
        if at >= 0:
            notes += 1
            data[at + STAMP.start:at + STAMP.stop] = bytes(STAMP.stop - STAMP.start)
        segs.append((flags, va, memsz, bytes(data)))
    if notes != 1:
        raise SystemExit(f"soc_cosim: {elf} has {notes} ABI stamps")
    return entry, segs


def carry(a) -> int:
    text = json.loads(a.record.read_text())
    bad, n = [], 0
    for e in text["cases"]:
        case, prof = CASES[e["case"]], f"{e['mode']}_{e['vlen_bits']}"
        rel = Path(f"{e['mode']}-{e['vlen_bits']}") / case.get("build", "O3") / case["elf"]
        old, new, why = a.carry_from / rel, a.images / rel, []
        want = soc_filelist.sha256(new)
        if e["elf_sha256"] == want:
            continue
        if soc_filelist.sha256(old) != e["elf_sha256"]:
            why.append("did not run the image of --carry-from")
        elif program(old) != program(new):
            why.append("the program changed")
        if not e["pass"] or e["arguments"] != case["args"]:
            why.append("did not pass, or ran with other arguments")
        if e["adapter"] != {Path(x["path"]).name: x["sha256"] for x in soc_filelist.load_staged((a.soc_root / prof).resolve())["adapter_files"]}:
            why.append("ran another SoC adapter")
        if json.loads(json.dumps(judge(a, e["mode"], e["vlen_bits"], case, a.out / prof, e["case"]))) != e["oracle"]:
            why.append("the oracle of today says something else about its results")
        bad += [f"{prof} {e['case']}: {w}" for w in why]
        e["same_program_as"] = OrderedDict([("elf_sha256", want), ("differs_in", "source commit and build ID of the ABI stamp"),
                                            ("judged_again", bool(case["oracle"]))])
        n += 1
    if not bad:
        a.record.write_text(json.dumps(text, indent=1) + "\n")
    print("\n".join(bad) or f"{n} of {len(text['cases'])} cases stand for the images of {a.images}")
    return 1 if bad else 0


def record(path: Path, e: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a+") as f:          # several invocations may add to the same summary
        fcntl.flock(f, fcntl.LOCK_EX)
        f.seek(0)
        text = f.read()
        old = json.loads(text)["cases"] if text else []
        cases = [x for x in old if (x["case"], x["mode"], x["vlen_bits"]) != (e["case"], e["mode"], e["vlen_bits"])] + [e]
        cases.sort(key=lambda x: (x["vlen_bits"], x["mode"], list(CASES).index(x["case"]) if x["case"] in CASES else 99))
        f.seek(0)
        f.truncate()
        f.write(json.dumps({
            "what": "Verilator co-simulation of cf_u50_shell_top with the Ocelot SoC (GUEST_KIND=1); results read from "
                    "HBM after STATUS.DONE and judged by host/bin/u50-oracle; diagnostic record, not a RESULT_SCHEMA "
                    "receipt", "cases": cases}, indent=1) + "\n")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--soc-root", type=Path, required=True)
    ap.add_argument("--images", type=Path, required=True)
    ap.add_argument("--oracle-bin", type=Path, required=True)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--record", type=Path)
    ap.add_argument("--profiles", default=",".join(f"{m}_{v}" for v in run_tb.VLENS for m in ("bl", "cf")))
    ap.add_argument("--cases", default=",".join(DEFAULT), help="of: " + ", ".join(CASES))
    ap.add_argument("--threads", type=int, default=2, choices=range(1, 9))
    ap.add_argument("--parallel", type=int, default=1, help="simulations at a time; each takes --threads threads")
    ap.add_argument("--carry-from", type=Path, help="images the cases of --record ran; simulates nothing")
    a = ap.parse_args(argv)
    names, profs = a.cases.split(","), a.profiles.split(",")
    if [c for c in names if c not in CASES] or [p for p in profs if p.split("_")[0] not in ("bl", "cf")]:
        ap.error("unknown case or profile")
    if a.parallel * a.threads > 8:
        ap.error("more than 8 simulation threads")
    a.out, a.images = a.out.resolve(), a.images.resolve()
    a.oracle_bin = a.oracle_bin.absolute()       # a link to the binary of all u50-* tools: its name selects the tool
    if a.carry_from:
        if not a.record:
            ap.error("--carry-from needs --record")
        return carry(a)
    jobs = [(p, c) for p in profs for c in names
            if CASES[c].get("only", p[:2]) == p[:2] and int(p.split("_")[1]) <= CASES[c].get("max_vlen", 1 << 20)]
    if not jobs:
        ap.error("none of these cases exists for these profiles")
    exes = {p: run_soc_sim.build(p.split("_")[0], int(p.split("_")[1]), (a.soc_root / p).resolve(), a.threads) for p in profs}

    def one(job):
        e = run_case(a, *job, exes[job[0]])
        if a.record:
            record(a.record, e)
        print(f"{'PASS' if e['pass'] else 'FAIL'} {job[0]} {job[1]} sim={e['simulator_exit']} "
              f"oracle={[o['verdict'] for o in e['oracle']]} {e['wall_seconds']}s {'; '.join(e['messages'])}", flush=True)
        return e["pass"]

    with ThreadPoolExecutor(a.parallel) as pool:
        return 0 if all(list(pool.map(one, jobs))) else 1


if __name__ == "__main__":
    os.environ.setdefault("OCELOT_JOBS", "4")
    sys.exit(main())
