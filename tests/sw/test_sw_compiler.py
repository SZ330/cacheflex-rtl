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
import shutil
import struct
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from fractions import Fraction

import pytest

REPO = pathlib.Path(__file__).resolve().parents[2]
SW = REPO / "sw"
BUILD = SW / "build"
GENERATED = REPO / "contracts" / "generated"
GOLDEN = pathlib.Path(__file__).resolve().parent / "golden"
for _p in (REPO / "contracts", SW / "compiler", REPO / "tests" / "oracle"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import cacheflex_asm as cfasm  # noqa: E402
from cfcontracts import fp16scan, isa as cfisa, minischema, tolerance  # noqa: E402
from cfcontracts.registry import load_registry, to_int  # noqa: E402
from cforacle import cd012  # noqa: E402  (CD-012 receipt rules)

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


def expected_classification(reg, variant, vlen_bits, complete):
    """result classification for a run on the (variant, VLEN) hardware profile (cf_app_classification)."""
    p = next(p for p in reg["hardware_profiles"]["profiles"]
             if p["mode"] == variant.upper() and p["vlen_bits"] == vlen_bits)
    dflt = p["default_classification"]
    return dflt if complete or dflt == "DIAGNOSTIC_BRINGUP" else "PROJECT_EXTENSION"


def cd012_receipt(r, vlenb):
    """The fields the CD-012 receipt rules read, filled from one gemm / attention result line as a bare-metal rtl_sim
    producer would (host-model lines here: this checks the kernels' reported scope, it is no RTL evidence)."""
    mode, vlen = r["mode"][-2:], vlenb * 8
    if r["kind"] == "gemm":
        roi = dict(r["sampled_roi"], workload=r["id"], scope="full" if r["full"] else "scaled")
        shape = {"op": "gemm", "dims": {k: roi[k] for k in "MNK"}}
        ways = r["tiles"]["spm_ways"]
    else:
        roi = {k: r[k] for k in ("br", "bc", "qblocks", "rows_computed", "kv_blocks", "pinned_blocks",
                                 "pinned_block_uses", "streamed_block_uses", "spm_ways")}
        roi.update(workload=r["id"], scope="full" if r["full"] else "sampled", algorithm=r["algo"])
        shape = {"op": "attention", "dims": {"tokens": r["T"], "heads": r["H"], "head_dim": r["d"]}}
        ways = r["spm_ways"]
    row = r["id"] + (cd012.UNFUSED_SUFFIX if r.get("algo") == cd012.UNFUSED else "")
    rec = {"environment": cd012.ENVIRONMENT, "runtime_mode": cd012.RUNTIME, "status": "PASS",
           "test_id": cd012.GEMM_TEST if r["kind"] == "gemm" else cd012.ATTENTION_TEST,
           "cell_id": cd012.canonical_cell(row, mode, vlen) + ("" if r["full"] else "/subset"),
           "classification": r["classification"], "variant": "CF-ON" if mode == "CF" else "BL",
           "vector": {"VLEN_bits": vlen, "vlenb": vlenb}, "config": {"spm_ways": ways},
           "workload": {"shape": shape}, "measurements": {"roi": roi}}
    assert cd012.applies(rec), rec     # else receipt_errors() is [] without looking at anything
    return rec


HOST_SUITE = [(v, prog, vb) for v in VARIANTS for prog in ("cf_selftest", "gemm_bench", "attn_bench") for vb in VLENBS]


@pytest.fixture(scope="session")
def host_suite(built):
    """Default host-model runs (full GEMM matrices and all attention query blocks - mandatory for host
    oracle runs) of every program x variant x VLENB, executed <= CF_JOBS at a time."""
    def one(key):
        v, prog, vb = key
        extra = {"CF_CHECK_MAX": 1024} if prog == "gemm_bench" else {}
        return key, run_host(v, prog, vb, timeout=1800, **extra)
    with ThreadPoolExecutor(max_workers=JOBS) as ex:
        return dict(ex.map(one, HOST_SUITE))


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


# --- independent datagen + FP64 oracle (pure Python; mirrors the canonical oracle stream of
# VERIFICATION_SPEC §1 / cforacle.numerics.gen_fp16, not the kernels)
M64 = (1 << 64) - 1
SM64_GAMMA = 0x9E3779B97F4A7C15


def _mix64(z):
    z = (z + SM64_GAMMA) & M64
    z = ((z ^ (z >> 30)) * 0xBF58476D1CE4E5B9) & M64
    z = ((z ^ (z >> 27)) * 0x94D049BB133111EB) & M64
    return z ^ (z >> 31)


def canonical_f16_bits(seed, index, lo, hi):
    """element `index` of the single SplitMix64(seed) stream: uniform (z >> 11) * 2^-53 over [lo, hi] in
    FP64, rounded to the nearest-even FP16 (struct 'e')"""
    z = _mix64((seed + index * SM64_GAMMA) & M64)  # state seed + (index + 1) * gamma
    return struct.unpack("<H", struct.pack("<e", lo + (hi - lo) * ((z >> 11) * 2.0 ** -53)))[0]


class Gen:
    """canonical inputs: GEMM A[M][K] then B[K][N]; attention Q, K, V ([heads][tokens][head_dim]) at
    stream offsets 0, n, 2n.  `index` is the logical row-major element index within the tensor."""

    def __init__(self, reg, kind, M=None, K=None, n=None):
        self.seed = c_int_define(SW / "apps" / "cf_app.h", "CF_SEED")
        self.lo, self.hi = (float(x) for x in reg["numerical_tolerances"]["input_ranges"][kind])
        self.base = {"A": 0, "B": M * K} if kind == "gemm" else {"Q": 0, "K": n, "V": 2 * n}

    def bits(self, tensor, index):
        return canonical_f16_bits(self.seed, self.base[tensor] + index, self.lo, self.hi)

    def val(self, tensor, index):
        return struct.unpack("<e", struct.pack("<H", self.bits(tensor, index)))[0]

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
    # V1 evidence only: guest on-target execution is owned by rtl-sim (V3) / u50_board, never claimed here
    assert built["verification_level"] == "V1"
    assert built["on_target_execution"]["status"] == "NOT_RUN"
    assert "rtl-sim (V3)" in built["on_target_execution"]["owners"]


# COMPILER_SW_SPEC §2 CC-001..005 (SPE-182): what `make -C sw` invokes - the driver, cc1 (C and .S
# preprocessing), as, collect2 and the ld it runs (no LTO: lto-wrapper / lto1 never run), the objdump /
# readelf of verify-elf / annotate / round-trip - and the one runtime library it links
TOOLCHAIN_COMPONENTS = {"gcc", "cc1", "as", "collect2", "ld", "runtime:libgcc.a", "tool:riscv64-unknown-elf-objdump",
                        "tool:riscv64-unknown-elf-readelf"}


def toolchain_args(**make_vars):
    """the toolchain-identity arguments of the build (`make -C sw print-toolchain-args`), one per element"""
    r = subprocess.run(["make", "-s", "-C", str(SW), "print-toolchain-args"] + ["%s=%s" % kv for kv in make_vars.items()],
                       env=_env(), capture_output=True, text=True)
    assert r.returncode == 0, r.stdout + r.stderr
    return r.stdout.splitlines()


def cli_identity(cc, args, tmp_path):
    """toolchain-id CLI: the identity JSON for `cc` and `args`"""
    out = tmp_path / ("ident-%d.json" % len(list(tmp_path.glob("ident-*.json"))))
    assert cfasm.main(["toolchain-id", "--cc", str(cc)] + list(args) + ["--json", str(out)]) == 0
    return json.loads(out.read_text())


def spec_identity(components):
    """CC-001..005 aggregate, independently: SHA-256 over '<role>:<sha256>\\n' in ASCII byte order of <role>"""
    text = "".join("%s:%s\n" % (r, components[r]["sha256"]) for r in sorted(components, key=lambda r: r.encode("ascii")))
    return text, hashlib.sha256(text.encode("ascii")).hexdigest()


def _fake_toolchain(root):
    """the real toolchain with its own copy of the gcc driver (everything else symlinked), so the driver at
    this path can be replaced by another build without touching the shared installation"""
    real = pathlib.Path(tool("gcc")).parent.parent
    (root / "bin").mkdir(parents=True)
    for e in real.iterdir():
        if e.name != "bin":
            (root / e.name).symlink_to(e)
    for e in (real / "bin").iterdir():
        if e.name == "riscv64-unknown-elf-gcc":
            shutil.copy2(e, root / "bin" / e.name)
        else:
            (root / "bin" / e.name).symlink_to(e)
    return root / "bin" / "riscv64-unknown-elf-gcc"


def test_toolchain_identity_is_exact(built, tmp_path):
    """CC-001..005: the build records the exact toolchain - the target triple the driver reports (checked,
    never hardcoded), its version, commit=null with an explicit note (the pinned prebuilt GCC 13.2.0 records
    no revision: pkgversion 'g') and the role-keyed SHA-256 of every toolchain executable the build invokes
    and runtime library it links, aggregated over '<role>:<sha256>\\n' lines - and keys its products on that
    identity.  The reviewer's case: another GCC build installed at the same path that prints the same
    version changes the configuration stamp and recompiles every object; a report against a build whose
    objects came from another toolchain fails closed; a toolchain that cannot be identified fails the build."""
    t = built["toolchain"]
    dumpmachine = subprocess.run([tool("gcc"), "-dumpmachine"], capture_output=True, text=True).stdout.strip()
    assert t["target_triple"] == dumpmachine == "riscv64-unknown-elf" and t["version"] == "13.2.0", t
    assert set(t["components"]) == TOOLCHAIN_COMPONENTS, sorted(t["components"])
    for name, c in t["components"].items():
        assert c["path"] == os.path.realpath(c["path"]), name  # hashed at the resolved realpath
        assert hashlib.sha256(pathlib.Path(c["path"]).read_bytes()).hexdigest() == c["sha256"], name
    assert t["components"]["gcc"]["path"] == os.path.realpath(tool("gcc"))
    for prog in ("cc1", "as", "collect2", "ld"):
        got = subprocess.run([tool("gcc"), "-print-prog-name=" + prog], capture_output=True, text=True).stdout.strip()
        assert t["components"][prog]["path"] == os.path.realpath(got), prog
    libgcc = subprocess.run([tool("gcc"), "-march=rv64imafdv", "-mabi=lp64d", "-print-libgcc-file-name"],
                            capture_output=True, text=True).stdout.strip()
    assert t["components"]["runtime:libgcc.a"]["path"] == os.path.realpath(libgcc)
    for b in ("objdump", "readelf"):
        assert t["components"]["tool:riscv64-unknown-elf-" + b]["path"] == os.path.realpath(tool(b))
    text, digest = spec_identity(t["components"])
    assert t["identity_lines"] == text and t["toolchain_sha256"] == digest
    assert t["commit"] is None and "cannot be established" in t["commit_note"] and t["pkgversion"] == "g", t
    assert cfasm.toolchain_stamp(t) in (BUILD / "config" / "guest.txt").read_text()
    assert "commit=null" in cfasm.toolchain_stamp(t)
    # the identity follows the build's own invocations (make print-toolchain-args): flags, sources, tools
    assert cli_identity(tool("gcc"), toolchain_args(), tmp_path)["toolchain_sha256"] == t["toolchain_sha256"]
    assert t["sources"] == [".c", ".S"] and "-lgcc" in t["link_flags"] and "-march=rv64imafdv" in t["compile_flags"]
    # with the pinned toolchain's commit null (stated) and its content identity, the report also states
    # -march / -mabi, flags, linker script and every artifact's SHA-256
    assert (built["march"], built["mabi"]) == ("rv64imafdv", "lp64d")
    assert "-march=%s" % built["march"] in built["cflags"] and "-mabi=%s" % built["mabi"] in built["cflags"]
    assert "-DCF_ENV_NAME='\"rtl_sim\"'" in built["cflags"]  # the exact flags, quoting intact
    assert built["ldflags"].endswith("-lgcc") and "-T %s" % (SW / "compiler" / "baremetal.ld") in built["ldflags"]
    assert built["linker_script"]["sha256"] == hashlib.sha256((SW / "compiler" / "baremetal.ld").read_bytes()).hexdigest()
    assert all(re.fullmatch(r"[0-9a-f]{64}", im["elf_sha256"]) for im in built["images"])
    cap = json.loads((BUILD / "capability_report.json").read_text())
    assert cap["toolchain"]["gcc"]["toolchain_sha256"] == t["toolchain_sha256"]
    assert cap["toolchain"]["target_triple"] == dumpmachine
    with pytest.raises(ValueError, match="target triple"):
        cfasm.toolchain_identity(tool("gcc"), triple="x86_64-linux-gnu")
    # the reviewer's case, on a private copy of the driver
    gcc = _fake_toolchain(tmp_path / "tc")
    b = tmp_path / "build"
    elf = b / "elf" / "cf-512" / "O3" / "gemm_bench.elf"
    man = elf.with_suffix(".manifest.json")

    def mk(**kw):
        r = subprocess.run(["make", "-C", str(SW), "-j%d" % JOBS, "B=%s" % b, "RISCV_BIN=%s" % gcc.parent, str(man)]
                           + ["%s=%s" % kv for kv in kw.items()], env=_env(), capture_output=True, text=True)
        return r, [ln for ln in r.stdout.splitlines() if str(gcc) in ln and " -c " in ln]

    r, first = mk()
    assert r.returncode == 0 and first, (r.stdout + r.stderr)[-4000:]
    stamp0 = (b / "config" / "guest.txt").read_text()
    assert cfasm.toolchain_stamp(t) in stamp0  # a byte-identical driver is the same toolchain
    assert mk()[1] == []  # same toolchain: nothing recompiled
    version = subprocess.run([str(gcc), "--version"], capture_output=True, text=True).stdout
    with open(gcc, "ab") as f:
        f.write(b"\0another gcc build")  # still runs, same --version output
    assert subprocess.run([str(gcc), "--version"], capture_output=True, text=True).stdout == version
    ident = cli_identity(gcc, toolchain_args(RISCV_BIN=gcc.parent), tmp_path)
    assert ident["version_line"] == t["version_line"] and ident["toolchain_sha256"] != t["toolchain_sha256"]
    assert set(ident["components"]) == TOOLCHAIN_COMPONENTS
    assert {k for k in ident["components"] if ident["components"][k]["sha256"] != t["components"][k]["sha256"]} == {"gcc"}
    st = cfasm.abi_stamp(cfasm.Elf(str(elf)))
    out = tmp_path / "report.json"
    r = _report_cli(b, out, [elf], st["source_sha"], st["build_id"], cc=gcc)  # objects of the old build
    rep = json.loads(out.read_text())
    assert r.returncode == 1 and rep["status"] == "FAIL", r.stdout
    assert any("is not the toolchain recorded in" in f for f in rep["failures"]), rep["failures"]
    r, again = mk()
    assert r.returncode == 0 and "configuration changed: %s" % (b / "config" / "guest.txt") in r.stdout, r.stdout[-3000:]
    assert len(again) == len(first), (len(again), len(first))  # every object recompiled
    assert cfasm.toolchain_stamp(ident) in (b / "config" / "guest.txt").read_text()
    r = _report_cli(b, out, [elf], st["source_sha"], st["build_id"], cc=gcc)
    rep = json.loads(out.read_text())
    assert r.returncode == 0 and rep["status"] == "PASS", rep["failures"]
    assert rep["toolchain"]["toolchain_sha256"] == ident["toolchain_sha256"] != t["toolchain_sha256"]
    # an unidentifiable toolchain fails the build before anything is compiled
    r = subprocess.run(["make", "-C", str(SW), "-j%d" % JOBS, "B=%s" % (tmp_path / "none"),
                        "RISCV_BIN=%s" % (tmp_path / "missing"), str(tmp_path / "none" / "elf" / "cf-512" / "O3" /
                                                                   "gemm_bench.elf")],
                       env=_env(), capture_output=True, text=True)
    assert r.returncode != 0 and "unidentified toolchain" in r.stderr, (r.stdout + r.stderr)[-3000:]
    assert not (tmp_path / "none" / "obj").exists()


def test_toolchain_identity_role_rules():
    """CC-001..005 role rules: fixed executable base roles assigned by tool function from the invoked name
    (target prefixes and version / variant suffixes mapped), any other toolchain executable
    tool:<escaped realpath basename>; %, #, : and every byte outside 0x20-0x7E escaped as uppercase %XX;
    lines in ASCII byte order of <role> (not of the whole line); the null-commit rule"""
    roles = {"riscv64-unknown-elf-gcc": "gcc", "riscv64-unknown-elf-gcc-13.2.0": "gcc", "x86_64-linux-gnu-gcc-13": "gcc",
             "riscv64-unknown-elf-g++": "g++", "riscv64-unknown-elf-c++": "g++", "g++-13": "g++", "cc1": "cc1",
             "cc1plus": "cc1plus", "riscv64-unknown-elf-as": "as", "as": "as", "riscv64-unknown-elf-ld": "ld",
             "riscv64-unknown-elf-ld.bfd": "ld", "x86_64-linux-gnu-ld.gold": "ld", "lld": "lld", "ld.lld": "lld",
             "riscv64-unknown-elf-ld.lld": "lld", "collect2": "collect2", "lto-wrapper": "lto-wrapper", "lto1": "lto1",
             "riscv64-unknown-elf-objcopy": "objcopy", "llvm-objcopy": "objcopy", "llvm-objcopy-17": "objcopy",
             "clang-17": "clang", "clang": "clang", "clang++-17": "clang++", "clang++": "clang++",
             # owner answer (1): binutils wrappers are not the compiler driver
             "riscv64-unknown-elf-gcc-ar": None, "riscv64-unknown-elf-gcc-nm": None, "riscv64-unknown-elf-gcc-ranlib": None,
             "gcc-ar-13": None, "riscv64-unknown-elf-c++filt": None, "llvm-as": None,
             "riscv64-unknown-elf-objdump": None, "riscv64-unknown-elf-readelf": None, "riscv64-unknown-elf-strip": None}
    # the fixed executable roles are exactly the GCC and LLVM/Clang role sets of the spec
    assert {r for r, _ in cfasm._EXEC_ROLES} == set(cfasm.GCC_ROLES) | set(cfasm.CLANG_ROLES)
    assert set(cfasm.GCC_ROLES) == {"gcc", "g++", "cc1", "cc1plus", "as", "ld", "lld", "collect2", "lto-wrapper", "lto1",
                                    "objcopy"}
    assert set(cfasm.CLANG_ROLES) == {"clang", "clang++", "as", "lld", "ld", "objcopy"}
    for name, want in roles.items():  # None: not a fixed role, so tool:<basename of the realpath>
        assert cfasm.exec_role("/p/" + name, "/r/real-" + name) == (want or "tool:real-" + name), name
    weird = os.fsdecode(b"/d/lib%#:\x01\x1f\x7f\xff \xc3\xa9~.a")
    assert cfasm.escape_basename(weird) == "lib%25%23%3A%01%1F%7F%FF %C3%A9~.a"
    assert cfasm.exec_role("/p/my:tool", os.fsdecode(b"/r/a#b\x80")) == "tool:a%23b%80"
    comps = {r: {"sha256": "%064x" % i} for i, r in enumerate(("tool:a", "tool:a.b", "tool:a-b", "cc1plus", "cc1"))}
    assert cfasm.toolchain_lines(comps).splitlines() == [
        "cc1:%064x" % 4, "cc1plus:%064x" % 3, "tool:a:%064x" % 0, "tool:a-b:%064x" % 2, "tool:a.b:%064x" % 1]
    assert cfasm.toolchain_lines(comps) == spec_identity(comps)[0]
    for verbose, commit in (("gcc version 13.2.0 (g) \n", None), ("gcc version 13.2.0 (g2ee5e430018) ", "2ee5e430018"),
                            ("gcc version 13.2.0 (g2ee5e430018-dirty)", "2ee5e430018"), ("x\nUbuntu clang version 14.0.0", None),
                            ("clang version 17.0.6 (https://github.com/llvm/llvm-project %s)" % ("ab" * 20), "ab" * 20)):
        pkg, got, note = cfasm.recorded_commit(verbose)
        assert got == commit and note, verbose
        assert ("cannot be established" in note) == (commit is None), note


def test_toolchain_identity_dedup_collisions_and_lto(built, tmp_path):
    """CC-001..005: entries of one base role are deduplicated by realpath (another name of the same file is
    one entry); distinct realpaths sharing a base role become <role>#0, #1, ... in ASCII order of their
    content SHA-256; lto-wrapper / lto1 are recorded iff LTO runs; a C++ build records cc1plus / g++."""
    args = toolchain_args()
    base = cli_identity(tool("gcc"), args, tmp_path)
    real_as = base["components"]["as"]["path"]
    (tmp_path / "alias").mkdir()
    (tmp_path / "alias" / "riscv64-unknown-elf-as").symlink_to(real_as)  # same realpath: deduplicated
    assert cli_identity(tool("gcc"), args + ["--tool", str(tmp_path / "alias" / "riscv64-unknown-elf-as")],
                        tmp_path)["toolchain_sha256"] == base["toolchain_sha256"]
    other = tmp_path / "other" / "riscv64-unknown-elf-as"
    other.parent.mkdir()
    other.write_bytes(pathlib.Path(real_as).read_bytes() + b"\0another as")
    ident = cli_identity(tool("gcc"), args + ["--tool", str(other)], tmp_path)
    c = ident["components"]
    assert "as" not in c and {"as#0", "as#1"} <= set(c), sorted(c)
    assert c["as#0"]["sha256"] < c["as#1"]["sha256"]
    assert {c["as#0"]["path"], c["as#1"]["path"]} == {real_as, str(other.resolve())}
    assert ident["identity_lines"] == spec_identity(c)[0] and ident["toolchain_sha256"] == spec_identity(c)[1]
    # LTO: recorded iff in effect (a later -fno-lto turns it off)
    def link_flags(extra):
        return [a + " " + extra if a.startswith("--ldflags=") else a for a in args]
    lto = cli_identity(tool("gcc"), link_flags("-flto"), tmp_path)
    assert {"lto-wrapper", "lto1"} <= set(lto["components"]), sorted(lto["components"])
    assert cli_identity(tool("gcc"), link_flags("-flto -fno-lto"), tmp_path)["toolchain_sha256"] == base["toolchain_sha256"]
    # C++: the g++ driver, cc1plus, and the libstdc++ it links
    gxx = tool("g++")
    cxx = cli_identity(gxx, ["--cflags=-march=rv64imafdv -mabi=lp64d", "--sources=.cc",
                             "--ldflags=-march=rv64imafdv -mabi=lp64d -static -lstdc++ -lgcc"], tmp_path)
    assert {"g++", "cc1plus", "as", "collect2", "ld", "runtime:libstdc++.a", "runtime:libgcc.a"} <= set(cxx["components"])
    assert "gcc" not in cxx["components"] and "cc1" not in cxx["components"]


def _runtime_fixture(root):
    l1, l2 = root / "l1", root / "l2"
    l1.mkdir()
    l2.mkdir()
    (l1 / "libgcc_s.so").write_text("/* GNU ld script */\nOUTPUT_FORMAT(elf64-littleriscv)\n"
                                     "GROUP ( libgcc_s.so.1 AS_NEEDED ( -lgcc ) )\n")
    (l1 / "libgcc_s.so.1").write_bytes(b"\x7fELF-shared")
    for lib in ("libgcc.a", "libstdc++.a", "libc.a"):
        (l2 / lib).write_bytes(b"!<arch>\n" + lib.encode())
    (l2 / "libstdc++.so").write_bytes(b"\x7fELF-dynamic")
    weird = root / os.fsdecode(b"libgcc_%#:\xff.a")
    weird.write_bytes(b"!<arch>\nweird")
    return l1, l2, weird


def test_linked_runtime_libraries(tmp_path):
    """runtime:<escaped basename> covers every compiler / C++ runtime library the link resolves, as ld
    resolves it: -L order, .so before .a unless -static / -Bstatic (with --push-state / --pop-state),
    -l:<file>, runtime archives named directly, and the libraries a GNU ld script names; never libc"""
    l1, l2, weird = _runtime_fixture(tmp_path)
    cmd = ["collect2", "-plugin", "/x/liblto_plugin.so", "-o", "a.out", "-L", str(l1), "-L%s" % l2, "crt0.o", "a.o",
           "-lgcc_s", "-lc", "-lstdc++", "--push-state", "-Bstatic", "-lstdc++", "--pop-state", "-l:libgcc.a",
           str(weird), "-T", "x.ld"]
    got = cfasm.linked_runtime_libraries(cmd)
    assert sorted(set(got)) == sorted(str(p.resolve()) for p in (
        l1 / "libgcc_s.so.1", l2 / "libgcc.a", l2 / "libstdc++.so", l2 / "libstdc++.a", weird))
    assert "runtime:" + cfasm.escape_basename(str(weird)) == "runtime:libgcc_%25%23%3A%FF.a"
    # owner answer (3): a runtime library named under --as-needed is linked; its ld script stands for the files it names
    host_style = ["collect2", "-o", "a.out", "-L", str(l1), "-L", str(l2), "a.o", "-lgcc", "--push-state", "--as-needed",
                  "-lgcc_s", "--pop-state", "-lc", "-lgcc", "--as-needed", "-lgcc_s", "--no-as-needed"]
    got = cfasm.linked_runtime_libraries(host_style)
    assert sorted(set(got)) == sorted(str(p.resolve()) for p in (l1 / "libgcc_s.so.1", l2 / "libgcc.a"))
    assert str((l1 / "libgcc_s.so").resolve()) not in got  # never the text script itself
    with pytest.raises(ValueError, match="-latomic"):
        cfasm.linked_runtime_libraries(["ld", "-L", str(l2), "-latomic"])
    assert cfasm.linked_runtime_libraries(["ld", "-L", str(l2), "-lc", "-lm"]) == []


def _traced_execs(cmd, cwd, env):
    """realpaths of every program `cmd` (and its children) successfully executed, by strace"""
    log = pathlib.Path(env["TMPDIR"]) / ("strace-%d.log" % os.getpid())
    r = subprocess.run(["strace", "-f", "-qq", "-e", "trace=execve", "-e", "status=successful", "-e", "signal=none",
                        "-o", str(log)] + cmd, cwd=cwd, env=env, capture_output=True, text=True)
    text = log.read_text() if log.exists() else ""
    log.unlink(missing_ok=True)
    return r, {os.path.realpath(m) for m in re.findall(r'execve\("([^"]+)"', text)}


def test_toolchain_identity_matches_traced_invocations(built, tmp_path):
    """CC-001..005 'if and only if invoked', against the real build: strace every program `make -C sw`
    executes while compiling, linking, verifying and packaging an image in a scratch build directory; the
    toolchain executables it ran are exactly the executable components of the build's identity."""
    if shutil.which("strace") is None:
        pytest.skip("strace not installed")
    env = _env()
    probe, seen = _traced_execs(["true"], str(tmp_path), env)
    if probe.returncode != 0 or os.path.realpath(shutil.which("true")) not in seen:
        pytest.skip("strace cannot trace here: %s" % probe.stderr.strip()[-200:])
    b = tmp_path / "build"
    target = b / "elf" / "bl-128" / "O0" / "cf_selftest.manifest.json"
    r, ran = _traced_execs(["make", "-C", str(SW), "-j%d" % JOBS, "B=%s" % b, str(target),
                            str(target.with_suffix("").with_suffix(".dis"))], str(SW), env)
    assert r.returncode == 0, (r.stdout + r.stderr)[-3000:]
    root = os.path.realpath(pathlib.Path(tool("gcc")).parent.parent) + os.sep
    t = built["toolchain"]
    executables = {c["path"] for k, c in t["components"].items() if not k.startswith("runtime:")}
    assert {p for p in ran if p.startswith(root)} == executables
    lto = [c for k, c in t["components"].items() if k in ("lto-wrapper", "lto1")]
    assert not lto  # never run by this build, so never recorded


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


def _stamp_patched(src, dst, offset, value):
    e = cfasm.Elf(str(src))
    data = bytearray(e.data)
    struct.pack_into("<I", data, e.section(".cacheflex.abi")["offset"] + offset, value)
    dst.write_bytes(bytes(data))
    return dst


def test_abi_stamp_mismatch_fails_closed(built, reg, tmp_path):
    """CC-006..011 / CC-T08 / FW-T03: an ELF whose only change is its stamped project ABI, SPM ISA,
    profile or VLEN is rejected by the verifier and by packaging, which writes no manifest."""
    cf = BUILD / "elf" / "cf-512" / "O3" / "gemm_bench.elf"
    bl = BUILD / "elf" / "bl-512" / "O3" / "gemm_bench.elf"
    pid = {p["mode"]: p["id"] for p in reg["hardware_profiles"]["profiles"] if p["vlen_bits"] == 512}
    good = to_int(reg["versions"]["project_abi_version"]["packed"])
    assert cfasm.abi_stamp(cfasm.Elf(str(cf)))["project_abi_version"] == good
    other = next(to_int(p["code"]) for p in reg["hardware_profiles"]["profiles"] if p["mode"] == "CF" and p["vlen_bits"] == 1024)
    cases = [  # (name, src, variant, stamp offset, value, verify error needle)
        ("ABI major", cf, "CF", 8, good + (1 << 16), "project_abi_version"),
        ("ABI minor", cf, "CF", 8, good + 1, "project_abi_version"),
        ("ABI major in BL", bl, "BL", 8, good ^ (3 << 16), "project_abi_version"),
        ("SPM ISA", cf, "CF", 12, 0x0101, "spm_isa_version"),
        ("SPM ISA in BL", bl, "BL", 12, to_int(reg["versions"]["spm_isa_version"]["packed"]), "spm_isa_version"),
        ("profile", cf, "CF", 16, other, "vlen"),
        ("magic", cf, "CF", 0, 0x12345678, "magic"),
    ]
    for n, (name, src, variant, off, val, needle) in enumerate(cases):
        bad = _stamp_patched(src, tmp_path / ("stamp_%d.elf" % n), off, val)
        rep = cfasm.verify(str(bad), variant, 512)
        assert not rep["pass"] and any(needle in e for e in rep["errors"]), (name, rep["errors"])
        man = cfasm.build_manifest(str(bad), pid[variant], "bare_metal", "rv64imafdv", "0" * 40, "t")
        assert cfasm.manifest_errors(man, str(bad)), name
        out = tmp_path / ("stamp_%d.manifest.json" % n)
        out.write_text("{}")  # a stale manifest must not survive a rejected packaging run
        r = subprocess.run([sys.executable, str(SW / "compiler" / "cacheflex_asm.py"), "manifest", str(bad),
                            "--profile", pid[variant], "--source-sha", "0" * 40, "--build-id", "t", "--out", str(out)],
                           capture_output=True, text=True)
        assert r.returncode != 0 and "FAIL" in r.stdout and not out.exists(), (name, r.stdout, r.stderr)
    # the unpatched images package cleanly, with the stamped versions and provenance
    for src, variant in ((cf, "CF"), (bl, "BL")):
        sp = cfasm.abi_stamp(cfasm.Elf(str(src)))
        man = cfasm.build_manifest(str(src), pid[variant], "bare_metal", "rv64imafdv", sp["source_sha"], sp["build_id"])
        assert not cfasm.manifest_errors(man, str(src)), cfasm.manifest_errors(man, str(src))
        assert man["project_abi_version"] == "%d.%d.0" % (good >> 16, good & 0xFFFF)
    # manifest-only checks (no ELF): ABI major, profile VLEN and SPM ISA rules
    man = cfasm.build_manifest(str(cf), pid["CF"], "bare_metal", "rv64imafdv", "0" * 40, "t")
    for field, val in (("project_abi_version", "2.0.0"), ("vlen_bits", 1024), ("spm_isa_version", "0x0000")):
        assert cfasm.manifest_errors(dict(man, **{field: val})), field
    # IC-001 provenance: packaging an image under another build's source SHA, build id or schema
    # version fails closed and writes nothing; the stamped values package cleanly
    st = cfasm.abi_stamp(cfasm.Elf(str(cf)))
    assert re.fullmatch(r"[0-9a-f]{40}", st["source_sha"]) and st["build_id"].startswith("cfsw-")
    assert st["schema_version"] == reg["versions"]["result_schema_version"]
    stamped = cfasm.build_manifest(str(cf), pid["CF"], "bare_metal", "rv64imafdv", st["source_sha"], st["build_id"])
    assert not cfasm.manifest_errors(stamped, str(cf)), cfasm.manifest_errors(stamped, str(cf))
    other = "u50_board" if not st["build_id"].endswith("u50_board") else "rtl_sim"
    for field, val in (("build_id", other), ("source_sha", "f" * 40), ("schema_version", "1.0.1")):
        errs = cfasm.manifest_errors(dict(stamped, **{field: val}), str(cf))
        assert any(field in e and "ABI stamp" in e for e in errs), (field, errs)
    for n, (sha, bid) in enumerate(((st["source_sha"], other), ("f" * 40, st["build_id"]))):
        out = tmp_path / ("prov_%d.manifest.json" % n)
        r = subprocess.run([sys.executable, str(SW / "compiler" / "cacheflex_asm.py"), "manifest", str(cf),
                            "--profile", pid["CF"], "--source-sha", sha, "--build-id", bid, "--out", str(out)],
                           capture_output=True, text=True)
        assert r.returncode != 0 and "FAIL" in r.stdout and not out.exists(), (sha, bid, r.stdout, r.stderr)
    # a stamp with malformed provenance is rejected by the verifier itself
    e = cfasm.Elf(str(cf))
    data = bytearray(e.data)
    off = e.section(".cacheflex.abi")["offset"]
    data[off + 64:off + 96] = b"\0" * 32  # empty build_id
    bad = tmp_path / "no_build_id.elf"
    bad.write_bytes(bytes(data))
    rep = cfasm.verify(str(bad), "CF", 512)
    assert not rep["pass"] and any("build_id" in x for x in rep["errors"]), rep["errors"]


def _arch_patched(src, dst, old, new):
    """copy of src whose Tag_RISCV_arch has token `old` replaced by the same-length token `new`"""
    assert len(old) == len(new)
    e = cfasm.Elf(str(src))
    sec = e.section(".riscv.attributes")
    data = bytearray(e.data)
    i = bytes(data[sec["offset"]:sec["offset"] + sec["size"]]).index(old.encode()) + sec["offset"]
    data[i:i + len(new)] = new.encode()
    dst.write_bytes(bytes(data))
    return dst


def test_isa_string_rule_implied_and_undeclared_extensions(built, reg, tmp_path):
    """FW-T03 / CC-T10 (owner ruling under ISA_ABI_SPEC §6 IC-001 and COMPILER_SW_SPEC §2): the single-letter
    extensions of an isa_string (g = imafd) equal the ELF Tag_RISCV_arch's; the multi-letter extensions GCC
    records as implied by the declared ones need not be repeated - only those (a vector Zve32x image is not
    an rv64imafd image); every other multi-letter extension in the ELF (zfh, zfhmin, zvfh, zvfhmin, zba,
    zbb, ...) is rejected unless the isa_string declares it."""
    implied = {"zicsr", "zifencei", "zmmul", "zve32x", "zve32f", "zve64x", "zve64f", "zve64d", "zvl32b", "zvl64b",
               "zvl128b"}
    march = reg["guest_abi"]["march"]
    assert march == "rv64imafdv"
    assert cfasm.isa_closure(cfasm.isa_extensions(march)[1] | cfasm.isa_extensions(march)[0]) - set("imafdv") == implied
    arch = cfasm.arch_attribute(str(BUILD / "elf" / "cf-512" / "O3" / "gemm_bench.elf"))
    single, multi = cfasm.isa_extensions(arch)
    assert single == frozenset("imafdv") and multi and multi <= implied, arch
    full = "rv64i2p1_m2p0_a2p1_f2p2_d2p2_v1p0_" + "_".join(t + "1p0" for t in sorted(implied))
    for a in (arch, full):  # every implied token accepted, with or without g
        assert cfasm.isa_errors(march, a) == [] and cfasm.isa_errors("rv64gv", a) == [], a
        assert cfasm.isa_errors("rv64imafdv_zicsr_zifencei", a) == [], a
    for ext in ("zfh", "zfhmin", "zvfh", "zvfhmin", "zba", "zbb", "zbc", "zbs", "zvl256b", "zicond"):
        a = arch + "_%s1p0" % ext
        for what in ("isa_string", "guest_abi.march"):
            errs = cfasm.isa_errors(march, a, what)
            assert len(errs) == 1 and ext in errs[0] and "not declared in %s" % what in errs[0], (ext, errs)
        assert cfasm.isa_errors(march + "_" + ext, a) == [], ext  # explicitly declared: accepted
    errs = cfasm.isa_errors(march + "_zba", arch + "_zba1p0_zbb1p0_zfh1p0")
    assert len(errs) == 1 and "zbb, zfh" in errs[0] and "zba," not in errs[0], errs
    # base letters differ; without v the image's Zve* / Zvl* (without m its Zmmul) are not implied either
    for declared, extra in (("rv64imafd", "zve32f, zve32x, zve64d, zve64f, zve64x, zvl128b, zvl32b, zvl64b"),
                            ("rv64imafdcv", None), ("rv64imav", None), ("rv64gcv", None), ("rv64iv", "zmmul")):
        errs = cfasm.isa_errors(declared, arch)
        assert errs and "base extensions" in errs[0], (declared, errs)
        assert errs[1:] == ([] if extra is None else ["ELF Tag_RISCV_arch %r uses %s not declared in isa_string %r" % (
            arch, extra, declared)]), (declared, errs)
    assert "not an RV64" in cfasm.isa_errors("rv32imafdv", arch)[0]
    assert "not an RV64" in cfasm.isa_errors(march, "")[0]  # an ELF without Tag_RISCV_arch fails closed
    # the implied set follows the declared extensions, checked against GCC's own expansion of each -march
    src = tmp_path / "e.c"
    src.write_text("int e;\n")

    def gcc_arch(m):
        obj = tmp_path / ("%s.o" % m)
        r = subprocess.run([tool("gcc"), "-march=" + m, "-mabi=lp64", "-c", str(src), "-o", str(obj)],
                           capture_output=True, text=True)
        assert r.returncode == 0, r.stderr
        return cfasm.arch_attribute(str(obj))
    for m in ("rv64i", "rv64im", "rv64imafd", "rv64imafdv", "rv64gc", "rv64imafd_zve32x", "rv64imafd_zve64d",
              "rv64imafdv_zvl256b"):
        assert cfasm.isa_errors(m, gcc_arch(m)) == [], (m, gcc_arch(m))
    for declared, built_as, extra in (("rv64imafd", "rv64imafd_zve32x", "zve32x, zvl32b"),
                                      ("rv64imafd_zve32x", "rv64imafd_zve64x", "zve64x, zvl64b"),
                                      ("rv64imafdv", "rv64imafdv_zvl256b", "zvl256b"),
                                      ("rv64i", "rv64i_zmmul", "zmmul")):
        errs = cfasm.isa_errors(declared, gcc_arch(built_as))
        assert len(errs) == 1 and "uses %s not declared" % extra in errs[0], (declared, built_as, errs)


def _package_cli(elf, profile_id, source_sha, build_id, out, march="rv64imafdv"):
    out.write_text("{}")  # a stale manifest must not survive a rejected packaging run
    return subprocess.run([sys.executable, str(SW / "compiler" / "cacheflex_asm.py"), "manifest", str(elf),
                           "--profile", profile_id, "--march", march, "--source-sha", source_sha,
                           "--build-id", build_id, "--out", str(out)], env=_env(), capture_output=True, text=True)


def test_packaging_refuses_what_verify_elf_rejects(built, reg, table, tmp_path):
    """CC-006..011 / CC-T08 / CC-T10: packaging runs verify-elf for the profile and fails closed.  The
    reviewer's case - an FLH patched into user text, the ABI stamp, profile, source SHA and build id left
    intact, --march rv64imafdv, the image hash recomputed - is refused with no manifest written, at every
    width for BL and CF; so is every other verify-elf reject class, and a manifest whose isa_string is not
    the ELF's ISA (FW-T03).  The untouched images still package to exactly the build's manifests."""
    flh = 0x00051507
    assert cfasm.scalar_fp16_word(flh)
    widths = set()
    for p in reg["hardware_profiles"]["profiles"]:
        key = "%s-%d" % (p["mode"].lower(), p["vlen_bits"])
        src = BUILD / "elf" / key / "O3" / "gemm_bench.elf"
        st = cfasm.abi_stamp(cfasm.Elf(str(src)))
        # untouched: the packaging command reproduces the build's manifest byte for byte
        out = tmp_path / ("%s.manifest.json" % key)
        r = _package_cli(src, p["id"], st["source_sha"], st["build_id"], out)
        assert r.returncode == 0 and out.read_text() == src.with_suffix(".manifest.json").read_text(), r.stdout
        bad = _patched_copy(src, tmp_path / ("%s.flh.elf" % key), ".text", [flh])
        assert cfasm.abi_stamp(cfasm.Elf(str(bad))) == st and not cfasm.stamp_errors(st, reg, p)
        assert not cfasm.verify(str(bad), p["mode"], p["vlen_bits"])["pass"]
        man = cfasm.build_manifest(str(bad), p["id"], "bare_metal", "rv64imafdv", st["source_sha"], st["build_id"])
        assert man["image_sha256"] == hashlib.sha256(bad.read_bytes()).hexdigest()
        errs = cfasm.manifest_errors(man, str(bad))
        assert errs and all(e.startswith("verify-elf: ") for e in errs), (key, errs)
        assert any("scalar FP16" in e for e in errs), (key, errs)
        out = tmp_path / ("%s.flh.manifest.json" % key)
        r = _package_cli(bad, p["id"], st["source_sha"], st["build_id"], out)
        assert r.returncode != 0 and "FAIL" in r.stdout and "scalar FP16" in r.stdout and not out.exists(), \
            (key, r.stdout, r.stderr)
        widths.add((p["mode"], p["vlen_bits"]))
    assert widths == {(m, v) for m in ("BL", "CF") for v in (128, 256, 512, 1024, 2048)}
    # every other verify-elf reject class, stamp intact, at 512
    pid = {p["mode"]: p["id"] for p in reg["hardware_profiles"]["profiles"] if p["vlen_bits"] == 512}
    cf = BUILD / "elf" / "cf-512" / "O3" / "gemm_bench.elf"
    bl = BUILD / "elf" / "bl-512" / "O3" / "gemm_bench.elf"
    cases = {
        "fadd.h in user text": (cf, "CF", [0x04B57553], "scalar FP16"),
        "spm_allocate in user text": (cf, "CF", [_golden_word(table, "spm_allocate")], "privileged"),
        "spm_config in user text": (cf, "CF", [_golden_word(table, "spm_config")], "privileged"),
        "SPM CSR read in user text": (cf, "CF", [0x00002573 | (0x5C0 << 20)], "SPM CSR"),
        "reserved bit set": (cf, "CF", [to_int(table["illegal_vectors"][0]["word"])], "illegal CacheFlex"),
        "spm_cp in BL image": (bl, "BL", [_golden_word(table, "spm_cp")], "BE-07"),
    }
    for n, (name, (src, variant, words, needle)) in enumerate(sorted(cases.items())):
        st = cfasm.abi_stamp(cfasm.Elf(str(src)))
        bad = _patched_copy(src, tmp_path / ("bad_%d.elf" % n), ".text", words)
        man = cfasm.build_manifest(str(bad), pid[variant], "bare_metal", "rv64imafdv", st["source_sha"], st["build_id"])
        errs = cfasm.manifest_errors(man, str(bad))
        assert any(e.startswith("verify-elf: ") and needle in e for e in errs), (name, errs)
        out = tmp_path / ("bad_%d.manifest.json" % n)
        r = _package_cli(bad, pid[variant], st["source_sha"], st["build_id"], out)
        assert r.returncode != 0 and needle in r.stdout and not out.exists(), (name, r.stdout, r.stderr)
    # FW-T03 ISA: the manifest's isa_string states the ELF's base letters exactly (rv64imafdv here)
    st = cfasm.abi_stamp(cfasm.Elf(str(cf)))
    assert cfasm.isa_extensions(cfasm.arch_attribute(str(cf)))[0] == frozenset("imafdv")
    for n, march in enumerate(("rv64imafd", "rv64imafdcv", "rv64imav", "rv32imafdv")):
        out = tmp_path / ("isa_%d.manifest.json" % n)
        r = _package_cli(cf, pid["CF"], st["source_sha"], st["build_id"], out, march=march)
        assert r.returncode != 0 and "FAIL" in r.stdout and not out.exists(), (march, r.stdout, r.stderr)
    man = json.loads(cf.with_suffix(".manifest.json").read_text())
    assert not cfasm.manifest_errors(man, str(cf))
    errs = cfasm.manifest_errors(dict(man, isa_string="rv64imafd"), str(cf))
    assert any("isa_string" in e and "Tag_RISCV_arch" in e for e in errs), errs
    # ... and an ELF whose Tag_RISCV_arch carries a non-implied multi-letter extension that neither the
    # manifest nor the guest ISA declares is refused (same-length token swaps in .riscv.attributes)
    for n, (old, ext) in enumerate((("zve32f1p0", "zfhmin1p0"), ("zvl128b1p0", "zvfhmin1p0"), ("zmmul1p0", "zawrs1p0"))):
        bad = _arch_patched(cf, tmp_path / ("arch_%d.elf" % n), old, ext)
        name = re.sub(r"\d+p\d+$", "", ext)
        assert name in cfasm.isa_extensions(cfasm.arch_attribute(str(bad)))[1]
        rep = cfasm.verify(str(bad), "CF", 512)
        assert not rep["pass"] and any(name in e and "guest_abi.march" in e for e in rep["errors"]), rep["errors"]
        out = tmp_path / ("arch_%d.manifest.json" % n)
        r = _package_cli(bad, pid["CF"], st["source_sha"], st["build_id"], out)
        assert r.returncode != 0 and "not declared in isa_string" in r.stdout and name in r.stdout \
            and not out.exists(), (ext, r.stdout, r.stderr)
    # an unreadable image or an unknown profile also fails closed, removing any stale manifest
    junk = tmp_path / "junk.elf"
    junk.write_bytes(b"\x7fELF" + b"\0" * 60)
    for n, (elf, profile) in enumerate(((junk, pid["CF"]), (tmp_path / "missing.elf", pid["CF"]), (cf, "NoSuchProfile"))):
        out = tmp_path / ("err_%d.manifest.json" % n)
        r = _package_cli(elf, profile, st["source_sha"], st["build_id"], out)
        assert r.returncode == 1 and "FAIL" in r.stdout and "cannot package" in r.stdout and not out.exists(), \
            (elf, profile, r.stdout, r.stderr)


def test_make_verifies_before_packaging(built, tmp_path):
    """CC-006..011: in the build, an image's manifest is a product of its verification - verify-elf runs
    first, and when it rejects a changed image the manifest step never runs and no manifest (stale or
    new) or verify result is left for a loader or the build report to consume."""
    b = tmp_path / "build"
    elf = b / "elf" / "cf-512" / "O3" / "gemm_bench.elf"
    ver, man = elf.with_suffix(".verify.json"), elf.with_suffix(".manifest.json")

    def mk():
        return subprocess.run(["make", "-C", str(SW), "-j%d" % JOBS, "B=%s" % b, str(man)], env=_env(),
                              capture_output=True, text=True)

    r = mk()
    assert r.returncode == 0, (r.stdout + r.stderr)[-4000:]
    cmds = r.stdout.splitlines()
    iv = [i for i, ln in enumerate(cmds) if "cacheflex_asm.py verify-elf" in ln]
    im = [i for i, ln in enumerate(cmds) if "cacheflex_asm.py manifest" in ln]
    assert iv and im and iv[0] < im[0], "manifest not built after verify-elf:\n" + r.stdout[-3000:]
    assert json.loads(ver.read_text())["pass"] and man.exists()
    assert json.loads(ver.read_text())["image_sha256"] == json.loads(man.read_text())["image_sha256"]
    # the image changes after it was verified and packaged (scalar FP16 in user text)
    _patched_copy(elf, elf, ".text", [0x00051507])
    t = elf.stat().st_mtime - 10
    for f in (ver, man):
        os.utime(f, (t, t))
    aggregates = [b / "build_manifest.json", b / "capability_report.json"]
    for f in aggregates:  # published aggregates of the earlier run
        f.write_text("{}")
    r = mk()
    assert r.returncode != 0, r.stdout
    assert "scalar FP16" in r.stderr and "FAIL" in r.stderr, r.stderr[-3000:]
    assert not any("cacheflex_asm.py manifest" in ln for ln in r.stdout.splitlines()), r.stdout
    assert not man.exists() and not ver.exists()
    # VERIFICATION_SPEC §6 rerun invalidation: no aggregate of the earlier run survives the rerun
    assert not any(f.exists() for f in aggregates)
    # relinking an image likewise drops its receipts and the aggregates before the link runs
    for f in aggregates + [ver, man]:
        f.write_text("{}")
    elf.unlink()
    r = subprocess.run(["make", "-C", str(SW), "B=%s" % b, str(elf)], env=_env(), capture_output=True, text=True)
    assert r.returncode == 0 and elf.exists(), (r.stdout + r.stderr)[-3000:]
    assert not any(f.exists() for f in aggregates + [ver, man])


def test_make_rejects_undeclared_isa_extension(built, reg, tmp_path):
    """FW-T03 / CC-T10: an image built with a global -march carrying an extension the guest ISA does not
    declare (Zba) links, fails verify-elf in the build and is never packaged; declaring it in a manifest
    isa_string matches the ELF but still not the profile's guest ISA, so packaging refuses it too."""
    b = tmp_path / "build"
    elf = b / "elf" / "cf-512" / "O3" / "gemm_bench.elf"
    ver, man = elf.with_suffix(".verify.json"), elf.with_suffix(".manifest.json")
    r = subprocess.run(["make", "-C", str(SW), "-j%d" % JOBS, "B=%s" % b, "MARCH=rv64imafdv_zba", str(man)],
                       env=_env(), capture_output=True, text=True)
    assert r.returncode != 0 and elf.exists(), (r.stdout + r.stderr)[-4000:]
    arch = cfasm.arch_attribute(str(elf))
    assert "zba" in cfasm.isa_extensions(arch)[1], arch
    assert "zba not declared in guest_abi.march" in r.stderr, r.stderr[-3000:]
    assert not man.exists() and not ver.exists()
    assert cfasm.isa_errors("rv64imafdv_zba", arch) == []
    pid = next(p["id"] for p in reg["hardware_profiles"]["profiles"] if p["mode"] == "CF" and p["vlen_bits"] == 512)
    st = cfasm.abi_stamp(cfasm.Elf(str(elf)))
    for march in ("rv64imafdv", "rv64imafdv_zba"):
        errs = cfasm.manifest_errors(cfasm.build_manifest(str(elf), pid, "bare_metal", march, st["source_sha"],
                                                          st["build_id"]), str(elf))
        assert errs and any("zba not declared in guest_abi.march" in e for e in errs), (march, errs)
        assert ("not declared in isa_string" in " ".join(errs)) == (march == "rv64imafdv"), (march, errs)


def test_build_report_provenance_fails_closed(built, reg, tmp_path):
    """IC-001: build_manifest.json reports exactly this build's images, each carrying the build's
    source SHA / build id in its ABI stamp and CFIM manifest; an image of another build, or a manifest
    of another ELF, fails the aggregate report, and files outside the image list are never reported."""
    profiles = set()
    for im in built["images"]:
        elf = BUILD / im["path"]
        st = cfasm.abi_stamp(cfasm.Elf(str(elf)))
        assert im["provenance_pass"], im["path"]
        assert (st["source_sha"], st["build_id"]) == (im["source_sha"], im["build_id"]) == \
            (built["source_sha"], built["build_id"]), im["path"]
        # every width x variant x opt: the CFIM manifest packages cleanly and states the stamped provenance
        man = json.loads(elf.with_suffix(".manifest.json").read_text())
        assert all(man[k] == st[k] for k in ("source_sha", "build_id", "schema_version")), im["path"]
        assert not cfasm.manifest_errors(man, str(elf)), (im["path"], cfasm.manifest_errors(man, str(elf)))
        if im["profile"] not in profiles:  # once per hardware profile: another build's provenance is refused
            profiles.add(im["profile"])
            for field, val in (("build_id", "cfsw-000000000000-u50_board"), ("source_sha", "f" * 40),
                               ("schema_version", "0.0.0")):
                errs = cfasm.manifest_errors(dict(man, **{field: val}), str(elf))
                assert any("ABI stamp %s" % field in e for e in errs), (im["path"], field, errs)
    assert len(profiles) == len(reg["hardware_profiles"]["profiles"])
    rel = pathlib.Path("elf") / "cf-512" / "O3"
    d = _scratch_build(tmp_path, rel)
    for suffix in (".elf", ".verify.json", ".manifest.json"):
        shutil.copy(BUILD / rel / ("gemm_bench" + suffix), d)
    shutil.copy(BUILD / rel / "gemm_bench.elf", d / "leftover.elf")  # not in the image list
    out = tmp_path / "build_manifest.json"

    def report(source_sha, build_id):
        r = _report_cli(tmp_path, out, [d / "gemm_bench.elf"], source_sha, build_id)
        return r, json.loads(out.read_text())

    r, rep = report(built["source_sha"], built["build_id"])
    assert r.returncode == 0 and rep["pass"], r.stdout + r.stderr
    assert [i["path"] for i in rep["images"]] == [str(rel / "gemm_bench.elf")]
    for sha, bid, field in ((built["source_sha"], "cfsw-000000000000-u50_board", "build_id"),
                            ("f" * 40, built["build_id"], "source_sha")):
        r, rep = report(sha, bid)
        assert r.returncode == 1 and not rep["pass"] and not rep["images"][0]["provenance_pass"], r.stdout
        assert any("ABI stamp %s" % field in f and "manifest %s" % field in f for f in rep["failures"]), rep["failures"]
    man = json.loads((d / "gemm_bench.manifest.json").read_text())
    (d / "gemm_bench.manifest.json").write_text(json.dumps(dict(man, image_sha256="0" * 64)))
    r, rep = report(built["source_sha"], built["build_id"])
    assert r.returncode == 1 and any("image_sha256" in f for f in rep["failures"]), rep["failures"]
    # a passing verify-elf result of another image is not this image's verification
    (d / "gemm_bench.manifest.json").write_text(json.dumps(man))
    ver = json.loads((d / "gemm_bench.verify.json").read_text())
    assert ver["pass"] and ver["image_sha256"] == hashlib.sha256((d / "gemm_bench.elf").read_bytes()).hexdigest()
    (d / "gemm_bench.verify.json").write_text(json.dumps(dict(ver, image_sha256="0" * 64)))
    r, rep = report(built["source_sha"], built["build_id"])
    assert r.returncode == 1 and not rep["images"][0]["verify_pass"] and rep["images"][0]["provenance_pass"]
    assert any("verify-elf result image_sha256" in f for f in rep["failures"]), rep["failures"]


def _scratch_build(root, rel):
    """a scratch build directory: the generated memory map and the guest configuration stamp (which names
    the toolchain the objects were compiled with) of the real build, plus an empty image directory"""
    for sub, name in (("gen", "cf_memmap.ld"), ("config", "guest.txt")):
        (root / sub).mkdir(exist_ok=True)
        shutil.copy(BUILD / sub / name, root / sub)
    (root / rel).mkdir(parents=True)
    return root / rel


def _report_cli(build, out, images, source_sha, build_id, cc=None):
    """build_report.py with the build's own toolchain-identity arguments (as sw/Makefile passes them)"""
    tc = toolchain_args(**({"RISCV_BIN": pathlib.Path(cc).parent} if cc else {}))
    return subprocess.run([sys.executable, str(SW / "compiler" / "build_report.py"), "--build", str(build),
                           "--cc", str(cc or tool("gcc"))] + tc + ["--march", "rv64imafdv", "--mabi", "lp64d",
                           "--opts", "O3", "--env", "rtl_sim", "--source-sha", source_sha, "--build-id", build_id,
                           "--out", str(out)] + [str(i) for i in images], env=_env(), capture_output=True, text=True)


def _check_report(report, build, images):
    return subprocess.run([sys.executable, str(SW / "compiler" / "build_report.py"), "--check", str(report),
                           "--build", str(build)] + [str(i) for i in images], env=_env(), capture_output=True, text=True)


def test_build_report_accounts_for_every_image_and_receipt(built, tmp_path):
    """VERIFICATION_SPEC §6 aggregates (approved edit): build_manifest.json gives every image of the build's
    list an explicit status and records path + SHA-256 of each receipt it was built from (ELF, verify-elf
    result, CFIM manifest); --check rejects an incomplete scope or a missing / changed receipt, and an image
    whose receipts are missing is reported NOT_RUN instead of being dropped."""
    elfs = sorted(BUILD / im["path"] for im in built["images"])
    assert built["status"] == "PASS" and built["scope"]["count"] == len(elfs) == 80
    assert built["scope"]["images"] == sorted(im["path"] for im in built["images"])
    for im in built["images"]:
        assert im["status"] == "PASS", im["path"]
        assert {r["kind"] for r in im["receipts"]} == {"image", "verify_elf", "cfim_manifest"}, im["path"]
        for rc in im["receipts"]:
            assert hashlib.sha256((BUILD / rc["path"]).read_bytes()).hexdigest() == rc["sha256"], rc["path"]
    r = _check_report(BUILD / "build_manifest.json", BUILD, elfs)
    assert r.returncode == 0 and "valid (report status PASS)" in r.stdout, r.stdout + r.stderr
    # a scratch build directory with two images
    rel = pathlib.Path("elf") / "cf-512" / "O3"
    d = _scratch_build(tmp_path, rel)
    for prog in ("gemm_bench", "attn_bench"):
        for suffix in (".elf", ".verify.json", ".manifest.json"):
            shutil.copy(BUILD / rel / (prog + suffix), d)
    imgs = [d / "attn_bench.elf", d / "gemm_bench.elf"]
    out = tmp_path / "build_manifest.json"

    def report():
        r = _report_cli(tmp_path, out, imgs, built["source_sha"], built["build_id"])
        return r, json.loads(out.read_text())

    r, rep = report()
    assert r.returncode == 0 and rep["status"] == "PASS" and rep["scope"]["count"] == 2, r.stdout + r.stderr
    assert _check_report(out, tmp_path, imgs).returncode == 0
    # scope: an image of the build's list missing from the report, or one outside it, is rejected
    r = _check_report(out, tmp_path, imgs + [d / "l2_microbench.elf"])
    assert r.returncode == 1 and "l2_microbench.elf has 0 entries" in r.stdout, r.stdout
    dropped = tmp_path / "dropped.json"
    dropped.write_text(json.dumps(dict(rep, images=rep["images"][1:])))
    r = _check_report(dropped, tmp_path, imgs)
    assert r.returncode == 1 and "has 0 entries" in r.stdout, r.stdout
    # a receipt changed or removed after the report was written
    ver = d / "gemm_bench.verify.json"
    ver.write_text(ver.read_text() + "\n")
    r = _check_report(out, tmp_path, imgs)
    assert r.returncode == 1 and "gemm_bench.verify.json SHA-256 differs" in r.stdout, r.stdout
    (d / "attn_bench.manifest.json").unlink()
    r = _check_report(out, tmp_path, imgs)
    assert r.returncode == 1 and "attn_bench.manifest.json is missing" in r.stdout, r.stdout
    # an image whose receipts are missing stays in scope as NOT_RUN, and the aggregate fails
    r, rep = report()
    st = {i["path"]: i["status"] for i in rep["images"]}
    assert r.returncode == 1 and rep["status"] == "FAIL" and not rep["pass"], r.stdout
    assert st == {str(rel / "attn_bench.elf"): "NOT_RUN", str(rel / "gemm_bench.elf"): "PASS"}, st
    assert any("NOT_RUN: missing" in f and "attn_bench.manifest.json" in f for f in rep["failures"]), rep["failures"]
    assert _check_report(out, tmp_path, imgs).returncode == 0  # a consistent FAIL aggregate
    forged = tmp_path / "forged.json"
    forged.write_text(json.dumps(dict(rep, failures=[], status="PASS", **{"pass": True})))
    r = _check_report(forged, tmp_path, imgs)
    assert r.returncode == 1 and "inconsistent" in r.stdout, r.stdout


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
    # SEW is 8: an exclusive bound of vlenb = 256 (VLEN 2048) would be compared as 0 and select no byte
    assert len(re.findall(r"vmsleu\.vx\s+v3,v1", dump)) == 2 and not re.search(r"vmsltu\.vx\s+v3", dump)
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


def test_osk012_context_switch_order(built, reg):
    rc, out, res, last = run_host("cf", "cf_selftest", 64, CF_EMU_TRACE=1)
    assert rc == 0 and last == "PASS", out[-3000:]
    assert any(r.get("section") == "osk012_ctx_switch" and r["pass"] for r in res)
    # a switch refused because the incoming context's ways are held by a retained context changes
    # nothing: the caller stays current with its way active, owner tag and data intact
    busy = next(r for r in res if r["kind"] == "selftest_ctx_busy")
    assert busy["rc_spill"] == busy["rc_retain"] == "EBUSY" and busy["a_off"] != busy["c_off"], busy
    # IC-004 / OSK-004..008: a live handle of another context on the same absolute way is refused by
    # the runtime, and the monitor refuses a release that does not name the current context's grant
    assert busy["foreign_release"] == busy["ungranted_release"] == "EPERM", busy
    assert any(r.get("section") == "osk012_refused_switch" and r["pass"] for r in res)
    # owner generation on every monitor release: partial mask, zero / never-issued id, double release
    # and the id of an earlier grant of the same ways are all refused (ways stay allocated)
    grant = next(r for r in res if r["kind"] == "selftest_grant")
    assert {grant[k] for k in ("partial", "zero", "unissued", "double", "stale")} == {"EPERM"}, grant
    assert any(r.get("section") == "osk004_grant_generation" and r["pass"] for r in res)
    # a handle released from the middle of a context's ways keeps that way parked, so the window
    # stays inside the context's ways and both retained and spilled restores verify (OSK-012)
    holes = next(r for r in res if r["kind"] == "selftest_ctx_holes")
    geo = reg["spm"]["geometry"]
    top = geo["l2_ways"] - 1
    assert holes["retained_restore"] == holes["spilled_restore"] == "OK", holes
    assert holes["active_after_middle_release"] == 0b111 << (top - 2), holes
    assert holes["active_after_edge_release"] == 1 << (top - 2), holes
    assert holes["reused_off"] == (top - 1) * geo["way_bytes"], holes
    assert any(r.get("section") == "osk012_window_holes" and r["pass"] for r in res)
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


def test_hpm_hook_programs_only_bound_selectors(built, tmp_path):
    """HW-016 hook: default images program no mhpmevent; binding selectors makes the monitor program them
    and open their counters to U-mode."""
    for im in ("cf-512/O3/gemm_bench", "bl-512/O0/cf_selftest"):
        assert "mhpmevent" not in (BUILD / "elf" / (im + ".dis")).read_text()
    flags = json.loads((BUILD / "build_manifest.json").read_text())["cflags"].split()
    flags = [f for f in flags if not f.startswith("-DCF_ENV_NAME")]
    obj = tmp_path / "tm.o"
    r = subprocess.run([tool("gcc")] + flags + ["-O2", "-DCF_VARIANT_CF=1", "-DCF_PRIVILEGED", "-DCF_ENV_NAME=\"rtl_sim\"",
                        "-DCF_HPM_EVENTS(X)=X(0,spm_ld,0x101)X(2,bridge,0x102)",
                        "-c", str(SW / "firmware" / "trap_monitor.c"), "-o", str(obj)],
                       env=_env(), capture_output=True, text=True)
    assert r.returncode == 0, r.stderr[-2000:]
    dump = objdump(obj)
    assert re.search(r"csrw\s+mhpmevent3,", dump) and re.search(r"csrw\s+mhpmevent5,", dump), dump[-2000:]
    assert re.search(r"csrs\s+mcounteren,", dump)
    assert re.search(r"csrs\s+scounteren,", dump)   # U-mode needs both when the hart has S-mode
    assert not re.search(r"csrw\s+mhpmevent[46],", dump)


def test_crt0_opens_user_counters_through_scounteren(built):
    """U-mode rdcycle traps on a hart with S-mode unless scounteren is opened as well as mcounteren (seen on the
    BOOM RTL: scounteren has no reset value); the write is guarded by misa.S for M/U-only harts."""
    for im in ("bl-128/O3/cf_selftest", "cf-2048/O0/gemm_bench"):
        start = (BUILD / "elf" / (im + ".dis")).read_text().split("<__image_start>:", 1)[1][:4000]
        m, isa, sc = (re.search(p, start) for p in (r"csrw\s+mcounteren,", r"csrr\s+t1,misa", r"csrw\s+scounteren,"))
        assert m and isa and sc and m.start() < isa.start() < sc.start(), im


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


# --------------------------------------------------------------------------------------------------
# CC-001..005 / FW-001..005: every packaged (ELF, manifest) pair is one the landed U50 loader accepts
# --------------------------------------------------------------------------------------------------
@pytest.fixture(scope="session")
def u50_load(tmp_path_factory):
    """the landed host loader (host/src/u50_load.c behind the u50-load CLI), built out of tree"""
    b = tmp_path_factory.mktemp("u50host")
    r = subprocess.run(["make", "-C", str(REPO / "host"), "-j%d" % JOBS, "BUILD_DIR=%s" % b, "tools"],
                       env=_env(), capture_output=True, text=True)
    assert r.returncode == 0, (r.stdout + r.stderr)[-4000:]
    return b / "bin" / "u50-load"


def _u50_load(tool_path, key, elf, man):
    """load the pair onto a mock card of profile `key` (e.g. cf-512): (exit code, status, loader error)"""
    mode, vlen = key.split("-")
    r = subprocess.run([str(tool_path), "--device", "mock:vlen=%s,mode=%s" % (vlen, mode), "--elf", str(elf),
                        "--manifest", str(man)], env=_env(), capture_output=True, text=True)
    rec = json.loads(r.stdout)
    return r.returncode, rec["status"], rec["host"]["error"]


def _pt_loads(path):
    """independent of cacheflex_asm: (p_paddr, p_memsz, perms, SHA-256 of the file bytes zero-extended to
    p_memsz) of every PT_LOAD with p_memsz != 0, exactly as host/src/u50_load.c u50_elf_check matches them"""
    d = pathlib.Path(path).read_bytes()
    phoff, = struct.unpack_from("<Q", d, 32)
    phentsize, phnum = struct.unpack_from("<HH", d, 54)
    out = []
    for i in range(phnum):
        t, fl, off, _, pa, fsz, msz, _ = struct.unpack_from("<IIQQQQQQ", d, phoff + i * phentsize)
        if t == 1 and msz:
            perms = "".join(c for c, bit in (("R", 4), ("W", 2), ("X", 1)) if fl & bit)
            out.append((pa, msz, perms, hashlib.sha256(d[off:off + fsz] + b"\0" * (msz - fsz)).hexdigest()))
    return out


def test_packaged_segments_are_what_the_u50_loader_loads(built, u50_load):
    """Registry image_manifest.segments (4 KiB aligned) and the landed loader (size == p_memsz, perms, the
    SHA-256 of the zero-extended segment): every PT_LOAD of every image is 4 KiB aligned in the ELF itself
    (the linker pads the RX segment), its manifest segment states exactly p_paddr / p_memsz / perms / hash
    (never a size rounded up past p_memsz), and u50-load accepts every packaged pair - the mock card loads
    it without error and reports BLOCKED only because it executes no RTL."""
    for im in built["images"]:
        elf = BUILD / im["path"]
        man = json.loads(elf.with_suffix(".manifest.json").read_text())
        loads = _pt_loads(elf)
        assert [p for _, _, p, _ in loads] == ["RX", "RW"], (im["path"], loads)
        assert all(a % 4096 == 0 and n % 4096 == 0 for a, n, _, _ in loads), (im["path"], loads)
        assert [(int(s["gpa"], 16), int(s["size"], 16), s["perms"], s["sha256"]) for s in man["segments"]] == loads
        syms = elf_symbols(elf)
        assert syms["__text_end"] == syms["__data_start"] == loads[0][0] + loads[0][1], im["path"]
        assert syms["__data_end"] == loads[1][0] + loads[1][1], im["path"]
        e = cfasm.Elf(str(elf))
        pad = e.section(".rx_pad")
        assert pad and not pad["flags"] & 0x4 and set(e.section_bytes(".rx_pad")) == {0}, im["path"]  # not code
        assert not cfasm.segment_errors(e) and not cfasm.loader_errors(man, e), im["path"]

    def load(im):
        elf = BUILD / im["path"]
        return im["path"], _u50_load(u50_load, im["profile"], elf, elf.with_suffix(".manifest.json"))

    with ThreadPoolExecutor(JOBS) as ex:
        res = dict(ex.map(load, built["images"]))
    assert len(res) == 80 and all(v == (2, "BLOCKED", None) for v in res.values()), \
        {k: v for k, v in res.items() if v != (2, "BLOCKED", None)}


def test_unpadded_segment_is_never_packaged(built, reg, u50_load, tmp_path):
    """The reviewer's case: an image linked without the RX pad (RX p_memsz not a 4 KiB multiple).  A manifest
    that rounds its size up (the old packaging) is refused by the landed loader; packaging now records the
    exact p_memsz and refuses the image (verify-elf: unaligned PT_LOAD; manifest: unaligned segment), so no
    manifest is written, and the pre-fix manifest is flagged as disagreeing with the PT_LOAD."""
    b = tmp_path / "build"
    elf = b / "elf" / "cf-512" / "O3" / "gemm_bench.elf"
    r = subprocess.run(["make", "-C", str(SW), "-j%d" % JOBS, "B=%s" % b, str(elf)], env=_env(),
                       capture_output=True, text=True)
    assert r.returncode == 0, (r.stdout + r.stderr)[-4000:]
    link = next(ln for ln in r.stdout.splitlines() if "-Wl,-Map=" in ln and str(elf) in ln)
    ld = (SW / "compiler" / "baremetal.ld").read_text()
    old = re.sub(r"\n  \.rx_pad :\n  \{.*?\} > LOAD :text\n", "\n", ld, flags=re.S)
    old = "\n".join(ln for ln in old.splitlines() if "__text_end" not in ln) + "\n"
    assert ".rx_pad" not in old and old != ld
    (tmp_path / "unpadded.ld").write_text(old)
    bad = tmp_path / "unpadded.elf"
    link = link.replace(str(SW / "compiler" / "baremetal.ld"), str(tmp_path / "unpadded.ld")).replace(str(elf), str(bad))
    r = subprocess.run(link, shell=True, cwd=str(tmp_path), env=_env(), capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    (rx, rx_size, _, _), _ = _pt_loads(bad)
    assert rx_size % 4096, hex(rx_size)
    p = next(q for q in reg["hardware_profiles"]["profiles"] if q["mode"] == "CF" and q["vlen_bits"] == 512)
    st = cfasm.abi_stamp(cfasm.Elf(str(bad)))
    ver = cfasm.verify(str(bad), "CF", 512)
    assert ver["errors"] == ["PT_LOAD at 0x%x size 0x%x not 4 KiB aligned" % (rx, rx_size)], ver["errors"]
    man = cfasm.build_manifest(str(bad), p["id"], "bare_metal", "rv64imafdv", st["source_sha"], st["build_id"])
    assert int(man["segments"][0]["size"], 16) == rx_size  # exact p_memsz, never rounded
    errs = cfasm.manifest_errors(man, str(bad))
    assert "segment seg0 not 4 KiB aligned" in errs and "verify-elf: " + ver["errors"][0] in errs, errs
    out = tmp_path / "unpadded.manifest.json"
    r = _package_cli(bad, p["id"], st["source_sha"], st["build_id"], out)
    assert r.returncode != 0 and "not 4 KiB aligned" in r.stdout and not out.exists(), r.stdout
    # the pre-fix manifest: size rounded up to 4 KiB, hash over the rounded size
    rounded = (rx_size + 0xFFF) & ~0xFFF
    data = bad.read_bytes()
    ph = next(q for q in cfasm.Elf(str(bad)).phdrs if q["type"] == 1 and q["paddr"] == rx)
    img = data[ph["offset"]:ph["offset"] + ph["filesz"]] + b"\0" * (rounded - ph["filesz"])
    man["segments"][0].update(size="0x%X" % rounded, sha256=hashlib.sha256(img).hexdigest())
    assert any("p_memsz 0x%x" % rx_size in e for e in cfasm.loader_errors(man, cfasm.Elf(str(bad)))), man["segments"]
    out.write_text(json.dumps(man, indent=1, sort_keys=True) + "\n")
    rc, status, err = _u50_load(u50_load, "cf-512", bad, out)
    assert (rc, status) == (1, "FAIL") and "disagrees with manifest segment seg0" in err, (rc, status, err)


def _syms_patched(src, dst, **values):
    """copy of `src` whose .symtab symbols `name` have value `values[name]` (loaded bytes, ABI stamp and
    headers unchanged)"""
    data = bytearray(pathlib.Path(src).read_bytes())
    e = cfasm.Elf(str(src))
    found = set()
    for sec in (s for s in e.sections if s["type"] == 2):
        strtab = e.sections[sec["link"]]
        for k in range(sec["size"] // 24):
            off = sec["offset"] + k * 24
            nm, = struct.unpack_from("<I", data, off)
            name = e._str(strtab["offset"], nm) if nm else ""
            if name in values:
                struct.pack_into("<Q", data, off + 8, values[name])
                found.add(name)
    assert found == set(values), set(values) - found
    dst.write_bytes(bytes(data))
    return dst


def test_runtime_regions_outside_guest_memory_are_never_packaged(built, reg, memmap, u50_load, tmp_path):
    """CC-006..011 package-time memory check, the reviewer's case: an otherwise valid ELF (same PT_LOADs, ABI
    stamp, verify-elf PASS) whose stack symbols declare [0x100000000, +0x1000), outside the guest DRAM window.
    Packaging refuses it and writes no manifest; the manifest the old packaging wrote for it is refused by the
    landed loader (host/src/u50_load.c) and flagged by manifest_errors.  The loader's other region rules (bss
    in the window, no wrap, mailbox == memory_map MAILBOX) are mirrored - the loader refuses each such
    manifest too - and regions in the window but outside the image's writable segment (unmapped), an empty
    stack, a trap vector outside the text, or regions other than the ELF's own are refused at packaging."""
    src = BUILD / "elf" / "cf-512" / "O3" / "gemm_bench.elf"
    p = next(q for q in reg["hardware_profiles"]["profiles"] if q["mode"] == "CF" and q["vlen_bits"] == 512)
    st = cfasm.abi_stamp(cfasm.Elf(str(src)))
    bad = _syms_patched(src, tmp_path / "stack_hi.elf", __user_stack_bottom=0x100000000, __user_stack_top=0x100001000)
    assert _pt_loads(bad) == _pt_loads(src) and cfasm.abi_stamp(cfasm.Elf(str(bad))) == st
    assert cfasm.verify(str(bad), "CF", 512)["errors"] == []
    man = cfasm.build_manifest(str(bad), p["id"], "bare_metal", "rv64imafdv", st["source_sha"], st["build_id"])
    assert man["stack"] == {"base": "0x100000000", "size": "0x1000"}
    errs = cfasm.manifest_errors(man, str(bad))
    assert errs == ["stack [0x100000000, +0x1000) outside the guest DRAM window [0x80000000, 0xffffffff] or overflowing",
                    "stack [0x100000000, +0x1000) is not inside a writable segment of the image (unmapped)"], errs
    out = tmp_path / "stack_hi.manifest.json"
    r = _package_cli(bad, p["id"], st["source_sha"], st["build_id"], out)
    assert r.returncode != 0 and "outside the guest DRAM window" in r.stdout and not out.exists(), r.stdout
    out.write_text(json.dumps(man, indent=1, sort_keys=True) + "\n")  # what the old packaging wrote
    rc, status, err = _u50_load(u50_load, "cf-512", bad, out)
    assert (rc, status) == (1, "FAIL") and "stack / bss outside the guest DRAM window" in err, (rc, status, err)

    good = json.loads(src.with_suffix(".manifest.json").read_text())
    assert not cfasm.manifest_errors(good, str(src)), cfasm.manifest_errors(good, str(src))
    (rx, _, _, _), (rw, rw_size, _, _) = _pt_loads(src)
    sb, ss = int(good["stack"]["base"], 16), int(good["stack"]["size"], 16)
    assert rw <= sb and sb + ss <= rw + rw_size
    mb, ms = memmap["CF_MM_MAILBOX_BASE"], memmap["CF_MM_MAILBOX_SIZE"]
    loader_too = {  # the landed loader's own rules: it refuses these manifests as well
        "stack wraps": (dict(stack={"base": "0xFFFFFFFFFFFFF000", "size": "0x2000"}),
                        "stack [0xfffffffffffff000, +0x2000) outside the guest DRAM window", "stack / bss outside"),
        "bss above DRAM": (dict(bss={"base": "0x100000000", "size": "0x40"}),
                           "bss [0x100000000, +0x40) outside the guest DRAM window", "stack / bss outside"),
        "bss below DRAM": (dict(bss={"base": "0x7FFFF000", "size": "0x2000"}),
                           "bss [0x7ffff000, +0x2000) outside the guest DRAM window", "stack / bss outside"),
        "foreign mailbox": (dict(mailbox={"gpa": "0x%X" % (mb - ms), "size": "0x%X" % ms}),
                            "mailbox {0x%x, 0x%x} != memory_map MAILBOX" % (mb - ms, ms), "mailbox must equal"),
    }
    for name, (patch, msg, lmsg) in loader_too.items():
        m = dict(good, **patch)
        assert any(msg in e for e in cfasm.manifest_errors(m)), (name, cfasm.manifest_errors(m))
        f = tmp_path / ("%s.manifest.json" % name.replace(" ", "_"))
        f.write_text(json.dumps(m, indent=1, sort_keys=True) + "\n")
        rc, status, err = _u50_load(u50_load, "cf-512", src, f)
        assert (rc, status) == (1, "FAIL") and lmsg in err, (name, rc, status, err)
    package_only = {
        "stack in DRAM, unmapped": (dict(stack={"base": "0xC0000000", "size": "0x1000"}),
                                    "stack [0xc0000000, +0x1000) is not inside a writable segment"),
        "stack in the text": (dict(stack={"base": "0x%X" % rx, "size": "0x1000"}), "is not inside a writable segment"),
        "stack past the image": (dict(stack={"base": "0x%X" % sb, "size": "0x%X" % (rw + rw_size - sb + 0x1000)}),
                                 "is not inside a writable segment"),
        "empty stack": (dict(stack={"base": "0x%X" % sb, "size": "0x0"}), "stack is empty"),
        "trap vector in data": (dict(trap_vector="0x%X" % rw), "trap_vector 0x%x outside an executable segment" % rw),
    }
    for name, (patch, msg) in package_only.items():
        assert any(msg in e for e in cfasm.manifest_errors(dict(good, **patch))), name
    # valid regions, but not this ELF's
    moved = dict(good, stack={"base": "0x%X" % (sb - 0x1000), "size": "0x%X" % ss})
    assert not cfasm.manifest_errors(moved)
    assert "manifest stack != the ELF's [__user_stack_bottom, __user_stack_top)" in cfasm.manifest_errors(moved, str(src))
    tv = dict(good, trap_vector="0x%X" % (int(good["trap_vector"], 16) + 4))
    assert cfasm.manifest_errors(tv, str(src)) == ["manifest trap_vector != the ELF's cf_trap_entry"]


def _ehdr_patched(src, dst, e_type=None, e_machine=None, e_flags=None):
    data = bytearray(pathlib.Path(src).read_bytes())
    for off, fmt, val in ((16, "<H", e_type), (18, "<H", e_machine), (48, "<I", e_flags)):
        if val is not None:
            struct.pack_into(fmt, data, off, val)
    dst.write_bytes(bytes(data))
    return dst


def test_elf_abi_matches_guest_abi(built, reg, tmp_path):
    """CC-006..011 / CC-T08: the guest calling convention is registry guest_abi.mabi (lp64d).  Every image is
    a RISC-V executable with e_flags double-float and no RVC / RVE / TSO; an image whose e_flags state another
    ABI (soft / single / quad float, RV64E, RVC or TSO without C / Ztso in guest_abi.march, unknown bits) or
    another e_machine fails verify-elf and is never packaged.  A whole image really built -mabi=lp64 (same
    march, so Tag_RISCV_arch alone cannot tell) fails the build at verify-elf with no manifest, and mixing
    float ABIs within one image fails at link time."""
    assert (reg["guest_abi"]["mabi"], reg["guest_abi"]["march"]) == ("lp64d", "rv64imafdv")
    for im in built["images"]:
        e = cfasm.Elf(str(BUILD / im["path"]))
        assert (e.e_machine, e.e_type, e.e_flags) == (243, 2, 0x4), (im["path"], e.e_machine, e.e_flags)
        assert json.loads((BUILD / im["path"]).with_suffix(".verify.json").read_text())["e_flags"] == "0x4"
    src = BUILD / "elf" / "cf-512" / "O3" / "gemm_bench.elf"
    e = cfasm.Elf(str(src))
    assert cfasm.abi_errors(e, "lp64d", "rv64imafdv") == []
    assert "double-float ABI != guest_abi.mabi lp64 (soft-float)" in cfasm.abi_errors(e, "lp64", "rv64imafdv")[0]
    p = next(q for q in reg["hardware_profiles"]["profiles"] if q["mode"] == "CF" and q["vlen_bits"] == 512)
    st = cfasm.abi_stamp(e)
    cases = [("softfloat", dict(e_flags=0x0), "soft-float ABI != guest_abi.mabi lp64d"),
             ("single", dict(e_flags=0x2), "single-float ABI != guest_abi.mabi lp64d"),
             ("quad", dict(e_flags=0x6), "quad-float ABI != guest_abi.mabi lp64d"),
             ("rve", dict(e_flags=0x4 | 0x8), "RV64E ABI"),
             ("rvc", dict(e_flags=0x4 | 0x1), "RVC set but guest_abi.march rv64imafdv has no C"),
             ("tso", dict(e_flags=0x4 | 0x10), "TSO set but guest_abi.march rv64imafdv has no Ztso"),
             ("unknown", dict(e_flags=0x4 | 0x100), "unknown flag bits"),
             ("dyn", dict(e_type=3), "not a RISC-V executable (e_machine 243, e_type 3)"),
             ("x86", dict(e_machine=62), "not a RISC-V executable (e_machine 62, e_type 2)")]
    for name, patch, msg in cases:
        bad = _ehdr_patched(src, tmp_path / ("%s.elf" % name), **patch)
        assert cfasm.abi_stamp(cfasm.Elf(str(bad))) == st
        ver = cfasm.verify(str(bad), "CF", 512)
        if name == "x86":  # no RISC-V code or attributes to decode either: fails closed, never raises
            assert any(msg in x for x in ver["errors"]) and not ver["pass"], ver["errors"]
        else:
            assert cfasm.arch_attribute(str(bad)) == cfasm.arch_attribute(str(src))
            assert len(ver["errors"]) == 1 and msg in ver["errors"][0], (name, ver["errors"])
            man = cfasm.build_manifest(str(bad), p["id"], "bare_metal", "rv64imafdv", st["source_sha"], st["build_id"])
            assert cfasm.manifest_errors(man, str(bad)) == ["verify-elf: " + ver["errors"][0]], name
        out = tmp_path / ("%s.manifest.json" % name)
        r = _package_cli(bad, p["id"], st["source_sha"], st["build_id"], out)
        assert r.returncode != 0 and msg in r.stdout and not out.exists(), (name, r.stdout)
    # declared C / Ztso make RVC / TSO consistent
    assert cfasm.abi_errors(cfasm.Elf(str(tmp_path / "rvc.elf")), "lp64d", "rv64imafdcv") == []
    assert cfasm.abi_errors(cfasm.Elf(str(tmp_path / "tso.elf")), "lp64d", "rv64imafdv_ztso") == []
    # a real soft-float image: links, carries the same Tag_RISCV_arch, fails verify-elf, is never packaged
    b = tmp_path / "build"
    elf = b / "elf" / "cf-512" / "O3" / "gemm_bench.elf"
    ver, man = elf.with_suffix(".verify.json"), elf.with_suffix(".manifest.json")
    r = subprocess.run(["make", "-C", str(SW), "-j%d" % JOBS, "B=%s" % b, "MABI=lp64", str(man)],
                       env=_env(), capture_output=True, text=True)
    assert r.returncode != 0 and elf.exists(), (r.stdout + r.stderr)[-4000:]
    assert cfasm.Elf(str(elf)).e_flags == 0x0 and cfasm.isa_errors("rv64imafdv", cfasm.arch_attribute(str(elf))) == []
    assert "ELF e_flags 0x0: soft-float ABI != guest_abi.mabi lp64d (double-float)" in r.stderr, r.stderr[-3000:]
    assert not man.exists() and not ver.exists()
    st = cfasm.abi_stamp(cfasm.Elf(str(elf)))
    errs = cfasm.manifest_errors(cfasm.build_manifest(str(elf), p["id"], "bare_metal", "rv64imafdv", st["source_sha"],
                                                      st["build_id"]), str(elf))
    assert any("soft-float ABI" in x for x in errs), errs
    # mixing float ABIs inside one image fails at link time (GNU ld)
    (tmp_path / "soft.c").write_text("int soft(double x) { return x > 0; }\n")
    (tmp_path / "hard.c").write_text("int soft(double);\nint _start(void) { return soft(1.0); }\n")
    objs = []
    for name, mabi in (("soft", "lp64"), ("hard", "lp64d")):
        subprocess.run([tool("gcc"), "-march=rv64imafdv", "-mabi=" + mabi, "-c", str(tmp_path / (name + ".c")),
                        "-o", str(tmp_path / (name + ".o"))], env=_env(), check=True)
        objs.append(str(tmp_path / (name + ".o")))
    r = subprocess.run([tool("gcc"), "-march=rv64imafdv", "-mabi=lp64d", "-nostdlib", "-static", "-o",
                        str(tmp_path / "mixed.elf")] + objs, env=_env(), capture_output=True, text=True)
    assert r.returncode != 0 and "soft-float" in r.stderr and "double-float" in r.stderr, r.stderr


def test_build_configuration_is_a_prerequisite(built, tmp_path):
    """CC-001..005: rebuilding the same targets in the same build directory with another ENV
    recompiles every object with that environment's flags and restamps the image, instead of
    reusing products of the other configuration; an unchanged configuration rebuilds nothing."""
    b = tmp_path / "build"
    elf = b / "elf" / "cf-512" / "O3" / "gemm_bench.elf"
    man = elf.with_suffix(".manifest.json")

    def mk(env):
        r = subprocess.run(["make", "-C", str(SW), "-j%d" % JOBS, "B=%s" % b, "ENV=%s" % env, str(elf), str(man)],
                           env=_env(), capture_output=True, text=True)
        assert r.returncode == 0, (r.stdout + r.stderr)[-4000:]
        return [ln for ln in r.stdout.splitlines() if "riscv64-unknown-elf-gcc" in ln and " -c " in ln]

    def stamped():
        st = cfasm.abi_stamp(cfasm.Elf(str(elf)))
        return st["build_id"], json.loads(man.read_text())["build_id"], elf.read_bytes()

    sim = mk("rtl_sim")
    assert sim and all("-DCF_CONSOLE_HTIF=1" in ln for ln in sim)
    bid, mid, data = stamped()
    assert bid == mid and bid.endswith("-rtl_sim") and b"u50_board" not in data
    assert mk("rtl_sim") == []  # same configuration: nothing recompiled
    board = mk("u50_board")
    assert len(board) == len(sim), (len(board), len(sim))
    assert all("-DCF_CONSOLE_HTIF=0" in ln and "-DCF_GEMM_FULL=1" in ln and "u50_board" in ln for ln in board)
    bid, mid, data = stamped()
    assert bid == mid and bid.endswith("-u50_board") and b"rtl_sim" not in data
    assert "env=u50_board" in (b / "config" / "guest.txt").read_text()
    assert len(mk("rtl_sim")) == len(sim) and stamped()[0].endswith("-rtl_sim")


def test_linker_script_matches_dtb_map(built, memmap):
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


ROI_MACS_DEFAULT = 1 << 24


def _roi_expect(M, N, K, budget):
    d = 1
    while max(M // d, 1) * max(N // d, 1) * max(K // d, 1) > budget:
        d *= 2
    return {"M": max(M // d, 1), "N": max(N // d, 1), "K": max(K // d, 1), "divisor": d}


@pytest.mark.parametrize("budget", (None, 1 << 18))
@pytest.mark.parametrize("vlenb", (16, 64, 256))
def test_rtl_sampled_roi_cd012(built, reg, vlenb, budget):
    """CD-012 sampled rtl_sim mode (CF_GEMM_FULL=0): aspect-proportional M/N/K ROI on the true strides,
    tiled for its own shape; W1..W7 keep distinct shapes and panel/tile traces (W3 never collapses onto
    W5); every record is tagged PROJECT_EXTENSION / DIAGNOSTIC_BRINGUP with the exact sampled_roi."""
    params = {"CF_GEMM_FULL": 0, "CF_GEMM_CASES": 0x7F}
    if budget:
        params["CF_GEMM_ROI_MACS"] = budget
    rc, out, res, last = run_host("cf", "gemm_bench", vlenb, **params)
    assert rc == 0 and last == "PASS", out[-3000:]
    spec = spec_workloads()
    want_class = expected_classification(reg, "cf", vlenb * 8, False)
    sig, shapes = {}, {}
    for r in (x for x in res if x["kind"] == "gemm"):
        M, K, N = spec[r["id"]]
        assert (r["M"], r["K"], r["N"]) == (M, K, N), r["id"]  # true workload recorded, never clamped
        assert (r["lda"], r["ldb"], r["ldc"]) == (K, N, N), r["id"]  # true full strides
        roi = r["sampled_roi"]
        assert roi == _roi_expect(M, N, K, budget or ROI_MACS_DEFAULT), (r["id"], roi)
        d = roi["divisor"]
        assert d > 1 and (roi["M"] * d, roi["N"] * d, roi["K"] * d) == (M, N, K), roi  # aspect-proportional
        assert r["full"] == 0 and r["classification"] == want_class, r
        assert cd012.receipt_errors(cd012_receipt(r, vlenb)) == [] and cd012.credit(cd012_receipt(r, vlenb)) == "scoped"
        assert r["region"] == [0, roi["M"], 0, roi["N"]]
        t = r["tiles"]
        assert t["nr"] == vlenb // 2 and t["mr"] == 8 and t["kc"] <= roi["K"] and t["mc"] <= -(-roi["M"] // 8) * 8
        assert r["pass"] and r["stray_writes"] == 0 and r["ukr_calls"] > 0 and r["roi_cycles"] > 0, r
        if r["mode"] == "RVV_CF":
            assert t["kc"] * t["nc"] * 2 <= t["spm_ways"] * reg["spm"]["geometry"]["way_bytes"], r
            assert r["b_bridge_slots"] + r["b_stage_rows_vec"] > 0 and r["fences"] > 0, r
        shapes[r["id"]] = (roi["M"], roi["N"], roi["K"])
        sig.setdefault(r["mode"], {})[r["id"]] = (roi["M"], roi["N"], roi["K"], t["mc"], t["nc"], t["kc"],
                                                   r["blocks"], r["ukr_calls"])
    assert sorted(shapes) == sorted(spec) and len(set(shapes.values())) == 7, shapes
    assert set(sig) == {"RVV_BL", "RVV_CF"}
    for mode, s_ in sig.items():
        assert len(set(s_.values())) == 7, (mode, s_)
        assert s_["W3"] != s_["W5"], (mode, s_["W3"], s_["W5"])
    ex = [r for r in res if r["kind"] == "gemm_blcf" and r["id"].startswith("W")]
    assert len(ex) == 7 and all(r["pass"] and r["mismatches"] == 0 for r in ex)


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


EMU_WRAP_HARNESS = r"""
#include <stdio.h>
#include <stdlib.h>
#include "cf_emu.h"
#include "cacheflex_isa.h"
int main(int argc, char **argv) {
  unsigned ways = (unsigned)strtoul(argv[1], 0, 0);
  unsigned long long ptr = strtoull(argv[2], 0, 0), rd, before, after;
  (void)argc;
  cf_emu_reset(64);
  cf_emu_spm_config(3, ptr);
  cf_emu_spm_allocate(ways);
  cf_emu_clear_faults();
  before = (cf_emu_csr_read(CF_CSR_SPM_STATUS) & CF_SPM_STATUS_ACTIVE_WAYS_MASK) >> CF_SPM_STATUS_ACTIVE_WAYS_SHIFT;
  rd = cf_emu_spm_deallocate(ways | CF_WAY_OPERAND_PRESERVE_MASK);
  after = (cf_emu_csr_read(CF_CSR_SPM_STATUS) & CF_SPM_STATUS_ACTIVE_WAYS_MASK) >> CF_SPM_STATUS_ACTIVE_WAYS_SHIFT;
  printf("%u %u 0x%llx 0x%llx 0x%llx 0x%llx\n", cf_emu_faults()->count, cf_emu_faults()->last_subcode,
         (unsigned long long)cf_emu_faults()->last_tval, rd, before, after);
  return 0;
}
"""


def test_emu_preserve_backing_wrap_boundary(built, tmp_path):
    """V-020 (approved edit) on the host model: spm_deallocate(preserve=1) of m ways checks the backing range
    [ptr, ptr + m*64 KiB) - an exclusive end of exactly 2^64 passes the wrap check; ptr + m*64 KiB > 2^64,
    or a misaligned ptr, raises BACKING_PMP_WRAP with the ways, rd and ACTIVE_WAYS unchanged."""
    src = tmp_path / "wrap.c"
    src.write_text(EMU_WRAP_HARNESS)
    exe = tmp_path / "wrap"
    r = subprocess.run(["gcc", "-std=gnu11", "-Wall", "-Werror", "-I" + str(GENERATED), "-I" + str(SW / "hostemu"),
                        "-DCF_HOST_EMU=1", str(src), str(SW / "hostemu" / "cf_emu.c"), "-o", str(exe)],
                       capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    wrap = c_int_define(GENERATED / "cacheflex_isa.h", "CF_SPM_FAULT_BACKING_PMP_WRAP")
    way = c_int_define(GENERATED / "cacheflex_isa.h", "CF_SPM_WAY_BYTES")
    top = 1 << 64
    cases = [  # (ways, ptr, faults)
        (0x80, top - way, False),          # one way ending exactly at 2^64
        (0x80, top - 0x1000, True),        # ... 60 KiB past 2^64
        (0xC0, top - 2 * way, False),      # two ways ending exactly at 2^64
        (0xC0, top - way, True),           # second way wraps
        (0xE0, top - 3 * way + 0x1000, True),
        (0x80, 0x80001000, False),         # ordinary 4 KiB-aligned buffer
        (0x80, 0x80000800, True),          # misaligned
    ]
    for ways, ptr, faults in cases:
        r = subprocess.run([str(exe), hex(ways), hex(ptr)], capture_output=True, text=True)
        assert r.returncode == 0, r.stderr
        count, sub, tval, rd, before, after = (int(x, 0) for x in r.stdout.split())
        assert before == ways, (hex(ways), hex(ptr), r.stdout)
        if faults:
            assert (count, sub, rd, after) == (1, wrap, 0, ways), (hex(ways), hex(ptr), r.stdout)
            assert tval & ((1 << 48) - 1) == ptr & ((1 << 48) - 1), (hex(ptr), hex(tval))
        else:
            assert (count, rd, after) == (0, 0, 0), (hex(ways), hex(ptr), r.stdout)


# --------------------------------------------------------------------------------------------------
# SW-010..013: the halt path (exit, fatal trap, monitor / boot failure) releases the SPM
# --------------------------------------------------------------------------------------------------
TEARDOWN_HARNESS = r"""
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "cacheflex_rt.h"
#include "cf_emu.h"

static unsigned long long active(void) {
  return (cf_emu_csr_read(CF_CSR_SPM_CTL) & CF_SPM_CTL_ACTIVE_WAYS_MASK) >> CF_SPM_CTL_ACTIVE_WAYS_SHIFT;
}

static void at_exit(void) { /* runs inside cf_platform_exit's exit(), after the monitor's halt path */
  uint64_t off;
  unsigned conv = 0;
  for (off = 0; off < CF_SPM_L2_BYTES; off += CF_SPM_SLOT_BYTES) conv += cf_emu_slot_converted(off) != 0;
  printf("AT_EXIT active=0x%llx enable=%llu converted=%u base=0x%llx bound=0x%llx\n", active(),
         (unsigned long long)(cf_emu_csr_read(CF_CSR_SPM_CTL) & CF_SPM_CTL_ENABLE_MASK), conv,
         (unsigned long long)cf_emu_csr_read(CF_CSR_SPM_BASE), (unsigned long long)cf_emu_csr_read(CF_CSR_SPM_BOUND));
  fflush(stdout);
}

int cf_app_main(void) {
  static unsigned char buf[4096];
  const char *mode = getenv("TEARDOWN_MODE");
  cf_spm_handle_t a, b;
  uint64_t v;
  memset(buf, 0x5A, sizeof buf);
  atexit(at_exit);
  if (cf_spm_alloc(CF_SPM_WAY_BYTES, 0, &a) != CF_OK || cf_spm_copy_in(a, 0, buf, sizeof buf) != CF_OK) return 90;
  if (!strcmp(mode, "two_contexts")) { /* context 0 retained (its way stays allocated), context 1 allocates */
    if (cf_mcall(CF_MCALL_CTX_SWITCH, 1, 0, 0, &v) != CF_OK) return 91;
    if (cf_spm_alloc(CF_SPM_WAY_BYTES, 0, &b) != CF_OK || cf_spm_copy_in(b, 0, buf, sizeof buf) != CF_OK) return 92;
  }
  printf("BEFORE active=0x%llx\n", active());
  fflush(stdout);
  if (!strcmp(mode, "exit")) cf_exit(7);
  return 0; /* "return": main returns with its ways allocated */
}
"""


def test_halt_path_releases_spm_host_model(built, tmp_path):
    """SW-010..013 / HREG-01..07 on the host model (the monitor, runtime and platform objects of the host
    twins): a CF program that allocates ways and fills SPM slots, then returns from main, calls cf_exit, or
    leaves a retained context holding a way, ends with every way deallocated (preserve = 0, after its last
    SPM op), no converted slot left, SPM disabled and the window closed; the exit status is unchanged."""
    obj = BUILD / "host" / "cf" / "obj"
    objs = sorted(str(o) for o in obj.glob("*.o") if o.stem not in PROGS)  # every object but the programs'
    src = tmp_path / "teardown.c"
    src.write_text(TEARDOWN_HARNESS)
    exe = tmp_path / "teardown"
    incs = [REPO / "contracts" / "generated", SW / "compiler", SW / "firmware", SW / "runtime", SW / "kernels",
            SW / "apps", BUILD / "gen", SW / "hostemu"]
    r = subprocess.run(["gcc", "-std=gnu11", "-O1", "-Wall", "-Werror", "-DCF_HOST_EMU=1", "-DCF_VARIANT_CF=1"]
                       + ["-I%s" % i for i in incs] + [str(src)] + objs + ["-lm", "-o", str(exe)],
                       env=_env(), capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    user_ops = {"spm_cp", "spm_wb", "spm_ld", "spm_st", "spm_allocate"}
    for mode, code, nways in (("return", 0, 1), ("exit", 7, 1), ("two_contexts", 0, 2)):
        r = subprocess.run([str(exe)], env=_env(dict(TEARDOWN_MODE=mode, CF_VLENB=64, CF_EMU_TRACE=1)),
                           capture_output=True, text=True)
        assert r.returncode == code, (mode, r.returncode, r.stdout[-2000:], r.stderr)
        before = int(re.search(r"^BEFORE active=(0x[0-9a-f]+)$", r.stdout, re.M).group(1), 16)
        assert bin(before).count("1") == nways, (mode, hex(before))
        at_exit = re.search(r"^AT_EXIT (.*)$", r.stdout, re.M).group(1)
        assert at_exit == "active=0x0 enable=0 converted=0 base=0x0 bound=0x0", (mode, at_exit)
        tr = [ln[len("CFTRACE "):].split() for ln in r.stdout.splitlines() if ln.startswith("CFTRACE ")]
        dealloc = [i for i, ev in enumerate(tr) if ev[0] == "spm_deallocate"]
        assert dealloc, (mode, "no spm_deallocate in the trace")
        last = tr[dealloc[-1]]
        rs1 = int(dict(t.split("=", 1) for t in last[1:] if "=" in t)["rs1"], 0)
        assert rs1 & 0xFF == before and not rs1 & 0x100, (mode, last, hex(before))  # every way, wiped
        assert not any(ev[0] in user_ops for ev in tr[dealloc[-1] + 1:]), (mode, tr[dealloc[-1]:])


def _dis_functions(path):
    """function name -> instruction lines of an objdump -d listing"""
    funcs, cur = {}, None
    for ln in pathlib.Path(path).read_text().splitlines():
        m = re.match(r"^[0-9a-f]+ <([^>]+)>:$", ln)
        if m:
            cur = funcs.setdefault(m.group(1), [])
        elif cur is not None and ln.strip():
            cur.append(ln)
    return funcs


def _first(lines, needle):
    return next((i for i, ln in enumerate(lines) if needle in ln), None)


def test_halt_path_releases_spm_in_every_image(built):
    """SW-010..013 / HREG-01..07 in the guest images (no RVV simulator here: the call order is checked in the
    disassembly of all 80 images): cf_platform_exit, which every halt reaches (CF_MCALL_EXIT, fatal trap,
    monitor failure), calls cf_mon_spm_teardown before it publishes the exit (tohost, mailbox state); the
    fatal-trap path and the boot fail-closed path call it before publishing TRAPPED / MISMATCH and exiting;
    in CF images the teardown issues spm_deallocate."""
    for im in built["images"]:
        f = _dis_functions(BUILD / im["disassembly"])
        td = f.get("cf_mon_spm_teardown")
        assert td, im["path"]
        assert any("spm_deallocate" in ln for ln in td) == (im["variant"] == "CF"), im["path"]
        ex = f["cf_platform_exit"]
        call = _first(ex, "<cf_mon_spm_teardown>")
        assert call is not None and call < _first(ex, "<tohost>"), (im["path"], ex[:40])
        if _first(ex, "<cf_mb_set_state>") is not None:
            assert call < _first(ex, "<cf_mb_set_state>"), im["path"]
        assert any("<cf_platform_exit>" in ln for ln in f["cf_mon_dispatch"]), im["path"]  # CF_MCALL_EXIT
        for name in ("fatal_trap" if "fatal_trap" in f else "cf_trap_handler", "fail_closed"):
            body = f[name]
            call = _first(body, "<cf_mon_spm_teardown>")
            assert call is not None and call < _first(body, "<cf_platform_exit>"), (im["path"], name)
            nxt = _first(body[call:], "<cf_mb_set_state>")  # -O0: the TRAPPED / MISMATCH publish follows it
            assert nxt is not None or im["opt"] == "O3", (im["path"], name)


FP16_MISMATCH = ("[cf-monitor] MISMATCH: FP16 vector probe (vfwcvt.f.f.v / vfwmacc.vv / vfncvt.f.f.w, e16) trapped or gave a wrong result "
                 "(fail closed, IC-001/BE-01)")


@pytest.mark.parametrize("variant", VARIANTS)
def test_fp16_probe_failure_fails_closed_host_model(built, variant):
    """BE-01 on the host model: a hart whose VLEN (and profile) match the image but whose FP16 vector probe
    fails (CF_HW_FP16_VECTOR=0) reaches MISMATCH before the program runs - the monitor's line is the only
    output and the run fails - for every program at every VLEN; with the probe passing the program runs."""
    for prog in PROGS:
        for vlenb in VLENBS:
            rc, out, _, _ = run_host(variant, prog, vlenb, CF_HW_FP16_VECTOR=0)
            assert rc != 0 and out.splitlines() == [FP16_MISMATCH], (prog, vlenb, rc, out[-2000:])
    rc, _, _, last = run_host(variant, "cf_selftest", 64, CF_HW_FP16_VECTOR=1)
    assert rc == 0 and last == "PASS"


BOOT_GATE_HARNESS = r"""
#include <stdio.h>
#include "monitor.h"

static void show(const char *name, const cf_abi_stamp_t *st, const cf_mon_hwinfo_t *hw) {
  const char *why = cf_mon_boot_mismatch(st, hw);
  printf("%s=%s\n", name, why ? why : "OK");
}

int cf_app_main(void) { /* the guest's boot-gate decision (cf_fw_main) for one modeled hart and its stamp */
  const cf_mon_hwinfo_t hw = *cf_platform_hwinfo();
  const cf_abi_stamp_t st = {CF_ABI_STAMP_MAGIC, 1u, CF_PROJECT_ABI_VERSION, 0u, hw.hw_profile_code, hw.vlenb * 8u,
                             "", "", ""};
  cf_abi_stamp_t s;
  cf_mon_hwinfo_t h;
  show("match", &st, &hw);
  h = hw, h.fp16_vector = 0, show("no_fp16", &st, &h);
  h = hw, h.vlenb *= 2u, h.hw_profile_code += 1u, h.fp16_vector = 0, show("vlen_and_fp16", &st, &h);
  h = hw, h.vlenb /= 2u, show("narrower", &st, &h);
  h = hw, h.hw_profile_code ^= 0x300u, show("profile", &st, &h);
  s = st, s.magic ^= 1u, show("magic", &s, &hw);
  s = st, s.project_abi_version += 0x10000u, show("abi_major", &s, &hw);
  s = st, s.project_abi_version += 1u, show("abi_minor", &s, &hw);
  return 0;
}
"""


@pytest.mark.parametrize("variant", VARIANTS)
def test_boot_gate_decision(built, tmp_path, variant):
    """BE-01 / IC-001: cf_mon_boot_mismatch (monitor_svc.c, the same source the guest monitor links) on the
    host objects - a hart matching the stamp passes; one without FP16 vector arithmetic fails even when VLEN and
    profile match; a VLEN, ABI-major or stamp-magic mismatch fails; a CF image also fails on a profile
    mismatch (BL images run on either mode's hardware)."""
    obj = BUILD / "host" / variant / "obj"
    objs = sorted(str(o) for o in obj.glob("*.o") if o.stem not in PROGS)
    src = tmp_path / "gate.c"
    src.write_text(BOOT_GATE_HARNESS)
    exe = tmp_path / "gate"
    incs = [REPO / "contracts" / "generated", SW / "compiler", SW / "firmware", SW / "runtime", SW / "kernels",
            SW / "apps", BUILD / "gen", SW / "hostemu"]
    r = subprocess.run(["gcc", "-std=gnu11", "-O1", "-Wall", "-Werror", "-DCF_HOST_EMU=1",
                        "-DCF_VARIANT_CF=%d" % (variant == "cf")] + ["-I%s" % i for i in incs]
                       + [str(src)] + objs + ["-lm", "-o", str(exe)], env=_env(), capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    r = subprocess.run([str(exe)], env=_env(dict(CF_VLENB=64)), capture_output=True, text=True)
    assert r.returncode == 0, (r.stdout, r.stderr)
    got = dict(ln.split("=", 1) for ln in r.stdout.splitlines())
    fp16 = "FP16 vector probe (vfwcvt.f.f.v / vfwmacc.vv / vfncvt.f.f.w, e16) trapped or gave a wrong result"
    vlen = "ABI stamp vlen_bits != hardware vlenb * 8"
    assert got == {"match": "OK", "no_fp16": fp16, "vlen_and_fp16": vlen, "narrower": vlen,
                   "profile": "ABI stamp hardware profile != hardware" if variant == "cf" else "OK",
                   "magic": "ABI stamp magic/project_abi_version", "abi_major": "ABI stamp magic/project_abi_version",
                   "abi_minor": "OK"}, got


_INSN = re.compile(r"^\s*([0-9a-f]+):\s+[0-9a-f]+\s+(\S+)\s*(.*)$")
_BRANCH = {"beq", "bne", "blt", "bge", "bltu", "bgeu", "beqz", "bnez", "blez", "bgez", "bltz", "bgtz", "bgt", "ble",
           "bgtu", "bleu"}


def _insns(body):
    """(address, mnemonic, operands) of each instruction line of a _dis_functions body"""
    return [(int(m.group(1), 16), m.group(2), m.group(3)) for m in map(_INSN.match, body) if m]


def _reaches(ins, i, names):
    """straight-line control flow from ins[i] (calls return, unconditional jumps followed): the first of
    `names` it calls or jumps to, or None at a conditional branch, return or the function's end"""
    at = {a: k for k, (a, _, _) in enumerate(ins)}
    seen = set()
    while i < len(ins) and i not in seen:
        seen.add(i)
        _, op, args = ins[i]
        hit = next((n for n in names if "<%s>" % n in args), None)
        if hit or op in ("ret", "jr") or op in _BRANCH:
            return hit
        i = at.get(int(args.split()[0], 16), len(ins)) if op == "j" else i + 1
    return None


FP16_PROBE_OPS = {"vfwcvt.f.f.v", "vfwmacc.vv", "vfncvt.f.f.w"}  # the e16 FP16 ops of the kernels (cf_vec.c)


def _e16_fp_ops(functions):
    """vector FP mnemonics an image issues while the last vsetvli / vsetivli in straight-line order selected
    SEW=16 (every FP16 vector op: the kernels' asm blocks set SEW right before their FP ops)"""
    ops = set()
    for body in functions.values():
        sew = None
        for _, op, a in _insns(body):
            if op in ("vsetvli", "vsetivli", "vsetvl"):
                m = re.search(r"\be(8|16|32|64)\b", a)
                sew = m.group(1) if m else None
            elif op.startswith("vf") and sew == "16":
                ops.add(op)
    return ops


def test_fp16_probe_gates_guest_entry_in_every_image(built):
    """BE-01 in the guest images (no RVV simulator here, so the control flow is checked in the disassembly of
    all 80 images): cf_fw_main runs the hardware probe (the e16 vfwcvt.f.f.v / vfwmacc.vv / vfncvt.f.f.w the
    kernels use), then calls the boot gate
    cf_mon_boot_mismatch, and the first control transfer after it is a conditional branch on its result whose
    one side calls fail_closed (MISMATCH) and whose other side enters U-mode (cf_enter_user); the gate's FP16
    reason is in the image."""
    for im in built["images"]:
        f = _dis_functions(BUILD / im["disassembly"])
        ins = _insns(f["cf_fw_main"])
        gate = [k for k, (_, _, a) in enumerate(ins) if "<cf_mon_boot_mismatch>" in a]
        assert len(gate) == 1, (im["path"], gate)
        gate = gate[0]
        probe = [k for k, (_, op, a) in enumerate(ins) if "<probe_hw>" in a or op in FP16_PROBE_OPS]
        assert probe and max(probe) < gate, (im["path"], probe, gate)
        body = _insns(f["probe_hw"]) if "<probe_hw>" in ins[probe[0]][2] else ins[:gate]  # -O0: not inlined
        assert FP16_PROBE_OPS <= {op for _, op, _ in body}, im["path"]
        # the probe covers every FP16 vector op the image issues (kernels and probe alike)
        assert _e16_fp_ops(f) == FP16_PROBE_OPS, (im["path"], _e16_fp_ops(f))
        br = next((k for k in range(gate + 1, len(ins))
                   if ins[k][1] in ("j", "jal", "jalr", "ret", "jr") or ins[k][1] in _BRANCH), None)
        assert br is not None and ins[br][1] in _BRANCH, (im["path"], ins[gate:gate + 8])
        target = int(ins[br][2].split(",")[-1].split()[0], 16)
        at = {a: k for k, (a, _, _) in enumerate(ins)}
        assert target in at, (im["path"], ins[br])
        ends = {_reaches(ins, at[target], ("fail_closed", "cf_enter_user")),
                _reaches(ins, br + 1, ("fail_closed", "cf_enter_user"))}
        assert ends == {"fail_closed", "cf_enter_user"}, (im["path"], ends, ins[gate:br + 4])
        ro = cfasm.Elf(str(BUILD / im["path"])).section_bytes(".rodata")
        assert b"FP16 vector probe (vfwcvt.f.f.v / vfwmacc.vv / vfncvt.f.f.w, e16) trapped or gave a wrong result\0" in ro, im["path"]


# every RVV strided / indexed (segment) memory op; unit-stride vle / vse / vlseg / vsseg do not match
_STRIDED_INDEXED = re.compile(r"^v[ls](s(seg[2-8])?e\d+|[uo]x(seg[2-8])?ei\d+)\.v$")
MAX_LINES_PER_VECTOR_OP = 256


def _run_strided(ins, vlenb, args):
    """Interpret one compiled leaf function (integer ops, vsetvli, e16 vlse16.v / vse16.v on v8; anything else fails)
    and return ([distinct 64 B lines of each strided load], {stored address: address it was loaded from})."""
    at = {a: k for k, (a, _, _) in enumerate(ins)}
    x, mem, loads, stored = dict(args, sp=1 << 40, zero=0), {}, [], {}
    i, vl, vreg = 0, 0, []
    for _ in range(100000):
        _, op, text = ins[i]
        o = [f.strip() for f in text.split("<")[0].split(",")]
        i += 1
        if op == "ret":
            return loads, stored
        if op in ("ld", "sd"):
            off, base = re.match(r"(-?\d+)\((\w+)\)$", o[1]).groups()
            addr = x[base] + int(off)
            if op == "ld":
                x[o[0]] = mem[addr]
            else:
                mem[addr] = x.get(o[0], 0)               # callee-saved registers hold any value
        elif op in ("li", "mv"):
            x[o[0]] = int(o[1], 0) if op == "li" else x[o[1]]
        elif op in ("addi", "slli"):
            x[o[0]] = x[o[1]] + int(o[2], 0) if op == "addi" else x[o[1]] << int(o[2], 0)
        elif op in ("add", "sub", "mul"):
            a, b = x[o[1]], x[o[2]]
            x[o[0]] = {"add": a + b, "sub": a - b, "mul": a * b}[op]
        elif op in ("beqz", "bnez"):
            if (x[o[0]] == 0) == (op == "beqz"):
                i = at[int(o[1], 16)]
        elif op == "bgeu":
            if x[o[0]] >= x[o[1]]:
                i = at[int(o[2], 16)]
        elif op == "vsetvli":
            assert o[2:4] == ["e16", "m4"], text
            vl = x[o[0]] = min(x[o[1]], 4 * vlenb // 2)
        elif op == "vlse16.v":
            vreg = [x[o[1].strip("()")] + k * x[o[2]] for k in range(vl)]
            assert o[0] == "v8" and all(a % 2 == 0 for a in vreg)      # aligned e16: no element crosses a line
            loads.append(len({a // 64 for a in vreg}))
        elif op == "vse16.v":
            stored.update((x[o[1].strip("()")] + 2 * k, a) for k, a in enumerate(vreg))
        else:
            assert op == "nop", (op, text)
    raise AssertionError("function did not return")


def test_strided_and_indexed_ops_touch_at_most_256_lines(built):
    """Shared BL / CF kernels touch <= 256 distinct 64 B lines per strided / indexed vector memory op (Ocelot
    vector-LSU limit reproduced at VLEN 2048).  All 80 images hold one such op, the vlse16.v of cf_vec_gather_u16;
    its compiled code (O0 and O3, every profile) is interpreted over lengths around the cap and the attention strides."""
    checked = set()
    for im in built["images"]:
        f = _dis_functions(BUILD / im["disassembly"])
        users = {fn: ops for fn, ops in ((fn, [op for _, op, _ in _insns(b) if _STRIDED_INDEXED.match(op)])
                                         for fn, b in f.items()) if ops}
        assert set(users) <= {"cf_vec_gather_u16"} and all(ops == ["vlse16.v"] for ops in users.values()), (im["path"], users)
        assert users or im["prog"] in ("gemm_bench", "l2_microbench"), im["path"]
        if not users:
            continue
        ins, vlenb = _insns(f["cf_vec_gather_u16"]), int(im["profile"].split("-")[1]) // 8
        for n in (0, 1, 127, 255, 256, 257, 384, 511, 512, 513, 2048, 4096):
            for stride in (1, 31, 64, 128):
                src, dst = 0x80200000 + 2, 0x90000000
                loads, stored = _run_strided(ins, vlenb, {"a0": src, "a1": stride, "a2": n, "a3": dst})
                assert all(k <= MAX_LINES_PER_VECTOR_OP for k in loads), (im["path"], n, stride, max(loads))
                assert stored == {dst + 2 * k: src + 2 * k * stride for k in range(n)}, (im["path"], n, stride)
        checked.add((im["profile"], im["opt"]))
        if vlenb == 256:                                 # the audit sees an uncapped loop: vlmax(e16, m4) = 512 lines
            uncapped = [(a, op, t.replace(",256", ",4096") if op == "li" else t) for a, op, t in ins]
            loads, _ = _run_strided(uncapped, vlenb, {"a0": 0x80200000, "a1": 64, "a2": 2048, "a3": 0x90000000})
            assert max(loads) == 512
    assert checked == {("%s-%d" % (v, vb * 8), opt) for v in VARIANTS for vb in VLENBS for opt in OPTS}


def _upstream_erratum(op, sew, lmul, vlen):
    """MICROARCH_HW_SPEC section 3, HW-SAFE-01 upstream Ocelot errata: what guest code must not emit
    (contracts/readiness_matrix.json known_upstream_errata "forbidden").  "a": any vlseg or vlsseg load at VLEN >= 512.
    "b": vluxei / vloxei / vsuxei / vsoxei or their segment forms with index EEW < SEW and index EMUL > 1, at any VLEN.
    The strided and indexed segment forms were not measured; they stay out until a directed probe qualifies them.
    None: any other instruction.  An unknown vtype (sew None) counts as the bad one."""
    if re.match(r"^vls?seg[2-8]e\d+(ff)?\.v$", op):
        return "a" if vlen >= 512 else None
    m = re.match(r"^v[ls][uo]x(?:seg[2-8])?ei(\d+)\.v$", op)
    if m:
        ieew = int(m.group(1))
        return "b" if sew is None or (ieew < sew and Fraction(ieew, sew) * lmul > 1) else None
    return None


def _errata_in(ins, vlen):
    """[(address, mnemonic, erratum)] of one function; vtype = the last vsetvli / vsetivli before the instruction."""
    hits, sew, lmul = [], None, None
    for addr, op, text in ins:
        if op.startswith("vset"):
            m = re.search(r"\be(\d+),\s*m(f?)(\d)", text)
            sew, lmul = (int(m.group(1)), Fraction(1, int(m.group(3))) if m.group(2) else Fraction(int(m.group(3)))) \
                if m else (None, None)
        e = _upstream_erratum(op, sew, lmul, vlen)
        if e:
            hits.append((addr, op, e))
    return hits


def test_guest_code_avoids_the_upstream_vector_memory_errata(built):
    """HW-SAFE-01: guest kernels, runtime libraries and compiler lowering must not emit the shapes of either erratum."""
    for vtype, op, want in (
            ((8, 4), "vlseg2e8.v", "a"), ((16, 1), "vlseg8e16.v", "a"), ((8, 1), "vlseg2e8.v", "a"),
            ((32, 4), "vlseg2e32ff.v", "a"), ((8, 8), "vle8.v", None), ((8, 4), "vsseg2e8.v", None), ((8, 8), "vl8re8.v", None),
            ((64, 8), "vsuxei16.v", "b"), ((64, 8), "vsoxei32.v", "b"), ((32, 8), "vsuxei16.v", "b"),
            ((64, 8), "vluxei16.v", "b"), ((16, 4), "vloxei8.v", "b"), ((None, None), "vsuxei16.v", "b"),
            ((64, 4), "vsuxei16.v", None), ((32, 1), "vsuxei32.v", None), ((32, 1), "vluxei32.v", None),
            ((32, 8), "vsuxei32.v", None), ((8, 4), "vsuxei16.v", None),
            ((8, 1), "vlsseg2e8.v", "a"), ((64, 1), "vlsseg8e64.v", "a"), ((8, 1), "vssseg2e8.v", None),
            ((32, 4), "vluxseg2ei16.v", "b"), ((32, 4), "vloxseg2ei16.v", "b"), ((16, 4), "vsuxseg2ei8.v", "b"),
            ((64, 4), "vsoxseg2ei32.v", "b"), ((32, 2), "vluxseg2ei16.v", None), ((32, 4), "vsoxseg2ei32.v", None)):
        for vlen in (128, 256, 512, 1024, 2048):
            assert _upstream_erratum(op, *vtype, vlen) == (None if want == "a" and vlen < 512 else want), (vtype, op, vlen)
    listing = [(0, "vsetvli", "t0,a0,e64,m8,ta,ma"), (4, "vsuxei16.v", "v8,(a0),v24"),
               (8, "vsetivli", "zero,4,e32,m1,ta,ma"), (12, "vsuxei32.v", "v9,(a0),v8"),
               (16, "vsetvl", "zero,a0,a1"), (20, "vlseg2e8.v", "v8,(a0)")]
    assert _errata_in(listing, 512) == [(4, "vsuxei16.v", "b"), (20, "vlseg2e8.v", "a")]
    assert _errata_in(listing, 256) == [(4, "vsuxei16.v", "b")]
    for im in built["images"]:
        vlen = int(im["profile"].split("-")[1])
        funcs = _dis_functions(BUILD / im["disassembly"])
        bad = {f: hits for f, hits in ((f, _errata_in(_insns(body), vlen)) for f, body in funcs.items()) if hits}
        assert not bad, (im["path"], bad)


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
        by = {c["scenario"]: c["sw_issued"] for c in cells if c["scenario"].startswith("S")}
        assert by["S01"]["spm_ld"] > 0 and by["S02"]["spm_st"] > 0
        assert by["S03"]["spm_cp"] > 0 and by["S04"]["spm_wb"] > 0
    # software issued-op counts are never reported as hardware HPM counters (selectors not bound yet)
    assert all(c["hpm"] == "NOT_BOUND" and set(c["sw_issued"]) == set(USER_OPS) for c in cells)
    assert not any(k in c for c in cells for k in USER_OPS)
    geo = reg["spm"]["geometry"]
    if variant == "cf":  # P01: L2-T11/T18 chase under the partition, L2-T19 contention, L2-T22 break-even
        p01 = {c["ways"]: c for c in cells if c["scenario"] == "P01"}
        assert all(c["metric"] == "cycles_per_load" and c["ws_bytes"] == c08["ws_bytes"] for c in p01.values()
                   for c08 in [next(x for x in cells if x["scenario"] == "C08")])
        assert not any(p01[0]["sw_issued"].values()) and p01[0]["lifecycle"] is None  # CF-OFF: no SPM op
        for w in (1, 2, 4):
            c, lc, ct = p01[w], p01[w]["lifecycle"], p01[w]["contention"]
            assert lc["timed"] == "config+alloc+stage+compute+wb+restore"
            assert lc["bytes"] == w * geo["way_bytes"] and lc["passes"] >= 1
            # one measured region encloses every phase, allocation and release included
            phases = {k: lc[k + "_cycles"] for k in ("alloc", "stage", "compute", "wb", "restore")}
            assert sum(phases.values()) <= lc["total_cycles"], lc
            assert lc["fixed_overhead_cycles"] == phases["alloc"] + phases["stage"] + phases["wb"] + phases["restore"]
            saving = lc["normal_cycles_per_pass"] - lc["spm_cycles_per_pass"]
            if saving > 0:
                assert c["metric2"] == "break_even_passes"
                assert lc["break_even_passes"] == pytest.approx(lc["fixed_overhead_cycles"] / saving, rel=1e-2)
                assert c["value2"] == pytest.approx(lc["break_even_passes"], rel=1e-3)
            else:
                assert lc["break_even_passes"] is None and c["metric2"] == "break_even_passes_never"
            # the SPM workload really runs: stage (spm_cp), compute (spm_ld), wb (spm_wb), stress (spm_st)
            si, slots = c["sw_issued"], lc["bytes"] // geo["slot_bytes"]
            assert si["spm_cp"] >= slots and si["spm_wb"] >= slots and si["spm_st"] > 0, si
            assert si["spm_ld"] >= lc["passes"] * lc["bytes"] // 64, si  # vlenb = 64 here
            assert ct["ordering_checks"] > 0 and ct["ordering_failures"] == 0, ct
            assert min(ct["normal_alone_cycles"], ct["spm_alone_cycles"], ct["interleaved_cycles"]) > 0, ct
    c08 = next(c for c in cells if c["scenario"] == "C08")
    assert (geo["l2_ways"] - 2) * geo["way_bytes"] < c08["ws_bytes"] < geo["l2_ways"] * geo["way_bytes"]


# --------------------------------------------------------------------------------------------------
# SW-T01/T02/T05/T06/T09, OSK-012: firmware/runtime self-test on the host model
# --------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("vlenb", VLENBS)
@pytest.mark.parametrize("variant", VARIANTS)
def test_selftest_host(host_suite, reg, variant, vlenb):
    rc, out, res, last = host_suite[(variant, "cf_selftest", vlenb)]
    assert rc == 0 and last == "PASS", out[-3000:]
    secs = {r["section"]: r["pass"] for r in res if r["kind"] == "selftest"}
    assert secs and all(secs.values()), secs
    assert {"tiles", "caps", "determinism"} <= set(secs)
    if variant == "cf":
        assert {"cf_runtime", "osk012_ctx_switch", "osk012_refused_switch", "osk012_window_holes",
                "osk004_grant_generation"} <= set(secs)
        # IC-004 / OSK-004..008 at every VLEN: a foreign handle on the same absolute way and every
        # release that is not the current context's live grant are refused with EPERM
        busy = next(r for r in res if r["kind"] == "selftest_ctx_busy")
        assert busy["foreign_release"] == busy["ungranted_release"] == "EPERM", busy
        assert busy["rc_spill"] == busy["rc_retain"] == "EBUSY", busy
        grant = next(r for r in res if r["kind"] == "selftest_grant")
        assert {grant[k] for k in ("partial", "zero", "unissued", "double", "stale")} == {"EPERM"}, grant
    else:  # no SPM: no grants, no context switches, every cf_spm_* is NOT_SUPPORTED
        assert secs.get("bl_not_supported") and not any(
            r["kind"] in ("selftest_grant", "selftest_ctx_busy", "selftest_ctx_holes") for r in res), secs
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
def test_gemm_host(host_suite, reg, variant, vlenb):
    """Host oracle runs on full matrices: W1..W7 and every edge shape, whole C computed."""
    rc, out, res, last = host_suite[(variant, "gemm_bench", vlenb)]
    assert rc == 0 and last == "PASS", out[-3000:]
    g = [r for r in res if r["kind"] == "gemm"]
    ids = {r["id"] for r in g}
    assert {"W%d" % i for i in range(1, 8)} <= ids and len(ids) == 16
    want_class = expected_classification(reg, variant, vlenb * 8, True)
    for r in g:
        assert r["pass"] and r["rc"] == 0 and r["failing"] == 0 and r["nan_inf"] == 0 and r["stray_writes"] == 0, r
        assert r["policy"] == TOL_SMALL_K and r["checked"] == min(1024, r["M"] * r["N"]), r
        assert r["full"] == 1 and r["classification"] == want_class, r
        assert r["sampled_roi"] == {"M": r["M"], "N": r["N"], "K": r["K"], "divisor": 1}
        assert r["region"] == [0, r["M"], 0, r["N"]]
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
    p = {"CF_GEMM_FULL": 0}  # sampled ROIs keep this repeat-run check quick
    runs = [run_host("cf", "gemm_bench", 32, **p)[2] for _ in range(2)]
    runs += [run_host("cf", "gemm_bench", 32, CF_GEMM_MODES=1, **p)[2], run_host("bl", "gemm_bench", 32, **p)[2]]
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


def _python_gemm_check(reg, dump, M, K, N, lda_pad, ldb_pad, ldc_pad, rows=None, cols=None, roi=None):
    """FP64 reference of C[i][j] = sum_{k < K_roi} A[i][k] B[k][j] on the whole workload's generator
    indices (row * K + k, k * N + j); roi = (M_roi, N_roi, K_roi) or None for the whole matrix.  Returns
    the SW-009 verdict and the number of sentinel violations in the band right of the computed columns."""
    gen = Gen(reg, "gemm", M=M, K=K)
    ldc = N + ldc_pad
    mr, nr, kr = roi or (M, N, K)
    rows = list(range(mr)) if rows is None else rows
    cols = list(range(nr)) if cols is None else cols
    A = {i: [gen.val("A", i * K + k) for k in range(kr)] for i in rows}
    Bc = {j: [gen.val("B", k * N + j) for k in range(kr)] for j in cols}
    out, ref = [], []
    for i in rows:
        a = A[i]
        for j in cols:
            b = Bc[j]
            ref.append(math.fsum(x * y for x, y in zip(a, b)))
            out.append(f16(dump, i * ldc + j))
    band = range(nr, ldc if roi is None else min(ldc, nr + 64))
    pad_bad = sum(1 for i in rows for j in band if struct.unpack_from("<H", dump, 2 * (i * ldc + j))[0] != 0x7C01)
    return tolerance.evaluate(reg, out, ref, TOL_SMALL_K), pad_bad


# the canonical oracle stream at CF_SEED, computed with cforacle.numerics.gen_fp16 (VERIFICATION_SPEC §1):
# its first 8 GEMM / attention values, GEMM stream indices 100000..100003, and the GEMM input SHA-256 the
# guest reports for two padded / misaligned edge cases
CANONICAL_GEMM8 = (0x9DCD, 0x29BF, 0xB1DD, 0xB326, 0xAE9C, 0xB2FE, 0xB0BA, 0xB143)
CANONICAL_ATTN8 = (0xA1CD, 0x2DBF, 0xB5DD, 0xB726, 0xB29C, 0xB6FE, 0xB4BA, 0xB543)
CANONICAL_GEMM_AT_100000 = (0xAE46, 0x2DAE, 0x33A6, 0xB0B1)
CANONICAL_GEMM_INPUT_SHA = {
    "E-stride": "eed5f5278be6f562c3bf49053107c99aa3e33096fccc164ee03d7ac25d4863ec",
    "E-misalign": "b063030c176c6b0da7c3487bee2b33c12dd6f7ef964f0549d86247ec57fec4d2",
}


def _sha_hex_u16(v):
    return hashlib.sha256(struct.pack("<%dH" % len(v), *v)).hexdigest()


def _canonical_input_sha(gen, tensors):
    """guest input_sha256: SHA-256 over the concatenated hex SHA-256 of each tensor's logical elements"""
    return hashlib.sha256("".join(_sha_hex_u16([gen.bits(t, i) for i in idx]) for t, idx in tensors).encode()).hexdigest()


@pytest.mark.parametrize("variant", VARIANTS)
def test_inputs_are_the_canonical_oracle_stream(built, reg, variant):
    """VERIFICATION_SPEC §1 (approved edit): the guest's GEMM and attention inputs are the canonical oracle
    stream - one SplitMix64(seed) stream, uniform over the registry range in FP64, round-to-nearest-even
    FP16, A then B (row-major) and Q then K then V ([heads][tokens][head_dim]) - so the independent oracle
    regenerates them from the seed alone: the guest's input SHA-256 matches bit for bit for every edge case
    (strides, padding, misalignment), a sampled W3 ROI (B at stream offset M*K of the whole workload) and
    an attention configuration."""
    seed = c_int_define(SW / "apps" / "cf_app.h", "CF_SEED")
    rng = reg["numerical_tolerances"]["input_ranges"]
    (glo, ghi), (alo, ahi) = (tuple(float(x) for x in rng[k]) for k in ("gemm", "attention"))
    assert seed == 0x5EEDC0DE and (glo, ghi, alo, ahi) == (-0.25, 0.25, -0.5, 0.5)
    assert tuple(canonical_f16_bits(seed, i, glo, ghi) for i in range(8)) == CANONICAL_GEMM8
    assert tuple(canonical_f16_bits(seed, i, alo, ahi) for i in range(8)) == CANONICAL_ATTN8
    assert tuple(canonical_f16_bits(seed, 100000 + i, glo, ghi) for i in range(4)) == CANONICAL_GEMM_AT_100000
    rc, out, res, last = run_host(variant, "gemm_bench", 64, CF_GEMM_CASES=GEMM_EDGE_MASK)
    assert rc == 0 and last == "PASS", out[-2000:]
    got = {}
    for r in res:
        if r["kind"] == "gemm":
            got.setdefault(r["id"], set()).add(r["input_sha256"])
    dims = _gemm_case_dims()
    assert set(got) == set(dims) and all(len(v) == 1 for v in got.values()), got
    for cid, (M, K, N, *_pads) in dims.items():
        want = _canonical_input_sha(Gen(reg, "gemm", M=M, K=K), (("A", range(M * K)), ("B", range(K * N))))
        assert got[cid] == {want}, cid
    for cid, sha in CANONICAL_GEMM_INPUT_SHA.items():
        assert got[cid] == {sha}, cid
    # sampled (rtl_sim default) ROI: the top-left corner of the whole W3 matrices' streams
    M, K, N = header_workloads()["W3"]
    rc, out, res, last = run_host(variant, "gemm_bench", 64, CF_GEMM_CASES=1 << 2, CF_GEMM_FULL=0)
    assert rc == 0 and last == "PASS", out[-2000:]
    rec = [r for r in res if r["kind"] == "gemm" and r["id"] == "W3"]
    roi = rec[0]["sampled_roi"]
    assert rec and roi["divisor"] > 1, rec
    mr, nr, kr = roi["M"], roi["N"], roi["K"]
    want = _canonical_input_sha(Gen(reg, "gemm", M=M, K=K), (
        ("A", [i * K + k for i in range(mr) for k in range(kr)]), ("B", [k * N + j for k in range(kr) for j in range(nr)])))
    assert {r["input_sha256"] for r in rec} == {want}
    # attention A256H2: Q, K, V at stream offsets 0, n, 2n
    rc, out, res, last = run_host(variant, "attn_bench", 64, CF_ATTN_CONFIGS_MASK=4, CF_ATTN_QBLOCKS=1)
    assert rc == 0 and last == "PASS", out[-2000:]
    T, H, d = 256, 2, 128
    n = H * T * d
    want = _canonical_input_sha(Gen(reg, "attention", n=n), [(t, range(n)) for t in "QKV"])
    assert {r["input_sha256"] for r in res if r["kind"] == "attention" and r["id"] == "A256H2"} == {want}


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
    # sampled rtl_sim ROI of W3 (aspect-proportional, true strides): reference over K_roi, guard band intact
    rc, out, res, last = run_host(variant, "gemm_bench", 64, CF_GEMM_CASES=1 << 2, CF_GEMM_FULL=0, CF_DUMP_DIR=tmp_path)
    assert rc == 0 and last == "PASS", out[-2000:]
    M, K, N = header_workloads()["W3"]
    roi = next(r["sampled_roi"] for r in res if r["kind"] == "gemm")
    assert roi["divisor"] > 1
    rows = sorted(set(list(range(0, roi["M"], 5)) + [roi["M"] - 1]))
    cols = sorted(set(list(range(0, roi["N"], 23)) + [roi["N"] - 1]))
    for m in modes:
        dump = (tmp_path / ("gemm_W3_%s_C.bin" % m)).read_bytes()
        ev, band_bad = _python_gemm_check(reg, dump, M, K, N, 0, 0, 0, rows, cols, (roi["M"], roi["N"], roi["K"]))
        assert ev["verdict"] == "PASS" and ev["failing_elements"] == 0 and band_bad == 0, (m, ev, band_bad)
        guard = [struct.unpack_from("<H", dump, 2 * (roi["M"] * N + j))[0] for j in range(roi["N"] + 64)]
        assert set(guard) == {0x7C01}, "guard row below the ROI was written"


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
    # whole suites (sampled, for speed) also fail closed
    for prog in ("gemm_bench", "attn_bench"):
        for variant in VARIANTS:
            rc, out, res, last = run_host(variant, prog, 64, CF_INJECT_ERROR=1, CF_GEMM_FULL=0, CF_ATTN_QBLOCKS=4)
            assert rc == 1 and last == "FAIL", (prog, variant, out[-1500:])
            assert any(r.get("kind") == "summary" and r["pass"] == 0 for r in res)


# --------------------------------------------------------------------------------------------------
# SW-T04 / CD-012 / CD-T08: attention (unfused / FlashAttention-2) on the host model
# --------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("vlenb", VLENBS)
@pytest.mark.parametrize("variant", VARIANTS)
def test_attention_host(host_suite, reg, variant, vlenb):
    rc, out, res, last = host_suite[(variant, "attn_bench", vlenb)]
    assert rc == 0 and last == "PASS", out[-3000:]
    a = [r for r in res if r["kind"] == "attention"]
    want_class = expected_classification(reg, variant, vlenb * 8, True)
    assert all(r["full"] == 1 and r["rows_computed"] == r["T"] and r["classification"] == want_class for r in a)
    combos = {(r["id"], r["algo"], r["mode"]) for r in a}
    modes = ("RVV_BL", "RVV_CF") if variant == "cf" else ("RVV_BL",)
    assert combos == {(i, al, m) for i in ("A2048", "A4096", "A256H2")
                      for al in ("UNFUSED_ATTN", "FUSED_FLASH_ATTN") for m in modes}
    for r in a:
        assert r["pass"] and r["rc"] == 0 and r["failing"] == 0 and r["stray_writes"] == 0 and r["checked"] > 0, r
        assert r["kv_bytes_per_head"] == 2 * r["T"] * r["d"] * 2
        if r["mode"] == "RVV_CF" and r["T"] >= 2048:
            assert r["kv_bytes_per_head"] > r["normal_l2_bytes"], r  # CD-012: K/V reuse beyond remaining L2
            if r["algo"] == "FUSED_FLASH_ATTN":  # capacity-bounded pinned subset, the rest streams
                assert 0 < r["pinned_blocks"] < r["kv_blocks"] and r["bridge_slots"] > 0, r
                assert r["pinned_block_uses"] > 0 and r["streamed_block_uses"] > 0, r
        rec = cd012_receipt(r, vlenb)
        want = "canonical" if r["algo"] == "FUSED_FLASH_ATTN" else "canonical_unfused"
        assert cd012.receipt_errors(rec) == [] and cd012.credit(rec) == want, (rec, cd012.receipt_errors(rec))
    if variant == "cf":
        ex = [r for r in res if r["kind"] == "attention_blcf"]
        assert len(ex) == 6 and all(r["pass"] and r["mismatches"] == 0 and r["compared"] > 0 for r in ex)


@pytest.mark.parametrize("vlenb", VLENBS)
def test_attention_a2048_two_query_blocks(built, vlenb):
    """CD-012 rtl_sim sampling of A2048 at its minimum of two query blocks: each still processes every K/V block
    over the full T; BL streams all of them, CF pins a capacity-bounded subset in SPM and streams the remainder."""
    rc, out, res, last = run_host("cf", "attn_bench", vlenb, CF_ATTN_CONFIGS_MASK=1, CF_ATTN_QBLOCKS=2)
    assert rc == 0 and last == "PASS", out[-2000:]
    fused = {r["mode"]: r for r in res if r["kind"] == "attention" and r["algo"] == "FUSED_FLASH_ATTN"}
    assert sorted(fused) == ["RVV_BL", "RVV_CF"]
    for mode, r in fused.items():
        assert (r["id"], r["T"], r["full"], r["qblocks"]) == ("A2048", 2048, 0, 2) and r["br"] >= cd012.UKR_MR
        assert r["pinned_block_uses"] + r["streamed_block_uses"] == 2 * r["kv_blocks"] == 2 * -(-2048 // r["bc"]), r
        assert (r["pinned_blocks"] == 0) if mode == "RVV_BL" else (0 < r["pinned_blocks"] < r["kv_blocks"]), r
        rec = cd012_receipt(r, vlenb)
        assert cd012.receipt_errors(rec) == [] and cd012.credit(rec) == "scoped"
        assert cd012.receipt_errors(dict(rec, cell_id=rec["cell_id"][:-len("/subset")]))   # never the canonical row
    # one query block is no sample: K/V is never reused
    rc, out, res, last = run_host("cf", "attn_bench", vlenb, CF_ATTN_CONFIGS_MASK=1, CF_ATTN_QBLOCKS=1)
    single = [cd012_receipt(r, vlenb) for r in res if r["kind"] == "attention"]
    assert rc == 0 and len(single) == 4 and all(cd012.credit(rec) is None for rec in single)
    assert all(any("query blocks" in e for e in cd012.receipt_errors(rec)) for rec in single), single


@pytest.mark.parametrize("vlenb", (16, 64))
def test_attention_sampled_query_blocks_tagged(built, reg, vlenb):
    """rtl_sim-style query-block subset: still every K/V block, BL == CF, tagged as a subset."""
    rc, out, res, last = run_host("cf", "attn_bench", vlenb, CF_ATTN_QBLOCKS=4)
    assert rc == 0 and last == "PASS", out[-2000:]
    a = [r for r in res if r["kind"] == "attention"]
    want_class = expected_classification(reg, "cf", vlenb * 8, False)
    assert len(a) == 12
    for r in a:
        sampled = r["T"] // r["br"] > 4  # A256H2 has only 4 query blocks: complete even when "sampled"
        assert r["full"] == (0 if sampled else 1) and r["qblocks"] == 4 and r["pass"], r
        assert r["classification"] == (want_class if sampled else expected_classification(reg, "cf", vlenb * 8, True))
        assert r["rows_computed"] == (4 * r["br"] if sampled else r["T"]), r
    assert sum(1 for r in a if r["full"] == 0) == 8
    assert all(r["pass"] and r["mismatches"] == 0 for r in res if r["kind"] == "attention_blcf")


@pytest.mark.parametrize("variant", VARIANTS)
def test_attention_independent_python_oracle(built, reg, variant, tmp_path):
    rc, out, res, last = run_host(variant, "attn_bench", 64, CF_ATTN_CONFIGS_MASK=4, CF_ATTN_QBLOCKS=0,
                                  CF_DUMP_DIR=tmp_path)
    assert rc == 0 and last == "PASS", out[-2000:]
    T, H, d = 256, 2, 128
    m = re.search(r"X\(A256H2,\s*(\d+),\s*(\d+),\s*(\d+)\)", (SW / "kernels" / "cf_workloads.h").read_text())
    assert m and tuple(int(x) for x in m.groups()) == (T, H, d)
    gen = Gen(reg, "attention", n=H * T * d)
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
