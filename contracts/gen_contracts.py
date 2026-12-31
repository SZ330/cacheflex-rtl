#!/usr/bin/env python3
"""Deterministic generator for CacheFlex contract artifacts (IC-002/IC-003).

Reads contracts/interface_registry.json and emits C headers, Scala constants,
the golden assembler/disassembler table and JSON Schemas into
contracts/generated/.

  python3 contracts/gen_contracts.py --generate   # (re)write all outputs
  python3 contracts/gen_contracts.py --check      # fail on any drift
"""

import argparse
import hashlib
import json
import pathlib
import re
import sys
from collections import OrderedDict
from typing import Any, Callable, Dict, List

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))

from cfcontracts.isa import (assemble, compute_match_mask, decode, disassemble, encode,  # noqa: E402
                             match_mask_to_bitpat, operand_fields)
from cfcontracts.layout import ioctl_number, struct_by_name, struct_layout  # noqa: E402
from cfcontracts.registry import (GENERATED_DIR, REGISTRY_PATH, field_mask,  # noqa: E402
                                  forbidden_isa_ext_pattern, load_registry, profiles, source_lock_pins,
                                  to_int)

GENERATOR = "contracts/gen_contracts.py"


class Ctx:
    def __init__(self, reg: Dict[str, Any], sha: str):
        self.reg = reg
        self.sha = sha
        self.version = reg["registry"]["registry_version"]


def banner(ctx: Ctx, prefix: str) -> str:
    lines = [
        "GENERATED FILE - DO NOT EDIT.",
        "Source: contracts/interface_registry.json v%s" % ctx.version,
        "Registry SHA-256: %s" % ctx.sha,
        "Regenerate: python3 %s --generate ; verify: --check" % GENERATOR,
    ]
    return "\n".join(prefix + l for l in lines) + "\n"


def hx(v: int, width: int = 8) -> str:
    return "0x%0*X" % (width, v)


def cname(s: str) -> str:
    return s.upper().replace("-", "_").replace(".", "_")


# --------------------------------------------------------------------------- C


def c_prologue(ctx: Ctx, guard: str, includes: str) -> List[str]:
    out = ["/*", banner(ctx, " * ").rstrip("\n"), " */", "#ifndef %s" % guard, "#define %s" % guard, ""]
    if includes:
        out += [includes, ""]
    out += ["#ifndef CF_STATIC_ASSERT",
            "#if defined(__cplusplus)",
            "#define CF_STATIC_ASSERT(c, m) static_assert(c, m)",
            "#else",
            "#define CF_STATIC_ASSERT(c, m) _Static_assert(c, m)",
            "#endif",
            "#endif",
            ""]
    return out


STDINT_INCLUDE = "#if defined(__KERNEL__)\n#include <linux/types.h>\n#else\n#include <stdint.h>\n#endif"


def c_field_macros(prefix: str, fields: List[Dict[str, Any]], ull: bool = True) -> List[str]:
    out = []
    suffix = "ull" if ull else "u"
    for f in fields:
        width = f["msb"] - f["lsb"] + 1
        m = field_mask(f["msb"], f["lsb"])
        n = "%s_%s" % (prefix, cname(f["name"]))
        out.append("#define %s_SHIFT %d" % (n, f["lsb"]))
        out.append("#define %s_WIDTH %d" % (n, width))
        out.append("#define %s_MASK 0x%016X%s" % (n, m, suffix) if ull else "#define %s_MASK 0x%08X%s" % (n, m, suffix))
    return out


def gen_isa_h(ctx: Ctx) -> str:
    reg = ctx.reg
    v = reg["versions"]
    out = c_prologue(ctx, "CACHEFLEX_ISA_H", STDINT_INCLUDE)
    out += ["#define CF_REGISTRY_VERSION \"%s\"" % ctx.version,
            "#define CF_REGISTRY_SHA256 \"%s\"" % ctx.sha,
            "#define CF_PROJECT_ABI_VERSION %su" % v["project_abi_version"]["packed"],
            "#define CF_SPM_ISA_VERSION %su" % v["spm_isa_version"]["packed"],
            "",
            "/* Opcode spaces */"]
    for name, sp in reg["isa"]["opcode_spaces"].items():
        out.append("#define CF_OPCODE_%s %su" % (cname(name), sp["opcode"]))
    out += ["", "/* Instruction word fields */",
            "#define CF_INSN_OPCODE_SHIFT 0", "#define CF_INSN_RD_SHIFT 7", "#define CF_INSN_FUNCT3_SHIFT 12",
            "#define CF_INSN_RS1_SHIFT 15", "#define CF_INSN_RS2_SHIFT 20", "#define CF_INSN_VM_SHIFT 25",
            "#define CF_INSN_FUNCT7_SHIFT 25", "#define CF_INSN_REG_MASK 0x1Fu", ""]
    op_ids = {o["name"]: o["op_id"] for o in reg["exceptions"]["spm_fault"]["op_ids"]}
    for ins in reg["isa"]["instructions"]:
        n = cname(ins["mnemonic"])
        match, mask = compute_match_mask(ins)
        f3 = next(f for f in ins["fields"] if f["name"] == "funct3")
        out.append("/* %s: %s (%s, privilege %s) */" % (ins["mnemonic"], ins["asm"], ins["opcode_space"], ins["privilege"]))
        out.append("#define CF_MATCH_%s %su" % (n, hx(match)))
        out.append("#define CF_MASK_%s %su" % (n, hx(mask)))
        out.append("#define CF_FUNCT3_%s %su" % (n, f3["value"]))
        out.append("#define CF_OP_ID_%s %du" % (n, op_ids[ins["mnemonic"]]))
        params = [a for a in ins["asm_operands"]]
        terms = ["CF_MATCH_%s" % n]
        for f in operand_fields(ins):
            width = f["msb"] - f["lsb"] + 1
            terms.append("((((uint32_t)(%s)) & 0x%Xu) << %d)" % (f["name"], (1 << width) - 1, f["lsb"]))
        out.append("#define CF_ENCODE_%s(%s) ((uint32_t)(%s))" % (n, ", ".join(params), " | ".join(terms)))
        out.append("#define CF_IS_%s(w) ((((uint32_t)(w)) & CF_MASK_%s) == CF_MATCH_%s)" % (n, n, n))
        out.append("")
    out.append("/* CSRs (supervisor custom block) */")
    for c in reg["csrs"]["registers"]:
        n = cname(c["name"])
        out.append("#define CF_CSR_%s %su" % (n, c["address"]))
    out.append("")
    for c in reg["csrs"]["registers"]:
        out.append("/* %s fields (%s) */" % (c["name"], c["access"]))
        out += c_field_macros("CF_" + cname(c["name"]), c["fields"])
        for fname, val in c.get("constant_fields", {}).items():
            out.append("#define CF_%s_%s_VALUE %su" % (cname(c["name"]), cname(fname), val))
        if "alignment" in c:
            out.append("#define CF_%s_ALIGN_BYTES %du" % (cname(c["name"]), c["alignment"]["bytes"]))
        out.append("")
    ctl_faults = next(f for f in reg["csrs"]["registers"][0]["fields"] if f["name"] == "FAULTS")
    exc = reg["exceptions"]["spm_fault"]
    out += ["/* spm_fault: custom synchronous exception, delegable via medeleg[%d] */" % exc["cause"],
            "#define CF_CAUSE_SPM_FAULT %du" % exc["cause"],
            "#define CF_MEDELEG_SPM_FAULT_BIT %d" % exc["cause"]]
    for code in exc["codes"]:
        out.append("#define CF_SPM_FAULT_%s 0x%02Xu" % (code["name"], code["code"]))
    for code in exc["codes"]:
        out.append("#define CF_SPM_CTL_FAULT_BIT_%s %d" % (code["name"], ctl_faults["lsb"] + code["code"] - 1))
    out += c_field_macros("CF_SPM_FAULT_TVAL", exc["tval_layout"]["fields"])
    out.append("#define CF_SPM_FAULT_TVAL(subcode, op_id, operand) ((((uint64_t)(subcode)) << CF_SPM_FAULT_TVAL_SUBCODE_SHIFT) | "
               "(((uint64_t)(op_id) & 0xFull) << CF_SPM_FAULT_TVAL_OP_ID_SHIFT) | (((uint64_t)(operand)) & CF_SPM_FAULT_TVAL_OPERAND_MASK))")
    out.append("")
    out.append("/* spm_allocate / spm_deallocate rs1 operand */")
    out += c_field_macros("CF_WAY_OPERAND", reg["isa"]["operand_formats"]["way_operand"]["fields"])
    out.append("")
    out.append("/* spm_config selectors (x[rs1]) */")
    for s in reg["isa"]["operand_formats"]["config_selectors"]:
        out.append("#define CF_SPM_CONFIG_SEL_%s %du" % (cname(s["name"]), s["value"]))
    out.append("")
    g = reg["spm"]["geometry"]
    out.append("/* SPM / private-L2 reference geometry */")
    for k in ("l2_bytes", "l2_ways", "line_bytes", "sets", "way_bytes", "log2_way_bytes", "slot_bytes",
              "slots_total", "min_normal_ways", "max_spm_ways"):
        out.append("#define CF_SPM_%s %du" % (cname(k), g[k]))
    out.append("#define CF_BRIDGE_BYTES %du" % reg["isa"]["bridge_granularity"]["bytes"])
    out += ["", "#endif /* CACHEFLEX_ISA_H */", ""]
    return "\n".join(out)


