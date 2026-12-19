#!/usr/bin/env python3
"""Remap aggregate DontTouch targets onto Low-FIRRTL leaf names.

Chisel 3.5.6 + SFC (-X low) leave DontTouchAnnotation targets that name
aggregates (e.g. `~TestHarness|StoreWalker>io.start.bits`) while the Low
FIRRTL they annotate has flattened those to ground-typed leaves
(`io_start_bits_vl`, ...). firtool-1.99.1 rejects unresolvable targets. This
rewrites each such annotation into one DontTouch per existing leaf (exact
flattened name, or every declaration with that name as `_` prefix), which
preserves the dont-touch intent. Annotations whose module or leaves cannot be
found are dropped and reported.

usage: p1_fix_annos.py <in.lo.fir> <in.anno.json> <out.anno.json> <report.txt>
"""
import json
import re
import sys

DECL = re.compile(r"^\s+(input|output|wire|reg|regreset|node|inst|mem)\s+([A-Za-z_$][\w$]*)")
MOD = re.compile(r"^\s*(?:ext)?module\s+([A-Za-z_$][\w$]*)\s*:")


def module_decls(fir_path):
    decls = {}
    cur = None
    with open(fir_path) as f:
        for line in f:
            m = MOD.match(line)
            if m:
                cur = decls.setdefault(m.group(1), set())
                continue
            if cur is not None:
                d = DECL.match(line)
                if d:
                    cur.add(d.group(2))
    return decls


def flatten(ref):
    return re.sub(r"\[(\d+)\]", r"_\1", ref).replace(".", "_")


def main():
    fir, ain, aout, rep = sys.argv[1:5]
    decls = module_decls(fir)
    annos = json.load(open(ain))
    out, log = [], []
    stats = {"kept": 0, "remapped": 0, "expanded_leaves": 0, "dropped": 0}
    for a in annos:
        t = a.get("target", "")
        if a.get("class") != "firrtl.transforms.DontTouchAnnotation" or ">" not in t:
            out.append(a)
            continue
        head, ref = t.split(">", 1)
        mod = head.split("|")[-1].split("/")[-1].split(":")[-1]
        names = decls.get(mod)
        if names is None:
            stats["dropped"] += 1
            log.append(f"drop (module not found): {t}")
            continue
        if ref in names:
            out.append(a)
            stats["kept"] += 1
            continue
        flat = flatten(ref)
        if flat in names:
            leaves = [flat]
        else:
            leaves = sorted(n for n in names if n.startswith(flat + "_"))
        if not leaves:
            stats["dropped"] += 1
            log.append(f"drop (no leaves): {t}")
            continue
        stats["remapped"] += 1
        stats["expanded_leaves"] += len(leaves)
        log.append(f"remap {t} -> {len(leaves)} leaves")
        for n in leaves:
            out.append({"class": a["class"], "target": f"{head}>{n}"})
    json.dump(out, open(aout, "w"))
    with open(rep, "w") as f:
        f.write(json.dumps(stats) + "\n")
        f.write("\n".join(log) + "\n")
    print(json.dumps(stats))


if __name__ == "__main__":
    main()
