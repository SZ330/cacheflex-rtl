#!/usr/bin/env python3
"""Aggregate the per-width Phase-1 receipts into
results/phase1/bl_qualification_summary.json, results/phase1/readiness_matrix.json
and results/phase1/bl_qualification_report.md, then run check_results.py on the tree.

  make_report.py [--allow-partial] [--res DIR]

Completeness and receipt binding (VERIFICATION_SPEC section 6, owner rulings
SPE-149/150): the summary, readiness matrix and report account for every
required cell (check_results.CELLS: build, full RVV, core subset and every test,
at every width) with an explicit status, NOT_RUN where no receipt exists (e.g. a
width invalidated for a rerun), and record the path and SHA-256 of every source
receipt they were generated from (source_receipts; the report lists them all).
check_results.py rejects them if a cell is missing or a source is missing or
differs; it rebuilds the summary and matrix from the receipts (aggregates) and
compares every field, and re-renders the report (render) from the checked summary,
matrix and receipts: any edited status, field or line is a problem. Exit status is
check_results.py's.
"""
import argparse
import collections
import datetime
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from make_receipts import (BASELINE_GAPS, COUNTERS_NOTE, G1_STATUS, KNOWN_BL_GAPS, SYS22_EXCEPTION,  # noqa: E402
                           TIER_RULE, IMAGE_PROVENANCE, TIMEOUT_POLICY)
from run_suite import ALL_TESTS, RES_ROOT, ROOT, WIDTHS, remove_aggregates, sha256  # noqa: E402
import check_results  # noqa: E402
from check_results import CELL_FILES, CELLS, RES_REL, STATUSES  # noqa: E402


class Sources(dict):
    """results/phase1/... path -> SHA-256 of every file the aggregates are generated from."""
    def __init__(self, res):
        super().__init__()
        self.res = res

    def rel(self, p):
        return os.path.join(RES_REL, os.path.relpath(p, self.res))

    def load(self, p):
        if not os.path.isfile(p):
            return None
        self[self.rel(p)] = sha256(p)
        return json.load(open(p))

    def listing(self):
        return [dict(path=p, sha256=h) for p, h in sorted(self.items())]


def cell_table(res, W, src):
    out = []
    for vl in WIDTHS:
        q = W[vl]["q"]
        for c in CELLS:
            p = os.path.join(res, f"vlen_{vl}", CELL_FILES[c])
            rec = src.load(p)
            x = dict(vlen=vl, cell=c, status=rec["status"] if rec else "NOT_RUN",
                     test_id=rec.get("test_id") if rec else None,
                     classification=rec.get("classification") if rec else None,
                     receipt=dict(path=src.rel(p), sha256=src.get(src.rel(p))))
            if c in ALL_TESTS:
                x["core_status"] = q["tests"][c]["core_status"] if q else "NOT_RUN"
            out.append(x)
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--allow-partial", action="store_true", help="passed to check_results.py")
    ap.add_argument("--res", default=RES_ROOT, help="results tree (default results/phase1)")
    args = ap.parse_args()
    return generate(args.res, args.allow_partial)


def load_widths(res, src=None):
    """Per-width documents render() reads (also used by check_results.py to re-render the report)."""
    src = Sources(res) if src is None else src
    W = {}
    for vl in WIDTHS:
        d = os.path.join(res, f"vlen_{vl}")
        q = src.load(os.path.join(d, "qualification.json"))
        W[vl] = dict(q=q, m=src.load(os.path.join(d, "manifest.json")),
                     b=src.load(os.path.join(d, "build_receipt.json")),
                     vstart=src.load(os.path.join(d, "verdicts", "vstart.json")) if q else None)
    return W