def c_struct(reg: Dict[str, Any], s: Dict[str, Any], ctype: Dict[str, str]) -> List[str]:
    fields, size = struct_layout(s["fields"])
    out = ["struct %s {" % s["name"]]
    for f in fields:
        t = ctype[f["base"]]
        arr = "[%d]" % f["count"] if f["count"] > 1 or "[" in f["type"] else ""
        out.append("    %s %s%s;" % (t, f["name"], arr))
    out.append("};")
    if s.get("typedef"):
        out.append("typedef struct %s %s;" % (s["name"], s["typedef"]))
    out.append("CF_STATIC_ASSERT(sizeof(struct %s) == %d, \"%s size\");" % (s["name"], size, s["name"]))
    for f in fields:
        out.append("CF_STATIC_ASSERT(__builtin_offsetof(struct %s, %s) == %d, \"%s.%s offset\");"
                   % (s["name"], f["name"], f["offset"], s["name"], f["name"]))
    return out


def gen_uapi_h(ctx: Ctx) -> str:
    reg = ctx.reg
    u = reg["linux_uapi"]
    inc = ("#if defined(__KERNEL__) || defined(__linux__)\n#include <linux/types.h>\n#include <linux/ioctl.h>\n"
           "typedef __u32 cf_u32;\ntypedef __u64 cf_u64;\n#else\n#include <stdint.h>\n"
           "typedef uint32_t cf_u32;\ntypedef uint64_t cf_u64;\n#endif")
    out = c_prologue(ctx, "CACHEFLEX_UAPI_H", inc)
    ver = reg["versions"]["linux_uapi_version"]
    out += ["/* /dev/cacheflex Linux UAPI (%s) */" % ", ".join(u["requirements"]),
            "#define CF_UAPI_DEVICE \"%s\"" % u["device"],
            "#define CF_UAPI_VERSION %su" % ver["packed"],
            "#define CF_UAPI_VERSION_MAJOR %du" % ver["major"],
            "#define CF_UAPI_VERSION_MINOR %du" % ver["minor"],
            "#define CF_IOC_TYPE %su" % u["ioctl_type"],
            ""]
    ctype = {"u32": "cf_u32", "u64": "cf_u64", "char": "char"}
    for s in u["structs"]:
        out += c_struct(reg, s, ctype)
        out.append("")
    out.append("/* ioctl numbers: asm-generic _IOC(dir, CF_IOC_TYPE, nr, sizeof(struct)) */")
    for cmd in u["commands"]:
        out.append("#define %s 0x%08Xu" % (cmd["name"], ioctl_number(reg, cmd)))
    out.append("")
    macro = {"W": "_IOW", "R": "_IOR", "RW": "_IOWR"}
    out.append("#if defined(_IOWR) && defined(_IOW)")
    for cmd in u["commands"]:
        out.append("CF_STATIC_ASSERT(%s == %s(CF_IOC_TYPE, %d, struct %s), \"%s encoding\");"
                   % (cmd["name"], macro[cmd["dir"]], cmd["nr"], cmd["struct"], cmd["name"]))
    out.append("#endif")
    out.append("")
    for fl in u["release_flags"]:
        out.append("#define %s (1u << %d)" % (fl["name"], fl["bit"]))
    out.append("")
    out.append("/* capability flags (shared with cf_caps_t.flags) */")
    for fl in reg["runtime_api"]["caps_flags"]:
        out.append("#define %s (1u << %d)" % (fl["name"], fl["bit"]))
    out += ["", "#endif /* CACHEFLEX_UAPI_H */", ""]
    return "\n".join(out)


def gen_runtime_h(ctx: Ctx) -> str:
    reg = ctx.reg
    rt = reg["runtime_api"]
    out = c_prologue(ctx, "CACHEFLEX_RUNTIME_H", "#include <stddef.h>\n#include <stdint.h>")
    out += ["#include \"cacheflex_isa.h\"", "#include \"cacheflex_uapi.h\"", "",
            "#ifdef __cplusplus", "extern \"C\" {", "#endif", "",
            "#define CF_RUNTIME_API_VERSION %su" % reg["versions"]["runtime_api_version"]["packed"], "",
            "/* Error codes (negative Linux errno values, identical on bare metal and Linux) */"]
    for e in rt["error_codes"]:
        out.append("#define %s (%d)" % (e["name"], e["value"]))
    caps = rt["caps_struct"]
    out += ["", "/* %s (struct %s, %d bytes) and CF_CAP_* flags come from cacheflex_uapi.h: %s */"
            % (caps["name"], caps["c_struct"], caps["size_bytes"], caps["source"]),
            "CF_STATIC_ASSERT(sizeof(%s) == %d, \"cf_caps_t size\");" % (caps["name"], caps["size_bytes"])]
    out += ["", "/* Handle: bits[31:0] = slot index + 1 (0 invalid), bits[63:32] = generation */",
            "typedef uint64_t cf_spm_handle_t;", "#define CF_SPM_HANDLE_INVALID ((cf_spm_handle_t)0)", ""]
    gabi = reg["guest_abi"]
    out += ["/* Guest ABI %s: global -march/-mabi. %s must never appear in a global -march or ISA string. */"
            % (gabi["id"], "/".join(gabi["fp16_isa_gating"]["forbidden_extensions"])),
            "#define CF_GUEST_MARCH \"%s\"" % gabi["march"],
            "#define CF_GUEST_MABI \"%s\"" % gabi["mabi"], ""]
    stamp = gabi["abi_stamp"]
    out += ["/* IC-001 ABI stamp, placed in section %s */" % stamp["section"],
            "#define CF_ABI_STAMP_SECTION \"%s\"" % stamp["section"],
            "#define CF_ABI_STAMP_MAGIC %su" % stamp["magic"],
            "typedef struct {"]
    ctype = {"u32": "uint32_t", "u64": "uint64_t", "char": "char"}
    fields, size = struct_layout(stamp["fields"])
    for f in fields:
        arr = "[%d]" % f["count"] if "[" in f["type"] else ""
        out.append("    %s %s%s;" % (ctype[f["base"]], f["name"], arr))
    out.append("} cf_abi_stamp_t;")
    out.append("CF_STATIC_ASSERT(sizeof(cf_abi_stamp_t) == %d, \"cf_abi_stamp_t size\");" % size)
    out += ["", "/* Runtime API (ISA_ABI_SPEC.md section 5, COMPILER_SW_SPEC.md section 3) */"]
    for fn in rt["functions"]:
        out.append(fn + ";")
    out += ["", "#ifdef __cplusplus", "}", "#endif", "", "#endif /* CACHEFLEX_RUNTIME_H */", ""]
    return "\n".join(out)


