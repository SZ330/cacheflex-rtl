#!/usr/bin/env python3
"""Determinism evidence for the firtool lowering (owner ruling 3).

  firtool_recheck.py --vlen N [--cpu C] [--out $P1_OUT] [--res results/phase1]   (source env.sh first)

Re-runs the build's exact firtool step twice, through the same shim
(scripts/bin/firtool) and with the same Chipyard common.mk options, on copies of
the build's Low-FIRRTL input and annotations in a scratch directory. The two
hierarchy-annotation output filenames are pointed into the scratch directory so
the build products are never touched. Pinned to one CPU (taskset): the server
job cap stays intact and the result does not depend on MLIR threading.

Writes results/phase1/vlen_N/firtool_determinism.json:
  deterministic  - run 1 and run 2 emit byte-identical trees (SV, mems.conf,
                   hierarchy JSON)
  vs_build       - each re-emitted file compared with the build's
                   gen-collateral file of the same name (Chipyard's later
                   uniquify step rewrites some files in place; listed)

Rerun hygiene (SPE-150): the report is a hashed artifact of vlen_N/build_receipt.json,
which vlen_N/manifest.json binds and the wider widths' SYS-22 records name. Once the
inputs are found, and before firtool runs, run_suite.invalidate removes width N's
receipts, every wider width's receipts and run records, and the parent aggregates
(width N's run records, build products and out/ archives are kept); reissue them
with make_receipts.py --vlen N, then rerun the wider widths in order. Missing inputs
refuse the recheck (exit 2) with nothing removed.
"""
import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from run_suite import CONFIGS, RES_ROOT, ROOT, WIDTHS, invalidate, sha256  # noqa: E402

FIRTOOL = "/workspace/local_tools/firtool-1.99.1/bin/firtool"
# Chipyard common.mk (pinned 0e7b024) firtool recipe; MFC_LOWERING_OPTIONS as set by common.mk for the
# ENABLE_CUSTOM_FIRRTL_PASS flow (identical to the argv the shim logged for the VLEN=1024/2048 builds).
LOWERING = ("emittedLineLength=2048,noAlwaysComb,disallowLocalVariables,verifLabels,"
            "locationInfoStyle=wrapInAtSquareBracket")


