#!/usr/bin/env python3
"""HW-015 evaluation: what micro-beat lane decoupling (DLEN < VLEN) would save on the U50, from measured netlists.

  hw015_eval.py [--check]      read the finished SoC builds ($TMPDIR/cf_u50_soc, run_u50_soc.py), write
                               fpga/u50/hw015_evaluation.json and fpga/u50/HW015_LANE_DECOUPLING.md
                               (--check: only validate the committed pair against each other)

Ocelot is built with DLEN == VLEN (VLEN / 64 lanes).  MICROARCH_HW_SPEC.md section 1 asks for an evaluation of
narrower lanes when the full-width ones fail placement or timing.  This is that evaluation, not an
implementation: it replaces the modules that would shrink with DLEN by the measured ones of the narrower build.
  lanes            the execution lanes (vpu/vecu: FP16 / FP32 / FP64, integer, divider) take the size they have at DLEN
  lanes_and_memory also the load queue, the store buffer and the mask unit move DLEN bits per beat
Everything else keeps its size at VLEN: the register file, the scoreboard, the scalar core, the caches and the SPM.
No LUTs are added for the beat sequencer or the wider muxes, so the estimates lean low.
"""
from __future__ import annotations

import argparse
import json
import sys
from collections import OrderedDict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import run_u50_flow as flow  # noqa: E402
import run_u50_soc as soc  # noqa: E402

DOC = flow.U50 / "HW015_LANE_DECOUPLING.md"
OPTIONS = OrderedDict([("lanes", ("vecu",)), ("lanes_and_memory", ("vecu", "lq_fifo", "store_buffer", "mask_fsm"))])
KEEP = ("regfile", "scoreboard")
REGION = sum(soc.BASE_5[s]["LUT"] for s in soc.BASE_5)


def vpu_modules(text: str) -> dict:
    """{child of the vector unit: LUTs} and the unit itself ("vpu") from report_utilization -hierarchical"""
    out, depth = {}, None
    for ln in text.splitlines():
        f = ln.split("|")
        if len(f) < 12 or not f[3].strip().isdigit():
            continue
        name, d = f[1].strip(), len(f[1]) - len(f[1].lstrip())
        if depth is None:
            if name == "vpu":
                depth, out["vpu"] = d, int(f[3])
        elif d <= depth:
            break
        elif d == depth + 2:
            out[name] = int(f[3])
    return out


def measure(prof: dict) -> OrderedDict:
    wd = soc.work_dir(prof["mode"].lower(), prof["vlen_bits"])
    size, rpt = soc.capacity(wd), wd / "utilization_hier_synth.rpt"
    mods = vpu_modules(rpt.read_text(errors="replace"))
    missing = [m for m in (*OPTIONS["lanes_and_memory"], *KEEP) if m not in mods]
    if size is None or missing:
        raise SystemExit(f"hw015_eval: {wd} has no post-opt size or lacks {missing}")
    return OrderedDict([("luts_after_synth", size["after_synth_design"]["LUT"]), ("luts_after_opt", size["after_opt_design"]["LUT"]),
                        ("fits_whole_chip", not size["over_whole_chip"]), ("fits_base_5", not size["over_base_5"]),
                        ("routed", any(x["step"] == "report" and x["ok"] for x in soc.load_steps(wd))),
                        ("vpu_luts", OrderedDict((m, mods[m]) for m in ("vpu", *OPTIONS["lanes_and_memory"], *KEEP))),
                        ("hier_report_sha256", flow.sha256_file(rpt))])


