#!/usr/bin/env python3
"""Who drives pin J18 (HBM_CATTRIP_LS) in the kernels that v++ linked into the platform, per .xclbin digest.

  audit_link_cattrip.py --links DIR --out FILE [--threads N]

  --links   the --out directory of link_u50.py; every <profile>.link with a routed checkpoint is opened (tcl/audit_link_cattrip.tcl)
  --out     the record to write; refused when it exists

U50_FPGA_HOST_SPEC.md section 1, Flow A.  board/cattrip_gate.py has the rules for the routed design: one output port on J18, bank 68
(SLR1), LVCMOS18; a pull that is PULLDOWN or not set, every other one is rejected; one output buffer that always drives the pad;
one register of the static shell behind it that samples CATTRIP of the HBM; no cell of the kernel on the way.  Two checks on files
are made here: the .xclbin still has the digest of the link record, and nothing that went into the link (the kernel's .xo, link.cfg,
the clock script) constrains the pin.  A checkpoint that this Tcl script has read before is not opened again
(<profile>.link/cattrip/facts.json); its facts are judged again.

The record covers the digests in it and no others.  It is not U50-B03: there a person compares it with the UG1371 master XDC on the
board host.  make_bundle.py and board_session.py refuse an .xclbin without both.  Exit code 0 = every check holds for every link.
"""
import argparse
import json
import re
import sys
import zipfile
from collections import OrderedDict
from pathlib import Path

HERE = Path(__file__).resolve()
sys.path[:0] = [str(HERE.parent), str(HERE.parents[1] / "board")]
import audit_xdc_cattrip as xdc  # noqa: E402
import cattrip_gate as gate  # noqa: E402
import link_signoff  # noqa: E402
from link_u50 import CLOCK_TCL  # noqa: E402
import run_u50_flow as flow  # noqa: E402

PIN, judge = gate.PIN, gate.judge
CONSTRAINT = re.compile(rf"\b{PIN}\b|CATTRIP", re.I)


def link_inputs(d: Path, link: dict) -> tuple[list[str], list[str]]:
    """(scanned, problems): scripts, configurations and constraints that went into the link, none may name the pin or its signal"""
    scanned, bad = [], []

    def scan(name: str, text: str) -> None:
        scanned.append(name)
        for line in xdc.strip_comments(text).splitlines():
            if CONSTRAINT.search(line):
                bad.append(f"{name}: {line.strip()[:120]}")

    paths, want = dict(link.get("input_paths") or {}), dict(link.get("inputs") or {})
    # kernel_clock.tcl of the link directory only sources tcl/link_kernel_clock.tcl, whose digest the link record has
    paths[CLOCK_TCL.name], want[CLOCK_TCL.name] = str(CLOCK_TCL), (link.get("kernel_clock_tcl") or {}).get("sha256")
    wrapper = d / "kernel_clock.tcl"
    if wrapper.is_file():
        scan(wrapper.name, wrapper.read_text(errors="replace"))
    else:
        bad.append(f"{wrapper.name}: missing")
    for name in ("cacheflex_top.xo", "link.cfg", CLOCK_TCL.name):
        p = Path(paths.get(name) or d / name)
        if not p.is_file() or flow.sha256_file(p) != want.get(name):
            bad.append(f"{name}: not the file of the link record")
        elif name.endswith(".xo"):
            with zipfile.ZipFile(p) as z:
                members = [n for n in z.namelist() if n.lower().endswith((".xdc", ".tcl", ".cfg"))]
                scanned.append(f"{name} ({len(z.namelist())} members)")
                for n in members:
                    scan(f"{name}!{n}", z.read(n).decode(errors="replace"))
        else:
            scan(name, p.read_text(errors="replace"))
    return scanned, bad


def entry(d: Path, facts: dict, rc: int, extra: OrderedDict) -> OrderedDict:
    """the audit of one link: the rules of cattrip_gate on the facts, then the checks on the files"""
    link = json.loads((d / "link.json").read_text())
    x = link.get("xclbin") or {}
    p = Path(x.get("path") or d.with_suffix(".xclbin"))
    sha = flow.sha256_file(p) if p.is_file() else None
    scanned, bad = link_inputs(d, link)
    checks = judge(facts)
    checks[gate.FILE_CHECKS[0]] = sha is not None and sha == x.get("sha256")
    checks[gate.FILE_CHECKS[1]] = bad == []
    return OrderedDict([("profile", d.name.removesuffix(".link")), ("xclbin_sha256", sha), ("pass", rc == 0 and all(checks.values())),
                        ("checks", checks), ("facts", facts), ("link_inputs_scanned", scanned), ("link_input_problems", bad),
                        *extra.items()])


def record(entries: list) -> OrderedDict:
    return OrderedDict([
        ("schema", gate.AUDIT_SCHEMA),
        ("what", "pin J18 (HBM_CATTRIP_LS) in the routed designs that v++ --link left behind, per .xclbin digest; diagnostic record, "
                 "not a RESULT_SCHEMA receipt and not U50-B03"),
        ("rules", "U50_FPGA_HOST_SPEC.md section 1, BOARD-007..010, Flow A"),
        ("auditor_sha256", OrderedDict((n, flow.sha256_file(flow.U50 / n)) for n in (
            "tcl/audit_link_cattrip.tcl", "scripts/audit_link_cattrip.py", "board/cattrip_gate.py"))),
        ("links", entries)])


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--links", type=Path, required=True)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--threads", type=int, default=2)
    a = ap.parse_args(argv)
    if a.out.exists():
        sys.exit(f"{a.out} exists; records are not replaced")
    entries, tcl = [], flow.sha256_file(flow.U50 / "tcl/audit_link_cattrip.tcl")
    for d in sorted(a.links.resolve().glob("*.link")):
        dcp, why = link_signoff.checkpoint(d)
        if not dcp:
            print(f"skipped {d.name}: {why}")
            continue
        out, key = d / "cattrip", OrderedDict([("tcl_sha256", tcl), ("checkpoint_sha256", flow.sha256_file(dcp))])
        done = out / "facts.json"
        old = json.loads(done.read_text(), object_pairs_hook=OrderedDict) if done.is_file() else {}
        if not (old.get("facts") and old.get("vivado_exit_code") == 0 and all(old.get(k) == v for k, v in key.items())):
            p = out / "link_cattrip_facts.json"
            p.unlink(missing_ok=True)
            rc, _, start, end = flow.run_vivado("audit_link_cattrip.tcl", OrderedDict([
                ("dcp", dcp), ("out", out), ("pin", PIN), ("threads", flow.threads(a.threads))]), out, "vivado_cattrip.log", 1800)
            facts = json.loads(p.read_text(), object_pairs_hook=OrderedDict) if rc == 0 and p.is_file() else {}
            old = OrderedDict([*key.items(), ("vivado_exit_code", rc), ("start_utc", start), ("end_utc", end), ("facts", facts)])
            done.write_text(json.dumps(old, indent=1) + "\n")
        entries.append(entry(d, old["facts"], old["vivado_exit_code"], OrderedDict((k, v) for k, v in old.items() if k != "facts")))
        e = entries[-1]
        print(("PASS " if e["pass"] else "FAIL ") + e["profile"], *[c for c, ok in e["checks"].items() if not ok], *e["link_input_problems"])
    if not entries:
        sys.exit(f"no routed link under {a.links}")
    a.out.parent.mkdir(parents=True, exist_ok=True)
    a.out.write_text(json.dumps(record(entries), indent=1) + "\n")
    return 0 if all(e["pass"] for e in entries) else 1


if __name__ == "__main__":
    sys.exit(main())
