#!/usr/bin/env python3
"""Collect the synthesizable RTL of one exported Ocelot BL / CacheFlex SoC for GUEST_KIND=1.

  soc_filelist.py list                                  show the ten profiles and whether an export exists
  soc_filelist.py collect --mode bl|cf --vlen N -o F    write F (JSON: files, SHA-256, include dirs, defines)
  soc_filelist.py stage   --mode bl|cf --vlen N -d DIR  copy that closure into DIR and write DIR/soc.json

The exports are the firtool collateral of the qualified Phase 1 (BL) and Phase 2 (CF) Chipyard builds, read
from <export-root>/phase1_bl_qual and <export-root>/phase2_cf_rtl (--export-root, default
$SOLACE_BUILD_CACHE).  They are only ever read.  The closure is every module reachable from ChipTop (the
SoC) and SerialRAM (the TLSerdes / TSI bridge); harness models (SimDRAM, SimSerial, SimUART, SimJTAG,
TestHarness, UARTAdapter) must not be reachable, and the two simulation-only clock cells are replaced by
fpga/u50/rtl/soc/cf_u50_soc_cells.sv.

`stage` refuses an export whose Ocelot SystemVerilog is not that of the generators/boom commit pinned in
contracts/source_lock.json: receipts and bundles name the pins, and an export tree outlives a change of them.
The commit's files are read from the submodule's object store, never from its checkout.  Generated Verilog (the
Chisel sources) cannot be compared this way, so export with build_sim.sh from a clean checkout of the pins.
"""
from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
from pathlib import Path

U50 = Path(__file__).resolve().parents[1]
RTL_SOC = U50 / "rtl" / "soc"
BOOM = "3rdparty/chipyard/generators/boom"            # the Ocelot source
VLENS = (128, 256, 512, 1024, 2048)
BL_CONFIG = {128: "SmallBobcatV128Config", 256: "SmallBobcatConfig", 512: "SmallBobcatV512Config",
             1024: "SmallBobcatV1024Config", 2048: "SmallBobcatV2048Config"}
ROOTS = ("ChipTop", "SerialRAM")
REPLACED = ("EICG_wrapper", "ClockDividerN")          # cf_u50_soc_cells.sv
FORBIDDEN = ("SimDRAM", "SimSerial", "SimUART", "SimJTAG", "SimDTM", "TestHarness", "UARTAdapter", "TestDriver")
ADAPTER = ("cf_u50_soc_cells.sv", "cf_u50_tsi_host.sv", "cf_u50_ocelot_guest.sv")
DEFINES = {"bl": ["CF_U50_SOC_GUEST"], "cf": ["CF_U50_SOC_GUEST", "CF_U50_SOC_CF"]}

# Fix-ups applied to the staged copy only: {file: [(exact old text, new text, why)]}.  Each old text must occur
# exactly once.  They fix a type Vivado rejects and incomplete case statements that infer latches with unclocked gate
# pins (check_timing no_clock); no reachable state behaves differently (tests/fpga/test_u50_soc.py compares old and new
# tt_mask_fsm cycle by cycle).  All are recorded in soc.json, and the co-simulation (run_soc_sim.py) builds the same
# staged files.
FIXUPS = {
    "tt_id.sv": [
        ("id_state_replay <= '0;", "id_state_replay <= tt_briscv_pkg::inst_state_e'('0);",
         "Synth 8-9123: enum variable assigned an uncast literal (same all-zero value)"),
    ],
    "tt_mask_fsm.sv": [
        ("""        num_transactions_next = num_transactions - mask_idx_valid_next;
      end
    endcase""", """        num_transactions_next = num_transactions - mask_idx_valid_next;
      end
      default: num_transactions_next = num_transactions;
    endcase""",
         "latch: in WAIT the latch held the value that num_transactions took on the edge that entered WAIT"),
        ("""          mask_fsm_next_state = SEND;
      end
    endcase""", """          mask_fsm_next_state = SEND;
      end
      default: mask_fsm_next_state = IDLE;
    endcase""", "latch: only the unused fourth state encoding was uncovered"),
    ],
}

_COMMENT = re.compile(r"//[^\n]*|/\*.*?\*/", re.S)
_DECL = re.compile(r"^\s*(module|package)\s+(?:automatic\s+)?([A-Za-z_]\w*)", re.M)
_IDENT = re.compile(r"[A-Za-z_]\w*")


class ExportError(RuntimeError):
    pass