def gen_host_regs_h(ctx: Ctx) -> str:
    reg = ctx.reg
    h = reg["host_registers"]
    out = c_prologue(ctx, "CACHEFLEX_HOST_REGS_H", "")
    out += ["/* Host-to-card AXI4-Lite control registers (little-endian, 32-bit word access).",
            " * Distinct from guest CacheFlex CSRs. Absolute offset = HOST_REG_BASE + offset. */",
            "#define CF_HREG_DEVICE_ID_MAGIC %su" % h["device_id"],
            "#define CF_HREG_ABI_VERSION_VALUE %su" % h["abi_version"],
            "#define CF_HREG_APERTURE_BYTES %su" % h["aperture_bytes"], ""]
    for b in h["base_offsets"]:
        out.append("#define CF_HOST_REG_BASE_%s_%s %su" % (cname(b["flow"]), cname(b["control_protocol"]).replace(" ", "_"),
                                                          b["host_reg_base"]))
    out.append("#define CF_HREG_ADDR(base, off) ((base) + (off))")
    out.append("")
    for r in h["registers"]:
        out.append("#define CF_HREG_%s %su /* %s: %s */" % (r["name"], r["offset"], r["access"], r["description"]))
    for group, prefix in (("capability_bits", "CF_HREG_CAP"), ("control_bits", "CF_HREG_CONTROL"),
                          ("status_bits", "CF_HREG_STATUS"), ("irq_bits", "CF_HREG_IRQ")):
        out.append("")
        for b in h[group]:
            out.append("#define %s_%s (1u << %d)" % (prefix, b["name"], b["bit"]))
    out.append("")
    for e in h["error_codes"]:
        out.append("#define CF_HREG_ERR_%s %su" % (e["name"], e["value"]))
    out += ["", "#endif /* CACHEFLEX_HOST_REGS_H */", ""]
    return "\n".join(out)


def gen_memmap_h(ctx: Ctx) -> str:
    reg = ctx.reg
    mm = reg["memory_map"]
    out = c_prologue(ctx, "CACHEFLEX_MEMMAP_H", "")
    out.append("/* Guest physical memory map (%s) */" % mm["id"])
    for r in mm["regions"]:
        n = cname(r["name"])
        out.append("#define CF_MM_%s_BASE %sull" % (n, r["base"]))
        out.append("#define CF_MM_%s_SIZE %sull" % (n, r["size"]))
    out.append("")
    for name, w in mm["windows"].items():
        out.append("#define CF_MM_WINDOW_%s_BASE %sull" % (cname(name), w["base"]))
        out.append("#define CF_MM_WINDOW_%s_LIMIT %sull" % (cname(name), w["limit"]))
    out.append("")
    for env, size in mm["dram_size_by_environment"].items():
        out.append("#define CF_MM_DRAM_SIZE_%s %sull" % (cname(env), size))
    out.append("")
    for r in mm["dram_layout"]:
        n = cname(r["name"])
        out.append("#define CF_MM_%s_BASE %sull" % (n, r["base"]))
        out.append("#define CF_MM_%s_SIZE %sull" % (n, r["size"]))
    out.append("")
    out.append("/* Mailbox layout (byte offsets from CF_MM_MAILBOX_BASE) */")
    for f in mm["mailbox_layout"]:
        out.append("#define CF_MB_%s_OFFSET %su /* %s */" % (cname(f["name"]), f["offset"], f["type"]))
        if "value" in f:
            out.append("#define CF_MB_%s_VALUE %su" % (cname(f["name"]), f["value"]))
    for s in mm["mailbox_states"]:
        out.append("#define CF_%s %du" % (cname(s["name"]), s["value"]))
    out.append("")
    for b in mm["boot_modes"]:
        out.append("#define CF_BOOT_MODE_%s %du" % (cname(b["name"]), b["value"]))
    pb = mm["run_param_layout"]
    out += ["", "/* Run-parameter block %s (byte offsets from CF_MM_%s_BASE) */" % (pb["id"], cname(pb["region"]))]
    for f in pb["header"]:
        out.append("#define CF_PB_%s_OFFSET %su /* %s */" % (cname(f["name"]), f["offset"], f["type"]))
        if "value" in f:
            out.append("#define CF_PB_%s_VALUE %su" % (cname(f["name"]), f["value"]))
    out += ["#define CF_PB_PARAMS_OFFSET %su" % pb["params_offset"], "#define CF_PB_PARAM_STRIDE %su" % pb["param_stride"],
            "#define CF_PB_MAX_PARAMS %du" % pb["max_params"]]
    for f in pb["param"]:
        out.append("#define CF_PB_PARAM_%s_OFFSET %su /* %s */" % (
            cname(f["name"]), f["offset"], "%s[%d]" % (f["type"], f["bytes"]) if "bytes" in f else f["type"]))
        if "bytes" in f:
            out.append("#define CF_PB_PARAM_%s_BYTES %du" % (cname(f["name"]), f["bytes"]))
    out += ["#define CF_PB_NAME_%s \"%s\"" % (cname(n), n) for n in pb["reserved_names"]]
    out += ["", "#endif /* CACHEFLEX_MEMMAP_H */", ""]
    return "\n".join(out)


def gen_profiles_h(ctx: Ctx) -> str:
    reg = ctx.reg
    out = c_prologue(ctx, "CACHEFLEX_PROFILES_H", "")
    hp = reg["hardware_profiles"]
    out.append("/* Hardware profiles; code = %s */" % hp["code_rule"])
    out.append("#define CF_PROFILE_MODE_BL 1u")
    out.append("#define CF_PROFILE_MODE_CF 2u")
    for p in profiles(reg):
        n = cname(p["id"])
        out.append("#define CF_PROFILE_%s_CODE %su" % (n, p["code"]))
        out.append("#define CF_PROFILE_%s_VLEN_BITS %du" % (n, p["vlen_bits"]))
        out.append("#define CF_PROFILE_%s_VLENB %du" % (n, p["vlenb"]))
    out.append("")
    out.append("/* X(id, code, mode, vlen_bits, vlenb, order) */")
    out.append("#define CF_HW_PROFILES(X) \\")
    rows = ["    X(%s, %su, %s, %du, %du, %du)" % (p["id"], p["code"], p["mode"], p["vlen_bits"], p["vlenb"], p["order"])
            for p in profiles(reg)]
    out.append(" \\\n".join(rows))
    out += ["", "#endif /* CACHEFLEX_PROFILES_H */", ""]
    return "\n".join(out)


# ----------------------------------------------------------------------- Scala


