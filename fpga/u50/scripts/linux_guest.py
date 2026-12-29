"""Guest Linux images of the deployment bundle: the LINUX_RVV guest of linux/rvv and one boot manifest per profile and boot.

`install(DIR, OUT)` takes the bundle directory that linux/rvv/build_rvv_guest.py wrote and fills OUT/guest/linux:

  opensbi.bin  Image  initramfs.cpio                  the same bytes for every profile and boot
  <boot mode>.<test list>.dtb                         device tree with the boot arguments of that test list
  <profile id>.<boot mode>.<test list>.manifest.json  what u50-run loads (contracts/generated/image_manifest.schema.json)
  linux_rvv_bundle.json                               manifest of the guest bundle: sources, toolchains, programs

Refused: files that differ from the guest bundle's own manifest, and a guest that was built from other sources than this tree has.
"""
from __future__ import annotations

import json
import re
import shutil
import sys
from collections import OrderedDict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "board"))
import board_plan as plan  # noqa: E402
import run_u50_flow as flow  # noqa: E402

ROOT = flow.ROOT
SCHEMA = "cacheflex-linux-rvv-bundle/1"
DIR = "guest/linux"
RECORD = "linux_rvv_bundle.json"
SHARED = OrderedDict([("opensbi", ("u50/fw_jump.bin", "opensbi.bin", "RWX")), ("kernel", ("Image", "Image", "RWX")),
                      ("initramfs", ("initramfs.cpio", "initramfs.cpio", "R"))])
# between the end of OpenSBI's own memory and the kernel; nothing uses them, the manifest schema wants both for every image
STACK, BSS = ("0x801f0000", "0x10000"), ("0x801e0000", "0x10000")
MARKER = "@@CF PID1"                     # printed by linux/rootfs/init as the first line of process 1


def boots() -> list[tuple[str, str, str]]:
    """(variant, boot mode, test list) of every guest Linux boot in the plan"""
    out = OrderedDict()
    for t in plan.T.values():
        for s in t["steps"]:
            for w in s["cmd"]:
                if w.startswith("{linux}."):
                    out[(s["only"], *w.split(".")[1:3])] = None
    return list(out)


def current_sources() -> dict:
    """{path: sha256} of what linux/rvv/build_rvv_guest.py would build the guest from now"""
    sys.path.insert(0, str(ROOT / "linux/rvv"))
    import build_rvv_guest
    return {**build_rvv_guest.b.guest_sources(ROOT), **build_rvv_guest.rvv_sources()}


def isa_string(dtb: bytes) -> str:
    """what the device tree tells the kernel; it never names an FP16 extension (contracts: guest_abi.fp16_isa_gating)"""
    found = set(re.findall(rb"rv64[a-z0-9_]+(?=\0)", dtb))
    if len(found) != 1:
        raise SystemExit(f"linux_guest: a device tree with {len(found)} ISA strings")
    return found.pop().decode()


