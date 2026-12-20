#!/usr/bin/env python3
"""build_report.py - aggregate build manifest for the guest images (CC-001..005, CC-016..017, BE-07).

Collects exactly the ELFs of this build (the Makefile passes its image list; files left over from
another configuration are never reported as this build) with its SHA-256, the verify-elf result
(CacheFlex op histogram, privilege placement, scalar-FP16 scan), the CFIM manifest, and the exact
toolchain / flags / linker script, plus the BL-vs-CF histogram summary per (opt, prog).

CC-001..005: the toolchain is recorded exactly (cacheflex_asm.toolchain_identity over the build's own
compile / link flags and tools: the target triple the driver reports, version, recorded commit or null with
its reason, and the role-keyed SHA-256 of every toolchain executable the build invokes and runtime library it
links, aggregated as toolchain_sha256), and it must be the toolchain the build's objects were compiled with
(the toolchain_sha256 in config/guest.txt), or the report fails closed.

IC-001: the report's source_sha / build_id describe every listed image - each ELF's ABI stamp and its
CFIM manifest must carry them, and the manifest and the verify-elf result must both hash to that ELF -
or the report fails closed.

VERIFICATION_SPEC §6 aggregates: every image of the build's list has exactly one entry with an explicit
status (PASS / FAIL, or NOT_RUN when a per-image receipt is missing - never a silently dropped row), and
records the path + SHA-256 of every receipt it was built from (ELF, verify-elf result, CFIM manifest).
`build_report.py --check REPORT --build B IMAGES...` rejects a report whose scope is incomplete or any of
whose receipts is missing or changed.
"""

import argparse
import hashlib
import json
import pathlib
import shlex
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import cacheflex_asm as cfasm  # noqa: E402


STATUSES = ("PASS", "FAIL", "BLOCKED", "NOT_RUN", "UNSUPPORTED")  # VERIFICATION_SPEC §6 status
RECEIPTS = ((".elf", "image"), (".verify.json", "verify_elf"), (".manifest.json", "cfim_manifest"))


