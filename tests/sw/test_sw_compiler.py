"""sw-compiler domain gates: RV64/RVV + CacheFlex guest toolchain, firmware, runtime and kernels.

COMPILER_SW_SPEC.md CC-001..017 / CC-T01..T10 / BE-01..07 / SW-T01..T10 and BENCHMARK_PERF_SPEC.md
CD-012, exercised on
  * the guest ELFs built by `make -C sw` with the native GCC 13.2.0 riscv64-unknown-elf toolchain
    (10 hardware profiles x {O0, O3} x 4 programs, statically verified: encodings, histograms,
    privilege placement, scalar-FP16 absence, manifests, layout);
  * the CC-T06 order probe against tests/sw/golden/order_probe.trace;
  * the x86 host-model twins (sw/hostemu): the same kernel / runtime / monitor sources compiled
    against a sequential CacheFlex model, checked against the SCALAR_ORACLE and against an
    independent pure-Python FP64 oracle under the registry SW-009 tolerances.
No RISC-V RVV simulator is available here, so guest images are build- and static-verified only; the
host twins carry the numerics (they are never RTL / FPGA evidence).
"""

import hashlib
import json
import math
import os
import pathlib
import re
import struct
import subprocess
import sys

import pytest

REPO = pathlib.Path(__file__).resolve().parents[2]
SW = REPO / "sw"
BUILD = SW / "build"
GENERATED = REPO / "contracts" / "generated"
GOLDEN = pathlib.Path(__file__).resolve().parent / "golden"
for _p in (REPO / "contracts", SW / "compiler"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import cacheflex_asm as cfasm  # noqa: E402
from cfcontracts import fp16scan, isa as cfisa, minischema, tolerance  # noqa: E402
from cfcontracts.registry import load_registry, to_int  # noqa: E402

JOBS = min(max(int(os.environ.get("CF_JOBS", "8") or "8"), 1), 8)
OPTS = ("O0", "O3")
PROGS = ("cf_selftest", "gemm_bench", "attn_bench", "l2_microbench")
VLENBS = (16, 32, 64, 128, 256)
VARIANTS = ("bl", "cf")
USER_OPS = ("spm_ld", "spm_st", "spm_cp", "spm_wb")
PRIV_OPS = ("spm_config", "spm_allocate", "spm_deallocate")
TOL_SMALL_K = "fp32_widening_or_small_k"


# --------------------------------------------------------------------------------------------------
# fixtures / helpers
# --------------------------------------------------------------------------------------------------
def tool(name):
    return cfasm.tool(name)


def _env(extra=None):
    env = dict(os.environ)
    env.setdefault("TMPDIR", "/workspace/tmp")
    env.pop("PYTHONPATH", None)
    for k in list(env):
        if k.startswith("CF_") and k not in ("CF_JOBS", "CF_RISCV_BIN"):
            env.pop(k)
    env.update({k: str(v) for k, v in (extra or {}).items()})
    return env


@pytest.fixture(scope="session")
def reg():
    return load_registry()


@pytest.fixture(scope="session")
def table():
    return cfasm.load_table()


@pytest.fixture(scope="session")
def treg(table):
    return cfasm.table_as_registry(table)


@pytest.fixture(scope="session")
def memmap():
    return cfasm.header_defines(GENERATED / "cacheflex_memmap.h")


@pytest.fixture(scope="session")
def built():
    """Bounded build of everything (no-op when scripts/check_sw.sh already built it)."""
    assert os.path.exists(tool("gcc")), "native riscv64-unknown-elf-gcc missing: %s" % tool("gcc")
    r = subprocess.run(["make", "-C", str(SW), "-j%d" % JOBS, "all"], env=_env(), capture_output=True, text=True)
    assert r.returncode == 0, "make -C sw all failed:\n" + (r.stdout + r.stderr)[-6000:]
    man = json.loads((BUILD / "build_manifest.json").read_text())
    return man


def parse_results(text):
    out = []
    for line in text.splitlines():
        if line.startswith("CFRES "):
            out.append(json.loads(line[6:]))
    return out


def run_host(variant, prog, vlenb=64, timeout=600, **params):
    exe = BUILD / "host" / variant / prog
    assert exe.exists(), exe
    r = subprocess.run([str(exe)], env=_env(dict(CF_VLENB=vlenb, **params)), capture_output=True, text=True,
                       timeout=timeout)
    lines = [ln for ln in r.stdout.splitlines() if ln.strip() and not ln.startswith("CFTRACE")]
    return r.returncode, r.stdout, parse_results(r.stdout), (lines[-1] if lines else "")


def objdump(path):
    return subprocess.run([tool("objdump"), "-d", "-w", str(path)], capture_output=True, text=True, check=True).stdout


def elf_symbols(path):
    out = subprocess.run([tool("nm"), str(path)], capture_output=True, text=True, check=True).stdout
    syms = {}
    for line in out.splitlines():
        p = line.split()
        if len(p) == 3:
            syms[p[2]] = int(p[0], 16)
    return syms


def images(man):
    return {(i["profile"], i["opt"], i["prog"]): i for i in man["images"]}


def c_int_define(path, name):
    m = re.search(r"#define\s+%s\s+(0x[0-9A-Fa-f]+|\d+)" % re.escape(name), path.read_text())
    assert m, "%s not in %s" % (name, path)
    return int(m.group(1), 0)


# --- independent datagen + FP64 oracle (pure Python; mirrors the generator contract, not the kernels)
M64 = (1 << 64) - 1


def _mix64(z):
    z = (z + 0x9E3779B97F4A7C15) & M64
    z = ((z ^ (z >> 30)) * 0xBF58476D1CE4E5B9) & M64
    z = ((z ^ (z >> 27)) * 0x94D049BB133111EB) & M64
    return z ^ (z >> 31)


class Gen:
    def __init__(self, reg, kind):
        self.seed = c_int_define(SW / "apps" / "cf_app.h", "CF_SEED")
        self.qmax = c_int_define(SW / "firmware" / "cf_util.h", "CF_GEN_Q_MAX")
        hi = float(reg["numerical_tolerances"]["input_ranges"][kind][1])
        self.denom = int(self.qmax / hi + 0.5)
        self.tid = {n: c_int_define(SW / "apps" / "cf_app.h", "CF_TENSOR_" + n) for n in "ABQKV"}

    def val(self, tensor, index):
        h = _mix64((self.seed * 0x9E3779B97F4A7C15 + self.tid[tensor] * 0xD1B54A32D192ED03 + index) & M64)
        q = int((h >> 11) % (2 * self.qmax + 1)) - self.qmax
        return q / self.denom

    def row(self, tensor, r, cols):
        return [self.val(tensor, r * cols + c) for c in range(cols)]


def f16(b, i):
    return struct.unpack_from("<e", b, 2 * i)[0]


# --------------------------------------------------------------------------------------------------
# CC-001..005, BE-01..02: toolchain, flags, all images built and verified
# --------------------------------------------------------------------------------------------------
def test_toolchain_and_flags(built):
    assert "13.2.0" in built["toolchain"]["version"], built["toolchain"]
    flags = built["cflags"]
    assert "-march=rv64imafdv " in flags + " " and "-mabi=lp64d" in flags
    assert not re.search(r"-march=\S*(zfh|zvfh)", flags), flags
    assert "-ffp-contract=off" in flags
    assert built["opts"] == list(OPTS)
    cap = json.loads((BUILD / "capability_report.json").read_text())
    assert cap, "capability report empty"


def test_all_profiles_opts_programs_built_and_verified(built, reg):
    want = {("%s-%d" % (p["mode"].lower(), p["vlen_bits"]), o, g)
            for p in reg["hardware_profiles"]["profiles"] for o in OPTS for g in PROGS}
    have = images(built)
    assert set(have) == want, sorted(set(want) ^ set(have))
    assert built["pass"] and not built["failures"], built["failures"]
    for k, im in have.items():
        assert im["verify_pass"], k
        assert not im["privilege_violations"], (k, im["privilege_violations"])
        elf = BUILD / im["path"]
        assert im["elf_sha256"] == hashlib.sha256(elf.read_bytes()).hexdigest(), k
        assert (BUILD / im["disassembly"]).stat().st_size > 0
        assert elf.with_suffix(".hist").exists() and elf.with_suffix(".map").exists()


# --------------------------------------------------------------------------------------------------
# CC-T10: zero scalar FP16, no FP16 extension advertised, unavailable ISA rejected
# --------------------------------------------------------------------------------------------------
def test_zero_scalar_fp16_in_every_image(built):
    checked = 0
    for im in built["images"]:
        elf = BUILD / im["path"]
        dump = objdump(elf)
        hits = fp16scan.scalar_fp16_hits(dump)
        raw = [w for _, w, _ in cfasm._objdump_words(dump) if cfasm.scalar_fp16_word(w)]
        assert not hits and not raw, (im["path"], hits[:3], ["0x%08X" % w for w in raw[:3]])
        arch = cfasm.arch_attribute(str(elf))
        assert arch.startswith("rv64i") and "_v1p0" in arch, arch
        assert not re.search(r"(^|_)(zvfh|zfhmin|zfh)\d", arch), (im["path"], arch)
        checked += 1
    assert checked == len(built["images"]) == 80


def test_fp16_extension_march_rejected(built, tmp_path):
    # Makefile: a global -march advertising FP16 extensions is refused (never silently targeted)
    r = subprocess.run(["make", "-C", str(SW), "-n", "guest", "MARCH=rv64imafdv_zvfh"], env=_env(),
                       capture_output=True, text=True)
    assert r.returncode != 0 and "CC-T10" in r.stderr, r.stderr[-2000:]
    # header: a translation unit compiled with Zfh/Zfhmin/Zvfh in -march fails to compile
    src = tmp_path / "t.c"
    src.write_text('#include "cacheflex_intrinsics.h"\nint f(void) { return 0; }\n')
    for march in ("rv64imafdv_zfh", "rv64imafdv_zfhmin", "rv64imafdv_zvfh"):
        r = subprocess.run([tool("gcc"), "-march=" + march, "-mabi=lp64d", "-DCF_VARIANT_CF=1",
                            "-I" + str(GENERATED), "-I" + str(SW / "compiler"), "-c", str(src),
                            "-o", str(tmp_path / "t.o")], capture_output=True, text=True)
        assert r.returncode != 0 and "CC-T10" in r.stderr, (march, r.stderr[-1000:])
    r = subprocess.run([tool("gcc"), "-march=rv64imafdv", "-mabi=lp64d", "-DCF_VARIANT_CF=1",
                        "-I" + str(GENERATED), "-I" + str(SW / "compiler"), "-c", str(src),
                        "-o", str(tmp_path / "t.o")], capture_output=True, text=True)
    assert r.returncode == 0, r.stderr


def _patched_copy(src, dst, section, words):
    e = cfasm.Elf(str(src))
    s = e.section(section)
    data = bytearray(e.data)
    for i, w in enumerate(words):
        struct.pack_into("<I", data, s["offset"] + 4 * i, w)
    dst.write_bytes(bytes(data))
    return dst


def _golden_word(table, mnemonic):
    return next(to_int(g["word"]) for g in table["golden_vectors"] if g["mnemonic"] == mnemonic)


def test_verifier_fails_closed(built, table, tmp_path):
    """CC-T08 / BE-04..07 / CC-T10: the ELF verifier rejects every class of bad image."""
    cf = BUILD / "elf" / "cf-512" / "O3" / "gemm_bench.elf"
    bl = BUILD / "elf" / "bl-512" / "O3" / "gemm_bench.elf"
    assert cfasm.verify(str(cf), "CF", 512)["pass"] and cfasm.verify(str(bl), "BL", 512)["pass"]
    cases = {
        "flh in user text": (cf, "CF", [0x00051507], "scalar FP16"),
        "fadd.h in user text": (cf, "CF", [0x04B57553], "scalar FP16"),
        "spm_allocate in user text": (cf, "CF", [_golden_word(table, "spm_allocate")], "privileged"),
        "spm_config in user text": (cf, "CF", [_golden_word(table, "spm_config")], "privileged"),
        "SPM CSR read in user text": (cf, "CF", [0x00002573 | (0x5C0 << 20)], "SPM CSR"),
        "reserved bit set": (cf, "CF", [to_int(table["illegal_vectors"][0]["word"])], "illegal CacheFlex"),
        "spm_cp in BL image": (bl, "BL", [_golden_word(table, "spm_cp")], "BE-07"),
    }
    for n, (name, (src, variant, words, needle)) in enumerate(sorted(cases.items())):
        bad = _patched_copy(src, tmp_path / ("bad_%d.elf" % n), ".text", words)
        rep = cfasm.verify(str(bad), variant, 512)
        assert not rep["pass"], name
        assert any(needle in e for e in rep["errors"]), (name, rep["errors"])
    # wrong variant / VLEN stamp
    assert not cfasm.verify(str(cf), "BL", 512)["pass"]
    assert not cfasm.verify(str(cf), "CF", 1024)["pass"]


# --------------------------------------------------------------------------------------------------
# CC-T01 / CC-T05 / BE-03: 7-op encode/decode round trip, reserved-bit rejection, U-mode rejection
# --------------------------------------------------------------------------------------------------
def test_asm_roundtrip_cli(built, tmp_path):
    out = tmp_path / "rt.json"
    r = subprocess.run([sys.executable, str(SW / "compiler" / "cacheflex_asm.py"), "roundtrip", "--json", str(out)],
                       env=_env(), capture_output=True, text=True)
    assert r.returncode == 0, r.stdout + r.stderr
    rep = json.loads(out.read_text())
    assert rep["pass"] and rep["golden"] and rep["illegal"]
    assert all(g["table_asm_ok"] for g in rep["golden"]) and all(i["rejected"] for i in rep["illegal"])
    assert len(rep["gcc_words"]) == len(rep["golden"])


def test_seven_ops_encode_decode_roundtrip(table, treg):
    mnems = [i["mnemonic"] for i in table["instructions"]]
    assert sorted(mnems) == sorted(USER_OPS + PRIV_OPS)
    for ins in table["instructions"]:
        ops = [f for f in ins["fields"] if f["kind"] in ("xreg", "vreg", "flag")]
        for seed in range(32):
            kw = {}
            for f in ops:
                width = f["msb"] - f["lsb"] + 1
                kw[f["name"]] = (seed * 7 + f["lsb"] * 3) % (1 << width)
            if ins["mnemonic"] == "spm_ld" and kw.get("vm") == 0 and kw.get("vd") == 0:
                kw["vd"] = 1
            w = cfisa.encode(treg, ins["mnemonic"], **kw)
            d = cfisa.decode(treg, w)
            assert d.get("mnemonic") == ins["mnemonic"], (ins["mnemonic"], hex(w), d)
            text = cfisa.disassemble(treg, w)
            assert cfisa.assemble(treg, text) == w, (text, hex(w))
            assert cfasm.main(["disasm", "0x%08X" % w]) == 0


def test_reserved_and_fixed_bits_rejected(table, treg):
    flips = 0
    for g in table["golden_vectors"]:
        ins = next(i for i in table["instructions"] if i["mnemonic"] == g["mnemonic"])
        word = to_int(g["word"])
        for f in ins["fields"]:
            if f["kind"] not in ("reserved_zero", "fixed") or f["name"] == "opcode":
                continue
            for b in range(f["lsb"], f["msb"] + 1):
                d = cfisa.decode(treg, word ^ (1 << b))
                if f["kind"] == "reserved_zero":
                    assert "illegal" in d, (g["asm"], f["name"], b, d)  # ISA-DEC-01
                else:
                    assert d.get("mnemonic") != g["mnemonic"], (g["asm"], f["name"], b, d)
                flips += 1
    assert flips > 100


def test_management_ops_illegal_in_user_mode(table, treg):
    for ins in table["instructions"]:
        w = _golden_word(table, ins["mnemonic"])
        d = cfisa.decode(treg, w, privilege="U")
        if ins["mnemonic"] in PRIV_OPS:
            assert ins["privilege"] == "S" and "illegal" in d, (ins["mnemonic"], d)
        else:
            assert d.get("mnemonic") == ins["mnemonic"], d


@pytest.mark.parametrize("opt", OPTS)
def test_intrinsics_emit_exact_encodings(opt, treg, tmp_path):
    """cacheflex_intrinsics.h: every op (incl. masked ld/st) emits a legal, decodable word whose unused
    fields are zero (ISA-DEC-01); BL builds refuse privileged intrinsics."""
    src = tmp_path / "intr.c"
    src.write_text(
        "#include \"cacheflex_intrinsics.h\"\n"
        "void t(void *p, uint64_t off, uint64_t sel, uint64_t data) {\n"
        "  cf_spm_cp(p, off);\n  cf_spm_wb(off, p);\n"
        "  cf_spm_ld_bytes(p, off, 16);\n  cf_spm_st_bytes(off, p, 16);\n"
        "  cf_spm_st_range_masked(off, (uintptr_t)p, 3, 50);\n  cf_spm_ld_range_masked((uintptr_t)p, off, 3, 50);\n"
        "  cf_spm_config(sel, data);\n  (void)cf_spm_allocate(data);\n  (void)cf_spm_deallocate(data);\n"
        "  (void)cf_csr_read_spm_status();\n}\n")
    obj = tmp_path / "intr.o"
    base = [tool("gcc"), "-march=rv64imafdv", "-mabi=lp64d", "-mcmodel=medany", "-ffreestanding", "-Wall", "-Werror",
            "-" + opt, "-I" + str(GENERATED), "-I" + str(SW / "compiler"), "-c", str(src), "-o", str(obj)]
    r = subprocess.run(base + ["-DCF_VARIANT_CF=1", "-DCF_PRIVILEGED=1"], capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    copc = cfasm.custom_opcodes(cfasm.load_table())
    seen, masked = set(), set()
    for _, w, _ in cfasm._objdump_words(objdump(obj)):
        if (w & 0x7F) in copc:
            d = cfisa.decode(treg, w)
            assert "illegal" not in d, hex(w)
            seen.add(d["mnemonic"])
            if d["operands"].get("vm") == 0:
                masked.add(d["mnemonic"])
    assert seen == set(USER_OPS + PRIV_OPS), seen
    assert masked == {"spm_ld", "spm_st"}, masked
    dump = objdump(obj)
    assert re.search(r"csrr[sw]?\s+\w+,0x5c4|csrrs\s+\w+,0x5c4,zero", dump), "spm_status read missing"
    r = subprocess.run(base + ["-DCF_VARIANT_CF=0", "-DCF_PRIVILEGED=1"], capture_output=True, text=True)
    assert r.returncode != 0


# --------------------------------------------------------------------------------------------------
# CC-T06: -O0/-O3 alias / fence / bridge ordering vs golden trace; OSK-012 order on the host model
# --------------------------------------------------------------------------------------------------
def probe_sequences(dump, treg):
    copc = cfasm.custom_opcodes(cfasm.load_table())
    seqs, cur = {}, None
    for line in dump.splitlines():
        m = re.match(r"^[0-9a-f]+ <(\w+)>:$", line)
        if m:
            cur = m.group(1) if m.group(1).startswith("probe_") else cur
            if cur == m.group(1):
                seqs[cur] = []
            continue
        m = re.match(r"^\s*[0-9a-f]+:\s+([0-9a-f]{8})\s+(\S+)\s*(.*)$", line)
        if not m or cur is None:
            continue
        w, mn, ops = int(m.group(1), 16), m.group(2), m.group(3)
        if (w & 0x7F) in copc:
            seqs[cur].append(cfisa.decode(treg, w)["mnemonic"])
        elif mn == "fence":
            seqs[cur].append("fence")
        elif re.fullmatch(r"v[ls]e\d+\.v", mn):
            seqs[cur].append(mn)
        elif re.fullmatch(r"l[bhwd]u?|s[bhwd]", mn):
            base = re.search(r"\((\w+)\)", ops)
            if base and base.group(1) not in ("sp", "s0", "fp"):
                seqs[cur].append(mn)
    return seqs


@pytest.mark.parametrize("opt", OPTS)
def test_order_probe_matches_golden_trace(built, treg, opt):
    golden = {}
    for line in (GOLDEN / "order_probe.trace").read_text().splitlines():
        if line.strip() and not line.startswith("#"):
            fn, seq = line.split(":", 1)
            golden[fn.strip()] = seq.split()
    got = probe_sequences(objdump(BUILD / "probe" / ("order_probe.%s.o" % opt)), treg)
    assert got == golden, "\n".join("%s: got %s want %s" % (k, got.get(k), golden.get(k))
                                    for k in sorted(set(got) | set(golden)) if got.get(k) != golden.get(k))


def test_osk012_context_switch_order(built):
    rc, out, res, last = run_host("cf", "cf_selftest", 64, CF_EMU_TRACE=1)
    assert rc == 0 and last == "PASS", out[-3000:]
    assert any(r.get("section") == "osk012_ctx_switch" and r["pass"] for r in res)
    tr = [ln[len("CFTRACE "):].split() for ln in out.splitlines() if ln.startswith("CFTRACE ")]
    assert tr, "no emulator trace"

    def kv(ev):
        out = {}
        for t in ev[1:]:
            k, _, v = t.partition("=")
            try:
                out[k] = int(v, 0)
            except ValueError:
                pass
        return out

    def is_ctl_write(ev):
        return ev[0] == "csrrw" and kv(ev).get("csr") == 0x5C0

    faults_mask = 0xFF << 32
    for ev in tr:  # software never forges FAULTS bits
        if is_ctl_write(ev):
            assert kv(ev)["val"] & faults_mask == 0, ev
    spills = [i for i, ev in enumerate(tr) if ev[0] == "spm_deallocate" and kv(ev)["rs1"] & 0x100]
    assert spills, "no spilling context switch in the trace"
    for d in spills:
        mask = kv(tr[d])["rs1"] & 0xFF
        # save: drain fence, latch + W1C-clear FAULTS with csrrc, zero-fill fence, then deallocate(PRESERVE)
        assert tr[d - 1][0] == "fence", tr[d - 3:d + 1]
        assert tr[d - 2][0] == "csrrc" and kv(tr[d - 2])["csr"] == 0x5C0, tr[d - 2]
        assert kv(tr[d - 2])["val"] == faults_mask, tr[d - 2]  # csrrc touches only FAULTS
        assert tr[d - 3][0] == "fence", tr[d - 3]
        # restore (spilled): base/bound/backing, spm_allocate(same ways), spm_ctl ENABLE=1, then spm_cp refill
        a = next(i for i in range(d + 1, len(tr)) if tr[i][0] == "spm_allocate" and kv(tr[i])["rs1"] == mask
                 and [kv(e).get("csr") for e in tr[i - 3:i]] == [0x5C1, 0x5C2, 0x5C3])
        assert is_ctl_write(tr[a + 1]) and kv(tr[a + 1])["val"] & 1, tr[a + 1]
        base, bound = kv(tr[a - 3])["val"], kv(tr[a - 2])["val"]
        j = a + 2
        while tr[j][0] == "spm_cp":
            j += 1
        assert j - (a + 2) == (bound - base) // 64, "refill must cover exactly the in-window slots"
        assert tr[j][0] == "fence", tr[j]  # PENDING_BRIDGES drained before the thread resumes


# --------------------------------------------------------------------------------------------------
# CC-T09 / BE-07 / SW-T10: BL vs CF instruction histograms
# --------------------------------------------------------------------------------------------------
SPM_INSN = re.compile(r"^\s*[0-9a-f]+:\s+[0-9a-f]{8}\s+(spm_\w+)", re.M)  # annotated .dis instruction lines


def test_bl_cf_histograms(built):
    summ = built["bl_cf_histogram_summary"]
    assert set(summ) == {"%s/%s" % (o, p) for o in OPTS for p in PROGS}
    for key, s in summ.items():
        assert len(s["BL_cf_ops_total"]) == 5 and len(s["CF_cf_ops_total"]) == 5, key
        assert all(t == 0 for t in s["BL_cf_ops_total"]), key
        assert all(t > 0 for t in s["CF_cf_ops_total"]), key
    for (profile, opt, prog), im in images(built).items():
        ver = json.loads((BUILD / im["path"]).with_suffix(".verify.json").read_text())
        hist = (BUILD / im["path"]).with_suffix(".hist").read_text()
        dis = (BUILD / im["disassembly"]).read_text()
        if im["variant"] == "BL":
            assert sum(ver["cf_ops"].values()) == 0 and not SPM_INSN.search(dis), im["path"]
            assert not any(k.startswith("csr_") for k in ver["histogram"]), im["path"]
        else:
            user = ver["cf_ops_by_section"].get(".text", {})
            mon = ver["cf_ops_by_section"].get(".text.monitor", {})
            assert all(user.get(m, 0) > 0 for m in USER_OPS), (im["path"], user)
            assert all(mon.get(m, 0) > 0 for m in PRIV_OPS), (im["path"], mon)
            assert not any(user.get(m, 0) for m in PRIV_OPS), (im["path"], user)
            assert {m.group(1) for m in SPM_INSN.finditer(dis)} == set(USER_OPS + PRIV_OPS), im["path"]
            assert re.search(r"^cf spm_cp\s+[1-9]", hist, re.M)
        assert ver["vector_instructions"] > 0, im["path"]


# --------------------------------------------------------------------------------------------------
# CC-016..017 / IC-001 / FW-001..005: manifests and image layout
# --------------------------------------------------------------------------------------------------
def test_image_manifests_and_layout(built, reg, memmap):
    schema = json.loads((GENERATED / "image_manifest.schema.json").read_text())
    prof = {p["id"]: p for p in reg["hardware_profiles"]["profiles"]}
    load_lo = memmap["CF_MM_LOAD_REGION_BASE"]
    load_hi = load_lo + memmap["CF_MM_LOAD_REGION_SIZE"]
    mbox = memmap["CF_MM_MAILBOX_BASE"]
    for im in built["images"]:
        elf = BUILD / im["path"]
        man = json.loads(elf.with_suffix(".manifest.json").read_text())
        assert not minischema.errors(schema, man), (im["path"], minischema.errors(schema, man)[:5])
        assert man["image_sha256"] == hashlib.sha256(elf.read_bytes()).hexdigest()
        assert int(man["entry_pc"], 16) == load_lo
        p = prof[man["hardware_profile_id"]]
        assert p["mode"] == im["variant"] and p["vlen_bits"] == man["vlen_bits"], im["path"]
        assert man["isa_string"] == "rv64imafdv"
        segs = sorted((int(s["gpa"], 16), int(s["size"], 16)) for s in man["segments"])
        for (a, n), (b, _) in zip(segs, segs[1:]):
            assert a + n <= b, (im["path"], segs)
        for a, n in segs:
            assert a % 4096 == 0 and load_lo <= a and a + n <= load_hi and not (a <= mbox < a + n), im["path"]
        syms = elf_symbols(elf)
        assert syms["_start"] == load_lo
        assert syms["__monitor_start"] <= int(man["trap_vector"], 16) < syms["__monitor_end"]
        assert syms["__heap_end"] == memmap["CF_MM_CF_SPILL_BACKING_BASE"]
        assert syms["__heap_start"] <= syms["__heap_end"]


def test_linker_script_matches_dtb_map(memmap):
    """baremetal.ld links into DRAM; UART, CLINT, L2 control and PLIC stay outside the image region."""
    ld = (SW / "compiler" / "baremetal.ld").read_text()
    assert "INCLUDE cf_memmap.ld" in ld and not re.search(r"0x[0-9A-Fa-f]{6,}", ld), "hardcoded address in ld"
    gen = (BUILD / "gen" / "cf_memmap.ld").read_text()
    assert "ORIGIN = 0x%X" % memmap["CF_MM_LOAD_REGION_BASE"] in gen
    assert memmap["CF_MM_LOAD_REGION_BASE"] == 0x80000000
    lo, hi = memmap["CF_MM_LOAD_REGION_BASE"], memmap["CF_MM_LOAD_REGION_BASE"] + memmap["CF_MM_LOAD_REGION_SIZE"]
    mmio = {k: v for k, v in memmap.items() if k.endswith("_BASE") and re.search(r"UART|CLINT|PLIC|L2", k)}
    assert len(mmio) >= 4, mmio
    dtb = {"CF_MM_UART0_BASE": 0x54000000, "CF_MM_CLINT_BASE": 0x02000000, "CF_MM_L2_CTRL_BASE": 0x02010000,
           "CF_MM_PLIC_BASE": 0x0C000000}
    assert {k: memmap.get(k) for k in dtb} == dtb
    for k, v in mmio.items():
        assert not lo <= v < hi, k


# --------------------------------------------------------------------------------------------------
# CD-012: workload fidelity, C08 sizing, attention K/V reuse, 156-cell grid
# --------------------------------------------------------------------------------------------------
def spec_workloads():
    text = (REPO / "specs_cacheflex" / "BENCHMARK_PERF_SPEC.md").read_text()
    rows = re.findall(r"^\|\s*`(W\d)`\s*\|[^|]*\|\s*(\d+)\s*\|\s*(\d+)\s*\|\s*(\d+)\s*\|", text, re.M)
    return {w: (int(m), int(k), int(n)) for w, m, k, n in rows}


def header_workloads():
    text = (SW / "kernels" / "cf_workloads.h").read_text()
    rows = re.findall(r"X\((W\d),\s*\"[^\"]*\",\s*(\d+),\s*(\d+),\s*(\d+)\)", text)
    return {w: (int(m), int(k), int(n)) for w, m, k, n in rows}


def test_workloads_match_spec_and_are_distinct():
    spec, hdr = spec_workloads(), header_workloads()
    assert sorted(spec) == ["W%d" % i for i in range(1, 8)]
    assert hdr == spec
    assert len(set(hdr.values())) == 7


@pytest.mark.parametrize("vlenb", (16, 64, 256))
def test_workload_traces_distinct_and_unclamped(built, reg, vlenb):
    rc, out, res, last = run_host("cf", "gemm_bench", vlenb, CF_GEMM_CASES=0x7F)
    assert rc == 0 and last == "PASS", out[-3000:]
    spec = spec_workloads()
    sig = {}
    for r in (x for x in res if x["kind"] == "gemm"):
        assert (r["M"], r["K"], r["N"]) == spec[r["id"]], r["id"]  # true dims, never clamped
        t = r["tiles"]
        assert t["nr"] == vlenb // 2 and t["mr"] == 8 and t["kc"] <= r["K"]
        r0, r1, c0, c1 = r["region"]  # sampled ROI: one full Mc x Nc block, all of K
        assert r1 - r0 == min(t["mc"], r["M"]) and c1 - c0 == min(t["nc"], r["N"]), r
        assert r["ukr_calls"] > 0 and r["roi_cycles"] > 0
        if r["mode"] == "RVV_CF":
            assert t["kc"] * t["nc"] * 2 <= t["spm_ways"] * reg["spm"]["geometry"]["way_bytes"], r
            assert r["b_bridge_slots"] + r["b_stage_rows_vec"] > 0 and r["fences"] > 0, r
        sig.setdefault(r["mode"], {})[r["id"]] = (r["M"], r["K"], r["N"], t["mc"], t["nc"], t["kc"], r["blocks"],
                                                   r["ukr_calls"])
    for mode, s in sig.items():
        assert sorted(s) == sorted(spec), mode
        assert len(set(s.values())) == 7, (mode, s)
        assert s["W3"] != s["W5"]


def test_l2_plan_156_cells_and_c08_sizing(built, reg):
    rc, out, res, last = run_host("cf", "l2_microbench", 64, CF_L2_PLAN=1)
    assert rc == 0, out[-2000:]
    plan = [r for r in res if r["kind"] == "l2plan"]
    geo = reg["spm"]["geometry"]
    nw, wb = geo["l2_ways"], geo["way_bytes"]
    assert len(plan) == 156 == (8 * 2 + 6 + 4) * 3 * 2
    ids = [p["cell"] for p in plan]
    assert len(set(ids)) == 156
    pat = re.compile(r"^L2-(C0[1-8]|S0[1-6]|P01)-(BL|CF)-(512|1024|2048)-([0-7])-(rtl_sim|u50_board)$")
    per = {}
    for p in plan:
        m = pat.match(p["cell"])
        assert m, p["cell"]
        assert (m.group(1), m.group(2), int(m.group(3)), int(m.group(4)), m.group(5)) == \
            (p["scenario"], p["variant"], p["vlen"], p["ways"], p["env"])
        per[(p["vlen"], p["env"])] = per.get((p["vlen"], p["env"]), 0) + 1
        assert p["normal_l2_bytes"] == (nw - p["ways"]) * wb
        if p["variant"] == "BL":
            assert p["ways"] == 0 and p["scenario"].startswith("C")
        if p["scenario"] == "C08":
            assert (nw - 2) * wb < p["ws_bytes"] < nw * wb, p  # CD-012 C08 sizing
        if p["scenario"] == "P01":
            assert p["ways"] in (0, 1, 2, 4)
    assert len(per) == 6 and set(per.values()) == {26}
    assert sorted(p["ways"] for p in plan if p["scenario"] == "P01" and p["vlen"] == 512
                  and p["env"] == "rtl_sim") == [0, 1, 2, 4]


@pytest.mark.parametrize("variant", VARIANTS)
def test_l2_microbench_host(built, reg, variant):
    rc, out, res, last = run_host(variant, "l2_microbench", 64)
    assert rc == 0 and last == "PASS", out[-3000:]
    cells = [r for r in res if r["kind"] == "l2cell"]
    assert cells and all(c["pass"] for c in cells)
    scen = sorted({c["scenario"] for c in cells})
    if variant == "bl":
        assert scen == ["C0%d" % i for i in range(1, 9)] and all(c["mode"] == "BL-FULL" for c in cells)
    else:
        assert scen == ["C0%d" % i for i in range(1, 9)] + ["P01"] + ["S0%d" % i for i in range(1, 7)]
        assert sorted(c["ways"] for c in cells if c["scenario"] == "P01") == [0, 1, 2, 4]
        by = {c["scenario"]: c for c in cells if c["scenario"].startswith("S")}
        assert by["S01"]["spm_ld"] > 0 and by["S02"]["spm_st"] > 0
        assert by["S03"]["spm_cp"] > 0 and by["S04"]["spm_wb"] > 0
    geo = reg["spm"]["geometry"]
    c08 = next(c for c in cells if c["scenario"] == "C08")
    assert (geo["l2_ways"] - 2) * geo["way_bytes"] < c08["ws_bytes"] < geo["l2_ways"] * geo["way_bytes"]


# --------------------------------------------------------------------------------------------------
# SW-T01/T02/T05/T06/T09, OSK-012: firmware/runtime self-test on the host model
# --------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("vlenb", VLENBS)
@pytest.mark.parametrize("variant", VARIANTS)
def test_selftest_host(built, reg, variant, vlenb):
    rc, out, res, last = run_host(variant, "cf_selftest", vlenb)
    assert rc == 0 and last == "PASS", out[-3000:]
    secs = {r["section"]: r["pass"] for r in res if r["kind"] == "selftest"}
    assert secs and all(secs.values()), secs
    assert {"tiles", "caps", "determinism"} <= set(secs)
    if variant == "cf":
        assert {"cf_runtime", "osk012_ctx_switch"} <= set(secs)
    ban = next(r for r in res if r["kind"] == "banner")
    caps = ban["caps"]
    assert caps["ok"] and caps["vlen_bits"] == vlenb * 8
    p = next(p for p in reg["hardware_profiles"]["profiles"] if to_int(p["code"]) == caps["hardware_profile_id"])
    assert p["mode"] == variant.upper() and p["vlen_bits"] == vlenb * 8
    # SW-T02: cf_caps_t field rules (runtime_api.caps_struct)
    bit = {f["name"]: 1 << f["bit"] for f in reg["runtime_api"]["caps_flags"]}
    assert caps["abi_version"] == to_int(reg["versions"]["project_abi_version"]["packed"])
    assert caps["spm_slot_bytes"] == reg["spm"]["geometry"]["slot_bytes"]
    assert caps["flags"] & bit["CF_CAP_RVV"] and caps["flags"] & bit["CF_CAP_FP16_VECTOR"]
    if variant == "cf":
        assert caps["spm_isa_version"] == to_int(reg["versions"]["spm_isa_version"]["packed"])
        assert caps["max_l2_ways"] == reg["spm"]["geometry"]["l2_ways"] and caps["flags"] & bit["CF_CAP_SPM"]
    else:  # CacheFlex absent: no SPM CSRs, no SPM capability
        assert caps["spm_isa_version"] == 0 and caps["max_l2_ways"] == 0 and not caps["flags"] & bit["CF_CAP_SPM"]


# --------------------------------------------------------------------------------------------------
# SW-T03 / SW-T07 / CC-T02 / CC-T07 / CD-T03: GEMM numerics on the host model
# --------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("vlenb", VLENBS)
@pytest.mark.parametrize("variant", VARIANTS)
def test_gemm_host(built, variant, vlenb):
    rc, out, res, last = run_host(variant, "gemm_bench", vlenb)
    assert rc == 0 and last == "PASS", out[-3000:]
    g = [r for r in res if r["kind"] == "gemm"]
    ids = {r["id"] for r in g}
    assert {"W%d" % i for i in range(1, 8)} <= ids and len(ids) == 16
    for r in g:
        assert r["pass"] and r["rc"] == 0 and r["failing"] == 0 and r["nan_inf"] == 0 and r["stray_writes"] == 0, r
        assert r["policy"] == TOL_SMALL_K and r["checked"] > 0
    modes = {r["mode"] for r in g}
    assert modes == ({"RVV_BL", "RVV_CF"} if variant == "cf" else {"RVV_BL"})
    ora = [r for r in res if r["kind"] == "gemm_oracle"]
    assert len(ora) == 9 and all(r["pass"] and r["mismatches"] == 0 for r in ora)  # SCALAR_ORACLE, edges
    if variant == "cf":
        ex = [r for r in res if r["kind"] == "gemm_blcf"]
        assert len(ex) == 16 and all(r["pass"] and r["mismatches"] == 0 and r["compared"] > 0 for r in ex)
        for i in ids:  # BL and CF outputs bit-identical over the common checked region
            sh = {r["output_sha256"] for r in g if r["id"] == i}
            assert len(sh) == 1, i


def test_gemm_determinism_and_bl_cf_binary_agreement(built):
    """SW-T07: repeat runs are hash-identical; RVV_BL run from the CF image and from the BL image (shared
    kernel sources, CD-012 identical-binary attribution) produce identical inputs and outputs."""
    runs = [run_host("cf", "gemm_bench", 32)[2] for _ in range(2)]
    runs += [run_host("cf", "gemm_bench", 32, CF_GEMM_MODES=1)[2], run_host("bl", "gemm_bench", 32)[2]]
    key = lambda res: {(r["id"], r["mode"]): (r["input_sha256"], r["output_sha256"])  # noqa: E731
                       for r in res if r["kind"] == "gemm"}
    a, b, c, d = (key(x) for x in runs)
    assert a == b and len(a) == 32
    assert c == d and len(c) == 16


GEMM_EDGE_MASK = 0xFF80  # E-* cases (full matrices, dumped)


def _gemm_case_dims():
    text = (SW / "apps" / "gemm_bench.c").read_text()
    rows = re.findall(r"\{\"(E-[\w]+)\",\s*(\d+),\s*(\d+),\s*(\d+),\s*(\d+),\s*(\d+),\s*(\d+),\s*(\d+),\s*1\}", text)
    return {r[0]: tuple(int(x) for x in r[1:]) for r in rows}  # M, K, N, lda_pad, ldb_pad, ldc_pad, misalign


def _python_gemm_check(reg, dump, M, K, N, lda_pad, ldb_pad, ldc_pad, rows=None, cols=None):
    gen = Gen(reg, "gemm")
    ldc = N + ldc_pad
    rows = list(range(M)) if rows is None else rows
    cols = list(range(N)) if cols is None else cols
    A = {i: gen.row("A", i, K) for i in rows}
    Bc = {j: [gen.val("B", k * N + j) for k in range(K)] for j in cols}
    out, ref = [], []
    for i in rows:
        a = A[i]
        for j in cols:
            b = Bc[j]
            ref.append(math.fsum(x * y for x, y in zip(a, b)))
            out.append(f16(dump, i * ldc + j))
    pad_bad = sum(1 for i in rows for j in range(N, ldc) if struct.unpack_from("<H", dump, 2 * (i * ldc + j))[0] != 0x7C01)
    return tolerance.evaluate(reg, out, ref, TOL_SMALL_K), pad_bad


@pytest.mark.parametrize("variant", VARIANTS)
def test_gemm_independent_python_oracle(built, reg, variant, tmp_path):
    """SW-009: dumped kernel outputs vs an independent pure-Python FP64 oracle (exact sums of exact FP16
    products), registry tolerance policy, for every edge shape and a whole W4 matrix (sampled)."""
    rc, out, res, last = run_host(variant, "gemm_bench", 64, CF_GEMM_CASES=GEMM_EDGE_MASK, CF_DUMP_DIR=tmp_path)
    assert rc == 0 and last == "PASS", out[-2000:]
    modes = ("RVV_BL", "RVV_CF") if variant == "cf" else ("RVV_BL",)
    dims = _gemm_case_dims()
    assert len(dims) == 9
    for cid, (M, K, N, lp, bp, cp, _mis) in dims.items():
        dumps = {}
        for m in modes:
            dumps[m] = (tmp_path / ("gemm_%s_%s_C.bin" % (cid, m))).read_bytes()
            ev, pad_bad = _python_gemm_check(reg, dumps[m], M, K, N, lp, bp, cp)
            assert ev["verdict"] == "PASS", (cid, m, ev)
            assert pad_bad == 0, (cid, m)
        assert len(set(dumps.values())) == 1, cid
    # whole W4 (512x768x768) through the blocked kernels, Python-checked on a row/column lattice
    rc, out, res, last = run_host(variant, "gemm_bench", 64, CF_GEMM_CASES=1 << 3, CF_GEMM_FULL=1, CF_DUMP_DIR=tmp_path)
    assert rc == 0 and last == "PASS", out[-2000:]
    M, K, N = header_workloads()["W4"]
    rows = sorted(set(list(range(0, M, 37)) + [M - 1]))
    cols = sorted(set(list(range(0, N, 29)) + [N - 1]))
    for m in modes:
        ev, _ = _python_gemm_check(reg, (tmp_path / ("gemm_W4_%s_C.bin" % m)).read_bytes(), M, K, N, 0, 0, 0, rows, cols)
        assert ev["verdict"] == "PASS" and ev["failing_elements"] == 0, (m, ev)


def test_injected_error_fails(built, reg, tmp_path):
    """SW-T08: an injected checksum error must produce FAIL (exit 1), and the independent oracle agrees."""
    rc, out, res, last = run_host("cf", "gemm_bench", 64, CF_GEMM_CASES=1 << 11, CF_INJECT_ERROR=1, CF_DUMP_DIR=tmp_path)
    assert rc == 1 and last == "FAIL", out[-2000:]
    bad = [r for r in res if r["kind"] == "gemm" and not r["pass"]]
    assert len(bad) == 1 and bad[0]["mode"] == "RVV_CF" and bad[0]["failing"] >= 1
    M, K, N, lp, bp, cp, _ = _gemm_case_dims()["E-odd"]
    ev, _ = _python_gemm_check(reg, (tmp_path / "gemm_E-odd_RVV_CF_C.bin").read_bytes(), M, K, N, lp, bp, cp)
    assert ev["verdict"] == "FAIL" and ev["failing_elements"] == 1, ev
    ev, _ = _python_gemm_check(reg, (tmp_path / "gemm_E-odd_RVV_BL_C.bin").read_bytes(), M, K, N, lp, bp, cp)
    assert ev["verdict"] == "PASS", ev
    # whole default suite and attention also fail closed
    for prog in ("gemm_bench", "attn_bench"):
        for variant in VARIANTS:
            rc, out, res, last = run_host(variant, prog, 64, CF_INJECT_ERROR=1)
            assert rc == 1 and last == "FAIL", (prog, variant, out[-1500:])
            assert any(r.get("kind") == "summary" and r["pass"] == 0 for r in res)


# --------------------------------------------------------------------------------------------------
# SW-T04 / CD-012 / CD-T08: attention (unfused / FlashAttention-2) on the host model
# --------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("vlenb", VLENBS)
@pytest.mark.parametrize("variant", VARIANTS)
def test_attention_host(built, variant, vlenb):
    rc, out, res, last = run_host(variant, "attn_bench", vlenb)
    assert rc == 0 and last == "PASS", out[-3000:]
    a = [r for r in res if r["kind"] == "attention"]
    combos = {(r["id"], r["algo"], r["mode"]) for r in a}
    modes = ("RVV_BL", "RVV_CF") if variant == "cf" else ("RVV_BL",)
    assert combos == {(i, al, m) for i in ("A2048", "A4096", "A256H2")
                      for al in ("UNFUSED_ATTN", "FUSED_FLASH_ATTN") for m in modes}
    for r in a:
        assert r["pass"] and r["rc"] == 0 and r["failing"] == 0 and r["stray_writes"] == 0 and r["checked"] > 0, r
        assert r["kv_bytes_per_head"] == 2 * r["T"] * r["d"] * 2
        if r["mode"] == "RVV_CF" and r["T"] >= 2048:
            assert r["kv_bytes_per_head"] > r["normal_l2_bytes"], r  # CD-012: K/V reuse beyond remaining L2
            if r["algo"] == "FUSED_FLASH_ATTN":
                assert r["pinned_blocks"] > 0 and r["pinned_block_uses"] > 0 and r["bridge_slots"] > 0, r
    if variant == "cf":
        ex = [r for r in res if r["kind"] == "attention_blcf"]
        assert len(ex) == 6 and all(r["pass"] and r["mismatches"] == 0 and r["compared"] > 0 for r in ex)


@pytest.mark.parametrize("variant", VARIANTS)
def test_attention_independent_python_oracle(built, reg, variant, tmp_path):
    rc, out, res, last = run_host(variant, "attn_bench", 64, CF_ATTN_CONFIGS_MASK=4, CF_ATTN_QBLOCKS=0,
                                  CF_DUMP_DIR=tmp_path)
    assert rc == 0 and last == "PASS", out[-2000:]
    T, H, d = 256, 2, 128
    m = re.search(r"X\(A256H2,\s*(\d+),\s*(\d+),\s*(\d+)\)", (SW / "kernels" / "cf_workloads.h").read_text())
    assert m and tuple(int(x) for x in m.groups()) == (T, H, d)
    gen = Gen(reg, "attention")
    Q = [gen.row("Q", r, d) for r in range(H * T)]
    K = [gen.row("K", r, d) for r in range(H * T)]
    V = [gen.row("V", r, d) for r in range(H * T)]
    inv = 1.0 / math.sqrt(d)
    rows = [0, 1, 63, 64, 127, 128, 200, 255]
    modes = ("RVV_BL", "RVV_CF") if variant == "cf" else ("RVV_BL",)
    for algo in ("UNFUSED", "FUSED"):
        dumps = {mo: (tmp_path / ("attn_A256H2_%s_%s_O.bin" % (algo, mo))).read_bytes() for mo in modes}
        assert len(set(dumps.values())) == 1, algo
        o_out, o_ref = [], []
        for h in range(H):
            for i in rows:
                q = Q[h * T + i]
                s = [math.fsum(x * y for x, y in zip(q, K[h * T + j])) * inv for j in range(T)]
                mx = max(s)
                p = [math.exp(v - mx) for v in s]
                l = math.fsum(p)
                for k in range(d):
                    o_ref.append(math.fsum(p[j] * V[h * T + j][k] for j in range(T)) / l)
                    o_out.append(f16(dumps[modes[0]], (h * T + i) * d + k))
        ev = tolerance.evaluate(reg, o_out, o_ref, TOL_SMALL_K)
        assert ev["verdict"] == "PASS", (algo, ev)