def boot_manifest(reg: dict, prof: dict, mode: str, tests: str, files: dict, layout: dict, source_sha: str) -> OrderedDict:
    abi = reg["versions"]["project_abi_version"]
    mailbox = next(r for r in reg["memory_map"]["dram_layout"] if r["name"] == "MAILBOX")
    sha = {k: flow.sha256_file(p) for k, p in files.items()}
    perms = {**{k: v[2] for k, v in SHARED.items()}, "dtb": "R"}
    return OrderedDict([
        ("magic", reg["image_manifest"]["magic"]), ("manifest_version", reg["image_manifest"]["manifest_version"]),
        ("schema_version", reg["result_schema"]["version"]), ("isa_class", "RV64-LE"),
        ("isa_string", isa_string(files["dtb"].read_bytes())), ("hardware_profile_id", prof["id"]), ("vlen_bits", prof["vlen_bits"]),
        ("spm_isa_version", reg["versions"]["spm_isa_version"]["packed"] if prof["mode"] == "cf" else "0x0000"),
        ("project_abi_version", "%d.%d.0" % (abi["major"], abi["minor"])), ("boot_mode", mode),
        ("entry_pc", layout["opensbi"]), ("trap_vector", layout["opensbi"]),
        ("segments", [OrderedDict([("name", k), ("file", p.name), ("gpa", layout[k]), ("size", hex(p.stat().st_size)),
                                   ("perms", perms[k]), ("sha256", sha[k])]) for k, p in files.items()]),
        ("stack", OrderedDict(zip(("base", "size"), STACK))), ("bss", OrderedDict(zip(("base", "size"), BSS))),
        ("mailbox", OrderedDict([("gpa", hex(int(mailbox["base"], 16))), ("size", hex(int(mailbox["size"], 16)))])),
        ("image_sha256", sha["kernel"]), ("opensbi_sha256", sha["opensbi"]), ("kernel_image_sha256", sha["kernel"]),
        ("dtb_sha256", sha["dtb"]), ("initramfs_sha256", sha["initramfs"]), ("source_sha", source_sha),
        ("build_id", f"linux-rvv-{prof['id']}-{mode}-{tests}"), ("pid1_ready_marker", MARKER)])


def install(src: Path, out: Path, source_sha: str) -> OrderedDict:
    """fill OUT/guest/linux from the guest bundle SRC; returns what INDEX.json says about it"""
    man = json.loads((src / "manifest.json").read_text())
    if man.get("manifest_schema") != SCHEMA:
        raise SystemExit(f"linux_guest: {src} is not a {SCHEMA} bundle")
    listed, now = {**man["guest_sources_sha256"], **man["rvv_sources_sha256"]}, current_sources()
    if other := sorted(p for p in {*listed, *now} if listed.get(p) != now.get(p)):
        raise SystemExit(f"linux_guest: {src} was built from other sources than this tree has: {', '.join(other[:5])}"
                         f"{f' and {len(other) - 5} more' if len(other) > 5 else ''}; rebuild it with linux/rvv/build_rvv_guest.py")
    dst = out / DIR
    dst.mkdir(parents=True)

    def take(name: str, to: str) -> Path:
        f, p = man["files"].get(name), src / name
        if f is None or not p.is_file() or (p.stat().st_size, flow.sha256_file(p)) != (f["bytes"], f["sha256"]):
            raise SystemExit(f"linux_guest: {p} is not the file that the manifest of the guest bundle lists")
        shutil.copyfile(p, dst / to)
        return dst / to

    shared = OrderedDict((k, take(name, to)) for k, (name, to, _) in SHARED.items())
    dtb = {(m, t): take(f"u50/{m}.{t}.dtb", f"{m}.{t}.dtb") for _, m, t in boots()}
    reg = json.loads((ROOT / "contracts/interface_registry.json").read_text())
    schema = json.loads((ROOT / "contracts/generated/image_manifest.schema.json").read_text())
    for vlen, variant, pid in plan.order():
        for v, mode, tests in boots():
            if v == variant:
                m = boot_manifest(reg, dict(id=pid, vlen_bits=vlen, mode=variant), mode, tests, {**shared, "dtb": dtb[mode, tests]},
                                  man["layout"], source_sha)
                if errs := flow.minischema.errors(schema, m):
                    raise SystemExit(f"linux_guest: manifest of {pid} {mode} {tests}: {'; '.join(errs)}")
                (dst / f"{pid}.{mode}.{tests}.manifest.json").write_text(json.dumps(m, indent=1) + "\n")
    shutil.copyfile(src / "manifest.json", dst / RECORD)
    return OrderedDict([("bundle", f"{DIR}/{RECORD}"), ("bundle_sha256", flow.sha256_file(dst / RECORD)),
                        ("kernel_release", man["kernel_release"]), ("user_state", "LINUX_RVV")]
                       + [(k + "_sha256", flow.sha256_file(p)) for k, p in shared.items()])