def evaluate(meas: dict, vlen: int) -> OrderedDict:
    """meas: {VLEN: measure()} of one variant"""
    m = meas[vlen]
    ratio = m["luts_after_opt"] / m["luts_after_synth"]
    rows = OrderedDict()
    for opt, shrink in OPTIONS.items():
        for d in (x for x in sorted(meas, reverse=True) if x < vlen):
            saved = sum(m["vpu_luts"][k] - meas[d]["vpu_luts"][k] for k in shrink)
            luts = round((m["luts_after_synth"] - saved) * ratio)
            rows[f"{opt}@{d}"] = OrderedDict([
                ("dlen_bits", d), ("lane_count", d // 64), ("beats_per_register", vlen // d), ("estimated_luts_after_opt", luts),
                ("share_of_base_5", round(luts / REGION, 3)), ("fits_base_5", luts <= REGION)])
    return rows


def conclude(vlen: int, m: dict, rows: dict, proven: int) -> str:
    if m["fits_base_5"]:
        return f"not needed: {m['luts_after_opt']} LUTs after opt_design fit the base_5 dynamic region ({REGION})"
    out = []
    for opt, name in (("lanes", "narrower execution lanes alone"),
                      ("lanes_and_memory", "narrower lanes, load queue, store buffer and mask unit")):
        r = [x for k, x in rows.items() if k.startswith(opt + "@")]
        fit = [x for x in r if x["fits_base_5"]]
        if not fit:
            least = min(r, key=lambda x: x["estimated_luts_after_opt"])
            out.append(f"{name} do not fit at any DLEN (smallest estimate {least['estimated_luts_after_opt']} LUTs at DLEN {least['dlen_bits']})")
            continue
        x = fit[0]
        y = next((x for x in fit if x["estimated_luts_after_opt"] <= proven), None)
        out.append(f"{name} fit from DLEN {x['dlen_bits']} ({x['estimated_luts_after_opt']} LUTs, {x['share_of_base_5']:.0%} of the "
                   f"region, {x['beats_per_register']} beats per register)" +
                   (f" and reach the size that has routed here from DLEN {y['dlen_bits']}" if y else
                    f"; no DLEN reaches the largest size that has routed here ({proven})"))
    return "; ".join(out)


def document(d: dict) -> str:
    L = ["# HW-015: micro-beat lane decoupling on the Alveo U50", "",
         "<!-- written by fpga/u50/scripts/hw015_eval.py from hw015_evaluation.json; do not edit -->", "",
         "`MICROARCH_HW_SPEC.md` section 1 requires this evaluation when the full-width lanes (`DLEN == VLEN`, `VLEN / 64` lanes)",
         "fail placement or timing. It is an estimate from measured netlists. Nothing here is implemented, and VLEN is never reduced:",
         "a decoupled unit still has VLEN-bit registers and takes `VLEN / DLEN` beats per register.", "",
         "Method: the modules of the vector unit that would shrink with DLEN are replaced by the measured ones of the narrower build",
         "of the same variant, then the whole is scaled by the saving `opt_design` made on the full-width netlist.", "",
         "- **lanes**: only the execution lanes (`vecu`).",
         "- **lanes + memory**: also the load queue, the store buffer and the mask unit.", "",
         "The register file and the scoreboard keep their VLEN size. No LUTs are added for the beat sequencer or its muxes, so the",
         "estimates lean low. Vivado also moves logic between modules when it rebuilds the hierarchy (compare the scoreboards at",
         "VLEN 256), so a difference of a few percent means little.", "", "## Measured sizes", "",
         "| Profile | LUTs after synth | LUTs after opt | Fits the chip | Fits base_5 | Routed | `vecu` | load queue | store buffer | mask unit | register file | scoreboard |",
         "|---|---:|---:|---|---|---|---:|---:|---:|---:|---:|---:|"]
    yn = lambda x: "yes" if x else "no"  # noqa: E731
    for pid, p in d["profiles"].items():
        m = p["measured"]
        L.append(f"| {pid} | {m['luts_after_synth']:,} | {m['luts_after_opt']:,} | {yn(m['fits_whole_chip'])} | {yn(m['fits_base_5'])} | "
                 f"{yn(m['routed'])} | " + " | ".join(f"{m['vpu_luts'][k]:,}" for k in ("vecu", "lq_fifo", "store_buffer", "mask_fsm",
                                                                                         "regfile", "scoreboard")) + " |")
    L += ["", f"The base_5 dynamic region has {d['base_5_luts']:,} LUTs. The largest profile that has routed here uses "
          f"{d['largest_routed_luts']:,} after `opt_design`.", "", "## Estimates for the widths that do not fit", ""]
    for pid, p in d["profiles"].items():
        if p["measured"]["fits_base_5"]:
            continue
        L += [f"### {pid}", "", "| Option | DLEN | Lanes | Beats per register | LUTs after opt (estimate) | Share of base_5 | Fits |",
              "|---|---:|---:|---:|---:|---:|---|"]
        for k, x in p["options"].items():
            L.append(f"| {'lanes' if k.startswith('lanes@') else 'lanes + memory'} | {x['dlen_bits']} | {x['lane_count']} | "
                     f"{x['beats_per_register']} | {x['estimated_luts_after_opt']:,} | {x['share_of_base_5']:.0%} | {yn(x['fits_base_5'])} |")
        L += ["", "Conclusion: " + p["conclusion"] + ".", ""]
    return "\n".join(L).rstrip() + "\n"


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--check", action="store_true")
    a = ap.parse_args()
    if a.check:
        ok = DOC.read_text() == document(json.loads(soc.HW015.read_text()))
        print("OK" if ok else f"{DOC} does not match {soc.HW015}")
        return 0 if ok else 1
    profs = sorted(flow.profile_by_id(flow.load_registry()).values(), key=lambda p: (p["vlen_bits"], p["mode"]))
    meas = {p["id"]: measure(p) for p in profs}
    proven = max(m["luts_after_opt"] for m in meas.values() if m["routed"])
    out = OrderedDict()
    for p in profs:
        mine = {q["vlen_bits"]: meas[q["id"]] for q in profs if q["mode"] == p["mode"]}
        rows = OrderedDict() if meas[p["id"]]["fits_base_5"] else evaluate(mine, p["vlen_bits"])
        out[p["id"]] = OrderedDict([("vlen_bits", p["vlen_bits"]), ("mode", p["mode"]), ("measured", meas[p["id"]]), ("options", rows),
                                    ("conclusion", conclude(p["vlen_bits"], meas[p["id"]], rows, proven))])
    d = OrderedDict([("title", "HW-015 micro-beat lane decoupling evaluation (estimate, not implemented)"),
                     ("part", flow.PARTS["u50"][0].upper()), ("base_5_luts", REGION), ("largest_routed_luts", proven),
                     ("document", DOC.name), ("profiles", out)])
    soc.HW015.write_text(json.dumps(d, indent=1) + "\n")
    DOC.write_text(document(d))
    for pid, p in out.items():
        print(f"{pid}: {p['conclusion']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
