#!/usr/bin/env python3
"""Self-contained, SHA-256-indexed deployment bundle for the on-card part of Gate G5.

  make_bundle.py make  --images DIR --out DIR --bundle-id ID [--linux DIR] [--soc-work DIR]
                       [--xclbin DIR --cattrip FILE [--vlens 128,256] [--staged DIR]] [--index FILE]
  make_bundle.py check BUNDLE [--all]

  --images    build directory of `make -C sw ENV=u50_board` (elf/<mode>-<vlen>/O3) and then of
              `make -C experiments/u50_rvv` (elf/cf-<vlen>/directed)
  --linux     bundle directory of linux/rvv/build_rvv_guest.py: the guest Linux of U50-LNX-01..05 (linux_guest.py)
  --soc-work  work directory of run_u50_soc.py (<mode><vlen>/routed.dcp and xo/): kernels for link_u50.py, which
              links them on the build host
  --xclbin    --out directory of link_u50.py; an .xclbin whose link is not signed off is refused
  --cattrip   record of audit_link_cattrip.py about pin J18; an .xclbin whose SHA-256 has no passing entry in it is refused, and the
              record goes into the bundle, where board_session.py judges it again before U50-B03
  --vlens     take the .xclbin files of these widths only: a bundle for the widths that are linked while others still are not
  --staged    directory of the staged SoC exports (soc_filelist.py stage, <mode>_<vlen>).  Every .xclbin is traced to the Ocelot commit of
              its RTL: .xo of the link -> its xo.json -> soc.json.  One that cannot be traced, or is not from the pinned commit, is
              refused.  Without --staged, or for a commit without the fix, the index lists the erratum of board_plan.py
  --index     copy of INDEX.json to commit; the bundle itself never goes into git

Layout (`transfer`: goes to the board host; the rest stays on the build host):
  INDEX.json README.md board_plan.py board_session.py cattrip_gate.py linux_console.py     transfer
  guest/<profile id>/<program>.{elf,manifest.json}          transfer
  guest/linux/{opensbi.bin,Image,initramfs.cpio,<boot mode>.<test list>.dtb}   transfer, with --linux
  guest/linux/<profile id>.<boot mode>.<test list>.manifest.json               transfer, with --linux
  src/{host,contracts} src/SOURCE_REVISIONS.json            transfer: sources of the host tools, built there against XRT
  xclbin/<profile id>.xclbin evidence/link_cattrip.json     transfer, when linked
  evidence/link/<profile id>/{*.xclbin.link_summary,*.xclbin.info,link.json,signoff.json,timing, utilization and CDC reports}   transfer
  kernels/<profile id>/{cacheflex_top.xo,link.cfg,routed.dcp,*_routed.rpt}     build host only
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
from collections import OrderedDict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "board"))
import board_plan as plan  # noqa: E402
import cattrip_gate  # noqa: E402
import link_signoff  # noqa: E402
import linux_guest  # noqa: E402
import run_u50_flow as flow  # noqa: E402
import soc_filelist  # noqa: E402

BOARD = flow.U50 / "board"
PROGRAMS = ("u50_accept", "gemm_bench", "attn_bench", "cf_selftest")
DIRECTED = ("cf_vec", "cf_bridge")     # CacheFlex profiles only; built by experiments/u50_rvv/Makefile
HOST = ("Makefile", "README.md", "cli/*", "include/*", "src/*", "tools/*")
CONTRACTS = ("interface_registry.json", "generated/*.h")
REPORTS = ("facts_routed.json", "timing_summary_routed.rpt", "utilization_slr_routed.rpt", "cdc_routed.rpt")
LINK_EVIDENCE = ("link.json", *("signoff/" + n for n in (
    "signoff.json", "facts_routed.json", "timing_summary_routed.rpt", "timing_summary_kernel_routed.rpt", "utilization_routed.rpt",
    "utilization_kernel_routed.rpt", "utilization_slr_routed.rpt", "cdc_routed.rpt")))
REPLAY = ("experiments/u50_rvv/replay.py", "experiments/phase2_cf_rtl/scripts/cfcheck.py",
          "experiments/phase2_cf_rtl/scripts/p2lib.py",
          *(f"tests/oracle/cforacle/{m}.py" for m in ("__init__", "archmodel", "isa", "registry")))
# everything a guest image is compiled from
GUEST_INPUTS = ("sw", "contracts", "host/include", "experiments/u50_rvv", "experiments/phase2_cf_rtl/tests",
                "experiments/phase1_bl_qual/tests/common")
BIG = 1 << 20     # larger files are hard-linked where possible


def git(*args) -> str:
    return subprocess.run(["git", "-C", str(flow.ROOT), *args], check=True, capture_output=True, text=True).stdout.strip()


def stale_images(built: set[str]) -> str:
    """why images that carry these source revisions are not the images of HEAD ('': they are)"""
    if len(built) != 1:
        return f"guest images were built from several commits: {sorted(built)}"
    sha = next(iter(built))
    if subprocess.run(["git", "-C", str(flow.ROOT), "merge-base", "--is-ancestor", sha, "HEAD"], capture_output=True).returncode:
        return f"guest images were built from {sha}, which is not in the history of HEAD"
    # committed since then, or not committed yet; the programs of the Linux guest are not in these images (linux_guest.py checks them)
    changed = git("diff", "--name-only", sha, "--", *GUEST_INPUTS, ":(exclude)sw/linux").split()
    return f"guest images were built from {sha}, and these sources changed since: {' '.join(changed[:5])}" if changed else ""


def specs_sha256(root: Path) -> str:
    h = hashlib.sha256()
    for p in sorted((root / "specs_cacheflex").glob("*.md")):
        h.update(p.read_bytes())
    return h.hexdigest()


def revisions() -> OrderedDict:
    """What the receipts of the board host report as source_revisions: there is no git checkout there."""
    r = flow.base_receipt(flow.load_registry(), run_id="none", test_id="none", cell_id="none", environment="build_only",
                          runtime_mode="none", status="NOT_RUN", classification="DIAGNOSTIC_BRINGUP", backend_id="none",
                          build_profile="none", variant="none", vlen=0, argv=[], cwd="", exit_code=2, start="", end="")
    src = r["source_revisions"]
    if not all(src.get(k) for k in ("chipyard", "ocelot")):
        raise SystemExit("make_bundle: the Chipyard / Ocelot revisions are unknown")
    return OrderedDict([("parent", git("rev-parse", "HEAD")), ("chipyard", src["chipyard"]), ("ocelot", src["ocelot"]),
                        ("specs_sha256", specs_sha256(flow.ROOT)),
                        ("worktree_clean", not git("status", "--porcelain", "--", "host", "fpga/u50", "linux", *GUEST_INPUTS))])


def on_card_tests() -> OrderedDict:
    return OrderedDict((t, OrderedDict([("what", v["what"]), ("commands", plan.example(t)), ("missing", v["missing"])]))
                       for t, v in plan.T.items())


def put(src: Path, dst: Path) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    if src.stat().st_size >= BIG:
        try:
            os.link(src, dst)
            return
        except OSError:
            pass
    shutil.copy2(src, dst)


def ocelot_of(link: Path, soc: Path) -> str:
    """the Ocelot commit that the kernel of this link was built from; SystemExit when a step from the .xclbin to the export is missing"""
    try:
        rec = json.loads((link / "link.json").read_text())
        xo = json.loads((Path(rec["input_paths"]["cacheflex_top.xo"]).parent / "xo.json").read_text())
        man = json.loads((soc / "soc.json").read_text())
        same = xo["sha256"] == rec["inputs"]["cacheflex_top.xo"] and xo["export_sha256"] == man["export_sha256"]
    except (OSError, KeyError, ValueError) as err:
        raise SystemExit(f"make_bundle: the RTL of {link.name} cannot be traced: {err!r}") from None
    if not same:
        raise SystemExit(f"make_bundle: the kernel of {link.name} was not packaged from the staged export {soc}")
    try:
        soc_filelist.require_pinned(man, f"the kernel of {link.name}")
    except soc_filelist.ExportError as err:
        raise SystemExit(f"make_bundle: {err}") from None
    return man["ocelot"]


def make(a) -> int:
    out = a.out.resolve()
    if out.exists():
        raise SystemExit(f"make_bundle: {out} exists; a bundle is never changed in place")
    rev = revisions()
    built = json.loads((a.images / "build_manifest.json").read_text())
    if built["environment"] != "u50_board":
        raise SystemExit(f"make_bundle: {a.images} holds {built['environment']} images, not u50_board")
    record = json.loads(a.cattrip.read_text()) if a.cattrip else {}
    covered = cattrip_gate.covered(record)
    for f in ("board_plan.py", "board_session.py", "cattrip_gate.py", "linux_console.py", "README.md"):
        put(BOARD / f, out / f)
    for base, globs in (("host", HOST), ("contracts", CONTRACTS)):
        for g in globs:
            for p in sorted((flow.ROOT / base).glob(g)):
                if p.is_file():
                    put(p, out / "src" / base / p.relative_to(flow.ROOT / base))
    for f in REPLAY:
        put(flow.ROOT / f, out / "src" / f)
    (out / "src" / "SOURCE_REVISIONS.json").write_text(json.dumps(rev, indent=1) + "\n")
    (out / "xclbin").mkdir()
    profiles, sources, rtl = [], set(), []
    widths = [int(v) for v in a.vlens.split(",")] if a.vlens else [v for v, _, _ in plan.order()]
    for vlen, mode, pid in plan.order():
        elf = a.images / "elf" / f"{mode}-{vlen}"
        for sub, prog in [("O3", p) for p in PROGRAMS] + [("directed", p) for p in DIRECTED if mode == "cf"]:
            put(elf / sub / f"{prog}.elf", out / "guest" / pid / f"{prog}.elf")
            put(elf / sub / f"{prog}.manifest.json", out / "guest" / pid / f"{prog}.manifest.json")
            m = json.loads((elf / sub / f"{prog}.manifest.json").read_text())
            if (m["hardware_profile_id"], m["vlen_bits"]) != (pid, vlen):
                raise SystemExit(f"make_bundle: {elf / prog} is for {m['hardware_profile_id']}, not {pid}")
            sources.add(m["source_sha"])
        e = OrderedDict([("id", pid), ("vlen_bits", vlen), ("mode", mode), ("xclbin", None), ("xclbin_sha256", None), ("kernel", None)])
        x = a.xclbin / f"{pid}.xclbin" if a.xclbin and vlen in widths else None
        if x and x.is_file():
            if why := link_signoff.judge(a.xclbin / f"{pid}.link")["reasons"]:      # what is in the bundle gets onto a card
                raise SystemExit(f"make_bundle: {x} is not signed off: {'; '.join(why)}")
            sha = flow.sha256_file(x)
            if covered.get(sha, {}).get("profile") != pid:
                raise SystemExit(f"make_bundle: {x} ({sha}) has no passing audit of pin J18 in --cattrip (audit_link_cattrip.py)")
            rtl.append(ocelot_of(a.xclbin / f"{pid}.link", a.staged / f"{mode}_{vlen}") if a.staged else None)
            for p in (a.xclbin / f"{x.name}.link_summary", a.xclbin / f"{x.name}.info", *(a.xclbin / f"{pid}.link" / n for n in LINK_EVIDENCE)):
                if p.is_file():
                    put(p, out / "evidence/link" / pid / p.name)
            put(x, out / "xclbin" / x.name)
            e["xclbin"], e["xclbin_sha256"] = f"xclbin/{x.name}", sha
        wd = a.soc_work / f"{mode}{vlen}" if a.soc_work else None
        if wd and (wd / "xo" / "cacheflex_top.xo").is_file() and (wd / "routed.dcp").is_file():
            try:
                soc_filelist.require_pinned(json.loads((wd / "soc_manifest.json").read_text()), f"the kernel of {pid} in {wd}")
            except (OSError, soc_filelist.ExportError) as err:
                raise SystemExit(f"make_bundle: {err}") from None
            k = out / "kernels" / pid
            for p in (wd / "xo" / "cacheflex_top.xo", wd / "xo" / "link.cfg", wd / "routed.dcp", *(wd / r for r in REPORTS)):
                put(p, k / p.name)
            e["kernel"] = f"kernels/{pid}/cacheflex_top.xo"
        profiles.append(e)
    linux = linux_guest.install(a.linux, out, rev["parent"]) if a.linux else None
    if any(e["xclbin"] for e in profiles):
        put(a.cattrip, out / cattrip_gate.AUDIT_FILE)
    if why := stale_images(sources):
        raise SystemExit("make_bundle: " + why)
    files = [OrderedDict([("path", str(p.relative_to(out))), ("bytes", p.stat().st_size), ("sha256", flow.sha256_file(p)),
                          ("transfer", p.relative_to(out).parts[0] != "kernels")])
             for p in sorted(out.rglob("*")) if p.is_file()]
    index = OrderedDict([
        ("schema", "u50-deployment-bundle/1"), ("bundle_id", a.bundle_id), ("created_utc", flow.now_utc()),
        ("source_revisions", rev), ("guest_environment", built["environment"]),
        ("guest_source_sha", next(iter(sources))),
        ("memory", "256 MiB of guest DRAM at 0x80000000 (HBM PC0), result buffer 0x8F000000"),
        ("platform", plan.SHELL), ("profiles", profiles), ("linux_guest", linux),
        ("blocked", [] if all(p["xclbin"] for p in profiles) else [
            "no .xclbin for " + ", ".join(p["id"] for p in profiles if not p["xclbin"]) + ": the BUILD-07b receipt of each says why "
            "(not linked with v++ --link, link_u50.py, a failed sign-off, or a kernel that does not fit the card or its shell)"
            + (f"; this bundle was made for VLEN {a.vlens} only" if a.vlens else "")]),
        ("errata", [] if rtl and set(rtl) <= set(plan.FIXED_IN) else [plan.ERRATUM]),
        ("xclbin_ocelot", rtl[0] if rtl and a.staged else None),
        ("on_card_tests", on_card_tests()),
        ("files", files)])
    text = json.dumps(index, indent=1) + "\n"
    (out / "INDEX.json").write_text(text)
    if a.index:
        a.index.parent.mkdir(parents=True, exist_ok=True)
        a.index.write_text(text)
    n = [f for f in files if f["transfer"]]
    print(f"{out}: {len(files)} files, {sum(f['bytes'] for f in n) / 1e6:.1f} MB to transfer, "
          f"{len([p for p in profiles if p['kernel']])} routed kernels, {len([p for p in profiles if p['xclbin']])} xclbin; "
          f"INDEX.json sha256 {flow.sha256_file(out / 'INDEX.json')}")
    return 0


def check(root: Path, everything: bool) -> list[str]:
    index, bad = json.loads((root / "INDEX.json").read_text()), []
    for f in index["files"]:
        p = root / f["path"]
        if not p.is_file():
            if everything or f["transfer"]:
                bad.append(f"missing {f['path']}")
        elif p.stat().st_size != f["bytes"] or flow.sha256_file(p) != f["sha256"]:
            bad.append(f"differs {f['path']}")
    return bad


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    m = sub.add_parser("make")
    for name, need in (("--images", True), ("--out", True), ("--linux", False), ("--soc-work", False), ("--xclbin", False), ("--cattrip", False),
                       ("--staged", False), ("--index", False)):
        m.add_argument(name, type=Path, required=need)
    m.add_argument("--bundle-id", required=True)
    m.add_argument("--vlens")
    c = sub.add_parser("check")
    c.add_argument("bundle", type=Path)
    c.add_argument("--all", action="store_true", help="also the files that stay on the build host")
    a = ap.parse_args(argv)
    if a.cmd == "make":
        return make(a)
    bad = check(a.bundle, a.all)
    print("\n".join(bad) if bad else "OK")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