def gen_scala(ctx: Ctx) -> str:
    reg = ctx.reg
    v = reg["versions"]
    out = [banner(ctx, "// ").rstrip("\n"), "package cacheflex.contracts", "",
           "/** Frozen Phase-0 CacheFlex constants (pure Scala; wrap *Bitpat strings with chisel3.util.BitPat). */",
           "object CacheFlexContracts {",
           "  val RegistryVersion: String = \"%s\"" % ctx.version,
           "  val RegistrySha256: String = \"%s\"" % ctx.sha,
           "  val ProjectAbiVersion: Long = %sL" % v["project_abi_version"]["packed"],
           "  val SpmIsaVersion: Int = %s" % v["spm_isa_version"]["packed"],
           "",
           "  object Opcodes {"]
    for name, sp in reg["isa"]["opcode_spaces"].items():
        out.append("    val %s: Int = %s" % (name.replace("-", "_").upper().replace("CUSTOM_", "Custom"), sp["opcode"]))
    out += ["  }", "", "  object Insn {"]
    for ins in reg["isa"]["instructions"]:
        n = cname(ins["mnemonic"])
        match, mask = compute_match_mask(ins)
        f3 = next(f for f in ins["fields"] if f["name"] == "funct3")
        out.append("    // %s (%s, privilege %s)" % (ins["asm"], ins["opcode_space"], ins["privilege"]))
        out.append("    val %s_MATCH: Long = %sL" % (n, hx(match)))
        out.append("    val %s_MASK: Long = %sL" % (n, hx(mask)))
        out.append("    val %s_FUNCT3: Int = %s" % (n, f3["value"]))
        out.append("    val %s_BITPAT: String = \"%s\"" % (n, match_mask_to_bitpat(match, mask)))
        out.append("    val %s_PRIVILEGED: Boolean = %s" % (n, "true" if ins["privilege"] == "S" else "false"))
    out.append("    val All: Seq[(String, Long, Long)] = Seq(")
    out.append(",\n".join("      (\"%s\", %s_MATCH, %s_MASK)" % (i["mnemonic"], cname(i["mnemonic"]), cname(i["mnemonic"]))
                          for i in reg["isa"]["instructions"]))
    out += ["    )", "  }", "", "  object Csr {"]
    for c in reg["csrs"]["registers"]:
        out.append("    val %s: Int = %s" % (cname(c["name"]), c["address"]))
    for c in reg["csrs"]["registers"]:
        for f in c["fields"]:
            out.append("    val %s_%s_LSB: Int = %d" % (cname(c["name"]), cname(f["name"]), f["lsb"]))
            out.append("    val %s_%s_WIDTH: Int = %d" % (cname(c["name"]), cname(f["name"]), f["msb"] - f["lsb"] + 1))
        for fname, val in c.get("constant_fields", {}).items():
            out.append("    val %s_%s_VALUE: Int = %s" % (cname(c["name"]), cname(fname), val))
        if "alignment" in c:
            out.append("    val %s_ALIGN_BYTES: Int = %d" % (cname(c["name"]), c["alignment"]["bytes"]))
    out += ["  }", ""]
    exc = reg["exceptions"]["spm_fault"]
    out += ["  object SpmFault {", "    val Cause: Int = %d" % exc["cause"]]
    for code in exc["codes"]:
        out.append("    val %s: Int = 0x%02X" % (code["name"], code["code"]))
    for o in exc["op_ids"]:
        out.append("    val OP_%s: Int = %d" % (cname(o["name"]), o["op_id"]))
    for f in exc["tval_layout"]["fields"]:
        out.append("    val TVAL_%s_LSB: Int = %d" % (f["name"], f["lsb"]))
        out.append("    val TVAL_%s_WIDTH: Int = %d" % (f["name"], f["msb"] - f["lsb"] + 1))
    out += ["  }", ""]
    out += ["  object WayOperand {"]
    for f in reg["isa"]["operand_formats"]["way_operand"]["fields"]:
        out.append("    val %s_LSB: Int = %d" % (f["name"], f["lsb"]))
        out.append("    val %s_WIDTH: Int = %d" % (f["name"], f["msb"] - f["lsb"] + 1))
    out += ["  }", ""]
    g = reg["spm"]["geometry"]
    out += ["  object Spm {"]
    for k in ("l2_bytes", "l2_ways", "line_bytes", "sets", "way_bytes", "log2_way_bytes", "slot_bytes",
              "slots_total", "min_normal_ways", "max_spm_ways"):
        camel = "".join(p.capitalize() for p in k.split("_"))
        out.append("    val %s: Int = %d" % (camel, g[k]))
    out.append("    val BridgeBytes: Int = %d" % reg["isa"]["bridge_granularity"]["bytes"])
    out += ["  }", ""]
    out += ["  final case class HwProfile(order: Int, id: String, mode: String, vlenBits: Int, vlenb: Int, code: Int,",
            "                             category: String, suppliedReferenceConfig: String)", "",
            "  object Profiles {", "    val All: Seq[HwProfile] = Seq("]
    rows = ["      HwProfile(%d, \"%s\", \"%s\", %d, %d, %s, \"%s\", \"%s\")"
            % (p["order"], p["id"], p["mode"], p["vlen_bits"], p["vlenb"], p["code"], p["category"],
               p["supplied_reference_config"]) for p in profiles(reg)]
    out.append(",\n".join(rows))
    out += ["    )", "    def byId(id: String): HwProfile = All.find(_.id == id).get", "  }", ""]
    h = reg["host_registers"]
    out += ["  object HostRegs {", "    val DeviceId: Long = %sL" % h["device_id"], "    val AbiVersion: Long = %sL" % h["abi_version"]]
    for r in h["registers"]:
        out.append("    val %s: Int = %s" % (r["name"], r["offset"]))
    for b in h["base_offsets"]:
        out.append("    val BASE_%s_%s: Int = %s" % (cname(b["flow"]), cname(b["control_protocol"]).replace(" ", "_"), b["host_reg_base"]))
    for group, prefix in (("capability_bits", "CAP"), ("control_bits", "CONTROL"), ("status_bits", "STATUS"), ("irq_bits", "IRQ")):
        for b in h[group]:
            out.append("    val %s_%s_BIT: Int = %d" % (prefix, b["name"], b["bit"]))
    for e in h["error_codes"]:
        out.append("    val ERR_%s: Int = %s" % (e["name"], e["value"]))
    out += ["  }", ""]
    mm = reg["memory_map"]
    out += ["  object MemMap {"]
    for r in mm["regions"] + mm["dram_layout"]:
        out.append("    val %s_BASE: Long = %sL" % (cname(r["name"]), r["base"]))
        out.append("    val %s_SIZE: Long = %sL" % (cname(r["name"]), r["size"]))
    out += ["  }", "}", ""]
    return "\n".join(out)


# ------------------------------------------------------------------ asm table

_GOLDEN_OPERANDS = {
    "spm_config": [dict(rs1=0, rs2=0), dict(rs1=10, rs2=11), dict(rs1=31, rs2=1)],
    "spm_allocate": [dict(rd=10, rs1=11), dict(rd=0, rs1=5), dict(rd=31, rs1=31)],
    "spm_deallocate": [dict(rd=10, rs1=11), dict(rd=0, rs1=5), dict(rd=31, rs1=31)],
    "spm_ld": [dict(vd=8, rs1=10, vm=1), dict(vd=8, rs1=10, vm=0), dict(vd=0, rs1=0, vm=1), dict(vd=31, rs1=31, vm=0)],
    "spm_st": [dict(vs3=8, rs1=10, vm=1), dict(vs3=0, rs1=10, vm=0), dict(vs3=31, rs1=31, vm=1)],
    "spm_cp": [dict(rs1=10, rs2=11), dict(rs1=0, rs2=0), dict(rs1=31, rs2=30)],
    "spm_wb": [dict(rs1=11, rs2=10), dict(rs1=0, rs2=0), dict(rs1=30, rs2=31)],
}


