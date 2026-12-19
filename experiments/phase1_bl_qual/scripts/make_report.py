#!/usr/bin/env python3
"""Aggregate per-width Phase-1 results into
results/phase1/bl_qualification_summary.json and bl_qualification_report.md.

  make_report.py
"""
import datetime
import json
import os

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(os.path.dirname(HERE)))
RES = os.path.join(ROOT, "results", "phase1")
WIDTHS = [128, 256, 512, 1024, 2048]
TESTS = ["scalar", "vcfg", "traps", "arith_int", "arith_fp", "strip", "vmem", "vload_lmul8", "vlse_directed",
         "vstart"]


def load(p):
    return json.load(open(p)) if os.path.exists(p) else None


def ext_failures(vlen):
    out = []
    for t in TESTS:
        v = load(os.path.join(RES, f"vlen_{vlen}", "verdicts", f"{t}.json"))
        if not v:
            continue
        for c in v.get("cases", []) or []:
            if c.get("tier") == "ext" and c.get("status") != "PASS":
                out.append(dict(test=t, id=c["id"], desc=c.get("desc"), errors=c.get("errors", [])[:2],
                                observed=c.get("observed")))
    return out


def vstart_matrix(vlen):
    v = load(os.path.join(RES, f"vlen_{vlen}", "verdicts", "vstart.json"))
    if not v:
        return None
    return v.get("probes", [])


def main():
    widths = {}
    order_ok = True
    stop_reason = None
    for vl in WIDTHS:
        q = load(os.path.join(RES, f"vlen_{vl}", "qualification.json"))
        if q is None:
            widths[vl] = dict(qualification="NOT_RUN")
            if stop_reason is None:
                stop_reason = f"VLEN={vl} not run"
            continue
        if stop_reason is not None:
            order_ok = False
        widths[vl] = q
        widths[vl]["ext_failures"] = ext_failures(vl)
        # SYS-22: advance only past a width that passed or whose exact failure is captured (every failing
        # gating test lists its failing cases with evidence)
        uncaptured = [t for t, tt in q.get("tests", {}).items()
                      if tt.get("gating") and tt.get("status") != "PASS" and not tt.get("gate_failures")]
        if q["qualification"] != "PASS" and uncaptured and stop_reason is None:
            stop_reason = f"VLEN={vl} qualification {q['qualification']} without captured failure: {uncaptured}"
    trap_scalar = {}
    for vl in WIDTHS:
        s = load(os.path.join(RES, f"vlen_{vl}", "verdicts", "scalar.json"))
        if s:
            trap_scalar[vl] = dict(zfhmin_absent=s.get("zfhmin_absent"), zfhmin_probes=s.get("zfhmin_probes"))
    summary = dict(
        task="Phase 1: independent BL (SZ330 Ocelot/Chipyard) RVV qualification in Verilator",
        generated_utc=datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds"),
        order=WIDTHS, ascending_order_respected=order_ok,
        widths={str(k): {kk: vv for kk, vv in v.items() if kk not in ("source_revisions",)}
                for k, v in widths.items()},
        source_revisions=next((v.get("source_revisions") for v in widths.values() if v.get("source_revisions")),
                              None),
        zfhmin=trap_scalar,
        vstart_probes={str(vl): vstart_matrix(vl) for vl in WIDTHS if vstart_matrix(vl) is not None},
    )
    json.dump(summary, open(os.path.join(RES, "bl_qualification_summary.json"), "w"), indent=1)
    open(os.path.join(RES, "bl_qualification_report.md"), "w").write(render(summary, widths))
    print(json.dumps({vl: widths[vl].get("qualification") for vl in WIDTHS}))


