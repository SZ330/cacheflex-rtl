"""SW preflight: generated headers compile for host C/C++ and the RISC-V guest; golden encodings
assemble bit-exactly with the pinned GNU toolchain; FP16 gating keeps scalar half-precision
instructions out of guest objects (guest_abi.fp16_isa_gating)."""

import json
import os
import pathlib
import shutil
import subprocess

import pytest

from conftest import GENERATED
from cfcontracts.fp16scan import scalar_fp16_hits
from cfcontracts.registry import to_int

RV = "/opt/eda_tools/vortex_tools/riscv64-gnu-toolchain/bin/riscv64-unknown-elf-"
GCC14 = "/opt/rh/gcc-toolset-14/root/usr/bin/"
HEADERS = ["cacheflex_isa.h", "cacheflex_uapi.h", "cacheflex_runtime.h", "cacheflex_host_regs.h",
           "cacheflex_memmap.h", "cacheflex_profiles.h"]
need_rv = pytest.mark.skipif(not os.path.exists(RV + "gcc"), reason="RISC-V GCC 13.2.0 not installed on this host")


def _run(argv, cwd):
    r = subprocess.run(argv, cwd=str(cwd), capture_output=True, text=True)
    assert r.returncode == 0, "%s\n%s%s" % (" ".join(argv), r.stdout, r.stderr)
    return r.stdout


def _all_headers_c(tmp):
    src = tmp / "all.c"
    src.write_text("".join('#include "%s"\n' % h for h in HEADERS) + "int cf_probe(void) { return 0; }\n")
    return src


def _golden_c(tmp, table):
    lines = ['#include "cacheflex_isa.h"']
    for i, g in enumerate(table["golden_vectors"]):
        ops = g["operands"]
        m = g["mnemonic"].upper()
        args = {"SPM_CONFIG": ("rs1", "rs2"), "SPM_ALLOCATE": ("rd", "rs1"), "SPM_DEALLOCATE": ("rd", "rs1"),
                "SPM_LD": ("vd", "rs1", "vm"), "SPM_ST": ("vs3", "rs1", "vm"), "SPM_CP": ("rs1", "rs2"),
                "SPM_WB": ("rs1", "rs2")}[m]
        call = "CF_ENCODE_%s(%s)" % (m, ", ".join(str(ops[a]) for a in args))
        lines.append('CF_STATIC_ASSERT(%s == %su, "golden %d");' % (call, g["word"], i))
        lines.append('CF_STATIC_ASSERT(CF_IS_%s(%su), "is %d");' % (m, g["word"], i))
    for i, v in enumerate(table["illegal_vectors"]):
        if v["reason"].startswith("ISA-DEC-01: ") and "funct3" not in v["reason"]:
            lines.append('CF_STATIC_ASSERT(!CF_IS_%s(%su), "illegal %d");' % (v["base"].upper(), v["word"], i))
    lines.append("int cf_golden(void) { return 0; }")
    src = tmp / "golden.c"
    src.write_text("\n".join(lines) + "\n")
    return src


@pytest.fixture(scope="module")
def table():
    return json.loads((GENERATED / "cacheflex_asm_table.json").read_text(encoding="utf-8"))


def test_headers_host_c11_cxx17(tmp_path, table):
    src = _all_headers_c(tmp_path)
    for cc in ("gcc", "cc"):
        if shutil.which(cc):
            _run([cc, "-std=c11", "-Wall", "-Wextra", "-Werror", "-pedantic", "-I", str(GENERATED), "-c", str(src),
                  "-o", str(tmp_path / "all.o")], tmp_path)
            _run([cc, "-std=c11", "-Wall", "-Werror", "-I", str(GENERATED), "-c", str(_golden_c(tmp_path, table)),
                  "-o", str(tmp_path / "golden.o")], tmp_path)
            break
    else:
        pytest.fail("no host C compiler")
    cxx = shutil.which("g++") or shutil.which("c++")
    assert cxx, "no host C++ compiler"
    cpp = tmp_path / "all.cpp"
    cpp.write_text(src.read_text())
    _run([cxx, "-std=c++17", "-Wall", "-Wextra", "-Werror", "-I", str(GENERATED), "-c", str(cpp),
          "-o", str(tmp_path / "allxx.o")], tmp_path)


@pytest.mark.skipif(not os.path.exists(GCC14 + "g++"), reason="gcc-toolset-14 not installed")
def test_headers_gcc14(tmp_path):
    src = _all_headers_c(tmp_path)
    _run([GCC14 + "gcc", "-std=c17", "-Wall", "-Wextra", "-Werror", "-I", str(GENERATED), "-c", str(src),
          "-o", str(tmp_path / "a.o")], tmp_path)
    cpp = tmp_path / "all.cpp"
    cpp.write_text(src.read_text())
    _run([GCC14 + "g++", "-std=c++20", "-Wall", "-Wextra", "-Werror", "-I", str(GENERATED), "-c", str(cpp),
          "-o", str(tmp_path / "b.o")], tmp_path)