def insn_directive(reg: Dict[str, Any], word: int) -> str:
    opcode = word & 0x7F
    funct3 = (word >> 12) & 0x7
    funct7 = (word >> 25) & 0x7F
    rd = (word >> 7) & 0x1F
    rs1 = (word >> 15) & 0x1F
    rs2 = (word >> 20) & 0x1F
    return ".insn r 0x%02X, %d, 0x%02X, x%d, x%d, x%d" % (opcode, funct3, funct7, rd, rs1, rs2)


def gen_asm_table(ctx: Ctx) -> str:
    reg = ctx.reg
    insns = []
    golden = []
    illegal = []
    for ins in reg["isa"]["instructions"]:
        match, mask = compute_match_mask(ins)
        insns.append(OrderedDict([
            ("mnemonic", ins["mnemonic"]), ("opcode_space", ins["opcode_space"]), ("privilege", ins["privilege"]),
            ("asm", ins["asm"]), ("match", hx(match)), ("mask", hx(mask)), ("bitpat", match_mask_to_bitpat(match, mask)),
            ("fields", ins["fields"]), ("constraints", ins.get("constraints", [])),
        ]))
        for ops in _GOLDEN_OPERANDS[ins["mnemonic"]]:
            word = encode(reg, ins["mnemonic"], **ops)
            text = disassemble(reg, word)
            if text == "illegal" or assemble(reg, text) != word:
                raise SystemExit("golden vector does not round-trip: %s %r" % (ins["mnemonic"], ops))
            golden.append(OrderedDict([("mnemonic", ins["mnemonic"]), ("operands", OrderedDict(sorted(ops.items()))),
                                       ("word", hx(word)), ("asm", text), ("insn", insn_directive(reg, word))]))
        base = encode(reg, ins["mnemonic"], **_GOLDEN_OPERANDS[ins["mnemonic"]][0])
        for f in ins["fields"]:
            if f["kind"] not in ("reserved_zero", "fixed") or f["name"] in ("opcode", "funct3"):
                continue
            for bit in range(f["lsb"], f["msb"] + 1):
                word = base | (1 << bit)
                if word == base:
                    continue
                if "illegal" not in decode(reg, word):
                    raise SystemExit("reserved bit %d of %s decodes legally" % (bit, ins["mnemonic"]))
                illegal.append(OrderedDict([("word", hx(word)), ("base", ins["mnemonic"]),
                                            ("reason", "ISA-DEC-01: %s bit %d set" % (f["name"], bit))]))
    for space, sp in reg["isa"]["opcode_spaces"].items():
        for f3 in sp["reserved_funct3"]:
            word = to_int(sp["opcode"]) | (f3 << 12)
            illegal.append(OrderedDict([("word", hx(word)), ("base", space), ("reason", "reserved funct3 %d" % f3)]))
    word = encode(reg, "spm_ld", vd=0, rs1=10, vm=0)
    illegal.append(OrderedDict([("word", hx(word)), ("base", "spm_ld"), ("reason", "masked spm_ld with vd == v0")]))
    doc = OrderedDict([
        ("generated_by", GENERATOR), ("registry_version", ctx.version), ("registry_sha256", ctx.sha),
        ("xreg_abi_names", ["zero", "ra", "sp", "gp", "tp", "t0", "t1", "t2", "s0", "s1", "a0", "a1", "a2", "a3", "a4",
                            "a5", "a6", "a7", "s2", "s3", "s4", "s5", "s6", "s7", "s8", "s9", "s10", "s11", "t3", "t4", "t5", "t6"]),
        ("opcode_spaces", reg["isa"]["opcode_spaces"]),
        ("instructions", insns),
        ("golden_vectors", golden),
        ("illegal_vectors", illegal),
    ])
    return json.dumps(doc, indent=2) + "\n"


# --------------------------------------------------------------- JSON Schema

PRESENT = {"not": {"enum": [None, "", [], {}]}}


def _nested(paths: Dict[str, Any]) -> Dict[str, Any]:
    """Build a schema requiring each dotted path, with the leaf schema given."""
    tree: Dict[str, Any] = OrderedDict()
    for path, leaf in paths.items():
        node = tree
        parts = path.split(".")
        for p in parts[:-1]:
            node = node.setdefault(p, OrderedDict())
        node[parts[-1]] = ("LEAF", leaf)

    def build(node: Dict[str, Any]) -> Dict[str, Any]:
        props = OrderedDict()
        for k, v in node.items():
            if isinstance(v, tuple):
                props[k] = v[1]
            else:
                sub = build(v)
                sub["type"] = "object"
                props[k] = sub
        return OrderedDict([("required", list(node.keys())), ("properties", props)])

    return build(tree)


def _nested_optional(paths: Dict[str, Any]) -> Dict[str, Any]:
    """Like _nested but nothing is required: each leaf applies only when its path is present."""
    tree: Dict[str, Any] = OrderedDict()
    for path, leaf in paths.items():
        node = tree
        parts = path.split(".")
        for p in parts[:-1]:
            node = node.setdefault(p, OrderedDict())
        node[parts[-1]] = ("LEAF", leaf)

    def build(node: Dict[str, Any]) -> Dict[str, Any]:
        return OrderedDict([("properties", OrderedDict(
            (k, v[1] if isinstance(v, tuple) else build(v)) for k, v in node.items()))])

    return build(tree)


def _per_slr_schema(rule: Dict[str, Any]) -> Dict[str, Any]:
    counts = OrderedDict([("type", "object"), ("required", rule["resources"]), ("properties", OrderedDict(
        (res, {"type": "number", "minimum": 0}) for res in rule["resources"]))])
    return OrderedDict([("type", "object"), ("required", rule["slrs"]),
                        ("properties", OrderedDict((slr, counts) for slr in rule["slrs"]))])


_NOT_U50_NONE = {"not": OrderedDict([
    ("required", ["environment", "runtime_mode"]),
    ("properties", OrderedDict([("environment", {"const": "u50_board"}), ("runtime_mode", {"const": "none"})])),
])}