def tree(d):
    files = sorted(os.path.relpath(os.path.join(r, f), d) for r, _, fs in os.walk(d) for f in fs)
    h = hashlib.sha256()
    shas = {}
    for f in files:
        shas[f] = sha256(os.path.join(d, f))
        h.update(f.encode() + b"\0" + shas[f].encode() + b"\n")
    return h.hexdigest(), shas


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--vlen", type=int, required=True, choices=WIDTHS)
    ap.add_argument("--cpu", default="0")
    ap.add_argument("--keep", action="store_true")
    ap.add_argument("--out", default=os.environ.get("P1_OUT"))
    ap.add_argument("--res", default=RES_ROOT, help="results tree (default results/phase1)")
    a = ap.parse_args(argv)
    cfg = CONFIGS[a.vlen]
    long = f"chipyard.TestHarness.{cfg}"
    w = os.path.join(a.out or "", f"vlen_{a.vlen}")
    gen = os.path.join(w, "generated-src", long)
    shim = os.path.join(os.path.dirname(HERE), "scripts", "bin", "firtool")
    anno_src = os.path.join(gen, f"{long}.sfc.anno.json")
    missing = [p for p in (os.path.join(gen, f"{long}.sfc.fir"), anno_src, shim, FIRTOOL)
               if not a.out or not os.path.isfile(p)]
    if missing:
        print(f"[firtool_recheck] VLEN={a.vlen}: refused, nothing invalidated; missing inputs {missing}",
              file=sys.stderr)
        return 2
    gone = invalidate(a.vlen, res=a.res)
    print(f"[firtool_recheck] VLEN={a.vlen}: invalidated {len(gone)} dependent receipts/aggregates before the "
          f"recheck; reissue with make_receipts.py --vlen {a.vlen}, then rerun the wider widths in order",
          file=sys.stderr)
    scratch = os.path.join(w, "firtool_recheck")
    shutil.rmtree(scratch, ignore_errors=True)
    os.makedirs(os.path.join(scratch, "in"))
    fir = os.path.join(scratch, "in", f"{long}.sfc.fir")
    shutil.copy(os.path.join(gen, f"{long}.sfc.fir"), fir)
    annos = json.load(open(anno_src))
    runs = []
    for k in (1, 2):
        rd = os.path.join(scratch, f"run{k}")
        out = os.path.join(rd, "out")
        os.makedirs(os.path.join(out, "gen-collateral"))
        moved = []
        for x in annos:
            if "filename" in x:
                moved.append((x["filename"], os.path.join(out, os.path.basename(x["filename"]))))
        an = [dict(x, filename=os.path.join(out, os.path.basename(x["filename"]))) if "filename" in x else x
              for x in annos]
        anno = os.path.join(rd, f"{long}.sfc.anno.json")
        json.dump(an, open(anno, "w"))
        argv = ["taskset", "-c", a.cpu, shim, "--format=fir", "--dedup", "--export-module-hierarchy",
                "--emit-metadata", "--verify-each=true", "--warn-on-unprocessed-annotations",
                "--disable-annotation-classless", "--disable-annotation-unknown", "--mlir-timing",
                f"--lowering-options={LOWERING}", "--repl-seq-mem",
                f"--repl-seq-mem-file={os.path.join(out, f'{long}.mems.conf')}", "--repl-seq-mem-circuit=TestHarness",
                f"--annotation-file={anno}", "--split-verilog", "-o", os.path.join(out, "gen-collateral"), fir]
        env = dict(os.environ, P1_FIRTOOL_LOG=os.path.join(rd, "firtool_argv.log"))
        t0 = time.time()
        p = subprocess.run(argv, env=env, capture_output=True, text=True)
        dt = round(time.time() - t0, 1)
        open(os.path.join(rd, "firtool.log"), "w").write(p.stdout + p.stderr)
        if p.returncode:
            sys.exit(f"firtool run {k} failed rc={p.returncode}; see {rd}/firtool.log")
        tsha, shas = tree(out)
        runs.append(dict(run=k, seconds=dt, rc=p.returncode, tree_sha256=tsha, files=len(shas),
                         shim_log=open(os.path.join(rd, "firtool_argv.log")).read().splitlines(),
                         hierarchy_outputs_redirected=[m[0] for m in moved], _shas=shas))
    det = runs[0]["tree_sha256"] == runs[1]["tree_sha256"]
    diff12 = sorted(f for f in set(runs[0]["_shas"]) | set(runs[1]["_shas"])
                    if runs[0]["_shas"].get(f) != runs[1]["_shas"].get(f))
    # compare against the build (gen-collateral files only)
    gc = os.path.join(gen, "gen-collateral")
    same, differ, missing = 0, [], []
    for f, s in runs[0]["_shas"].items():
        if not f.startswith("gen-collateral/"):
            continue
        b = os.path.join(gc, f[len("gen-collateral/"):])
        if not os.path.exists(b):
            missing.append(f)
        elif sha256(b) == s:
            same += 1
        else:
            differ.append(f)
    for r in runs:
        r.pop("_shas")
    rep = dict(vlen=a.vlen, config=cfg, cpu_affinity=a.cpu, firtool=FIRTOOL, firtool_sha256=sha256(FIRTOOL),
               shim=os.path.relpath(shim, ROOT), shim_sha256=sha256(shim),
               fix_annos_sha256=sha256(os.path.join(os.path.dirname(shim), "p1_fix_annos.py")),
               inputs=dict(sfc_fir_sha256=sha256(fir), sfc_anno_sha256=sha256(anno_src)),
               runs=runs, deterministic=det, run1_vs_run2_differing_files=diff12[:50],
               vs_build=dict(compared=same + len(differ) + len(missing), identical=same,
                             differing=differ[:200], n_differing=len(differ), not_in_build=missing[:50],
                             note="the build's gen-collateral is post-processed in place by Chipyard "
                                  "(uniquify-module-names.py, MacroCompiler); files it rewrites differ"),
               utc=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()))
    dst = os.path.join(a.res, f"vlen_{a.vlen}", "firtool_determinism.json")
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    with open(dst + ".partial", "w") as f:
        json.dump(rep, f, indent=1)
    os.replace(dst + ".partial", dst)
    if not a.keep:
        shutil.rmtree(scratch, ignore_errors=True)
    print(json.dumps({k: rep[k] for k in ("vlen", "deterministic")} |
                     dict(seconds=[r["seconds"] for r in runs], vs_build=dict(identical=same, differ=len(differ),
                                                                            missing=len(missing)))))
    return 0 if det else 1


if __name__ == "__main__":
    sys.exit(main())