def render(summary, widths):
    L = []
    a = L.append
    a("# Phase 1 — BL (SZ330 Ocelot) RVV qualification in Verilator\n")
    a(f"Generated {summary['generated_utc']} by `experiments/phase1_bl_qual/scripts/make_report.py`.\n")
    src = summary.get("source_revisions") or {}
    a("Sources: parent `{}`, Chipyard `{}`, Ocelot (nested `generators/boom`) `{}` — no Chipyard/Ocelot "
      "source modified.\n".format(src.get("parent"), src.get("chipyard"), src.get("ocelot_nested_generators_boom")))
    a("## Per-width verdicts (ascending order, SYS-22)\n")
    a("| VLEN | vlenb | config | build | " + " | ".join(TESTS) + " | qualification |")
    a("|---:|---:|---|---|" + "---|" * len(TESTS) + "---|")
    for vl in WIDTHS:
        q = widths[vl]
        if q.get("qualification") == "NOT_RUN" and "tests" not in q:
            a(f"| {vl} | {vl // 8} | — | NOT_RUN |" + " NOT_RUN |" * len(TESTS) + " NOT_RUN |")
            continue
        cells = []
        for t in TESTS:
            tt = q["tests"].get(t, {})
            st = tt.get("status", "NOT_RUN")
            if t == "vstart":
                oc = tt.get("outcome_counts") or {}
                cells.append("diag: " + ", ".join(f"{k} {v}" for k, v in sorted(oc.items())))
            else:
                cells.append(f"{st} (gate {tt.get('gate')}, ext {tt.get('ext')})")
        a(f"| {vl} | {q['vlenb']} | `{q['config']}` | {q['build_status']} | " + " | ".join(cells)
          + f" | **{q['qualification']}** |")
    a("")
    a("Gating tests: scalar, vcfg, traps, arith_int, arith_fp, strip and vmem (gate tier), plus the "
      "directed load checks vload_lmul8 and vlse_directed. Those two were added after vmem gate failures at "
      "1024 and 2048 and run at every width. `ext` cases (integer divide/permute, FP divide/sqrt, "
      "optional-trap conformance) and the vstart probe are reported but do not gate the width.\n")
    a("## Gating failures\n")
    nf = 0
    for vl in WIDTHS:
        q = widths[vl]
        for t, tt in (q.get("tests") or {}).items():
            if tt.get("gating") and tt.get("status") != "PASS":
                nf += 1
                a(f"- VLEN={vl} `{t}`: {tt.get('status')}")
                for g in tt.get("gate_failures") or []:
                    a(f"  - #{g['id']} {g['desc']}: {'; '.join(map(str, g['errors']))}")
    if not nf:
        a("None.")
    a("")
    a(LMUL8_NOTE)
    a(VLSE_NOTE)
    a("## Build (elaboration → Verilog → Verilator → C++)\n")
    a("| VLEN | elab s | verilog s | verilate s | compile s | simulator SHA-256 | Verilog tree SHA-256 |")
    a("|---:|---:|---:|---:|---:|---|---|")
    for vl in WIDTHS:
        q = widths[vl]
        if "build" not in q:
            continue
        b = q["build"]
        s = b["stage_seconds"]
        a(f"| {vl} | {s.get('elab')} | {s.get('verilog')} | {s.get('verilate')} | {s.get('compile')} | "
          f"`{b['simulator_sha256'][:16]}…` | `{b['generated_verilog_tree_sha256'][:16]}…` |")
    a("")
    a("Elaboration at 256+ reuses the Chipyard classes sbt compiled during the first (VLEN=128) build; "
      "128's elab time includes that Scala compile.\n")
    a("## Findings (non-gating `ext` failures, RTL assertions)\n")
    for vl in WIDTHS:
        q = widths[vl]
        if "tests" not in q:
            continue
        ef = q.get("ext_failures", [])
        asserts = sorted({x for t in q["tests"].values() for x in (t.get("rtl_asserts") or [])})
        if not ef and not asserts:
            continue
        a(f"### VLEN={vl}\n")
        for e in ef:
            a(f"- `{e['test']}` #{e['id']} {e['desc']}: {'; '.join(map(str, e['errors']))}")
        for x in asserts:
            a(f"- RTL assertion: `{x}`")
        a("")
    a("## vstart ≠ 0 diagnostic probe (Phase-2 evidence)\n")
    for vl, probes in summary["vstart_probes"].items():
        a(f"### VLEN={vl}\n")
        a("| kind | SEW | LMUL | vstart | byte offset | ≥32 B | outcome | detail |")
        a("|---|---:|---|---:|---:|---|---|---|")
        for p in probes:
            a(f"| {p['kind']} | {p['sew']} | {p['lmul']} | {p['vstart']} | {p['byte_off']} | "
              f"{'yes' if p['ge32B'] else 'no'} | {p['outcome']} | {p['detail']} |")
        a("")
    z = summary.get("zfhmin") or {}
    if z:
        a("## Scalar FP16 (Zfhmin) absence\n")
        a("BOOM's scalar FPU decode has no half-precision ops and the DTS ISA string is "
          "`rv64imafdcvZicsr_Zifencei_Zihpm` (no Zfh/Zfhmin/Zvfh). All images are built with "
          "`-march=rv64imafdv` (MICROARCH_HW_SPEC §1 FP16 policy; no C, no zvfh/zfhmin/zfh); FP16 vector "
          "arithmetic is emitted as plain V mnemonics on uint16_t data with NaN-boxed `.vf` scalars (`fmv.d.x`), and `build_tests.sh` rejects any image containing scalar FP16 "
          "instructions. Raw-encoded probes in `scalar.c`:\n")
        for vl, v in z.items():
            a(f"- VLEN={vl}: zfhmin_absent={v.get('zfhmin_absent')} {json.dumps(v.get('zfhmin_probes'))}")
        a("")
    a(METHOD)
    return "\n".join(L) + "\n"