def _numeric_rules(reg: Dict[str, Any], rule: Dict[str, Any]) -> List[Dict[str, Any]]:
    """SW-009 gate: the policy named by the receipt bounds its own reported numbers."""
    pols = reg["numerical_tolerances"]["policies"]
    cond = OrderedDict([("status", {"const": "PASS"}), ("environment", {"enum": rule["environments"]})])
    nonneg = {"type": "number", "minimum": 0}
    base = OrderedDict([(rule["policy_path"], {"enum": [p["name"] for p in pols]}),
                        (rule["norm_path"], nonneg), (rule["rtol_path"], nonneg), (rule["atol_path"], nonneg)])
    base.update((z, {"type": "integer", "const": 0}) for z in rule["zero_count_paths"])
    ops = rule["shape_ops"]
    base[rule["shape_path"]] = OrderedDict([("type", "object"), ("required", ["op", "dims"]), ("properties", {
        "op": {"enum": list(ops)},
        "dims": {"type": "object", "additionalProperties": {"type": "integer", "minimum": 1}}})])
    out = [OrderedDict([("if", {"allOf": [_nested(cond), _NOT_U50_NONE]}), ("then", _nested(base))])]
    for name, op in ops.items():
        if op["dims"]:
            out.append(OrderedDict([
                ("if", {"allOf": [_nested(OrderedDict(cond, **{rule["shape_path"] + ".op": {"const": name}})),
                                  _NOT_U50_NONE]}),
                ("then", _nested({rule["shape_path"] + ".dims": {"required": op["dims"]}}))]))
    for p in pols:
        bounds = OrderedDict([(rule["norm_path"], {"maximum": p["frobenius_rel_max"]}),
                              (rule["rtol_path"], {"maximum": p["rtol"]})])
        then: Dict[str, Any]
        if isinstance(p["atol"], (int, float)):
            bounds[rule["atol_path"]] = {"maximum": p["atol"]}
            then = _nested(bounds)
        else:  # K-scaled atol: k == reduction length and the sqrt bound are validator-only
            big = OrderedDict([("type", "integer"), ("minimum", p["atol_k_ref"] + 1)])
            bounds[rule["k_path"]] = big
            then = {"allOf": [_nested(bounds), {"anyOf": [
                _nested(OrderedDict([(rule["shape_path"] + ".op", {"const": name}),
                                     (rule["shape_path"] + ".dims." + d, big)]))
                for name, op in ops.items() for d in op["reduction_dims"]]}]}
        out.append(OrderedDict([
            ("if", {"allOf": [_nested(OrderedDict(cond, **{rule["policy_path"]: {"const": p["name"]}})),
                              _NOT_U50_NONE]}),
            ("then", then)]))
    return out


def _spm_ways_rules(rule: Dict[str, Any]) -> List[Dict[str, Any]]:
    """BENCHMARK_PERF_SPEC.md section 1: config.spm_ways must match the variant's SPM way count."""
    pass_c = {"status": {"const": "PASS"}}

    def ways(lo: int, hi: int) -> Dict[str, Any]:
        return _nested({rule["path"]: OrderedDict([("type", "integer"), ("minimum", lo), ("maximum", hi)])})

    out = [_if(dict(pass_c, variant={"const": v}), ways(n, n)) for v, n in rule["exact"].items()]
    out += [_if(dict(pass_c, variant={"pattern": "^" + re.escape(p)}), ways(0, 0)) for p in rule["zero_prefixes"]]
    out.append(_if(dict(pass_c, variant={"pattern": "^CF", "not": {"enum": list(rule["exact"])}}),
                   ways(*rule["cf_range"])))
    return out


def _contains_kind(kind: str) -> Dict[str, Any]:
    return {"properties": {"artifacts": {"contains": {"type": "object", "required": ["kind"],
                                                      "properties": {"kind": {"const": kind}}}}}}


def _if(cond: Dict[str, Any], then: Dict[str, Any]) -> Dict[str, Any]:
    req = [k for k in cond if k in ("status", "environment", "runtime_mode", "classification", "backend_id",
                                    "architecture", "build_profile", "variant", "test_id")]
    return OrderedDict([("if", OrderedDict([("required", req), ("properties", cond)])), ("then", then)])


