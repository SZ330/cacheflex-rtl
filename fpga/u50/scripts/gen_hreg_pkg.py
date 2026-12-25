#!/usr/bin/env python3
"""Generate fpga/u50/rtl/cf_u50_hreg_pkg.sv from contracts/interface_registry.json.

The U50 RTL consumes HREG-MAP-1 offsets / bits / error codes, the MEM-MAP-1 DRAM window and mailbox
layout, and the ABI version words only through this generated package (registry change_policy:
downstream RTL takes constants from the registry, never by hand).

  gen_hreg_pkg.py --generate   rewrite the package
  gen_hreg_pkg.py --check      exit 1 when the committed package is stale

The package carries no registry hash, registry version or description: it changes only when a value it renders
changes (offsets, bits, codes, register names, memory map, ABI versions, profile code rule), so prose edits and
additions elsewhere in the registry never make it, or the Vivado evidence built from it, stale.
--check compares the full rendered text, so any drift of a consumed value still fails.
"""

import argparse
import json
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parents[3]
REGISTRY = ROOT / "contracts" / "interface_registry.json"
OUT = ROOT / "fpga" / "u50" / "rtl" / "cf_u50_hreg_pkg.sv"


def _int(v):
    return int(v, 0) if isinstance(v, str) else int(v)


def _ident(name):
    return name.upper().replace("-", "_").replace(" ", "_")


def dram_sizes(mm):
    """DRAM apertures the U50 RTL uses.  A bare-metal U50 build backs the DRAM below EXTENDED_RAM only."""
    sizes = {k: _int(mm["dram_size_by_environment"][k]) for k in ("fpga_hardware_emulation", "rtl_sim", "u50_board")}
    layout = {r["name"]: _int(r["base"]) for r in mm["dram_layout"]}
    bare = layout["EXTENDED_RAM"] - _int(mm["windows"]["dram"]["base"])
    listed = mm["dram_size_by_environment"].get("u50_board_bare_metal")
    if listed is not None and _int(listed) != bare:
        raise SystemExit("u50_board_bare_metal is %s, but EXTENDED_RAM starts after 0x%X bytes" % (listed, bare))
    return dict(sizes, u50_board_bare_metal=bare)


