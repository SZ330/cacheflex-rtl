#!/usr/bin/env python3
"""On-card U50 acceptance receipts that cannot be run yet, and the U50 readiness matrix.

  board_receipts.py blocked --bundle INDEX.json [--run-id ID] [--out-root DIR]
        one BLOCKED u50_board receipt per on-card test: U50-C00..C04, U50-V02..V06, U50-V09, U50-V09b,
        FPGA-HW-01..12, U50-S01..S15, U50-LNX-01..05, LNX-T13, LNX-T14, U50-W01..W06, U50-P05..P07, HOST-T01..T12.  INDEX.json is the
        index of the deployment bundle (make_bundle.py) those tests run from; every receipt carries its hash and the commands
  board_receipts.py matrix RUN_DIR... [--out FILE]
        aggregate of the receipts under RUN_DIR (VERIFICATION_SPEC.md section 6): every profile x build gate, the
        build-side checks U50-V01 / V07 / V08 / P01 / P03 / P04 of every profile (each answered by a build receipt)
        and every on-card test with its status, receipt path and SHA-256.  Exit 1 when an entry has no receipt, or when a
        test is PASS and one it needs (`needs` in board_plan.py: U50-V09b for U50-LNX-04 and -05) is not

A receipt here never carries a measurement: it says which test was not run, for which profiles, and why.  The
board preflight U50-B01..B08 is run_u50_flow.py preflight.
"""
from __future__ import annotations

import argparse
import datetime
import json
import sys
import uuid
from collections import OrderedDict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "board"))
import board_plan as plan  # noqa: E402
import cattrip_gate as gate  # noqa: E402
import run_u50_flow as flow  # noqa: E402

BUILD_TESTS = ("BUILD-06", "BUILD-07a", "BUILD-07b")
# build-side checks of the per-width gates: test id -> (receipt that answers it, what of that receipt does)
PER_WIDTH = OrderedDict([
    ("U50-V01", ("BUILD-06", "elaboration: synth_design finished without a black box, whatever the size of the netlist")),
    ("U50-V07", ("BUILD-06", "Vivado synthesis, out of context")),
    ("U50-V08", ("BUILD-07a", "place and route, out of context: WNS / TNS >= 0 at the stated clock, legal in both SLRs")),
    ("U50-P01", ("BUILD-06", "utilization and timing estimate after synthesis; the size is judged after opt_design")),
    ("U50-P02", ("BUILD-07a", "routed timing sign-off, out of context: WNS / TNS >= 0 at the stated clock, clean CDC")),
    ("U50-P03", ("BUILD-07a", "per-SLR utilization of the routed design")),
    ("U50-P04", ("shell", "static CATTRIP / XDC audit of the shell RTL that every profile shares, and of both placed board "
                          "XDCs; the check on the card is U50-B03")),
])
# on-card tests after the preflight: what they check, their commands and runtime_mode are the plan of the board session
V09B_ON_CARD = "results/phase4/u50-g5-oncard-128-256/20261227T015500Z-vlen128-256-full/session.json"
TESTS = OrderedDict((t, v) for t, v in plan.T.items() if t not in plan.PREFLIGHT)