def build_receipt_schema(ctx: Ctx) -> Dict[str, Any]:
    reg = ctx.reg
    rs = reg["result_schema"]
    en = rs["enumerations"]
    ok = rs["object_keys"]
    hex64 = {"type": "string", "pattern": "^[0-9a-f]{64}$"}
    hex40 = {"type": "string", "pattern": "^[0-9a-f]{40}$"}
    nonempty = {"type": "string", "minLength": 1}

    def obj(keys: List[str], extra: Dict[str, Any] = None) -> Dict[str, Any]:
        props = OrderedDict((k, {}) for k in keys)
        if extra:
            props.update(extra)
        return OrderedDict([("type", "object"), ("required", keys), ("properties", props)])

    prof = profiles(reg)
    props = OrderedDict([
        ("schema_version", {"const": rs["version"]}),
        ("run_id", nonempty), ("test_id", nonempty), ("cell_id", nonempty),
        ("timestamp_utc", {"type": "string", "pattern": r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d+)?Z$"}),
        ("environment", {"enum": en["environment"]}),
        ("runtime_mode", {"enum": en["runtime_mode"]}),
        ("status", {"enum": en["status"]}),
        ("classification", {"enum": en["classification"]}),
        ("architecture", {"enum": en["architecture"]}),
        ("backend_id", {"enum": en["backend_id"]}),
        ("build_profile", {"enum": [p["id"] for p in prof] + rs["build_profile_extra_values"]}),
        ("variant", nonempty),
        ("source_revisions", obj(ok["source_revisions"])),
        ("spec_revisions", obj(ok["spec_revisions"])),
        ("tools", obj(ok["tools"])),
        ("vector", obj(ok["vector"], {"VLEN_bits": {"enum": en["vlen_bits"]}})),
        ("config", obj(ok["config"])),
        ("workload", obj(ok["workload"])),
        ("execution", obj(ok["execution"])),
        ("correctness", obj(ok["correctness"], {"verdict": {"enum": en["correctness_verdict"]}})),
        ("measurements", obj(ok["measurements"])),
        ("artifacts", {"type": "array", "items": obj(ok["artifact"], {"path": nonempty, "sha256": hex64, "kind": nonempty})}),
        ("blockers", {"type": "array", "items": obj(ok["blocker"], OrderedDict((k, nonempty) for k in ok["blocker"]))}),
    ])
    rules: List[Dict[str, Any]] = []
    pass_c = {"status": {"const": "PASS"}}
    rules.append(_if({"status": {"enum": ["BLOCKED", "UNSUPPORTED"]}}, {"properties": {"blockers": {"minItems": 1}}}))
    fmt = {"sha256": hex64, "git_sha1": hex40}
    vf = rs["pass_rules"]["value_formats"]
    formats = OrderedDict((path, {"anyOf": [{"type": "null"}, fmt[kind]]})
                          for kind in ("sha256", "git_sha1") for path in vf[kind])
    rules.append(_if(pass_c, {"allOf": [
        OrderedDict([("properties", OrderedDict([
            ("blockers", {"maxItems": 0}),
            ("artifacts", {"minItems": 1}),
            ("source_revisions", {"properties": {"parent": hex40, "chipyard": hex40, "ocelot": hex40}}),
            ("spec_revisions", {"properties": {"interface_registry_version": {"const": ctx.version}}}),
        ]))]),
        _nested(OrderedDict((p, PRESENT) for p in rs["pass_rules"]["all_paths"])),
        _nested_optional(formats)]}))
    # consistency (all statuses)
    arm = "arm_reference_gem5"
    rules.append(_if({"environment": {"const": arm}}, {"properties": {
        "runtime_mode": {"const": "arm_reference"}, "classification": {"const": "REFERENCE_REPRODUCTION"},
        "backend_id": {"const": "arm_sve_reference"}, "architecture": {"const": "aarch64"}}}))
    for key, val in (("runtime_mode", "arm_reference"), ("classification", "REFERENCE_REPRODUCTION"),
                     ("backend_id", "arm_sve_reference"), ("architecture", "aarch64")):
        rules.append(_if({key: {"const": val}}, {"properties": {"environment": {"const": arm}}}))
    rules.append(_if({"environment": {"enum": ["build_only", "fpga_synthesis", "fpga_placed_routed"]}},
                     {"properties": {"runtime_mode": {"const": "none"}}}))
    rules.append(_if({"runtime_mode": {"const": "linux_guest"}},
                     {"properties": {"environment": {"enum": ["rtl_sim", "fpga_hardware_emulation", "u50_board"]}}}))
    diag = ["DIAGNOSTIC_BRINGUP", "PROJECT_EXTENSION"]
    rules.append(_if({"architecture": {"const": "riscv64"},
                      "build_profile": {"enum": [p["id"] for p in prof if p["vlen_bits"] in (128, 256)]}},
                     {"properties": {"classification": {"enum": diag}}}))
    no_hw = OrderedDict([("required", ["architecture", "build_profile", "vector"]), ("properties", OrderedDict([
        ("architecture", {"const": "riscv64"}), ("build_profile", {"enum": rs["build_profile_extra_values"]}),
        ("vector", {"required": ["VLEN_bits"], "properties": {"VLEN_bits": {"enum": [128, 256]}}})]))])
    rules.append(OrderedDict([("if", no_hw), ("then", {"properties": {"classification": {"enum": diag}}})]))
    # PASS: vector consistency
    for vl in en["vlen_bits"]:
        if vl == 0:
            continue
        cond = OrderedDict([("required", ["status", "vector"]), ("properties", OrderedDict([
            ("status", {"const": "PASS"}), ("vector", {"required": ["VLEN_bits"], "properties": {"VLEN_bits": {"const": vl}}})]))])
        rules.append(OrderedDict([("if", cond), ("then", {"properties": {"vector": {"properties": {"vlenb": {"const": vl // 8}}}}})]))
    for p in prof:
        rules.append(_if({"status": {"const": "PASS"}, "build_profile": {"const": p["id"]}},
                         {"properties": {"vector": {"properties": {"VLEN_bits": {"const": p["vlen_bits"]}}}}}))
    # PASS: per-environment evidence
    for env, er in rs["pass_rules"]["by_environment"].items():
        verdicts = ["PASS"] if er["verdict"] == "PASS" else ["PASS", "NOT_APPLICABLE"]
        leaves: Dict[str, Any] = OrderedDict((p, PRESENT) for p in er["paths"])
        for p, m in er.get("numeric_min", {}).items():
            leaves[p] = {"type": "number", "minimum": m}
        for p in er.get("true_flags", []):
            leaves[p] = {"const": True}
        for p, vals in er.get("allowed_values", {}).items():
            leaves[p] = {"enum": vals}
        if "per_slr" in er:
            leaves[er["per_slr"]["path"]] = _per_slr_schema(er["per_slr"])
        if er.get("pinned_revisions"):
            pins = source_lock_pins()
            for path, pin_path in er["pinned_revisions"].items():
                leaves[path] = {"const": pins[pin_path]}
        leaves["correctness.verdict"] = {"enum": verdicts}
        then_parts = [_nested(leaves)] + [_contains_kind(k) for k in er["artifact_kinds"]]
        if env in ("rtl_sim", "isa_model"):
            then_parts.append({"properties": {"vector": {"properties": {"VLEN_bits": {"not": {"const": 0}}}}}})
        env_cond: Dict[str, Any] = OrderedDict([("status", {"const": "PASS"}), ("environment", {"const": env})])
        if env == "u50_board":
            env_cond["runtime_mode"] = {"not": {"const": "none"}}
        rules.append(_if(env_cond, {"allOf": then_parts}))
    nr = rs["pass_rules"]["u50_board_runtime_mode_none"]
    none_cond = OrderedDict([("status", {"const": "PASS"}), ("environment", {"const": "u50_board"}),
                             ("runtime_mode", {"const": "none"})])
    none_common = OrderedDict((p, PRESENT) for p in nr["common_paths"])
    none_common["correctness.verdict"] = {"const": nr["verdict"]}
    for p, vals in nr.get("allowed_values", {}).items():
        none_common[p] = {"enum": vals}
    none_then = [
        OrderedDict([("required", ["test_id"]), ("properties", {"test_id": {"enum": nr["allowed_test_ids"]}})]),
        _nested(none_common),
    ] + [_contains_kind(k) for k in nr["common_artifact_kinds"]]
    rules.append(_if(none_cond, {"allOf": none_then}))
    ts_rule = nr["telemetry_source_rule"]
    fallback_ids = set(ts_rule["fallback_test_ids"])
    req_src_tid = ts_rule.get("required_source_test_id", {})
    for tid, tr in nr["by_test_id"].items():
        tid_then: List[Dict[str, Any]] = []
        if tr["paths"]:
            tid_then.append(_nested(OrderedDict((p, PRESENT) for p in tr["paths"])))
        tid_then += [_contains_kind(k) for k in tr["artifact_kinds"]]
        if tid in fallback_ids:
            ts_props = OrderedDict([
                ("test_id", {"const": req_src_tid[tid]} if tid in req_src_tid else {"type": "string", "minLength": 1}),
                ("path", {"type": "string", "minLength": 1}),
                ("sha256", {"type": "string", "pattern": "^[0-9a-f]{64}$"}),
            ])
            ts_schema: Dict[str, Any] = {"anyOf": [
                {"type": "null"},
                OrderedDict([
                    ("type", "object"),
                                ("required", list(ts_rule["fields"])),
                    ("properties", ts_props),
                ]),
            ]}
        else:
            ts_schema = {"type": "null"}
        tid_then.append(OrderedDict([
            ("properties", {"config": OrderedDict([
                ("properties", {"board": OrderedDict([
                    ("properties", {"telemetry_source": ts_schema}),
                ])}),
            ])}),
        ]))
        rules.append(_if(OrderedDict(none_cond, test_id={"const": tid}), {"allOf": tid_then}))
    for mode, mr in rs["pass_rules"]["by_runtime_mode"].items():
        then_parts = [_nested(OrderedDict((p, PRESENT) for p in mr["paths"]))] + [_contains_kind(k) for k in mr["artifact_kinds"]]
        rules.append(_if({"status": {"const": "PASS"}, "runtime_mode": {"const": mode}}, {"allOf": then_parts}))
        rules.append(_if({"status": {"const": "PASS"}, "runtime_mode": {"const": mode},
                          "variant": {"pattern": "^CF", "not": {"const": "CF-OFF"}}},
                         {"allOf": [_contains_kind(k) for k in mr["cf_artifact_kinds"]]}))
    rules += _numeric_rules(reg, rs["pass_rules"]["numeric"])
    rules += _spm_ways_rules(rs["pass_rules"]["spm_ways_rule"])
    counters = ["spm_reads", "spm_writes", "spm_bridge_ops"]
    hw_envs = ["rtl_sim", "isa_model", "fpga_hardware_emulation", "u50_board"]
    int0 = {"type": "integer", "minimum": 0}
    cf_then = {"allOf": [
        _nested(OrderedDict(("measurements.counters." + c, int0) for c in counters)),
        {"anyOf": [_nested({"measurements.counters." + c: {"minimum": 1}}) for c in counters]}]}
    rules.append(OrderedDict([
        ("if", {"allOf": [
            OrderedDict([("required", ["status", "environment", "variant"]),
                         ("properties", {"status": {"const": "PASS"}, "environment": {"enum": hw_envs},
                                         "variant": {"pattern": "^CF", "not": {"const": "CF-OFF"}}})]),
            _NOT_U50_NONE,
        ]}),
        ("then", cf_then),
    ]))
    zero_spm = {"anyOf": [{"pattern": "^BL"}, {"const": "CF-OFF"}]}  # CF-OFF: CF RTL present, 0 SPM ways
    rules.append(OrderedDict([
        ("if", {"allOf": [
            OrderedDict([("required", ["status", "environment", "variant"]),
                         ("properties", {"status": {"const": "PASS"}, "environment": {"enum": hw_envs},
                                         "variant": zero_spm})]),
            _NOT_U50_NONE,
        ]}),
        ("then", _nested(OrderedDict(("measurements.counters." + c, {"type": "integer", "const": 0}) for c in counters))),
    ]))
    return OrderedDict([
        ("$schema", "https://json-schema.org/draft/2020-12/schema"),
        ("$id", "urn:cacheflex:result-receipt:%s" % rs["version"]),
        ("title", "CacheFlex RESULT_SCHEMA receipt v%s" % rs["version"]),
        ("$comment", "Generated by %s from interface_registry.json v%s (sha256 %s). Artifact-on-disk SHA-256 "
                     "verification, expected-environment checks, cutoff-bounded config.board.telemetry_source "
                     "verification, correctness.k == the workload.shape reduction length, "
                     "the K-scaled SW-009 atol bound and finiteness of numbers are enforced by "
                     "contracts/validate_receipt.py. Pinned revisions come from "
                     "contracts/source_lock.json."
         % (GENERATOR, ctx.version, ctx.sha)),
        ("type", "object"),
        ("required", rs["required_top_level"]),
        ("properties", props),
        ("allOf", rules),
    ])


def gen_receipt_schema(ctx: Ctx) -> str:
    return json.dumps(build_receipt_schema(ctx), indent=2) + "\n"


def gen_manifest_schema(ctx: Ctx) -> str:
    reg = ctx.reg
    im = reg["image_manifest"]
    hexs = {"type": "string", "pattern": "^0x[0-9a-fA-F]+$"}
    props = OrderedDict([
        ("magic", {"const": im["magic"]}),
        ("manifest_version", {"const": im["manifest_version"]}),
        ("isa_class", {"const": "RV64-LE"}),
        ("isa_string", {"type": "string", "pattern": "^rv64", "not": {"pattern": forbidden_isa_ext_pattern(reg)}}),
        ("vlen_bits", {"enum": [128, 256, 512, 1024, 2048]}),
        ("spm_isa_version", {"enum": [reg["versions"]["spm_isa_version"]["packed"], "0x0000"]}),
        ("project_abi_version", {"type": "string", "pattern": "^%d\\.[0-9]+\\.[0-9]+$" % reg["versions"]["project_abi_version"]["major"]}),
        ("hardware_profile_id", {"enum": [p["id"] for p in profiles(reg)]}),
        ("boot_mode", {"enum": [b["name"] for b in reg["memory_map"]["boot_modes"]]}),
        ("entry_pc", hexs),
        ("segments", {"type": "array", "minItems": 1, "items": OrderedDict([
            ("type", "object"), ("required", ["name", "gpa", "size", "perms", "sha256"]),
            ("properties", OrderedDict([("name", {"type": "string", "minLength": 1}), ("gpa", hexs), ("size", hexs),
                                        ("perms", {"type": "string", "pattern": "^R?W?X?$", "minLength": 1}),
                                        ("sha256", {"type": "string", "pattern": "^[0-9a-f]{64}$"})]))])}),
        ("stack", {"type": "object", "required": ["base", "size"], "properties": {"base": hexs, "size": hexs}}),
        ("bss", {"type": "object", "required": ["base", "size"], "properties": {"base": hexs, "size": hexs}}),
        ("trap_vector", hexs),
        ("mailbox", {"type": "object", "required": ["gpa", "size"], "properties": {"gpa": hexs, "size": hexs}}),
        ("image_sha256", {"type": "string", "pattern": "^[0-9a-f]{64}$"}),
        ("source_sha", {"type": "string", "pattern": "^[0-9a-f]{40}$"}),
        ("build_id", {"type": "string", "minLength": 1}),
        ("schema_version", {"const": reg["versions"]["result_schema_version"]}),
    ])
    linux = OrderedDict((k, {"type": "string", "pattern": "^[0-9a-f]{64}$"}) for k in im["linux_fields"])
    props.update(linux)
    schema = OrderedDict([
        ("$schema", "https://json-schema.org/draft/2020-12/schema"),
        ("$id", "urn:cacheflex:image-manifest:%d" % im["manifest_version"]),
        ("title", "CacheFlex guest image manifest v%d" % im["manifest_version"]),
        ("$comment", "Generated by %s from interface_registry.json v%s (sha256 %s). Segment overlap/range checks "
                     "are enforced by the loader." % (GENERATOR, ctx.version, ctx.sha)),
        ("type", "object"),
        ("required", [f["name"] for f in im["required_fields"]]),
        ("properties", props),
        ("allOf", [_if({"boot_mode": {"enum": ["linux_bl", "linux_cf_disabled", "linux_cf_enabled"]}},
                       {"required": im["linux_fields"]})]),
    ])
    return json.dumps(schema, indent=2) + "\n"


OUTPUTS: Dict[str, Callable[[Ctx], str]] = OrderedDict([
    ("cacheflex_isa.h", gen_isa_h),
    ("cacheflex_uapi.h", gen_uapi_h),
    ("cacheflex_runtime.h", gen_runtime_h),
    ("cacheflex_host_regs.h", gen_host_regs_h),
    ("cacheflex_memmap.h", gen_memmap_h),
    ("cacheflex_profiles.h", gen_profiles_h),
    ("CacheFlexContracts.scala", gen_scala),
    ("cacheflex_asm_table.json", gen_asm_table),
    ("result_receipt.schema.json", gen_receipt_schema),
    ("image_manifest.schema.json", gen_manifest_schema),
])


def render_all(registry_path: pathlib.Path = REGISTRY_PATH) -> Dict[str, str]:
    raw = registry_path.read_bytes()
    ctx = Ctx(load_registry(registry_path), hashlib.sha256(raw).hexdigest())
    return OrderedDict((name, fn(ctx)) for name, fn in OUTPUTS.items())


def main(argv: List[str] = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    mode = ap.add_mutually_exclusive_group(required=True)
    mode.add_argument("--generate", action="store_true", help="write all generated artifacts")
    mode.add_argument("--check", action="store_true", help="verify generated artifacts have zero drift")
    mode.add_argument("--list", action="store_true", help="list generated artifact names")
    ap.add_argument("--out-dir", default=str(GENERATED_DIR))
    args = ap.parse_args(argv)
    out_dir = pathlib.Path(args.out_dir)
    if args.list:
        print("\n".join(OUTPUTS))
        return 0
    rendered = render_all()
    if args.generate:
        out_dir.mkdir(parents=True, exist_ok=True)
        for name, text in rendered.items():
            (out_dir / name).write_text(text, encoding="utf-8")
        stale = sorted(p.name for p in out_dir.iterdir() if p.is_file() and p.name not in rendered)
        for name in stale:
            print("warning: stale file not produced by the generator: %s" % name, file=sys.stderr)
        print("generated %d artifacts in %s" % (len(rendered), out_dir))
        return 0
    drift = []
    for name, text in rendered.items():
        path = out_dir / name
        if not path.is_file():
            drift.append("%s: missing" % name)
        elif path.read_text(encoding="utf-8") != text:
            drift.append("%s: content differs from registry rendering" % name)
    extra = sorted(p.name for p in out_dir.iterdir() if p.is_file() and p.name not in rendered) if out_dir.is_dir() else []
    drift += ["%s: unexpected file in generated/" % n for n in extra]
    if drift:
        print("CONTRACT DRIFT DETECTED (run: python3 %s --generate):" % GENERATOR)
        for d in drift:
            print("  " + d)
        return 1
    print("contracts: zero drift across %d generated artifacts (registry v%s)" % (len(rendered), load_registry()["registry"]["registry_version"]))
    return 0


if __name__ == "__main__":
    sys.exit(main())