def sha256(path: pathlib.Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def receipts(elf: pathlib.Path, build: pathlib.Path) -> list:
    return [{"path": str(elf.with_suffix(suf).relative_to(build)), "sha256": sha256(elf.with_suffix(suf)), "kind": kind}
            for suf, kind in RECEIPTS if elf.with_suffix(suf).is_file()]


def required_scope(build: pathlib.Path, images: list) -> list:
    return sorted({str(pathlib.Path(p).resolve().relative_to(build)) for p in images})


def aggregate_errors(report: dict, build: pathlib.Path, images: list) -> list:
    """Reject an aggregate that does not account for every required image exactly once with an explicit
    status, or whose source receipts are missing or no longer hash to the recorded SHA-256."""
    errs = []
    want = required_scope(build, images)
    entries = report.get("images", [])
    got = [i.get("path") for i in entries]
    if report.get("scope", {}).get("images") != want:
        errs.append("report scope does not list exactly the %d required images" % len(want))
    for p in want:
        if got.count(p) != 1:
            errs.append("required image %s has %d entries" % (p, got.count(p)))
    for p in sorted(set(got) - set(want)):
        errs.append("image %s is outside the required scope" % p)
    kinds = {k for _, k in RECEIPTS}
    for i in entries:
        if i.get("status") not in STATUSES:
            errs.append("image %s has no valid status (%r)" % (i.get("path"), i.get("status")))
        rec = i.get("receipts", [])
        if i.get("status") == "PASS" and {r.get("kind") for r in rec} != kinds:
            errs.append("image %s is PASS without all of %s" % (i.get("path"), sorted(kinds)))
        for r in rec:
            f = build / r.get("path", "")
            if not f.is_file():
                errs.append("receipt %s is missing" % r.get("path"))
            elif sha256(f) != r.get("sha256"):
                errs.append("receipt %s SHA-256 differs from the report" % r.get("path"))
    ok = bool(entries) and all(i.get("status") == "PASS" for i in entries) and not report.get("failures")
    if report.get("pass") is not ok or report.get("status") != ("PASS" if ok else "FAIL"):
        errs.append("report pass/status %r/%r inconsistent with its image statuses" % (report.get("pass"), report.get("status")))
    return errs


def toolchain_record(cc: str, build: pathlib.Path, **kw) -> tuple:
    """(exact toolchain identity, errors): the toolchain at `cc` now (toolchain_identity keywords `kw`: the
    build's flags, source kinds and tools), which must be the one whose identity the guest configuration
    stamp recorded when this build's objects were compiled"""
    try:
        ident = cfasm.toolchain_identity(cc, **kw)
    except ValueError as e:
        return {"cc": cc, "error": str(e)}, ["toolchain: %s" % e]
    stamp = build / "config" / "guest.txt"
    text = stamp.read_text() if stamp.is_file() else ""
    if cfasm.toolchain_stamp(ident) not in text:
        return ident, ["toolchain: %s (%s) is not the toolchain recorded in %s; rebuild" % (
            cc, cfasm.toolchain_stamp(ident), stamp)]
    return ident, []


def provenance_errors(elf: pathlib.Path, man: dict, source_sha: str, build_id: str) -> list:
    st = cfasm.abi_stamp(cfasm.Elf(str(elf)))
    if st is None:
        return ["missing .cacheflex.abi stamp (IC-001)"]
    errs = []
    if man.get("image_sha256") != sha256(elf):
        errs.append("manifest image_sha256 does not describe this ELF")
    for k, want in (("source_sha", source_sha), ("build_id", build_id)):
        if st[k] != want:
            errs.append("ABI stamp %s %r != build %r" % (k, st[k], want))
        if man.get(k) != want:
            errs.append("manifest %s %r != build %r" % (k, man.get(k), want))
    if man.get("schema_version") != st["schema_version"]:
        errs.append("manifest schema_version %r != ABI stamp %r" % (man.get("schema_version"), st["schema_version"]))
    return errs


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--build", required=True)
    ap.add_argument("--check", metavar="REPORT", help="validate an existing report against the image list")
    for opt in ("--cc", "--triple", "--march", "--mabi", "--cflags", "--ldflags", "--opts", "--env", "--source-sha",
                "--build-id", "--out"):
        ap.add_argument(opt)
    ap.add_argument("--sources", default=".c", help="source kinds the build compiles (toolchain identity)")
    ap.add_argument("--tool", action="append", help="other toolchain executable the build runs (repeatable)")
    ap.add_argument("images", nargs="+", help="<build>/elf/<profile>/<opt>/<prog>.elf of this build")
    a = ap.parse_args()
    b = pathlib.Path(a.build).resolve()
    if a.check:  # integrity of an existing aggregate (complete scope, unchanged receipts, consistent status)
        try:
            rep = json.loads(pathlib.Path(a.check).read_text())
            errs = aggregate_errors(rep, b, a.images)
        except (OSError, ValueError, AttributeError) as e:
            rep, errs = {}, ["cannot read %s: %s" % (a.check, e)]
        print("build_report --check %s: %s" % (a.check, "valid (report status %s)" % rep.get("status") if not errs
                                                  else "INVALID:\n  " + "\n  ".join(errs)))
        return 0 if not errs else 1
    missing = [o for o in ("cc", "triple", "march", "mabi", "cflags", "ldflags", "opts", "env", "source_sha", "build_id",
                           "out") if getattr(a, o) is None]
    if missing:
        ap.error("missing --%s" % ", --".join(m.replace("_", "-") for m in missing))
    sw = pathlib.Path(__file__).resolve().parent.parent
    images, failures = [], []
    toolchain, terr = toolchain_record(a.cc, b, triple=a.triple, cflags=shlex.split(a.cflags),
                                       ldflags=shlex.split(a.ldflags), tools=a.tool or [],
                                       sources=[x for x in a.sources.split(",") if x])
    failures.extend(terr)
    summary = {}
    for elf in sorted({pathlib.Path(p).resolve() for p in a.images}):
        profile, opt, prog = elf.parent.parent.name, elf.parent.name, elf.stem
        entry = {"path": str(elf.relative_to(b)), "profile": profile, "opt": opt, "prog": prog,
                 "status": "NOT_RUN", "verify_pass": False, "provenance_pass": False, "receipts": receipts(elf, b),
                 "manifest": str(elf.with_suffix(".manifest.json").relative_to(b)),
                 "disassembly": str(elf.with_suffix(".dis").relative_to(b))}
        images.append(entry)
        absent = [str(elf.with_suffix(suf).relative_to(b)) for suf, _ in RECEIPTS if not elf.with_suffix(suf).is_file()]
        if absent:  # never a silently dropped row: the image stays in scope as NOT_RUN
            failures.append("%s: NOT_RUN: missing %s" % (entry["path"], ", ".join(absent)))
            continue
        ver = json.loads(elf.with_suffix(".verify.json").read_text())
        man = json.loads(elf.with_suffix(".manifest.json").read_text())
        prov = provenance_errors(elf, man, a.source_sha, a.build_id)
        elf_sha = sha256(elf)
        ver_errs = list(ver["errors"])
        if ver.get("image_sha256") != elf_sha:  # a verify result of another image proves nothing
            ver_errs.append("verify-elf result image_sha256 does not describe this ELF")
        entry.update({
            "hardware_profile_id": man["hardware_profile_id"], "variant": ver["variant"], "elf_sha256": elf_sha,
            "cf_ops": ver["cf_ops"], "vector_instructions": ver["vector_instructions"],
            "scalar_fp16": len(ver["scalar_fp16"]), "privilege_violations": ver["privilege_violations"],
            "arch_attribute": ver["arch_attribute"], "verify_pass": ver["pass"] and not ver_errs,
            "source_sha": man.get("source_sha"), "build_id": man.get("build_id"), "provenance_pass": not prov,
        })
        errs = ver_errs + prov
        entry["status"] = "FAIL" if errs else "PASS"
        if errs:
            failures.append("%s: %s" % (entry["path"], "; ".join(errs)))
        key = "%s/%s" % (opt, prog)
        s = summary.setdefault(key, {"BL_cf_ops_total": [], "CF_cf_ops_total": []})
        s["%s_cf_ops_total" % ver["variant"]].append(sum(ver["cf_ops"].values()))
    ok = not failures and bool(images)
    report = {
        "generated_by": "sw/compiler/build_report.py",
        "environment": a.env,
        "source_sha": a.source_sha,
        "build_id": a.build_id,
        "toolchain": toolchain,
        "march": a.march,
        "mabi": a.mabi,
        "cflags": a.cflags,
        "ldflags": a.ldflags,
        "opts": a.opts.split(),
        "linker_script": {"path": "sw/compiler/baremetal.ld", "sha256": sha256(sw / "compiler" / "baremetal.ld")},
        "memmap_include_sha256": sha256(b / "gen" / "cf_memmap.ld"),
        "scope": {"images": required_scope(b, a.images), "count": len(images)},
        "images": images,
        "bl_cf_histogram_summary": summary,
        # V1 sw-compiler evidence is build + static verification (+ host-model functional copies); guest
        # on-target execution is owned by rtl-sim (V3) and u50_board and is never claimed here.
        "verification_level": "V1",
        "on_target_execution": {"status": "NOT_RUN", "owners": ["rtl-sim (V3)", "u50_board"],
                                "reason": "no RVV-capable RISC-V simulator in the sw-compiler check"},
        "failures": failures,
        "status": "PASS" if ok else "FAIL",
        "pass": ok,
    }
    pathlib.Path(a.out).write_text(json.dumps(report, indent=1, sort_keys=True) + "\n")
    if failures:
        print("build_report: %d image(s) failed verification:\n  %s" % (len(failures), "\n  ".join(failures)))
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