def cmd_blocked(a, reg: dict) -> int:
    probe = flow.probe_board()
    profiles = sorted(flow.profile_by_id(reg).values(), key=lambda p: (p["vlen_bits"], p["mode"]))
    index = json.loads(a.bundle.read_text())
    if set(index["on_card_tests"]) != set(plan.T):
        raise SystemExit(f"board_receipts: {a.bundle} was made from another test plan")
    unlinked = [p["id"] for p in index["profiles"] if not p["xclbin"]]
    linked = OrderedDict((p["id"], p["xclbin_sha256"]) for p in index["profiles"] if p["xclbin"])
    audit = next((f["sha256"] for f in index["files"] if f["path"] == gate.AUDIT_FILE), None)
    where = a.bundle.resolve()
    where = where.relative_to(flow.ROOT) if where.is_relative_to(flow.ROOT) else where
    rc = 0
    for tid, t in TESTS.items():
        what, mode, commands = t["what"], t["mode"], index["on_card_tests"][tid]["commands"]
        now = flow.now_utc()
        r = flow.base_receipt(reg, run_id=a.run_id, test_id=tid, cell_id=f"u50-board/{tid}", environment="u50_board",
                              runtime_mode=mode, status="BLOCKED", classification="DIAGNOSTIC_BRINGUP",
                              backend_id="none", build_profile="none", variant="U50-BOARD", vlen=0, argv=sys.argv,
                              cwd=str(flow.ROOT), exit_code=2, start=now, end=now)
        for k in ("chipyard", "ocelot"):       # of the kernels in the bundle; the pins of HEAD may be newer
            r["source_revisions"][k] = index["source_revisions"][k]
        r["correctness"]["verdict"] = "NOT_RUN"
        r["config"]["board"] = OrderedDict([
            ("probe", probe), ("profiles_not_run", [p["id"] for p in profiles if plan.applies(tid, p["vlen_bits"], p["mode"].lower())]),
            ("bundle", OrderedDict([("bundle_id", index["bundle_id"]), ("index_sha256", flow.sha256_file(a.bundle)),
                                    ("link_cattrip_sha256", audit), ("xclbin_sha256", linked)])),
            ("commands", commands), ("note", t["note"]),
            ("errata", [OrderedDict(plan.ERRATUM, this_test=plan.exposure(tid))] if plan.has_erratum(index) else []),
            ("runner", f"python3 board_session.py run --device $U50_BDF --mgmt $U50_MGMT_BDF --out $OUT --tests {tid}")])
        r["artifacts"] = [OrderedDict([("path", str(where)),
                                       ("sha256", flow.sha256_file(a.bundle)), ("kind", "deployment_bundle_index"),
                                       ("description", "SHA-256 index of the bundle this test runs from")])]
        r["blockers"] = [
            flow.blocker(
                f"{tid} ({what}) was not run: no Alveo U50 is attached to {probe['hostname']}, and this session may not open "
                "a remote shell on the board host",
                "an authorized session on the board host (user@u50-board-host.local, U50 and XRT installed), started there",
                f"local read-only probes: lspci -d 10ee: -> {probe['lspci_xilinx']!r}, xbutil "
                f"{probe['xbutil'] or 'not installed'}, U50 platforms {probe['u50_platforms'] or 'none'}",
                f"copy bundle {index['bundle_id']} to the board host and run board_session.py check, build, run (README.md of the "
                "bundle): preflight U50-B01..B08 first, then ascending VLEN 128 -> 2048, BL before CF")]
        r["blockers"].append(flow.blocker(
            f"no U50-B03 attestation for this card: a person compares pin {gate.PIN} of every .xclbin, named by its SHA-256 "
            f"({len(linked)} in this bundle), with the UG1371 master XDC of the installed card: bank {gate.BANK}, {gate.IOSTANDARD}, "
            "pull NONE or PULLDOWN, driven by the static shell only.  The audit of the linked designs on the build host does not "
            "replace that",
            "a person at the board host with the master XDC of the installed card",
            f"{gate.AUDIT_FILE} of the bundle (SHA-256 {audit}); board_session.py loads no .xclbin whose digest is not in both the "
            "audit and the attestation; receipt U50-B03 of the preflight",
            "board_session.py attest --out b03.json, fill it in, then board_session.py run ... --attest U50-B03=b03.json"))
        if unlinked:
            r["blockers"].append(flow.blocker(
                ("no profile has an .xclbin" if len(unlinked) == len(profiles) else "no .xclbin for " + ", ".join(unlinked)),
                f"v++ --link against the U50 Vitis platform {plan.SHELL} on the build host, with a complete Vitis 2025.1 "
                "(scripts/xsd/k2f.xsl), of a kernel that fits its base_5 region",
                "the BUILD-06 / BUILD-07a / BUILD-07b receipts of these profiles; `blocked` in the bundle index",
                "link the kernels that fit (link_u50.py), sign off timing inside the shell, make a bundle with their .xclbin files; "
                "the tests of the other profiles do not wait for them"))
        if t["missing"]:
            r["blockers"].append(flow.blocker(
                "no command is packaged for this test: " + t["missing"], "a board program for the test",
                "on_card_tests of the bundle index", "add the program to the bundle"))
        if mode == "linux_guest" and not index.get("linux_guest"):
            r["blockers"].append(flow.blocker(
                "the bundle has no guest Linux images (guest/linux)", "a guest bundle of linux/rvv/build_rvv_guest.py",
                "linux_guest of the bundle index is null", "make the bundle with make_bundle.py --linux"))
        if t["needs"] and "U50-V09b" not in t["needs"]:
            names = " and ".join([", ".join(t["needs"][:-1]), t["needs"][-1]])
            r["blockers"].append(flow.blocker(
                f"{names} have to pass in the session that runs this test, before it: the driver, UAPI and privilege checks stand on a "
                "guest that boots and restarts, and on the SPM instructions and CSRs of the same card",
                f"{names}: PASS on every profile they apply to, at every VLEN up to the one of this test",
                "contracts/decision_log.md R14 (the owner's answer); `needs` in fpga/u50/board/board_plan.py",
                f"run {names} of the bundle on the card, then this test, in one session"))
        if "U50-V09b" in t["needs"]:
            r["blockers"].append(flow.blocker(
                f"{', '.join(t['needs'])} has to pass in the session that runs this test, before it: RVV user code under demand paging.  After "
                "a page fault a store restarts at vstart != 0, and at VLEN 128 and 256 tt_store_buffer.sv before Ocelot feb6947c then waited "
                "for registers it had dropped from the 64-byte beat (HW-SAFE-01 item 3, V-022).  The fix passed in RTL simulation "
                "(results/phase2/vstart_rvv) and, in an earlier session with other guest images, on the card.  Scalar Linux "
                "(LINUX_SCALAR_ONLY) is not affected", plan.VSTART_FIX,
                f"{V09B_ON_CARD}: PASS, BL and CF, at VLEN 128 and 256; fpga/u50/README.md, limits of the vector unit; vstart_store of "
                "sw/apps/u50_accept.c leaves these restarts out, so a PASS of FPGA-HW-06 does not cover them; its section vstart_in_beat "
                "(U50-V09b) runs them",
                "run U50-V09b of the bundle on the card, BL and CF, at VLEN 128 and 256, then this test, in one session"))
        if plan.has_erratum(index) and any(s.get("user_rvv") for s in t["steps"]):
            r["blockers"].append(flow.blocker(
                f"erratum {plan.ERRATUM['id']} of every current U50 bitstream: a reserved OP-V word on a wrong path of a user program "
                "with RVV stops the core at the kernel's next vector restore.  Kernel and firmware cannot prevent it.  The test may still be "
                "run on these bitstreams; a guest that stops is FAIL, is not repeated and is not excused",
                "RTL that decodes reserved OP-V words as illegal instructions before issue and releases the load queue entries of killed "
                "ones, from the work item Phase2-Ocelot-OPV-Fix, and new bitstreams of it",
                ", ".join(plan.ERRATUM["evidence"]),
                "land the RTL change, build and sign off new bitstreams, make a bundle with them, run this test from it"))
        if a.supersedes:
            r["config"]["supersedes_run_id"] = a.supersedes
        out = flow.new_dir(a, "u50-board", tid)
        errs = flow.write_receipt(reg, r, out)
        for e in errs:
            print(f"  INVALID {tid}: {e}")
        rc |= bool(errs)
    print(f"{len(TESTS)} BLOCKED on-card receipts -> {Path(a.out_root) / a.date / a.run_id / 'u50-board'}")
    return rc


