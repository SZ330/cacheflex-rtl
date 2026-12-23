#!/usr/bin/env python3
"""Append a finished run_soc_sim.py run to a co-simulation summary.

  record_soc_sim.py --mode bl|cf --vlen N --soc DIR --case NAME --elf ELF --stdout FILE [--guest-log FILE] -o JSON

FILE is the stdout of `run_soc_sim.py run`.  The run is refused unless the simulator it names is the one built from
exactly the present sources (RTL, adapter, staged SoC, testbench).  The summary is a diagnostic record of the
pre-synthesis check, not a RESULT_SCHEMA receipt.  Exit 1 when the recorded run failed.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import run_soc_sim  # noqa: E402
import run_tb  # noqa: E402
import soc_filelist  # noqa: E402


def entry(a) -> dict:
    text = a.stdout.read_text(errors="replace")
    mdir = run_soc_sim.work_dir(a.mode, a.vlen, a.soc.resolve(), a.threads, [])
    if str(mdir / "Vtb_soc") not in text:
        raise SystemExit(f"record_soc_sim: {a.stdout} is not a run of {mdir.name}, the simulator of the present sources")
    rows = [json.loads(ln[len("RESULT "):]) for ln in text.splitlines() if ln.startswith("RESULT ")]
    for r in rows:
        if r["mailbox_state"] != 3:   # only the trap monitor writes these; otherwise it is uninitialised memory
            r["mcause"] = r["mepc"] = None
    guest = a.guest_log.read_text(errors="replace").splitlines() if a.guest_log else []
    checks = [json.loads(ln[len("CFRES "):]) for ln in guest if ln.startswith("CFRES ") and '"kind":"summary"' in ln]
    man = soc_filelist.load_staged(a.soc)
    ok = bool(rows) and all(r["ok"] for r in rows) and "PASS" in text.splitlines() and all(c["failed"] == 0 for c in checks)
    return {"case": a.case, "mode": a.mode, "vlen_bits": a.vlen, "pass": ok, "elf": a.elf.name,
            "elf_sha256": soc_filelist.sha256(a.elf), "export_sha256": man["export_sha256"], "simulator": mdir.name,
            "adapter": {Path(x["path"]).name: x["sha256"] for x in man["adapter_files"]}, "runs": rows,
            "guest_summaries": checks}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--mode", choices=("bl", "cf"), required=True)
    ap.add_argument("--vlen", type=int, choices=run_tb.VLENS, required=True)
    ap.add_argument("--soc", type=Path, required=True)
    ap.add_argument("--case", required=True)
    ap.add_argument("--elf", type=Path, required=True)
    ap.add_argument("--stdout", type=Path, required=True)
    ap.add_argument("--guest-log", type=Path)
    ap.add_argument("--threads", type=int, default=2, help="the --threads of the run (part of the simulator key)")
    ap.add_argument("-o", "--out", type=Path, required=True)
    a = ap.parse_args()
    e = entry(a)
    old = json.loads(a.out.read_text())["cases"] if a.out.is_file() else []
    cases = [x for x in old if (x["case"], x["mode"], x["vlen_bits"]) != (a.case, a.mode, a.vlen)] + [e]
    cases.sort(key=lambda x: (x["vlen_bits"], x["mode"], x["case"]))
    a.out.parent.mkdir(parents=True, exist_ok=True)
    a.out.write_text(json.dumps({
        "what": "Verilator co-simulation of cf_u50_shell_top with the Ocelot SoC (GUEST_KIND=1); diagnostic record, "
                "not a RESULT_SCHEMA receipt", "cases": cases}, indent=1) + "\n")
    print(f"{'PASS' if e['pass'] else 'FAIL'} {a.mode} {a.vlen} {a.case} -> {a.out}")
    return 0 if e["pass"] else 1


if __name__ == "__main__":
    sys.exit(main())