def render(reg):
    hr = reg["host_registers"]
    mm = reg["memory_map"]
    lines = [
        "// GENERATED FILE - DO NOT EDIT.",
        "// Source: contracts/interface_registry.json",
        "// Regenerate: python3 fpga/u50/scripts/gen_hreg_pkg.py --generate ; verify: --check",
        "//",
        "// %s host-to-card registers (U50_FPGA_HOST_SPEC.md section 3), %s guest DRAM window and" % (hr["id"], mm["id"]),
        "// mailbox layout, ABI version words and hardware_profile_code rule for the U50 shell RTL.",
        "/* verilator lint_off UNUSEDPARAM */",
        "package cf_u50_hreg_pkg;",
        "",
        "  localparam int unsigned HREG_APERTURE_BYTES = %d;" % _int(hr["aperture_bytes"]),
        "  localparam int unsigned HREG_ACCESS_WIDTH_BITS = %d;" % hr["access_width_bits"],
        "  localparam logic [31:0] HREG_DEVICE_ID_MAGIC = 32'h%08X;" % _int(hr["device_id"]),
        "  localparam logic [31:0] HREG_ABI_VERSION_VALUE = 32'h%08X;" % _int(hr["abi_version"]),
        "",
        "  // Register offsets relative to HOST_REG_BASE (%s endian, 32-bit word access)." % hr["endianness"],
    ]
    for r in hr["registers"]:
        lines.append("  localparam logic [6:0] HREG_%s = 7'h%02X; // %s" % (r["name"], _int(r["offset"]), r["access"]))
    lines.append("")
    lines.append("  // HOST_REG_BASE per integration flow / XRT control protocol.")
    seen = set()
    for b in hr["base_offsets"]:
        name = "HOST_REG_BASE_%s_%s" % (_ident(b["flow"]), _ident(b["control_protocol"]))
        if name in seen:
            continue
        seen.add(name)
        lines.append("  localparam int unsigned %s = 'h%X;" % (name, _int(b["host_reg_base"])))
    for group, prefix in (("capability_bits", "HREG_CAP"), ("control_bits", "HREG_CONTROL"),
                          ("status_bits", "HREG_STATUS"), ("irq_bits", "HREG_IRQ")):
        lines.append("")
        lines.append("  // %s (bit positions)" % group)
        for b in hr[group]:
            lines.append("  localparam int unsigned %s_%s = %d;" % (prefix, b["name"], b["bit"]))
    lines.append("")
    lines.append("  // ERROR_CODE values")
    for e in hr["error_codes"]:
        lines.append("  localparam logic [7:0] HREG_ERR_%s = 8'h%02X;" % (e["name"], _int(e["value"])))
    lines.append("")
    lines.append("  // %s guest physical windows" % mm["id"])
    dram = mm["windows"]["dram"]
    dram_base = _int(dram["base"])
    lines.append("  localparam logic [63:0] MM_DRAM_BASE = 64'h%016X;" % dram_base)
    lines.append("  localparam logic [63:0] MM_DRAM_LIMIT = 64'h%016X;" % _int(dram["limit"]))
    lines.append("  // u50_board_bare_metal: the 256 MiB below EXTENDED_RAM, one HBM pseudo-channel (BOARD-MEM-01)")
    for env, size in sorted(dram_sizes(mm).items()):
        lines.append("  localparam logic [63:0] MM_DRAM_SIZE_%s = 64'h%016X;" % (_ident(env), size))
    for w in ("boot_low", "mmio"):
        win = mm["windows"][w]
        lines.append("  localparam logic [63:0] MM_%s_BASE = 64'h%016X;" % (_ident(w), _int(win["base"])))
        lines.append("  localparam logic [63:0] MM_%s_LIMIT = 64'h%016X;" % (_ident(w), _int(win["limit"])))
    mailbox = [r for r in mm["dram_layout"] if r["name"] == "MAILBOX"][0]
    lines.append("  localparam logic [63:0] MM_MAILBOX_BASE = 64'h%016X;" % _int(mailbox["base"]))
    lines.append("  localparam logic [63:0] MM_MAILBOX_SIZE = 64'h%016X;" % _int(mailbox["size"]))
    params = [r for r in mm["dram_layout"] if r["name"] == "RUN_PARAMS"][0]
    lines.append("  localparam logic [63:0] MM_RUN_PARAMS_BASE = 64'h%016X;" % _int(params["base"]))
    lines.append("  localparam logic [63:0] MM_RUN_PARAMS_SIZE = 64'h%016X;" % _int(params["size"]))
    lines.append("")
    lines.append("  // Mailbox layout (byte offsets from MM_MAILBOX_BASE)")
    for f in mm["mailbox_layout"]:
        lines.append("  localparam int unsigned MB_%s_OFFSET = 'h%02X; // %s" % (_ident(f["name"]), _int(f["offset"]),
                                                                            f["type"]))
        if "value" in f:
            lines.append("  localparam logic [31:0] MB_%s_VALUE = 32'h%08X;" % (_ident(f["name"]), _int(f["value"])))
    for s in mm["mailbox_states"]:
        lines.append("  localparam logic [31:0] %s = 32'd%d;" % (_ident(s["name"]), s["value"]))
    for b in mm["boot_modes"]:
        lines.append("  localparam logic [31:0] BOOT_MODE_%s = 32'd%d;" % (_ident(b["name"]), _int(b["value"])))
    lines.append("")
    v = reg["versions"]
    lines.append("  localparam logic [31:0] PROJECT_ABI_VERSION = 32'h%08X;" % _int(v["project_abi_version"]["packed"]))
    lines.append("  localparam logic [31:0] SPM_ISA_VERSION = 32'h%08X;" % _int(v["spm_isa_version"]["packed"]))
    lines.append("")
    hp = reg["hardware_profiles"]
    modes = {}
    for p in hp["profiles"]:
        modes.setdefault(p["mode"], _int(p["code"]) >> 8)
    lines.append("  // %s" % hp["code_rule"])
    for m in sorted(modes):
        lines.append("  localparam int unsigned PROFILE_MODE_%s = %d;" % (m, modes[m]))
    lines.append("")
    lines.append("  function automatic logic [31:0] profile_code(input int unsigned vlen_bits, input bit cf);")
    lines.append("    return ((cf ? 32'(PROFILE_MODE_CF) : 32'(PROFILE_MODE_BL)) << 8) | 32'($clog2(vlen_bits));")
    lines.append("  endfunction")
    lines.append("")
    lines.append("  function automatic bit vlen_bits_legal(input int unsigned vlen_bits);")
    lines.append("    return %s;" % " || ".join("vlen_bits == %d" % x for x in
                                             sorted({p["vlen_bits"] for p in hp["profiles"]})))
    lines.append("  endfunction")
    lines.append("")
    lines.append("endpackage")
    lines.append("/* verilator lint_on UNUSEDPARAM */")
    return "\n".join(lines) + "\n"


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--generate", action="store_true")
    g.add_argument("--check", action="store_true")
    a = ap.parse_args(argv)
    text = render(json.loads(REGISTRY.read_text(encoding="utf-8")))
    if a.generate:
        OUT.write_text(text, encoding="utf-8")
        print("wrote %s" % OUT.relative_to(ROOT))
        return 0
    if not OUT.is_file() or OUT.read_text(encoding="utf-8") != text:
        print("STALE: %s does not match contracts/interface_registry.json; run --generate" % OUT.relative_to(ROOT),
              file=sys.stderr)
        return 1
    print("ok: %s matches the registry" % OUT.relative_to(ROOT))
    return 0


if __name__ == "__main__":
    sys.exit(main())