def profile_dir(root: Path, mode: str, vlen: int) -> Path:
    if mode == "bl":
        return root / "phase1_bl_qual" / f"vlen_{vlen}" / "generated-src" / f"chipyard.TestHarness.{BL_CONFIG[vlen]}"
    return root / "phase2_cf_rtl" / f"vlen_{vlen}" / "generated-src" / f"chipyard.TestHarness.U50CacheFlexVLEN{vlen}Config"


def default_root() -> Path | None:
    r = os.environ.get("SOLACE_BUILD_CACHE")
    return Path(r) if r else None


def sha256(p: Path) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as fh:
        for b in iter(lambda: fh.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


def closure(collateral: Path) -> list[Path]:
    """Files reachable from ROOTS, packages first, then in name order."""
    decl: dict[str, Path] = {}
    uses: dict[Path, set[str]] = {}
    is_pkg: set[Path] = set()
    for f in sorted(collateral.iterdir()):
        if f.suffix not in (".v", ".sv") or not f.is_file():
            continue
        text = _COMMENT.sub(" ", f.read_text(errors="replace"))
        for kind, name in _DECL.findall(text):
            if name in decl and decl[name] != f:
                raise ExportError(f"module {name} is defined in both {decl[name].name} and {f.name}")
            decl[name] = f
            if kind == "package":
                is_pkg.add(f)
        uses[f] = set(_IDENT.findall(text))
    missing = [r for r in ROOTS if r not in decl]
    if missing:
        raise ExportError(f"{collateral}: no module {missing}")
    todo, seen = [decl[r] for r in ROOTS], set()
    while todo:
        f = todo.pop()
        if f in seen:
            continue
        seen.add(f)
        for name in uses[f]:
            g = decl.get(name)
            if g is not None and name not in REPLACED and g not in seen:
                todo.append(g)
    bad = [f.name for f in seen if f.stem in FORBIDDEN]
    if bad:
        raise ExportError(f"harness models are reachable from {ROOTS}: {bad}")
    return sorted(seen, key=lambda f: (f not in is_pkg, f.name))


def _includes(files: list[Path]) -> list[Path]:
    """`include files used by the closure (they stay next to the sources)."""
    out: set[Path] = set()
    todo = list(files)
    while todo:
        f = todo.pop()
        for inc in re.findall(r'`include\s+"([^"]+)"', f.read_text(errors="replace")):
            p = f.parent / inc
            if p.is_file() and p not in out:
                out.add(p)
                todo.append(p)
    return sorted(out)


def collect(root: Path, mode: str, vlen: int) -> dict:
    d = profile_dir(root, mode, vlen)
    coll = d / "gen-collateral"
    if not coll.is_dir():
        raise ExportError(f"no {mode.upper()} VLEN={vlen} export at {d}")
    files = closure(coll)
    incs = _includes(files)
    adapter = [RTL_SOC / n for n in ADAPTER]
    digest = hashlib.sha256()
    entries = []
    for f in files + incs:
        s = sha256(f)
        digest.update(f"{f.name} {s}\n".encode())
        entries.append({"path": str(f), "sha256": s, "kind": "include" if f in incs else "source"})
    return {
        "mode": mode, "vlen_bits": vlen, "config": d.name, "export_dir": str(d),
        "export_sha256": digest.hexdigest(), "export_files": entries,
        "adapter_files": [{"path": str(f), "sha256": sha256(f)} for f in adapter],
        "include_dirs": [str(coll)], "defines": list(DEFINES[mode]),
    }


def ocelot_pin() -> str:
    pins = json.loads((U50.parents[1] / "contracts/source_lock.json").read_text())["pins"]
    return next(p["sha"] for p in pins if p["path"] == BOOM)


def _plain(text: bytes) -> bytes:
    """without what firtool adds to a source it copies: a banner line and one end of line"""
    return re.sub(rb"\A// Generated by CIRCT firtool-[^\n]*\n", b"", text).rstrip()


def ocelot_sources(sha: str) -> dict[str, set[bytes]]:
    """{file name: contents} of the SystemVerilog that the Ocelot commit `sha` hands to firtool"""
    r = subprocess.run(["git", "-C", str(U50.parents[1] / BOOM), "archive", sha, "src/main/resources/vsrc"], capture_output=True)
    if r.returncode:
        raise ExportError(f"cannot read the pinned Ocelot commit {sha} from {BOOM}: {r.stderr.decode(errors='replace').strip()}")
    out: dict[str, set[bytes]] = {}
    with tarfile.open(fileobj=io.BytesIO(r.stdout)) as tar:
        for m in tar:
            if m.isfile() and Path(m.name).suffix in (".v", ".sv", ".vi", ".vh", ".svh"):
                out.setdefault(Path(m.name).name, set()).add(_plain(tar.extractfile(m).read()))
    return out


def check_ocelot(files: list[Path]) -> str:
    """The pinned Ocelot commit, if every exported file that Ocelot supplies is the one of that commit"""
    pin = ocelot_pin()
    want = ocelot_sources(pin)
    ours = [f for f in files if f.name in want]
    bad = sorted(f.name for f in ours if _plain(f.read_bytes()) not in want[f.name])
    if bad or not ours:
        raise ExportError(f"the export was not made from the pinned Ocelot commit {pin}: "
                          + (f"{', '.join(bad)} differ" if bad else "it has no Ocelot source") + "; export the SoC again")
    return pin


def require_pinned(man: dict, what: str) -> None:
    """Receipts and bundles name the pins of HEAD, so what they describe must be built from them."""
    if man.get("ocelot") != ocelot_pin():
        raise ExportError(f"{what} was not built from the pinned Ocelot commit {ocelot_pin()} (soc.json names "
                          f"{man.get('ocelot') or 'none'}): export, stage and build it again")


def stage(root: Path, mode: str, vlen: int, dst: Path) -> dict:
    """Copy the closure (a build must not depend on a cache another task may rebuild)."""
    man = collect(root, mode, vlen)
    man["ocelot"] = check_ocelot([Path(e["path"]) for e in man["export_files"]])
    dst.mkdir(parents=True, exist_ok=True)
    for e in man["export_files"]:
        src = Path(e["path"])
        out = dst / src.name
        shutil.copyfile(src, out)
        if sha256(out) != e["sha256"]:
            raise ExportError(f"{src} changed while it was copied")
        e["path"] = src.name
        if src.name in FIXUPS:
            text = out.read_text()
            for old, new, why in FIXUPS[src.name]:
                if text.count(old) != 1:
                    raise ExportError(f"{src.name}: fix-up text occurs {text.count(old)} times: {old!r}")
                text = text.replace(old, new)
            out.write_text(text)
            e["fixups"] = [{"old": o, "new": n, "why": w} for o, n, w in FIXUPS[src.name]]
            e["staged_sha256"] = sha256(out)
    man["include_dirs"] = ["."]
    (dst / "soc.json").write_text(json.dumps(man, indent=1) + "\n")
    return man


def load_staged(d: Path) -> dict:
    """Read DIR/soc.json, make its export paths absolute and verify every SHA-256."""
    d = d.resolve()
    man = json.loads((d / "soc.json").read_text())
    digest = hashlib.sha256()
    for e in man["export_files"]:
        e["path"] = str(d / e["path"])
        if sha256(Path(e["path"])) != e.get("staged_sha256", e["sha256"]):
            raise ExportError(f"{e['path']} does not match soc.json")
        digest.update(f"{Path(e['path']).name} {e['sha256']}\n".encode())
    if digest.hexdigest() != man["export_sha256"]:
        raise ExportError(f"{d}/soc.json: export_sha256 mismatch")
    man["adapter_files"] = [{"path": str(RTL_SOC / n), "sha256": sha256(RTL_SOC / n)} for n in ADAPTER]
    man["include_dirs"] = [str(d / i) for i in man["include_dirs"]]
    return man


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("action", choices=("list", "collect", "stage"))
    ap.add_argument("--export-root", type=Path, default=default_root())
    ap.add_argument("--mode", choices=("bl", "cf"))
    ap.add_argument("--vlen", type=int, choices=VLENS)
    ap.add_argument("-o", "--out", type=Path)
    ap.add_argument("-d", "--dir", type=Path)
    a = ap.parse_args(argv)
    if a.export_root is None:
        ap.error("--export-root is required when SOLACE_BUILD_CACHE is not set")
    try:
        if a.action == "list":
            for m in ("bl", "cf"):
                for v in VLENS:
                    d = profile_dir(a.export_root, m, v)
                    print(f"{m} {v:5d} {'present' if (d / 'gen-collateral').is_dir() else 'missing'}  {d}")
            return 0
        if a.mode is None or a.vlen is None:
            ap.error("--mode and --vlen are required")
        if a.action == "stage":
            if a.dir is None:
                ap.error("stage needs --dir")
            man = stage(a.export_root, a.mode, a.vlen, a.dir)
        else:
            man = collect(a.export_root, a.mode, a.vlen)
            if a.out:
                a.out.write_text(json.dumps(man, indent=1) + "\n")
        n = sum(e["kind"] == "source" for e in man["export_files"])
        print(f"{man['config']}: {n} sources, export_sha256={man['export_sha256']}")
        return 0
    except ExportError as e:
        print(f"soc_filelist: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