def cmd_matrix(a, reg: dict) -> int:
    if a.out:
        a.out.unlink(missing_ok=True)      # a matrix that cannot be made again must not stay
    best: dict = {}
    shell: dict = {}   # newest shell-only U50-P01 receipt that carries the XDC audit
    for d in a.runs:
        for p in sorted(Path(d).rglob("manifest.json")):
            r = json.loads(p.read_text())
            errs = flow.validate_file(reg, p)
            if errs:
                print(f"INVALID {p}: {errs}")
                return 1
            if r["test_id"] == "U50-P01" and r["build_profile"] == "none":
                if any(x["path"].endswith("xdc_audit.json") for x in r["artifacts"]) and (
                        not shell or r["timestamp_utc"] > shell["r"]["timestamp_utc"]):
                    shell.update(r=r, p=p)
                continue
            key = (r["test_id"], r["build_profile"])
            old = best[key][0] if key in best else None      # rewritten receipts of one build have the same times
            if not old or r["timestamp_utc"] > old["timestamp_utc"] or r["config"].get("supersedes_run_id") == old["run_id"]:
                best[key] = (r, p)
    root = a.out.resolve().parent if a.out else Path.cwd()

    def blocked(e: OrderedDict, r: dict) -> OrderedDict:
        """a BLOCKED row says what is missing and what to do next; the evidence stays in the receipt"""
        if e["status"] == "BLOCKED":
            e["blockers"] = [OrderedDict((k, b[k]) for k in ("reason", "prerequisite", "next_action")) for b in r["blockers"]]
        return e

    def entry(tid: str, prof: str) -> OrderedDict | None:
        if (tid, prof) not in best:
            missing.append(f"{tid} {prof}")
            return None
        r, p = best[(tid, prof)]
        e = OrderedDict([("status", r["status"]), ("receipt", str(flow.os.path.relpath(p.resolve(), root))),
                         ("sha256", flow.sha256_file(p))])
        fp = r["measurements"].get("fpga") or {}
        for k in ("stated_clock_mhz", "wns_ns", "tns_ns", "achieved_fmax_mhz"):
            if fp.get(k) is not None:
                e[k] = fp[k]
        if fp.get("status_reasons"):
            e["reasons"] = fp["status_reasons"]
        return blocked(e, r)

    def per_width(tid: str, prof: str) -> OrderedDict | None:
        source, note = PER_WIDTH[tid]
        if source == "shell":
            r, p = (shell["r"], shell["p"]) if shell else (None, None)
        else:
            r, p = best.get((source, prof)) or (None, None)
        if r is None:
            missing.append(f"{tid} {prof}")
            return None
        status, fp = r["status"], r["measurements"].get("fpga") or {}
        if tid == "U50-V01" and fp.get("black_boxes") == 0:
            status = "PASS"
        return blocked(OrderedDict([("status", status), ("answered_by", r["test_id"]), ("note", note), ("receipt", str(
            flow.os.path.relpath(p.resolve(), root))), ("sha256", flow.sha256_file(p))]), r)

    missing: list[str] = []
    profiles = sorted(flow.profile_by_id(reg).values(), key=lambda p: (p["vlen_bits"], p["mode"]))
    m = OrderedDict([
        ("title", "U50 readiness matrix"), ("generated_utc", flow.now_utc()),
        ("runs", sorted({r["run_id"] for r, _ in best.values()} | ({shell["r"]["run_id"]} if shell else set()))),
        ("scope", "VERIFICATION_SPEC.md section 5 U50 / FPGA-HW / HOST gates: every BL / CF profile x build gate and "
                   "build-side check, and every on-card test; BUILD-06 and BUILD-07a are out of context, BUILD-07b is the kernel linked "
                   "into the platform.  Each entry is the receipt of exactly that "
                   "test ID: an FPGA-HW PASS is not counted for U50-B or U50-S"),
        ("builds", OrderedDict((p["id"], OrderedDict((t, entry(t, p["id"])) for t in BUILD_TESTS)) for p in profiles)),
        ("per_width_gates", OrderedDict((p["id"], OrderedDict((t, per_width(t, p["id"])) for t in PER_WIDTH)) for p in profiles)),
        ("board", OrderedDict((t, entry(t, "none")) for t in [*flow.BOARD_CHECKS, *TESTS])),
        ("errata", [OrderedDict(plan.ERRATUM, linux_tests=[t for t in TESTS if any(s.get("user_rvv") for s in TESTS[t]["steps"])])]
         if any((best[k][0]["config"].get("board") or {}).get("errata", [1]) for k in best if k[0] in TESTS) else []),
    ])
    state = {t: (e or {}).get("status") for t, e in m["board"].items()}
    m["unmet"] = [f"{t} is PASS and {n}, which it needs, is {state[n]}" for t in TESTS if state[t] == "PASS"
                  for n in TESTS[t]["needs"] if state[n] != "PASS"]
    m["complete"], m["missing"] = not missing and not m["unmet"], missing
    text = json.dumps(m, indent=1) + "\n"
    if a.out:
        a.out.write_text(text)
    for pid, row in m["builds"].items():
        print(f"{pid:26s} " + "  ".join(f"{t} {(e or {}).get('status', 'MISSING')}" for t, e in row.items()))
    for pid, row in m["per_width_gates"].items():
        print(f"{pid:26s} " + "  ".join(f"{t} {(e or {}).get('status', 'MISSING')}" for t, e in row.items()))
    states: dict = {}
    for e in m["board"].values():
        states[(e or {}).get("status", "MISSING")] = states.get((e or {}).get("status", "MISSING"), 0) + 1
    print(f"board tests: {states}")
    for x in m["unmet"]:
        print("UNMET " + x)
    return 0 if m["complete"] else 1


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("cmd", choices=("blocked", "matrix"))
    ap.add_argument("runs", nargs="*", type=Path)
    ap.add_argument("--run-id")
    ap.add_argument("--supersedes", help="blocked: run id of the earlier run these receipts replace (SCHEMA-IMMUT-01)")
    ap.add_argument("--out-root", default=str(flow.ROOT / "out"))
    ap.add_argument("--out", type=Path)
    ap.add_argument("--bundle", type=Path, help="INDEX.json of the deployment bundle")
    a = ap.parse_args()
    reg = flow.load_registry()
    if a.cmd == "matrix":
        if not a.runs:
            ap.error("matrix needs at least one run directory")
        return cmd_matrix(a, reg)
    if not a.bundle:
        ap.error("blocked needs --bundle")
    stamp = datetime.datetime.now(datetime.timezone.utc)
    a.run_id = a.run_id or f"{stamp.strftime('%Y%m%dT%H%M%SZ')}-u50board-{uuid.uuid4().hex[:6]}"
    a.date = flow.run_date(a.run_id, stamp)
    return cmd_blocked(a, reg)


if __name__ == "__main__":
    sys.exit(main())
