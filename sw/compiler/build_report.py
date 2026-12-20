#!/usr/bin/env python3
"""build_report.py - aggregate build manifest for the guest images (CC-001..005, CC-016..017, BE-07).

Collects exactly the ELFs of this build (the Makefile passes its image list; files left over from
another configuration are never reported as this build) with its SHA-256, the verify-elf result
(CacheFlex op histogram, privilege placement, scalar-FP16 scan), the CFIM manifest, and the exact
toolchain / flags / linker script, plus the BL-vs-CF histogram summary per (opt, prog).

IC-001: the report's source_sha / build_id describe every listed image - each ELF's ABI stamp and its
CFIM manifest must carry them, and the manifest and the verify-elf result must both hash to that ELF -
or the report fails closed.
"""

import argparse
import hashlib
import json
import pathlib
import subprocess
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import cacheflex_asm as cfasm  # noqa: E402


def sha256(path: pathlib.Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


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
    ap.add_argument("--cc", required=True)
    ap.add_argument("--cflags", required=True)
    ap.add_argument("--ldflags", required=True)
    ap.add_argument("--opts", required=True)
    ap.add_argument("--env", required=True)
    ap.add_argument("--source-sha", required=True)
    ap.add_argument("--build-id", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("images", nargs="+", help="<build>/elf/<profile>/<opt>/<prog>.elf of this build")
    a = ap.parse_args()
    b = pathlib.Path(a.build).resolve()
    sw = pathlib.Path(__file__).resolve().parent.parent
    gcc_v = subprocess.run([a.cc, "--version"], capture_output=True, text=True).stdout.splitlines()[0]
    images, failures = [], []
    summary = {}
    for elf in sorted({pathlib.Path(p).resolve() for p in a.images}):
        profile, opt, prog = elf.parent.parent.name, elf.parent.name, elf.stem
        ver = json.loads(elf.with_suffix(".verify.json").read_text())
        man = json.loads(elf.with_suffix(".manifest.json").read_text())
        prov = provenance_errors(elf, man, a.source_sha, a.build_id)
        elf_sha = sha256(elf)
        ver_errs = list(ver["errors"])
        if ver.get("image_sha256") != elf_sha:  # a verify result of another image proves nothing
            ver_errs.append("verify-elf result image_sha256 does not describe this ELF")
        images.append({
            "path": str(elf.relative_to(b)), "profile": profile, "hardware_profile_id": man["hardware_profile_id"],
            "opt": opt, "prog": prog, "variant": ver["variant"], "elf_sha256": elf_sha,
            "cf_ops": ver["cf_ops"], "vector_instructions": ver["vector_instructions"],
            "scalar_fp16": len(ver["scalar_fp16"]), "privilege_violations": ver["privilege_violations"],
            "arch_attribute": ver["arch_attribute"], "verify_pass": ver["pass"] and not ver_errs,
            "source_sha": man.get("source_sha"), "build_id": man.get("build_id"), "provenance_pass": not prov,
            "manifest": str(elf.with_suffix(".manifest.json").relative_to(b)),
            "disassembly": str(elf.with_suffix(".dis").relative_to(b)),
        })
        errs = ver_errs + prov
        if errs:
            failures.append("%s: %s" % (elf.relative_to(b), "; ".join(errs)))
        key = "%s/%s" % (opt, prog)
        s = summary.setdefault(key, {"BL_cf_ops_total": [], "CF_cf_ops_total": []})
        s["%s_cf_ops_total" % ver["variant"]].append(sum(ver["cf_ops"].values()))
    report = {
        "generated_by": "sw/compiler/build_report.py",
        "environment": a.env,
        "source_sha": a.source_sha,
        "build_id": a.build_id,
        "toolchain": {"cc": a.cc, "version": gcc_v, "target_triple": "riscv64-unknown-elf"},
        "cflags": a.cflags,
        "ldflags": a.ldflags,
        "opts": a.opts.split(),
        "linker_script": {"path": "sw/compiler/baremetal.ld", "sha256": sha256(sw / "compiler" / "baremetal.ld")},
        "memmap_include_sha256": sha256(b / "gen" / "cf_memmap.ld"),
        "images": images,
        "bl_cf_histogram_summary": summary,
        # V1 sw-compiler evidence is build + static verification (+ host-model functional copies); guest
        # on-target execution is owned by rtl-sim (V3) and u50_board and is never claimed here.
        "verification_level": "V1",
        "on_target_execution": {"status": "NOT_RUN", "owners": ["rtl-sim (V3)", "u50_board"],
                                "reason": "no RVV-capable RISC-V simulator in the sw-compiler check"},
        "failures": failures,
        "pass": not failures and bool(images),
    }
    pathlib.Path(a.out).write_text(json.dumps(report, indent=1, sort_keys=True) + "\n")
    if failures:
        print("build_report: %d image(s) failed verification:\n  %s" % (len(failures), "\n  ".join(failures)))
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