LMUL8_NOTE = """### Root cause: unit-stride load into the upper registers of an LMUL=8 group

Found by vmem gate case 10 at VLEN=1024 (`vle16.v` e16 m8 vl=512, source 2 B past a 64 B line): the first
6 B of v13, v14 and v15 kept their previous contents. The failure is deterministic: it reproduces
bit-identically from a cold start at case 10 and in a full rerun (`logs/diag_vmem10_{cold,rerun}.log`).
`scripts/diag_lmul8.py` (`tests/diag_lmul8.c`, results in `vlen_N/diag_lmul8.json`) isolates it:

- **Load side, not store side.** Per-register `vse8.v` readback shows the same bytes as `vs8r.v`.
- **Trigger: base address not 8-byte aligned.** Line offset 2 fails; offsets 0, 8 and 64 are clean at
  every EEW.
- **Seen only with LMUL=8 and vl > 256.** The registers whose first element index is ≥ 320 lose their
  first `8 - (base mod 8)` bytes, which keep their old value:
  - e8 m8 at 512: v13–v15;
  - e8 m8 at 1024: v11–v15;
  - e16 m8 at 1024: v13–v15, or v21–v23 for a v16 group.
- **Not seen in these cases.** vl = VLMAX−1 gives the same result as VLMAX. An e8 **m4** group with
  vl = 512 at 1024 (v15 starts at element 384) is clean, as are 128/256, where vl ≤ 256.
- **Width-specific: VLEN=2048 is clean.** All 62 records pass at 2048, including e8 m8 at vl = 2048 and
  e16 m8 at vl = 1024 from line offset 2. So the defect depends on the 512/1024 build parameters
  (lane count / OVI beat width), not on the RVV-visible vl alone.
- **Where the suite stood.** The 512 suite's random cases never hit this case and the directed check
  catches it. 1024's vmem#10 hit it.
- **Not root-caused in RTL.** The location in the Ocelot OVI load-data/sequence path (element index or
  partial-beat handling) is still open; that is Phase-2 work.

This is a gating load-correctness defect at VLEN 512 and 1024. The regression is `diag_lmul8.py`.
"""


VLSE_NOTE = """### Root cause: strided loads with a negative stride (every width)

Found by vmem gate case 34 at VLEN=2048 (`vlse8.v` vl=256, stride −2): elements 131–255 held the data
that case 32 (`vlse8.v`, stride +64, two instructions earlier) had loaded at the same indices.
`scripts/diag_vlse.py` (`tests/diag_vlse.c`, results in `vlen_N/diag_vlse.json`) runs every target after a
stride-64 "prime" load and reproduces the failure deterministically, including from a cold start:

- **|stride| ≥ 32 B, negative:** every element reads **zero** at every width. Covered: e8 at −32/−63/
  −64/−65/−128, and e16/e32/e64 at −64.
- **Small negative strides:** only elements more than about 256 B below the base go wrong, so the bad
  region begins mid-line. Seen at 2048 with stride −2 (from element 131, or 129 with a line-aligned base)
  and at 1024/2048 with stride −4 (from element 64/66). Those elements read zeros or stale load-buffer
  data. At 128–512, e8 m1 never spans more than 256 B with these strides.
- **Clean:** positive strides +1/2/4/64 at every width; e16 at stride −4; strided stores (`vsse`),
  including negative strides, in the vmem suite.
- **Why the suite missed it at 128–1024:** its negative-stride cases (−2/−8/−16) stayed inside the
  256 B window. The directed check catches the defect at every width.
- **Not root-caused in RTL.** Likely in the negative-stride address/sequence handling of the Ocelot
  strided-load path (VGen/OVI); still open, Phase-2 work.

This is a gating load-correctness defect at every width. The regression is `diag_vlse.py`.
"""


