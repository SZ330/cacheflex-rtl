#!/usr/bin/env python3
"""The suites published before the OP-V fix (decision log R17), run again on the simulators of the fixed generators/boom
and compared case by case with what they published -> results/phase2/opv_decode/regression.json

  opv_regression.py --rvv-res DIR [--not-run VLEN/IMAGE ... --why TEXT] [--halves DIR]

rvv        the Phase-1 RVV suite on the BL simulator (run_suite.py --res DIR); published: results/phase1/vlen_<N>
cacheflex  the CacheFlex qualification images on the CF and BL simulators (run_tests.py --variant ALL, $P2_OUT);
           published: results/phase2/vlen_<N>

The published receipts stay as they are: they qualify the simulators they name.  This file says only that the fix takes
nothing away.  Exit 0: every image and every case that passed before passes now, at every width; 1: some does not;
2: a run is missing or used another simulator or uncommitted inputs.  An image named by --not-run may be missing: the file
lists it under not_run with the reason.  If split_image.py ran it in two halves (--halves, its --out), they stand there
too, and together they have to pass every case that the image passed; for the others the verdict says nothing."""
import argparse
import collections
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import make_receipts as MR  # noqa: E402
import opv_decode as D  # noqa: E402
import p2catalog  # noqa: E402
import p2lib  # noqa: E402

GOOD = ("PASS", "OK")
PUBLISHED = {"rvv": os.path.join(p2lib.ROOT, "results", "phase1"), "cacheflex": MR.RES_ROOT}


def cases_of(verdict):
    """{case: outcome} of one oracle verdict of either suite"""
    if "probes" in verdict:                                                       # Phase-1 vstart: a diagnostic
        return {"%d %s e%d m%s vstart=%d" % (p["id"], p["kind"], p["sew"], p["lmul"], p["vstart"]): p["outcome"]
                for p in verdict["probes"]}
    cs = verdict.get("cases") or {}
    if isinstance(cs, list):
        out = {"%s %s" % (c["id"], c.get("desc") or c["name"]): c["status"] for c in cs}
        if len(out) != len(cs):
            raise ValueError("two cases of %s have the same name" % verdict.get("test"))
        return out
    return {k: c["verdict"] for k, c in cs.items() if "verdict" in c}             # "(prologue)" has none


def compare(old, new):
    """What changed between two verdicts of the same image; new: one verdict, or those of the programs that share its work,
    where a case passes if it passes in every program that has it"""
    new = new if isinstance(new, list) else [new]
    a, b = cases_of(old), {}
    for v in new:
        for k, x in cases_of(v).items():
            b[k] = x if b.get(k) is None or b[k] in GOOD else b[k]
    name = lambda v: v.get("verdict") or v["status"]                              # noqa: E731
    now = next((name(v) for v in new if name(v) not in GOOD), name(new[0]))
    row = dict(published=name(old), now=now, cases=len(b),
               passing=dict(published=sum(x in GOOD for x in a.values()), now=sum(x in GOOD for x in b.values())),
               fixed=sorted(k for k in b if b[k] in GOOD and a.get(k) not in GOOD),
               broken=sorted(k for k in a if a[k] in GOOD and b.get(k) not in GOOD))
    if name(old) in GOOD and now not in GOOD:
        row["broken"].append("the image")
    return row


def rvv(W, res, errors):
    d = os.path.join(res, "vlen_%d" % W.vlen)
    run = MR.load(os.path.join(d, "run_results.json"))
    if run["simulator_sha256"] != W.bl_sim_sha:
        errors.append("VLEN=%d rvv: the suite ran on another BL simulator" % W.vlen)
    pub = os.path.join(PUBLISHED["rvv"], "vlen_%d" % W.vlen, "verdicts")
    out = {}
    for f in sorted(os.listdir(pub)):
        t = f[:-len(".json")]
        new = os.path.join(d, "verdicts", f)
        if t not in run["tests"] or not os.path.isfile(new):
            errors.append("VLEN=%d rvv: %s was not run" % (W.vlen, t))
            continue
        out[t] = dict(compare(MR.load(os.path.join(pub, f)), MR.load(new)), simulator=run["tests"][t]["sim_verdict"],
                      rtl_asserts=run["tests"][t]["rtl_asserts"], elf_sha256=run["tests"][t]["elf_sha256"],
                      cycles=sum(x.get("cycles") or 0 for x in run["tests"][t]["attempts"]))
    return out