def generate(res, allow_partial=False):
    summary, rm, W = aggregates(res, datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"))
    remove_aggregates(res)      # no mix of old and new aggregates if this process dies while writing
    json.dump(summary, open(os.path.join(res, "bl_qualification_summary.json"), "w"), indent=1)
    json.dump(rm, open(os.path.join(res, "readiness_matrix.json"), "w"), indent=1)
    open(os.path.join(res, "bl_qualification_report.md"), "w").write(render(summary, W, rm))
    print(json.dumps({vl: (summary["widths"][str(vl)]["full_rvv"], summary["widths"][str(vl)]["core_subset"])
                      for vl in WIDTHS}))
    return check_results.main(["--res", res] + (["--allow-partial"] if allow_partial else []))


def aggregates(res, generated_utc):
    """-> (summary, readiness matrix, per-width documents), built only from the receipts under res
    (check_results.py rebuilds them to check the published ones field for field)."""
    src = Sources(res)
    W = load_widths(res, src)
    cells = cell_table(res, W, src)
    g1_open = any(not W[vl]["q"] or W[vl]["q"]["full_rvv"] != "PASS" for vl in WIDTHS)
    order = []
    for i, vl in enumerate(WIDTHS):
        q = W[vl]["q"]
        if not q:
            continue
        s = q["sys22"]
        order.append(dict(s["this_width"], **s["checks"], run_mode=s.get("run_mode"),
                          run_mode_reason=s.get("run_mode_reason")))
    summary = dict(
        task="Phase 1: independent qualification of the supplied SZ330 Ocelot BL RTL in Verilator",
        generated_utc=generated_utc,
        order=WIDTHS, g1_gate="OPEN" if g1_open else "PASS",
        g1_status=G1_STATUS if g1_open else "G1 full-RVV qualification: PASS at every width",
        tier_rule=TIER_RULE, sys22_diagnostic_exception=SYS22_EXCEPTION,
        image_provenance=IMAGE_PROVENANCE, timeout_policy=TIMEOUT_POLICY, counters_note=COUNTERS_NOTE,
        known_bl_gaps=KNOWN_BL_GAPS, baseline_gaps=BASELINE_GAPS,
        sys22_ordering=order,
        required_cells=dict(widths=WIDTHS, cells=CELLS, statuses=STATUSES, count=len(WIDTHS) * len(CELLS),
                            rule="every cell is listed with an explicit status; NOT_RUN = no receipt (not run, or "
                                 "invalidated for a rerun)"),
        cells=cells,
        widths={str(vl): (dict(full_rvv=W[vl]["q"]["full_rvv"], core_subset=W[vl]["q"]["core_subset"],
                               classification=W[vl]["q"]["classification"], build_profile=W[vl]["q"]["build_profile"],
                               config=W[vl]["q"]["config"], build_status=W[vl]["q"]["build_status"],
                               g1_full_rvv_gate="OPEN" if W[vl]["q"]["full_rvv"] != "PASS" else "PASS",
                               run_mode=W[vl]["q"]["sys22"].get("run_mode"),
                               excluded_from_core=W[vl]["q"].get("excluded_from_core"),
                               receipt_validation_errors=W[vl]["q"]["receipt_validation_errors"],
                               simulator_sha256=W[vl]["b"]["build"]["simulator_sha256"],
                               lowering_determinism=(W[vl]["b"]["build"]["lowering"].get("determinism") or {}).get(
                                   "deterministic"),
                               tests={t: {k: v for k, v in W[vl]["q"]["tests"][t].items() if k != "failures"}
                                      for t in ALL_TESTS},
                               failures={t: W[vl]["q"]["tests"][t].get("failures") for t in ALL_TESTS
                                         if W[vl]["q"]["tests"][t].get("failures")})
                          if W[vl]["q"] else dict(full_rvv="NOT_RUN", core_subset="NOT_RUN", build_status="NOT_RUN",
                                                  g1_full_rvv_gate="OPEN",
                                                  tests={t: dict(full_status="NOT_RUN", core_status="NOT_RUN")
                                                         for t in ALL_TESTS}))
                for vl in WIDTHS},
        source_revisions=next((W[vl]["m"]["source_revisions"] for vl in WIDTHS if W[vl]["m"]), None),
        source_receipts=src.listing(),
    )
    rm = readiness(W)
    rm["source_receipts"] = src.listing()
    return summary, rm, W


# ---------------------------------------------------------------------------
def per_width(W, fn):
    """Every width, NOT_RUN where it has no receipts (never omitted)."""
    return {str(vl): fn(vl, W[vl]["q"]) if W[vl]["q"] else dict(core="NOT_RUN", full_rvv="NOT_RUN", gaps=[])
            for vl in WIDTHS}


def readiness(W):
    """Phase-1 evidence for the MICROARCH_HW_SPEC.md section 5 rows this phase owns (same answer/level
    vocabulary as contracts/readiness_matrix.json; that file is Phase-0 owned and is not edited here)."""
    def tests_ok(q, ts, key="core_status"):
        # an ext-only test (arith_div, core_status N/A) has no core checks
        return all(q["tests"][t][key] == "PASS" or (key == "core_status" and q["tests"][t][key] == "N/A")
                   for t in ts)

    def row(rid, title, ts, gaps_fn, notes=""):
        per = per_width(W, lambda vl, q: dict(core=("PASS" if tests_ok(q, ts) else "FAIL"),
                                              full_rvv=("PASS" if tests_ok(q, ts, "full_status") else "FAIL"),
                                              gaps=gaps_fn(vl, q)))
        def answer(key):
            vals = [v[key] for v in per.values()]
            return "YES" if all(x == "PASS" for x in vals) else ("NO" if "FAIL" in vals else "UNKNOWN")
        all_full, all_core = answer("full_rvv") == "YES", answer("core") == "YES"
        not_run = [vl for vl, v in per.items() if v["full_rvv"] == "NOT_RUN"]
        return dict(id=rid, title=title, answer=answer("full_rvv"), core_subset_answer=answer("core"),
                    level="RTL_SIM_READY" if all_full else "NOT_EVALUATED",
                    core_subset_level="RTL_SIM_READY" if all_core else "NOT_EVALUATED",
                    level_note=None if all_full else
                    (f"NOT_RUN at VLEN {', '.join(not_run)}; " if not_run else
                     "evaluated in RTL simulation at every width; ") +
                    "the full-RVV answer is not YES (G1 open), so no readiness level is claimed",
                    tests=ts, per_width=per,
                    evidence=[f"results/phase1/vlen_{vl}/manifest.json" for vl in WIDTHS if W[vl]["q"]],
                    notes=notes)

    def gaps(ts):
        def f(vl, q):
            out = []
            for t in ts:
                fs = q["tests"][t].get("failures") or []
                c = collections.Counter(f"{x['tier']}:{x['mode']}" for x in fs)
                if c:
                    out.append(f"{t}: " + ", ".join(f"{n} {k}" for k, n in sorted(c.items())))
            return out
        return f

    rows = [
        row("CPU-01", "RV64 base (scalar smoke, CSRs, precise scalar traps)", ["scalar"], gaps(["scalar"]),
            "S-mode/Sv39 not exercised in Phase 1 (bare-metal M-mode)"),
        row("CPU-02", "Full RVV + FP16 arithmetic verified against oracle",
            ["vcfg", "traps", "arith_int", "arith_div", "arith_fp", "vmem", "vload_lmul8", "vlse_directed"],
            gaps(["traps", "arith_int", "arith_div", "arith_fp", "vmem", "vload_lmul8", "vlse_directed", "vstart"]),
            "answer = full RVV; core_subset_answer = kernel-required subset (FUNCTIONAL_SUBSET); vstart != 0 "
            "store restart is a full-RVV gap (diagnostic probe)"),
        row("CPU-03", "Elaboration & datapath scaling across VLEN 128 -> 2048", ["vcfg"], gaps(["vcfg"]),
            "all five supplied configs elaborate, build and report vlenb == VLEN/8"),
        row("CPU-04", "Tails/masks/stripmining at all widths", ["arith_int", "arith_fp", "strip"],
            gaps(["arith_int", "arith_fp", "strip"])),
        row("CPU-14", "Revalidated 128 -> 2048 end-to-end RVV/FP16/multi-beat execution",
            ["arith_fp", "strip", "vmem", "vload_lmul8", "vlse_directed"],
            gaps(["arith_fp", "strip", "vmem", "vload_lmul8", "vlse_directed"])),
    ]
    g1_open = any(not W[vl]["q"] or W[vl]["q"]["full_rvv"] != "PASS" for vl in WIDTHS)
    return dict(matrix_version=1, phase="Phase 1 (supplied BL RTL simulation, Verilator 5.026)",
                spec="MICROARCH_HW_SPEC.md section 5 rows CPU-01..04, CPU-14; SPEC.md G1",
                answers=["YES", "NO", "UNKNOWN"], widths=WIDTHS,
                rule="answer = full RVV at every width (governs G1): YES only if PASS at all five widths, NO if "
                     "any width FAILs, else UNKNOWN (a width NOT_RUN); level RTL_SIM_READY only when that answer "
                     "is YES; core_subset_answer/core_subset_level = 100% core at every width (does not close G1)",
                g1_gate="OPEN" if g1_open else "PASS", g1_status=G1_STATUS if g1_open else "PASS", items=rows,
                known_bl_gaps=KNOWN_BL_GAPS, tier_rule=TIER_RULE, sys22_diagnostic_exception=SYS22_EXCEPTION)


# ---------------------------------------------------------------------------
def render(S, W, rm):
    L = []
    a = L.append
    src = S.get("source_revisions") or {}
    a("# Phase 1: BL (SZ330 Ocelot) RVV qualification in Verilator\n")
    a(f"Generated {S['generated_utc']} by `experiments/phase1_bl_qual/scripts/make_report.py` from the per-width "
      "receipts.\n")
    a(f"Sources: parent `{src.get('parent')}` (commit the runs used), Chipyard `{src.get('chipyard')}`, Ocelot "
      f"(nested `generators/boom`) `{src.get('ocelot')}`. No Chipyard, BOOM or Ocelot source was modified.\n")
    a("## Verdicts\n")
    a("Each width has two verdicts:\n")
    fails = [str(vl) for vl in WIDTHS if not W[vl]["q"] or W[vl]["q"]["full_rvv"] != "PASS"]
    a("- **Full RVV (G1 / CPU-02 / TT-03|TT-04)**, in `vlen_N/manifest.json`. It passes only if every core "
      "*and* ext check passes. " +
      (f"It is **not PASS at VLEN {', '.join(fails)}** "
       f"({'every width' if len(fails) == len(WIDTHS) else 'see the table'}), and the "
       f"**G1 full-RVV qualification gate is {S['g1_gate']}**." if fails else
       "It is PASS at every width."))
    a("- **Core subset**, in `vlen_N/core_subset.json`. It passes only if 100% of the kernel-required core "
      "checks pass, and every excluded (ext) check is reconciled to a baseline gap with causal evidence "
      "(`qualification.excluded_from_core`). It is classified `FUNCTIONAL_SUBSET` at 512–2048 and "
      "`DIAGNOSTIC_BRINGUP` at 128/256, because the RESULT_SCHEMA validator requires that class for 128/256 "
      "runs (SYS-23). It does **not** close G1 and does not mark CPU-02 full RVV PASS while any ext or "
      "full-RVV check fails.\n")
    a("Kernel-required core subset (owner answer to the tiering question, per binding rulings "
      "SPE-113..116 and SPE-134..137): `vsetvli`/`vsetvl`, runtime `vlenb`, FP16 arithmetic and FMA against the "
      "oracle, unit-stride, strided, indexed, segment and fault-only-first loads and stores, masks, tails, LMUL, "
      "stripmining, `vstart` CSR behavior (core `traps#5`: `vredsum.vs` with `vstart=1` traps precisely with "
      "`vstart` preserved; every trap records `vstart`), `vl == 0`, vector LSU backpressure and precise vector "
      "traps. Ext "
      "checks are the non-kernel-required edge cases listed in the tiering rule below (misaligned `vle32` among "
      "them), and every failing ext check is recorded as an open blocker with causal evidence. The "
      "`vstart ≠ 0` restart probes remain diagnostic, as the task and SPE-113..116 specify; full `vstart ≠ 0` "
      "support is a G3 requirement.\n")
    a(f"**G1:** {S['g1_status']}.\n")
    a("| VLEN | vlenb | build profile (config) | build | full RVV | core subset | core checks | ext checks | "
      "vstart≠0 probe | suite run (UTC) |")
    a("|---:|---:|---|---|---|---|---|---|---|---|")
    for vl in WIDTHS:
        q = W[vl]["q"]
        if not q:
            a(f"| {vl} | {vl // 8} | — | NOT_RUN | NOT_RUN | NOT_RUN | | | | |")
            continue
        cp, ct, ep, et = 0, 0, 0, 0
        for t in ALL_TESTS:
            tt = q["tests"][t]
            for key, acc in (("core", "c"), ("ext", "e")):
                s = tt.get(key) or ""
                if "/" in s and s != "n/a":
                    p, n = (int(x) for x in s.split("/"))
                    if acc == "c":
                        cp, ct = cp + p, ct + n
                    else:
                        ep, et = ep + p, et + n
        oc = q["tests"]["vstart"].get("outcome_counts") or {}
        s22 = q["sys22"]["this_width"]
        a(f"| {vl} | {vl // 8} | `{q['build_profile']}` (`{q['config']}`) | {q['build_status']} | "
          f"**{q['full_rvv']}** | **{q['core_subset']}** ({q['classification']['core_subset']}) | {cp}/{ct} | "
          f"{ep}/{et} | " + ", ".join(f"{k} {v}" for k, v in sorted(oc.items())) +
          f" | {(s22['run_started_utc'] or '')[:19]} → {(s22['run_finished_utc'] or '')[11:19]} |")
    a("")
    a(f"Tiering: {TIER_RULE}.\n")
    a(f"**SYS-22 diagnostic exception.** {SYS22_EXCEPTION}\n")
    a("Run mode per width: " + "; ".join(f"{o['vlen']}: `{o.get('run_mode')}`" for o in S["sys22_ordering"]) +
      ". A width runs only after the previous width's full-RVV receipt was written (`run_suite.py` refuses "
      "otherwise and records that receipt in `run_results.json`); a width that follows a full-RVV FAIL is "
      "diagnostic characterization only.\n")
    nr = collections.Counter(c["status"] for c in S["cells"])
    a(f"Cells: {len(S['cells'])} of {S['required_cells']['count']} required (every width × build, full RVV, core "
      "subset and each test), " + ", ".join(f"{n} {k}" for k, n in sorted(nr.items())) +
      ". Every cell's receipt path and SHA-256, and every other source this report was generated from, are listed "
      "in *Cells and source receipts* at the end; `experiments/phase1_bl_qual/scripts/check_results.py` rejects "
      "the tree if a cell is missing or a source is missing or differs.\n")
    a("### Baseline gaps excluded from the core subset (reconciliation)\n")
    a("Failing / total ext-tier checks per gap and width. Every ext check maps to exactly one gap; "
      "`qualification.excluded_from_core` in each `core_subset.json` lists the failing checks, evidence files "
      "(with SHA-256) and the RTL assertions observed.\n")
    a("| gap | excluded checks | " + " | ".join(str(vl) for vl in WIDTHS) + " | causal evidence | RTL site |")
    a("|---|---|" + "---|" * len(WIDTHS) + "---|---|")
    for g in BASELINE_GAPS:
        cells = []
        for vl in WIDTHS:
            ex = (W[vl]["q"] or {}).get("excluded_from_core") or {}
            row = next((x for x in ex.get("gaps", []) if x["id"] == g["id"]), None)
            cells.append(f"{row['ext_failed']}/{row['ext_checks']}" if row else "—")
        a(f"| {g['id']} | {g['excluded']} | " + " | ".join(cells) + f" | {g['trigger']} | {g['rtl_site']} |")
    unc = {vl: (W[vl]["q"] or {}).get("excluded_from_core", {}).get("unclassified") for vl in WIDTHS}
    a("\nUnclassified ext checks: " + ("none" if not any(unc.values()) else
                                        "; ".join(f"{vl}: {len(u)}" for vl, u in unc.items() if u)) + ".\n")
    a("### Per-test verdicts (full RVV / core)\n")
    a("| test | " + " | ".join(str(vl) for vl in WIDTHS) + " |")
    a("|---|" + "---|" * len(WIDTHS))
    for t in ALL_TESTS:
        cells = []
        for vl in WIDTHS:
            q = W[vl]["q"]
            if not q:
                cells.append("NOT_RUN")
                continue
            tt = q["tests"][t]
            if tt.get("diag", "n/a") != "n/a":
                cells.append(f"{tt['full_status']} / {tt['core_status']} (diag {tt['diag']} probes OK)")
            else:
                cells.append(f"{tt['full_status']} / {tt['core_status']} (core {tt.get('core')}, ext {tt.get('ext')})")
        a(f"| `{t}` | " + " | ".join(cells) + " |")
    a("")
    a("## Phase-1 readiness matrix\n")
    a("This matrix covers the MICROARCH_HW_SPEC §5 rows Phase 1 owns (`results/phase1/readiness_matrix.json`). "
      "`contracts/readiness_matrix.json` is Phase-0 owned and is not edited here.\n")
    a("| id | title | answer (full RVV, governs G1) | level | core subset | core-subset level | "
      "open gaps (per width) |")
    a("|---|---|---|---|---|---|---|")
    for r in rm["items"]:
        g = "; ".join(f"{vl}: " + " / ".join(v["gaps"]) for vl, v in r["per_width"].items() if v["gaps"]) or "none"
        a(f"| {r['id']} | {r['title']} | {r['answer']} | {r['level']} | {r['core_subset_answer']} | "
          f"{r['core_subset_level']} | {g} |")
    a("")
    a("### Known supplied-BL baseline gaps (confirmed)\n")
    for k in KNOWN_BL_GAPS:
        a(f"- **{k['id']}** (tier `{k['tier']}`): {k['gap']}. {k['policy']}. Evidence: {', '.join(k['evidence'])}.")
    a("")
    a("## Full-RVV gaps (ext tier and diagnostics) per width\n")
    for vl in WIDTHS:
        q = W[vl]["q"]
        if not q:
            continue
        a(f"### VLEN={vl}\n")
        any_ = False
        for t in ALL_TESTS:
            fs = q["tests"][t].get("failures") or []
            if not fs:
                continue
            any_ = True
            if t == "vstart":
                c = collections.Counter((f["desc"].split()[0], f["mode"]) for f in fs)
                a(f"- `vstart` (diagnostic): " + ", ".join(f"{k[0]} {k[1]} ×{n}" for k, n in sorted(c.items())))
                continue
            for f in fs[:40]:
                a(f"- `{t}` #{f['id']} [{f['tier']}, {f['mode']}] {f['desc']}: {f['error']}")
            if len(fs) > 40:
                a(f"- `{t}`: … {len(fs) - 40} more in `vlen_{vl}/receipts/{t}.json`")
        asserts = sorted({x for t in ALL_TESTS for x in (q["tests"][t].get("rtl_asserts") or [])})
        for x in asserts:
            a(f"- RTL assertion fired: `{x}`")
        if not any_ and not asserts:
            a("None.")
        a("")
    a(DIV_NOTE)
    a(LMUL8_NOTE)
    a(VLSE_NOTE)
    a("## SYS-22 ordering evidence\n")
    a("| VLEN | build started | simulator compiled | last build change | suite run started | suite run finished | "
      "build after previous build | run after previous run | previous receipt captured first | run mode |")
    a("|---:|---|---|---|---|---|---|---|---|---|")
    for o in S["sys22_ordering"]:
        a(f"| {o['vlen']} | {o['build_started_utc']} | {o['build_compiled_utc']} | {o['build_last_change_utc']} | "
          f"{(o['run_started_utc'] or '')[:19]} | {(o['run_finished_utc'] or '')[:19]} | "
          f"{o.get('build_after_previous_build', '—')} | {o.get('run_after_previous_run', '—')} | "
          f"{o.get('previous_width_receipt_captured_before_run', '—')} | {o.get('run_mode')} |")
    a("")
    a("The per-stage rule (owner ruling) is that width N+1 may be built once width N's build passes, and N+1's "
      "suite runs only after N's run has completed, with N's full failure receipt captured. `run_suite.py` "
      "refuses to start width N until width N−1's `run_results.json` records a finished run and a status for "
      "every test and its `manifest.json` exists; it records that receipt's SHA-256 and status as "
      "`previous_width_receipt`.\n")
    a(RUN_NOTES)
    a("## Build, lowering and determinism\n")
    a("| VLEN | elab s | verilog s | verilate s | compile s | simulator SHA-256 | firtool re-run deterministic | "
      "re-emitted files identical to build |")
    a("|---:|---:|---:|---:|---:|---|---|---|")
    for vl in WIDTHS:
        b = W[vl]["b"]
        if not b:
            continue
        st = b["execution"]["stages"]
        det = b["build"]["lowering"].get("determinism") or {}
        vb = det.get("vs_build") or {}
        a(f"| {vl} | {st.get('elab', {}).get('seconds')} | {st.get('verilog', {}).get('seconds')} | "
          f"{st.get('verilate', {}).get('seconds')} | {st.get('compile', {}).get('seconds')} | "
          f"`{b['build']['simulator_sha256'][:16]}…` | {det.get('deterministic', 'not run')} | "
          f"{vb.get('identical')}/{vb.get('compared')} |")
    a("")
    b0 = next((W[vl]["b"] for vl in WIDTHS if W[vl]["b"]), None)
    if b0:
        lo = b0["build"]["lowering"]
        a("Lowering path (also recorded in every `manifest.json` → `lowering`):\n")
        for i, s in enumerate(lo["path"], 1):
            a(f"{i}. {s}")
        a("")
        a(f"Shim `{lo['shim']['path']}` sha256 `{lo['shim']['sha256']}`; annotation fixer sha256 "
          f"`{lo['anno_fix']['sha256']}`; `{lo['firtool']['version']}` sha256 `{lo['firtool']['sha256']}`.")
        a(f"Synthesizability ({lo['synthesizability'].get('evidence_level', 'lint_elaboration_only')}, not "
          f"fpga_synthesis): {'. '.join(lo['synthesizability']['evidence'])}. Limits: "
          f"{lo['synthesizability']['limits']}.\n")
        a("Elaboration at 256 and above reuses the Chipyard classes that sbt compiled during the first "
          "(VLEN=128) build, so 128's elab time includes that Scala compile. Sources other than the harness "
          "were not rebuilt for this rerun; the simulators are the ones the build receipts hash.\n")
    a("## vstart ≠ 0 diagnostic probe\n")
    a("| VLEN | kind | < 32 B: OK / CORRUPT / HANG | ≥ 32 B: OK / CORRUPT / HANG |")
    a("|---:|---|---|---|")
    for vl in WIDTHS:
        v = W[vl]["vstart"]
        if not v:
            continue
        c = collections.Counter((p["kind"], p["ge32B"], p["outcome"]) for p in v.get("probes", []))
        for kind in ("vse", "vse_m", "vle", "vadd"):
            cell = lambda ge: " / ".join(str(c[(kind, ge, o)]) for o in ("OK", "CORRUPT", "HANG"))  # noqa: E731
            a(f"| {vl} | {kind} | {cell(False)} | {cell(True)} |")
    a("")
    a("Full probe lists are in `bl_qualification_summary.json` → `widths.N.failures.vstart` and in "
      "`vlen_N/verdicts/vstart.json`.\n")
    a(METHOD)
    a("## Cells and source receipts\n")
    a("Every required cell with its explicit status (`NOT_RUN` = no receipt) and the receipt it was read from:\n")
    a("| VLEN | cell | status | core | receipt | SHA-256 |")
    a("|---:|---|---|---|---|---|")
    for c in S["cells"]:
        a(f"| {c['vlen']} | `{c['cell']}` | {c['status']} | {c.get('core_status', '')} | `{c['receipt']['path']}` | "
          f"`{c['receipt']['sha256'] or '—'}` |")
    cell_paths = {c["receipt"]["path"] for c in S["cells"]}
    a("\nOther sources:\n")
    for s in S["source_receipts"]:
        if s["path"] not in cell_paths:
            a(f"- `{s['path']}` `{s['sha256']}`")
    return "\n".join(L) + "\n"


RUN_NOTES = """Run notes:

- Builds: the simulators come from the original ascending-order builds. The timestamps above are taken
  from each width's `build_timing.json`; later harness relinks appear in `build_receipt.json` →
  `build.stage_history`. The simulator hashes in the build receipts are the ones every run record names.
- Runs: all five widths were rerun in ascending order with the binding-checked runner (oracle exit code,
  per-launch image/ELF hashes, verdict-to-dump binding; parent commit in each `run_results.json`), because
  the earlier run records did not carry that evidence. `qualify_all.sh` ran 128 → 1024 in one job and 2048
  in a second job after 1024's receipts were written; each width cleared its previous outputs first.
- Consistency and rerun hygiene (owner rulings SPE-149/150): a snapshot of the tree taken while 1024 was
  being rerun held a stale 1024 `core_subset.json` (whose build receipt, run record and test receipts had
  already been cleared) and the pre-rerun summary and report. Now, before a width is rerun or its receipts
  are rewritten, `run_suite.invalidate()` removes, in this order, this summary, the readiness matrix and this
  report, then that width's receipts and the receipt-derived files under its `logs/` (assertion summaries,
  build-log copies, DTS; also on a partial `--tests` rerun), and its run records for a full rerun, then the
  receipts and run records
  of every wider width (their SYS-22 record names that width's receipt). The aggregates are then republished
  at once with those cells `NOT_RUN`, so a mid-run tree never omits a cell or claims a stale one. Build
  products and immutable `out/<date>/<run_id>/` archives are never touched. `check_results.py` rejects any
  receipt whose artifacts are missing or whose hashes differ, any aggregate that omits a required cell,
  misreports a cell's status, or records a source receipt that is missing or changed, and any non-ascending
  set of widths. `qualification.json` was bound to its source receipts in place
  (`make_receipts.py --rebind-only`), without rewriting any receipt.
- Rebuilds and refused reruns: `build_sim.sh` and `build_tests.sh` invalidate the same way before they
  rebuild a width's simulator or test images (a simulator rebuild also drops that width's firtool
  determinism report), and `qualify_width.sh` runs the SYS-22 order check (`run_suite.py
  --order-check-only`) before it invalidates anything, so a refused rerun leaves the tree as it was.
  `make_receipts.py` opens the width's build cache and run record before it removes anything (a missing
  input, or a run record made after another previous-width `manifest.json` than the current one, refuses
  the reissue and leaves every receipt in place); it then removes these aggregates, every wider width's
  receipts and run records (they name this width's `manifest.json`) and the width's own receipts before
  writing any (an aborted reissue removes its partial receipts and publishes no aggregates).
  `firtool_recheck.py` rewrites a determinism report only after removing the receipts that hash it (the
  width's receipts, every wider width's receipts and run records) and these aggregates. Every removal
  runs widest width first and removes a file only after the files that name it, so a process killed at
  any point leaves no receipt bound to a removed one. A run on another simulator, or one that read the
  wrong `vlenb`, is FAIL in its receipt and in the width's full-RVV and core verdicts.
  `check_results.py` rebuilds the summary and readiness matrix from the receipts and compares every
  field, and re-renders this report and rejects any line that differs, so no status here can disagree
  with its receipt.
- Immutable archives: each width's completed run (its receipts, run records, verdicts, logs and the raw
  result dumps) is copied once into `out/<date>/<run_id>/<profile>/` with `SHA256SUMS`
  (`archive_run.py`, called by `qualify_width.sh`; files read-only, never modified or removed by a
  rerun). The archives of the runs reported here were written from these receipts after the runs;
  `out/` is git-ignored and host-local.
- Chipyard pin: every build and run used `3rdparty/chipyard` at `0e7b0247` (`tools/cde` at `384c06b`),
  and the receipts record those revisions. The coordinator once auto-committed sbt build output under the
  read-only `tools/cde/target/` to the submodule task branches; that was reverted and the task branches
  were moved back to the pins (tree-identical), like every other submodule's task branch. The parent's
  chipyard gitlink is the `contracts/source_lock.json` pin `0e7b0247` (BUILD_REPRO_SPEC section 1, TT-01).
"""


DIV_NOTE = """### Integer divide (`arith_div`, ext): failure modes

`vdiv*`/`vrem*` run in their own image, `arith_div` (test id 11), so a divider hang cannot touch a core run.
The watchdogs are the same as for every test: BOOM's `Pipeline has hung` assertion (`core.scala:1479`, 8192
idle cycles) and the harness's `+stall`/`+max-cycles` limits. The harness then re-launches the image past
the hung case. Each case's mode (`wrong_result` or `hang`) is listed above and recorded in
`vlen_N/receipts/arith_div.json` → `qualification.failures`.
"""


LMUL8_NOTE = """### Root cause: unit-stride load into the upper registers of an LMUL=8 group (ext)

This was found by vmem case 10 at VLEN=1024 (`vle16.v` e16 m8 vl=512, source 2 B past a 64 B line): the
first 6 B of v13–v15 kept their previous contents. The directed check `vload_lmul8` (`tests/diag_lmul8.c`)
isolates it:

- It is on the load side. Per-register `vse8.v` readback shows the same bytes as `vs8r.v`.
- The trigger is a base address that is not 8-byte aligned. Line offset 2 fails; offsets 0, 8 and 64 are
  clean.
- It needs LMUL=8 with vl > 256. The registers whose first element index is ≥ 320 lose their first
  `8 − (base mod 8)` bytes, which keep their old value. vl = VLMAX−1 behaves like VLMAX. An e8 m4 group with
  vl = 512 is clean.
- Per the owner ruling, LMUL=8 with vl > 256 is ext. These records stay full-RVV failures, while every core
  record (LMUL ≤ 4, or LMUL=8 with vl ≤ 256) must pass.
- The RTL location (Ocelot OVI load data/sequence path) is still open and is Phase-2 work.
"""


VLSE_NOTE = """### Root cause: strided loads with a negative stride (ext)

This was found by vmem case 34 at VLEN=2048 (`vlse8.v` vl=256, stride −2). The directed check
`vlse_directed` (`tests/diag_vlse.c`) runs each target after a stride-64 "prime" load:

- With a negative stride of magnitude ≥ 32 B, every element (or all but one or two) reads zero, at every
  width, for e8 at −32/−63/−64/−65/−128 and for e16/e32/e64 at −64.
- With small negative strides, the elements more than about 256 B below the base read wrong data. That
  data is zeros, the preceding prime load's data at the same index, or other values (`vlse_directed`
  receipts split each record into these three classes). At 128–512, e8 m1 at strides −1/−2/−4 never spans
  that far.
- Positive strides, the stride-64 primes and the suite's strided stores are clean.
- Per the owner ruling, negative-stride strided accesses are ext.
- The RTL location (negative-stride address/sequence handling in the Ocelot VGen/OVI strided-load path) is
  still open and is Phase-2 work.
"""


METHOD = """## Method

**Build** (`scripts/build_sim.sh <vlen>`) uses the unmodified Chipyard `sims/verilator` make targets
(`-j1`, because host GNU make 4.2.1 lacks grouped targets) with `ENABLE_CUSTOM_FIRRTL_PASS=1`, then the host
firtool-1.99.1 through the logged shim. Verilator 5.026 runs with `--no-timing` and `-Wno-ENUMVALUE`.
Server-safety caps: `make -j8`, `SBT_OPTS=-Xmx8g -Xss8m`, at most 8 concurrent simulations, TMPDIR on /data2.
The firtool determinism re-check (`scripts/firtool_recheck.py`) is pinned to one CPU.

**Harness** (`harness/`). fesvr is absent on this host, so a minimal TSI host (`p1_tsi.cc`, testchipip
SerialAdapter protocol) replaces the Chipyard TSI/DTM C++. It:
- starts hart 0 via CLINT MSIP and serves the tohost/fromhost mailbox over TSI;
- runs the cycle watchdogs;
- dumps the program's result buffer coherently over TSI after exit, a hang, or an assertion storm.

RTL assertions are enabled (`--assert`) and each failure is attributed to the running case through the
progress word.
""" + IMAGE_PROVENANCE + "\n\n" + TIMEOUT_POLICY + """.

**Tests** (`tests/`, `scripts/gen_tests.py`, seed 0xCAFEF1E5 ^ VLEN) are built with GCC 13.2.0
`-march=rv64imafdv -mabi=lp64d` (MICROARCH_HW_SPEC §1: no zvfh/zfhmin/zfh). Vector FP16 is issued as
SEW=16 V encodings on `uint16_t` data with NaN-boxed `.vf` scalars, and `build_tests.sh` rejects any image
that contains scalar FP16 instructions. The suite is:

| test | id | contents |
|---|---:|---|
| `scalar` | 1 | scalar smoke (TT-02) |
| `vcfg` | 2 | vlenb, vsetvl rules |
| `traps` | 3 | precise vector traps |
| `arith_int` | 4 | integer arithmetic, SEW 8..64, LMUL mf2..m4, masks, vta/vma, permutes |
| `arith_fp` | 5 | FP16/32/64 arithmetic, FMA, div/sqrt |
| `strip` | 6 | stripmining, vl = 0 |
| `vmem` | 7 | unit/strided/indexed/segment/whole-register/mask memory forms, backpressure kernels |
| `vstart` | 8 | vstart ≠ 0 probe matrix (diagnostic) |
| `vload_lmul8` | 9 | directed check |
| `vlse_directed` | 10 | directed check |
| `arith_div` | 11 | ext tier |

**Oracle** (`scripts/oracle.py`, `oracle_hand.py`, `p1lib.py`, `diag_*.py`) is an independent Python model.
FP uses exact rational arithmetic with a single IEEE-754 RNE rounding, and results are compared bit-exactly
(policy `exact_bitwise`: atol = rtol = 0). Tail- or mask-agnostic elements accept "undisturbed or all-ones".

**Receipts** (RESULT_SCHEMA 1.0.0) are written under `results/phase1/vlen_N/`:
- `manifest.json` (full RVV) and `core_subset.json`;
- `build_receipt.json` (`build_only`);
- `receipts/<test>.json` (`rtl_sim`, `bare_metal`).

Each is validated by `contracts/cfcontracts` (schema and registry rules, artifact hashes on disk). The
supplied BL RTL has no CacheFlex SPM/LSQ hardware or counters; `spm_reads`, `spm_writes` and
`spm_bridge_ops` are integer 0 as RESULT_SCHEMA requires for BL variants (note in
`measurements.counters_note`).

**Run/receipt binding.** Each launch records the SHA-256 of the image and ELF it loaded. The runner deletes any
previous verdict before the oracle runs and treats a non-zero oracle exit, a missing verdict, or a verdict
computed from other dumps as FAIL. Receipts take every hash from the run record and are FAIL if it no longer
matches the current manifest, the files on disk, the dumps or the verdict (`workload.binding_errors`).

Reproduce, in ascending order, with the standard entry point `make rtl-bl-N` for N = 128 256 512 1024 2048
(`scripts/run_rtl.sh bl N` → `scripts/flows/rtl_bl.sh N <profile>`: SYS-22 order check, then
`experiments/phase1_bl_qual/scripts/build_sim.sh N`, then `qualify_width.sh N`, which writes the receipts,
republishes this report and archives the run; exit 0 only for a full-RVV PASS). Check the tree with
`python3 experiments/phase1_bl_qual/scripts/check_results.py --gates` (also run by `scripts/check_rtl.sh`).
Re-validate with `python3 contracts/validate_receipt.py results/phase1/vlen_*/manifest.json
results/phase1/vlen_*/core_subset.json results/phase1/vlen_*/build_receipt.json results/phase1/vlen_*/receipts/*.json`.
"""


if __name__ == "__main__":
    sys.exit(main())