@need_rv
def test_headers_riscv_guest(tmp_path, reg, table):
    march, mabi = reg["guest_abi"]["march"], reg["guest_abi"]["mabi"]
    for src in (_all_headers_c(tmp_path), _golden_c(tmp_path, table)):
        _run([RV + "gcc", "-march=%s" % march, "-mabi=%s" % mabi, "-mcmodel=medany", "-std=c11", "-Wall",
              "-Wextra", "-Werror", "-I", str(GENERATED), "-c", str(src), "-o", str(tmp_path / (src.stem + ".o"))],
             tmp_path)


@need_rv
def test_insn_directives_assemble_bit_exact(tmp_path, table):
    asm = tmp_path / "golden.S"
    asm.write_text(".text\n.globl golden\ngolden:\n" + "".join("  %s\n" % g["insn"] for g in table["golden_vectors"]))
    obj = tmp_path / "golden.o"
    _run([RV + "gcc", "-march=rv64imafdv", "-mabi=lp64d", "-c", str(asm), "-o", str(obj)], tmp_path)
    binf = tmp_path / "golden.bin"
    _run([RV + "objcopy", "-O", "binary", "-j", ".text", str(obj), str(binf)], tmp_path)
    data = binf.read_bytes()
    words = [int.from_bytes(data[i:i + 4], "little") for i in range(0, len(data), 4)]
    assert words == [to_int(g["word"]) for g in table["golden_vectors"]]


@need_rv
def test_fp16_gating_scoped_zvfh_has_no_scalar_fp16(tmp_path, reg):
    src = tmp_path / "vadd.c"
    src.write_text(r'''
#include <stddef.h>
#include <stdint.h>
void vadd_f16(uint16_t *d, const uint16_t *a, const uint16_t *b, size_t n) {
  size_t vl;
  for (; n; n -= vl, a += vl, b += vl, d += vl) {
    __asm__ volatile(".option push\n.option arch, +zvfh\n"
                     "vsetvli %0, %1, e16, m1, ta, ma\n"
                     "vle16.v v8, (%2)\nvle16.v v9, (%3)\n"
                     "vfadd.vv v8, v8, v9\nvfwmacc.vv v10, v8, v9\nvse16.v v8, (%4)\n"
                     ".option pop\n"
                     : "=&r"(vl) : "r"(n), "r"(a), "r"(b), "r"(d) : "v8", "v9", "v10", "memory");
  }
}
''')
    obj = tmp_path / "vadd.o"
    _run([RV + "gcc", "-O2", "-march=%s" % reg["guest_abi"]["march"], "-mabi=lp64d", "-c", str(src), "-o", str(obj)],
         tmp_path)
    dis = _run([RV + "objdump", "-d", "-M", "no-aliases", str(obj)], tmp_path)
    assert "vfadd.vv" in dis and "vfwmacc.vv" in dis
    assert scalar_fp16_hits(dis) == []


@need_rv
def test_fp16_scanner_flags_forbidden_zfhmin_codegen(tmp_path, reg):
    """A global zfhmin -march (implied by standard Zvfh) makes GCC emit scalar FP16 conversions and
    loads/stores, which BOOM does not implement: the scanner must flag them."""
    assert "zfhmin" in reg["guest_abi"]["fp16_isa_gating"]["forbidden_extensions"]
    src = tmp_path / "scalar.c"
    src.write_text("float widen(const _Float16 *p) { return (float)p[0] + (float)p[1]; }\n"
                   "void narrow(_Float16 *p, float x) { p[0] = (_Float16)x; }\n")
    obj = tmp_path / "scalar.o"
    _run([RV + "gcc", "-O2", "-march=rv64imafdv_zfhmin", "-mabi=lp64d", "-c", str(src), "-o", str(obj)], tmp_path)
    dis = _run([RV + "objdump", "-d", "-M", "no-aliases", str(obj)], tmp_path)
    mnems = {m for m, _ in scalar_fp16_hits(dis)}
    assert mnems & {"flh", "fsh"} and mnems & {"fcvt.s.h", "fcvt.h.s"}, dis
    # the same source under the frozen global -march contains no scalar FP16 instruction
    _run([RV + "gcc", "-O2", "-march=%s" % reg["guest_abi"]["march"], "-mabi=lp64d", "-c", str(src), "-o", str(obj)],
         tmp_path)
    assert scalar_fp16_hits(_run([RV + "objdump", "-d", "-M", "no-aliases", str(obj)], tmp_path)) == []


def test_fp16_scanner_unit():
    sample = ("   0:\t0005a587          \tflh\tfa1,0(a1)\n"
              "   4:\t02849457          \tvfadd.vv\tv8,v8,v9\n"
              "   8:\t4025f553          \tfcvt.s.h\tfa0,fa1\n"
              "   c:\t00b52027          \tfsw\tfa1,0(a0)\n")
    assert [m for m, _ in scalar_fp16_hits(sample)] == ["flh", "fcvt.s.h"]
