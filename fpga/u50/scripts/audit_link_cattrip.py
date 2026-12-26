#!/usr/bin/env python3
"""Who drives pin J18 (HBM_CATTRIP_LS) in the kernels that v++ linked into the platform.

  audit_link_cattrip.py --links DIR --out FILE [--threads N]

  --links   the --out directory of link_u50.py; every <profile>.link with a routed checkpoint is opened (tcl/audit_link_cattrip.tcl)
  --out     the record to write; refused when it exists

U50_FPGA_HOST_SPEC.md section 1: under Flow A the static shell owns the pin and a kernel must not drive it.  Checked per link: one
output port on J18, LVCMOS18, in bank 68; one register outside the kernel drives it, and it samples the CATTRIP output of the
HBM; no cell of the kernel is on the way.  The pull is recorded, not judged: the shell sets it, not the kernel.  A checkpoint that
this Tcl script has read before is not opened again (<profile>.link/cattrip/entry.json).

This is a diagnostic record about files.  It is not U50-B03: there a person compares pin, IOSTANDARD and pull with the UG1371
master XDC before a card is loaded.  Exit code 0 = every check holds for every link, 1 = not.
"""
import argparse
import json
import sys
from collections import OrderedDict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import link_signoff  # noqa: E402
import run_u50_flow as flow  # noqa: E402

PIN = "J18"


def judge(f: dict) -> OrderedDict:
    drv, src = f.get("pad_drivers") or [], f.get("register_sources") or []
    k = f"{f.get('kernel_cell')}/"
    return OrderedDict([
        ("one_output_port_on_j18", f.get("package_pin") == PIN and f.get("direction") == "OUT"),
        ("iostandard_lvcmos18_in_bank_68", f.get("iostandard") == "LVCMOS18" and str(f.get("bank")) == "68"),
        ("one_register_outside_the_kernel_drives_it",
         len(drv) == 1 and drv[0].startswith("FD") and not drv[0].split(" ", 1)[1].startswith(k)),
        ("the_register_samples_the_hbm", any(s.startswith("HBM_") for s in src)),
        ("no_cell_of_the_kernel_on_the_way", bool(f.get("cells_traced")) and f.get("cells_in_kernel") == [])])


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
        out, dcp_sha = d / "cattrip", flow.sha256_file(dcp)
        link = json.loads((d / "link.json").read_text())
        key = {"tcl_sha256": tcl, "checkpoint_sha256": dcp_sha, "xclbin_sha256": (link.get("xclbin") or {}).get("sha256")}
        done = out / "entry.json"
        old = json.loads(done.read_text(), object_pairs_hook=OrderedDict) if done.is_file() else {}
        if old.get("pass") and all(old.get(k) == v for k, v in key.items()):
            entries.append(old)
            print(f"PASS {old['profile']} (read before)")
            continue
        (out / "link_cattrip_facts.json").unlink(missing_ok=True)
        rc, _, start, end = flow.run_vivado("audit_link_cattrip.tcl", OrderedDict([
            ("dcp", dcp), ("out", out), ("pin", PIN), ("threads", flow.threads(a.threads))]), out, "vivado_cattrip.log", 1800)
        p = out / "link_cattrip_facts.json"
        facts = json.loads(p.read_text(), object_pairs_hook=OrderedDict) if rc == 0 and p.is_file() else {}
        checks = judge(facts)
        entries.append(OrderedDict([
            ("profile", d.name.removesuffix(".link")), ("pass", rc == 0 and all(checks.values())), ("checks", checks), ("facts", facts),
            *key.items(), ("vivado_exit_code", rc), ("start_utc", start), ("end_utc", end)]))
        done.write_text(json.dumps(entries[-1], indent=1) + "\n")
        print(("PASS " if entries[-1]["pass"] else "FAIL ") + entries[-1]["profile"])
    if not entries:
        sys.exit(f"no routed link under {a.links}")
    a.out.write_text(json.dumps(OrderedDict([
        ("what", "pin J18 (HBM_CATTRIP_LS) in the routed designs that v++ --link left behind; diagnostic record, not a "
                 "RESULT_SCHEMA receipt and not U50-B03"),
        ("links", entries)]), indent=1) + "\n")
    return 0 if all(e["pass"] for e in entries) else 1


if __name__ == "__main__":
    sys.exit(main())