METHOD = """## Method

**Build** (`scripts/build_sim.sh <vlen>`): unmodified Chipyard `sims/verilator` make targets (`-j1`:
host GNU make 4.2.1 lacks grouped targets) with `ENABLE_CUSTOM_FIRRTL_PASS=1` (SFC lowers to Low FIRRTL),
then the host firtool-1.99.1 through `scripts/bin/firtool` (drops `--dedup/--emit-metadata/
--repl-seq-mem-circuit`, relabels FIRRTL 1.1.0 → 2.0.0, remaps DontTouch annotations onto Low-FIRRTL
leaves; every rewrite logged in `logs/firtool_argv.log.gz` and `firtool_dontouch_remap_report.txt`).
Verilator 5.026 adds `--no-timing` (SimJTAG `#0.1` delays) and `-Wno-ENUMVALUE` (Ocelot `tt_id.sv:367`).
Caps: `make -j8`, `SBT_OPTS=-Xmx8g -Xss8m`, ≤ 8 concurrent simulations, TMPDIR on /data2.

**Harness** (`harness/`): fesvr is absent on this host, so the Chipyard TSI host/DRAM/DTM C++ is replaced by
a minimal TSI host (`p1_tsi.cc`, testchipip SerialAdapter protocol) that wakes hart 0 via CLINT MSIP,
serves a tohost/fromhost mailbox (putchar/puts/exit), watches a progress word (stall watchdog), and dumps the
program's result buffer coherently over TSI after exit (or after a hang/assertion storm). DRAM is preloaded
via `+loadmem` into the testchipip `mm_magic_t` model. RTL assertions run enabled (`--assert`); failures
are counted, attributed to the current probe via the progress word, and reported; a per-cycle storm (e.g.
BOOM's "Pipeline has hung" idle watchdog, `core.scala:1479`) turns assertions off and triggers the dump.

**Tests** (`tests/`, `scripts/gen_tests.py`, seed 0xCAFEF1E5 ^ VLEN): GCC 13.2.0 `-march=rv64imafdv
-mabi=lp64d`, bare-metal M-mode. scalar (TT-02), vcfg (vlenb, vsetvl rules), traps (precise vector traps),
arith_int / arith_fp (full-register `.vv/.vx/.vf` at SEW 8..64, LMUL mf2..m4, masks, vta/vma, FP16/32/64
including vfmacc/vfadd/vfmul), strip (odd-length stripmining, vl = 0), vmem (unit/strided/indexed/segment/
whole-register/mask loads & stores + streaming backpressure kernels), vstart (vstart ≠ 0 probe matrix with
re-launch past each hang). Generated tests re-launch past any case that wedges the core or trips an RTL
assertion (`gen_first`), so every case gets a verdict. Directed gating checks: `scripts/diag_lmul8.py`
(full LMUL-group unit-stride loads) and `scripts/diag_vlse.py` (strided loads, ± strides, primed buffers).

**Oracle** (`scripts/oracle.py`, `scripts/oracle_hand.py`, `scripts/p1lib.py`): independent Python model;
FP via exact rational arithmetic with a single IEEE-754 RNE rounding (subnormals, overflow, canonical NaN);
elementwise FP is compared bit-exactly (0 ULP; atol = rtol = 0); tail/mask-agnostic elements accept
"undisturbed or all-ones" per RVV 1.0.

**Receipts**: `results/phase1/vlen_N/receipts/<test>.json` (RESULT_SCHEMA, `rtl_sim`/`bare_metal`),
`build_receipt.json` (`build_only`), `qualification.json`, simulation logs and oracle verdicts.
`128/256` are `DIAGNOSTIC_BRINGUP`; `512/1024/2048` functional qualification is `FUNCTIONAL_SUBSET`.

Reproduce one width: `bash experiments/phase1_bl_qual/scripts/build_sim.sh N && bash
experiments/phase1_bl_qual/scripts/build_tests.sh N && (source experiments/phase1_bl_qual/env.sh &&
python3 experiments/phase1_bl_qual/scripts/run_suite.py --vlen N && python3
experiments/phase1_bl_qual/scripts/make_receipts.py --vlen N)`.
"""


if __name__ == "__main__":
    main()