def cacheflex(W, errors, skipped):
    out = {}
    for t in p2catalog.by_name([]):
        for variant in t["variants"]:
            stem = os.path.join(p2lib.p2_out(), "vlen_%d" % W.vlen, "runs", variant, t["name"])
            pub = os.path.join(PUBLISHED["cacheflex"], "vlen_%d" % W.vlen, "verdicts", t["name"] + ".json")
            who = "VLEN=%d cacheflex: %s" % (W.vlen, t["name"])
            if "%d/%s" % (W.vlen, t["name"]) in skipped:
                continue
            if not (os.path.isfile(stem + ".check.json") and os.path.isfile(pub)):
                errors.append(who + " was not run or not published")
                continue
            r = MR.load(stem + ".run.json")
            if r["simulator_sha256"] != (W.sim_sha if variant == "CF" else W.bl_sim_sha):
                errors.append(who + " ran on another simulator")
            if r["git"]["inputs_dirty"]:
                errors.append(who + " ran with uncommitted inputs")
            before = MR.load(pub.replace("/verdicts/", "/receipts/"))["measurements"]
            out[t["name"]] = dict(compare(MR.load(pub), MR.load(stem + ".check.json")), variant=variant,
                                  simulator=r["verdict"], rtl_asserts=r["rtl_asserts"], elf_sha256=r["elf_sha256"],
                                  cycles=r["cycles"], cycles_published=before.get("sim_cycles") or before["cycles"])
    return out


def halves(W, d, image, errors):
    """The two programs of split_image.py in place of a CacheFlex image that was not run whole, compared with it as one"""
    pub = MR.load(os.path.join(PUBLISHED["cacheflex"], "vlen_%d" % W.vlen, "verdicts", image + ".json"))
    programs, checks = {}, []
    for h in ("a", "b"):
        stem = os.path.join(d, "vlen_%d" % W.vlen, "runs", "CF", "%s_%s" % (image, h))
        if not os.path.isfile(stem + ".check.json"):
            return None
        r = MR.load(stem + ".run.json")
        checks.append(MR.load(stem + ".check.json"))
        if r["simulator_sha256"] != W.sim_sha or r["git"]["inputs_dirty"]:
            errors.append("VLEN=%d %s: another simulator or uncommitted inputs" % (W.vlen, os.path.basename(stem)))
        programs[r["test"]] = dict(now=checks[-1]["verdict"], simulator=r["verdict"], rtl_asserts=r["rtl_asserts"],
                                   cases=sorted(cases_of(checks[-1])), elf_sha256=r["elf_sha256"], cycles=r["cycles"])
    row = dict(compare(pub, checks), variant="CF", programs=programs)
    row["broken"] += ["%s: simulator %s" % (t, p["simulator"]) for t, p in programs.items() if p["simulator"] not in GOOD]
    return row


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--rvv-res", required=True)
    ap.add_argument("--not-run", nargs="*", default=[], metavar="VLEN/IMAGE")
    ap.add_argument("--why", help="why the --not-run images were not run")
    ap.add_argument("--halves", metavar="DIR", help="--out of split_image.py")
    a = ap.parse_args(argv)
    known = {"%d/%s" % (n, t["name"]) for n in p2lib.VLENS for t in p2catalog.by_name([])}
    if set(a.not_run) - known or bool(a.not_run) != bool(a.why):
        ap.error("--not-run needs --why and images of the catalog: %s" % sorted(set(a.not_run) - known))
    errors, widths, split = [], {}, {}
    for n in p2lib.VLENS:
        W = MR.Width(n)
        errors += ["VLEN=%d %s: %s" % (n, v, p) for v in ("BL", "CF") for p in
                   D.V.source_problems(W, v) + D.rtl_problems(W.gen if v == "CF" else W.bl_gen)]
        widths[str(n)] = dict(simulators=dict(BL=W.bl_sim_sha, CF=W.sim_sha), boom=W.prov["boom"],
                              overlay_sha256=W.prov["overlay_sha256"],
                              suites=dict(rvv=rvv(W, a.rvv_res, errors), cacheflex=cacheflex(W, errors, a.not_run)))
        split.update({x: halves(W, a.halves, x.split("/")[1], errors) for x in a.not_run
                      if a.halves and x.startswith("%d/" % n)})
    rows = [(n, s, t, r) for n, w in widths.items() for s, d in w["suites"].items() for t, r in d.items()]
    broken = [(n, s, t, b) for n, s, t, r in rows +
              [(x.split("/")[0], "halves", x.split("/")[1], r) for x, r in split.items() if r] for b in r["broken"]]
    doc = dict(schema="cacheflex-opv-regression/1", verdict="FAIL" if broken or errors else "PASS",
               images=len(rows), cases=sum(r["cases"] for *_, r in rows), broken=len(broken),
               fixed=dict(collections.Counter("%s/%s" % (s, t) for _, s, t, r in rows for _ in r["fixed"])),
               not_run=[dict(vlen=int(x.split("/")[0]), image=x.split("/")[1], reason=a.why, halves=split.get(x))
                        for x in a.not_run],
               errors=errors, widths=widths)
    p2lib.write_json(os.path.join(MR.RES_ROOT, "opv_decode", "regression.json"), doc)
    for e in errors:
        print("[opv_regression] ERROR " + e, file=sys.stderr)
    for b in broken:
        print("[opv_regression] BROKEN VLEN=%s %s %s: %s" % b)
    print("[opv_regression] %s: %s" % (doc["verdict"], json.dumps(dict(
        {k: doc[k] for k in ("images", "cases", "broken", "fixed")}, not_run=a.not_run))))
    return 2 if errors else 1 if broken else 0


if __name__ == "__main__":
    sys.exit(main())
