"""Shared helpers for the tests/host suite (U50 host library + CLI, U50_FPGA_HOST_SPEC sections 3-4).

Builds host/ once per pytest process into a scratch BUILD_DIR, runs the u50-* tools against the
register-accurate mock backend (and the fail-closed xrt backend), validates every receipt against
RESULT_SCHEMA (contracts/cfcontracts validate_receipt + minischema), and writes guest fixtures:
FW-MANIFEST-1 manifests, RV64 ELF images carrying the IC-001 .cacheflex.abi stamp, CFMG scripted mock
guests, Linux boot bundles and xclbin / .bit headers.  Every constant comes from the registry or the
generated headers; nothing is duplicated by hand.  Kept out of conftest.py so the repository-level
`from conftest import ...` users are never shadowed.
"""

import atexit
import hashlib
import json
import os
import pathlib
import re
import shutil
import struct
import subprocess
import sys
import tempfile

REPO_ROOT = pathlib.Path(__file__).resolve().parents[2]
CONTRACTS = REPO_ROOT / "contracts"
GENERATED = CONTRACTS / "generated"
if str(CONTRACTS) not in sys.path:
    sys.path.insert(0, str(CONTRACTS))

from cfcontracts import minischema  # noqa: E402
from cfcontracts.receipt import validate_receipt  # noqa: E402

REG = json.loads((CONTRACTS / "interface_registry.json").read_text(encoding="utf-8"))
SCHEMA = json.loads((GENERATED / "result_receipt.schema.json").read_text(encoding="utf-8"))
TOOLS = ("info", "load", "run", "dump", "reset", "bench")
EXIT = {"PASS": 0, "FAIL": 1, "BLOCKED": 2, "NOT_RUN": 2, "UNSUPPORTED": 2}

_DEFINE = re.compile(r"^#define\s+(CF_\w+)\s+\(?\s*(0x[0-9A-Fa-f]+|\d+)(?:u|ull|ul)?\s*\)?\s*(?:/\*.*)?$")
_SHIFT = re.compile(r"^#define\s+(CF_\w+)\s+\(1u << (\d+)\)\s*(?:/\*.*)?$")


def _defines():
    out = {}
    for h in ("cacheflex_host_regs.h", "cacheflex_memmap.h", "cacheflex_profiles.h", "cacheflex_isa.h",
              "cacheflex_runtime.h"):
        for line in (GENERATED / h).read_text(encoding="utf-8").splitlines():
            m = _DEFINE.match(line)
            if m:
                out[m.group(1)] = int(m.group(2), 0)
            m = _SHIFT.match(line)
            if m:
                out[m.group(1)] = 1 << int(m.group(2))
    return out


C = _defines()
PROFILES = {p["id"]: p for p in REG["hardware_profiles"]["profiles"]}
for _p in PROFILES.values():
    _p["code_int"] = int(_p["code"], 16)
HREGS = {r["name"]: int(r["offset"], 16) for r in REG["host_registers"]["registers"]}
MM = {k[len("CF_MM_"):]: v for k, v in C.items() if k.startswith("CF_MM_")}
SCHEMA_VERSION = REG["result_schema"]["version"]
PROJECT_ABI = "%d.%d.0" % (REG["versions"]["project_abi_version"]["major"], REG["versions"]["project_abi_version"]["minor"])
SPM_ISA_PACKED = REG["versions"]["spm_isa_version"]["packed"]
MAILBOX_LOG_RING = MM["MAILBOX_BASE"] + 0x1000
PID1_MARKER = "CACHEFLEX_PID1_READY"
IMG_GPA = MM["LOAD_REGION_BASE"]
IN_GPA = MM["LOAD_REGION_BASE"] + 0x100000
RES_GPA = MM["HOST_SHARED_BASE"]


def profile(vlen, cf):
    for p in PROFILES.values():
        if p["vlen_bits"] == vlen and (p["mode"] == "CF") == bool(cf):
            return p
    raise KeyError((vlen, cf))


# ---------------------------------------------------------------------------- build
_BUILD = {}


def build():
    """make -C host into a scratch BUILD_DIR once per process; returns {'bin': Path, 'log': str}."""
    if _BUILD:
        if _BUILD.get("error"):
            raise RuntimeError(_BUILD["error"])
        return _BUILD
    base = os.environ.get("TMPDIR") or None
    bdir = pathlib.Path(tempfile.mkdtemp(prefix="u50_host_build.", dir=base))
    atexit.register(shutil.rmtree, str(bdir), True)
    jobs = os.environ.get("CF_JOBS", "4")
    r = subprocess.run(["make", "-C", str(REPO_ROOT / "host"), "-j%s" % jobs, "BUILD_DIR=%s" % bdir, "all"],
                       capture_output=True, text=True)
    if r.returncode != 0:
        _BUILD["error"] = "host build failed (exit %d)\n%s\n%s" % (r.returncode, r.stdout[-4000:], r.stderr[-4000:])
        raise RuntimeError(_BUILD["error"])
    _BUILD.update(bin=bdir / "bin", dir=bdir, log=r.stdout)
    return _BUILD


def tool_path(tool):
    return build()["bin"] / ("u50-%s" % tool)


# ---------------------------------------------------------------------------- receipts
def check_receipt(r, environment=None):
    """RESULT_SCHEMA validity plus the host's honesty invariants; returns r."""
    errs = validate_receipt(r, expected_environment=environment)
    errs += ["schema: %s" % e for e in minischema.errors(SCHEMA, r)]
    assert errs == [], "receipt rejected:\n  " + "\n  ".join(errs) + "\n" + json.dumps(r, indent=1)[:3000]
    host = r["host"]
    assert host["tool"].startswith("u50-") and host["selector"]
    if host["backend"] == "mock":
        # the mock is a register/DMA protocol model: a build_only bring-up diagnostic, never hardware evidence
        assert r["environment"] == "build_only" and r["runtime_mode"] == "none"
        assert r["classification"] == "DIAGNOSTIC_BRINGUP"
        assert host["runtime_mode_requested"] in ("none", "bare_metal", "linux_guest")
        assert r["status"] != "PASS"
        assert all(v is None for k, v in r["measurements"].items() if k != "repetition_index")
        if r["status"] == "BLOCKED" and host["outcome"] == "OK":
            assert [b["reason"] for b in r["blockers"]] == ["mock_device_only"]
    if host["backend"] == "xrt" and host["outcome"] in ("BLOCKED", "NODEV"):
        # a physical board command without hardware
        assert r["status"] == "BLOCKED" and r["blockers"][0]["reason"] == "mock_device_only"
    if r["status"] == "PASS":
        assert r["correctness"]["verdict"] == "PASS"
    if r["status"] in ("BLOCKED", "UNSUPPORTED"):
        assert r["blockers"], "BLOCKED / UNSUPPORTED receipts must say why"
    assert r["execution"]["exit_code"] in (0, 1, 2, 130)
    # a non-PASS receipt can never be relabelled into a PASS
    if r["status"] != "PASS":
        assert validate_receipt(dict(r, status="PASS")), "relabelled receipt accepted as PASS"
    return r


class Result:
    def __init__(self, proc, receipts):
        self.code = proc.returncode
        self.stdout = proc.stdout
        self.stderr = proc.stderr
        self.receipts = receipts

    @property
    def r(self):
        assert isinstance(self.receipts, dict), "expected one receipt"
        return self.receipts

    @property
    def rs(self):
        assert isinstance(self.receipts, list), "expected a receipt array"
        return self.receipts

    def __repr__(self):
        return "Result(code=%s, stderr=%r)" % (self.code, self.stderr[-800:])


def tool_env(tmp_path, extra=None):
    env = dict(os.environ)
    env.pop("U50_DEVICE", None)
    env.pop("XCL_EMULATION_MODE", None)
    lock = pathlib.Path(tmp_path) / "locks"
    lock.mkdir(exist_ok=True)
    env["U50_LOCK_DIR"] = str(lock)
    env["CF_ROOT"] = str(REPO_ROOT)
    if extra:
        env.update(extra)
    return env


def run(tool, *args, tmp_path, env=None, timeout=120, environment=None, expect=None, validate=True):
    """Run u50-<tool>; parse + validate its receipt(s); optionally assert the exit code."""
    cmd = [str(tool_path(tool))] + [str(a) for a in args]
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, env=tool_env(tmp_path, env),
                          cwd=str(tmp_path))
    receipts = None
    if proc.stdout.strip():
        receipts = json.loads(proc.stdout)
    res = Result(proc, receipts)
    if expect is not None:
        assert proc.returncode == expect, "%s exit %d (want %d)\nstderr: %s\nstdout: %s" % (
            " ".join(cmd), proc.returncode, expect, proc.stderr[-2000:], proc.stdout[-3000:])
    if validate and receipts is not None:
        for r in receipts if isinstance(receipts, list) else [receipts]:
            check_receipt(r, environment)
            assert r["execution"]["exit_code"] == proc.returncode or proc.returncode == 130
    return res


def blockers_text(r):
    return " | ".join(json.dumps(b) for b in r["blockers"])


# ---------------------------------------------------------------------------- guest fixtures
MG = {"NOP": 0, "XOR_COPY": 1, "TRAP": 2, "HANG": 3, "CONSOLE": 4, "AXI_ERROR": 5, "SPM_FAULT": 6,
      "SELFCHECK_FAIL": 7, "HANDOFF": 8}
MG_USE_SPM, MG_THEN_HANG, MG_ENABLE_SPM, MG_NO_TELEMETRY, MG_TRANSIENT_SPM = 1, 2, 4, 8, 16


def cfmg(op, flags=0, vlen=0, in_gpa=0, in_size=0, work=0, arg=0, profile_code=0, aux=0, text=b"", size=4096):
    """CFMG scripted mock guest (host/include/u50_mock_guest.h)."""
    if text:
        aux = len(text)
    hdr = struct.pack("<IHHIIQQQIIQII", 0x474D4643, 1, MG[op], flags, vlen, in_gpa, in_size, work, arg, profile_code,
                      aux, 64 if text else 0, 0)
    assert len(hdr) == 64
    body = hdr + text
    assert len(body) <= size
    return body + b"\0" * (size - len(body))


def abi_stamp(vlen, profile_code, spm, source_sha, build_id, schema=SCHEMA_VERSION, abi=None, magic=None):
    """IC-001 cf_abi_stamp_t (112 bytes)."""
    abi = C["CF_PROJECT_ABI_VERSION"] if abi is None else abi
    magic = C["CF_ABI_STAMP_MAGIC"] if magic is None else magic
    return struct.pack("<6I40s32s16s", magic, 1, abi, spm, profile_code, vlen, source_sha.encode(),
                       build_id.encode(), schema.encode())


def elf64_riscv(entry, segments, stamp=None, machine=243):
    """Minimal ELF64 LE ET_EXEC: segments = [(paddr, filedata, memsz, flags 'RWX')]; optional ABI stamp."""
    shstr = b"\0.cacheflex.abi\0.shstrtab\0"
    nph = len(segments)
    off = 64 + 56 * nph
    blobs, phdrs = [], []
    for paddr, data, memsz, perms in segments:
        off = (off + 4095) & ~4095
        pf = (4 if "R" in perms else 0) | (2 if "W" in perms else 0) | (1 if "X" in perms else 0)
        phdrs.append(struct.pack("<IIQQQQQQ", 1, pf, off, paddr, paddr, len(data), memsz, 4096))
        blobs.append((off, data))
        off += len(data)
    stamp_off = off
    off += len(stamp or b"")
    str_off = off
    off += len(shstr)
    off = (off + 7) & ~7
    sh_off = off
    shdrs = [b"\0" * 64]
    if stamp is not None:
        shdrs.append(struct.pack("<IIQQQQIIQQ", 1, 1, 2, 0, stamp_off, len(stamp), 0, 0, 8, 0))
    shdrs.append(struct.pack("<IIQQQQIIQQ", 16, 3, 0, 0, str_off, len(shstr), 0, 0, 1, 0))
    ehdr = struct.pack("<4sBBBBB7sHHIQQQIHHHHHH", b"\x7fELF", 2, 1, 1, 0, 0, b"\0" * 7, 2, machine, 1, entry, 64,
                       sh_off, 0, 64, 56, nph, 64, len(shdrs), len(shdrs) - 1)
    img = bytearray(ehdr + b"".join(phdrs))
    for o, data in blobs:
        img += b"\0" * (o - len(img))
        img += data
    img += stamp or b""
    img += shstr
    img += b"\0" * (sh_off - len(img))
    img += b"".join(shdrs)
    return bytes(img)


def sha256(b):
    return hashlib.sha256(b).hexdigest()


def seg_sha(data, memsz):
    return sha256(data + b"\0" * (memsz - len(data)))


def hx(v):
    return "0x%x" % v


class Guest:
    """A bare-metal guest: ELF + FW-MANIFEST-1 manifest (written to dir)."""

    def __init__(self, path, elf, manifest):
        self.dir = path
        self.elf_path = path / "guest.elf"
        self.manifest_path = path / "guest.json"
        self.elf = elf
        self.manifest = manifest

    def args(self):
        return ["--elf", self.elf_path, "--manifest", self.manifest_path]


def make_guest(dir_, vlen=512, cf=True, text=None, data=b"cacheflex-data", stamp_kw=None, manifest_kw=None,
               elf_kw=None, no_stamp=False, name="guest"):
    """Bare-metal guest for profile (vlen, cf); text is the CFMG program at the entry PC."""
    p = profile(vlen, cf)
    d = pathlib.Path(dir_) / name
    d.mkdir(parents=True, exist_ok=True)
    text = text if text is not None else cfmg("NOP", work=2000)
    src, bid = "0123456789abcdef0123456789abcdef01234567", "host-test-1"
    spm = int(SPM_ISA_PACKED, 16) if cf else 0
    text_gpa, data_gpa = IMG_GPA, IMG_GPA + 0x1000 * ((len(text) + 4095) // 4096)
    data_mem = 0x2000
    segs = [(text_gpa, text, len(text), "RX"), (data_gpa, data, data_mem, "RW")]
    skw = dict(vlen=vlen, profile_code=p["code_int"], spm=spm, source_sha=src, build_id=bid)
    skw.update(stamp_kw or {})
    st = abi_stamp(**skw)
    elf = elf64_riscv(text_gpa, segs, None if no_stamp else st, **(elf_kw or {}))
    m = {
        "magic": REG["image_manifest"]["magic"],
        "manifest_version": REG["image_manifest"]["manifest_version"],
        "isa_class": "RV64-LE",
        "isa_string": "rv64imafdv",
        "vlen_bits": vlen,
        "spm_isa_version": "0x%04x" % spm,
        "project_abi_version": PROJECT_ABI,
        "hardware_profile_id": p["id"],
        "boot_mode": "bare_metal",
        "entry_pc": hx(text_gpa),
        "segments": [{"name": n, "gpa": hx(g), "size": hx(ms), "perms": pr, "sha256": seg_sha(b, ms)}
                     for n, (g, b, ms, pr) in zip(("text", "data"), segs)],
        "stack": {"base": hx(MM["LOAD_REGION_BASE"] + 0x0D000000), "size": "0x10000"},
        "bss": {"base": hx(data_gpa + data_mem), "size": "0x1000"},
        "trap_vector": hx(text_gpa + 0x40),
        "mailbox": {"gpa": hx(MM["MAILBOX_BASE"]), "size": hx(MM["MAILBOX_SIZE"])},
        "image_sha256": sha256(elf),
        "source_sha": src,
        "build_id": bid,
        "schema_version": SCHEMA_VERSION,
    }
    m.update(manifest_kw or {})
    g = Guest(d, elf, m)
    g.elf_path.write_bytes(elf)
    g.manifest_path.write_text(json.dumps(m, indent=1))
    return g


def boot_console(marker=PID1_MARKER, panic=False, version="6.6.0-cacheflex"):
    lines = ["OpenSBI v1.4", "Platform Name: cacheflex-u50", "Boot HART ISA: rv64imafdcv",
             "[    0.000000] Linux version %s (riscv64) #1 SMP" % version,
             "[    0.000000] Machine model: CacheFlex U50"]
    if panic:
        lines.append("[    1.234567] Kernel panic - not syncing: VFS: Unable to mount root fs")
    else:
        lines += ["[    1.000000] Run /init as init process", marker]
    return ("\n".join(lines) + "\n").encode()


class LinuxBundle:
    def __init__(self, path, manifest, files):
        self.dir = path
        self.manifest_path = path / "linux.json"
        self.manifest = manifest
        self.files = files

    def args(self):
        return ["--linux-manifest", self.manifest_path]


def make_linux_bundle(dir_, boot_mode="linux_cf_enabled", vlen=512, cf=None, console=None, flags=0, work=0,
                      manifest_kw=None, tamper=None, name="linux"):
    """OpenSBI + Image + initramfs + DTB staged per MEM-MAP-1; OpenSBI is a CFMG console program on the mock."""
    cf = (boot_mode != "linux_bl") if cf is None else cf
    p = profile(vlen, cf)
    d = pathlib.Path(dir_) / name
    d.mkdir(parents=True, exist_ok=True)
    text = boot_console() if console is None else console
    files = {
        "opensbi": ("fw_jump.bin", cfmg("CONSOLE", flags=flags, text=text, work=work,
                                        size=max(0x2000, (64 + len(text) + 4095) & ~4095))),
        "kernel": ("Image", (b"MZ\0\0RISCV\0" + bytes(range(256)) * 32)[:8192]),
        "initramfs": ("initramfs.cpio", b"070701" + b"\0" * 4090),
        "dtb": ("cacheflex.dtb", b"\xd0\x0d\xfe\xed" + b"\0" * 4092),
    }
    bases = {"opensbi": "LINUX_OPENSBI_BASE", "kernel": "LINUX_KERNEL_BASE", "initramfs": "LINUX_INITRAMFS_BASE",
             "dtb": "LINUX_DTB_BASE"}
    perms = {"opensbi": "RX", "kernel": "RWX", "initramfs": "R", "dtb": "R"}
    for k, (fn, data) in files.items():
        (d / fn).write_bytes(data)
    shas = {k: sha256(data) for k, (fn, data) in files.items()}
    spm = int(SPM_ISA_PACKED, 16) if cf else 0
    m = {
        "magic": REG["image_manifest"]["magic"],
        "manifest_version": REG["image_manifest"]["manifest_version"],
        "isa_class": "RV64-LE",
        "isa_string": "rv64imafdcv",
        "vlen_bits": vlen,
        "spm_isa_version": "0x%04x" % spm,
        "project_abi_version": PROJECT_ABI,
        "hardware_profile_id": p["id"],
        "boot_mode": boot_mode,
        "entry_pc": hx(MM["LINUX_OPENSBI_BASE"]),
        "segments": [{"name": k, "gpa": hx(MM[bases[k]]), "size": hx(len(data)), "perms": perms[k],
                      "sha256": shas[k], "file": fn} for k, (fn, data) in files.items()],
        "stack": {"base": hx(MM["LINUX_INITRAMFS_BASE"] + MM["LINUX_INITRAMFS_SIZE"] - 0x10000), "size": "0x10000"},
        "bss": {"base": hx(MM["LINUX_KERNEL_BASE"] + 0x01000000), "size": "0x1000"},
        "trap_vector": hx(MM["LINUX_OPENSBI_BASE"] + 0x40),
        "mailbox": {"gpa": hx(MM["MAILBOX_BASE"]), "size": hx(MM["MAILBOX_SIZE"])},
        "image_sha256": shas["kernel"],
        "source_sha": "89abcdef0123456789abcdef0123456789abcdef",
        "build_id": "linux-test-1",
        "schema_version": SCHEMA_VERSION,
        "opensbi_sha256": shas["opensbi"],
        "kernel_image_sha256": shas["kernel"],
        "dtb_sha256": shas["dtb"],
        "initramfs_sha256": shas["initramfs"],
    }
    m.update(manifest_kw or {})
    if tamper:
        fn = files[tamper][0]
        (d / fn).write_bytes(b"X" + files[tamper][1][1:])
    b = LinuxBundle(d, m, files)
    b.manifest_path.write_text(json.dumps(m, indent=1))
    return b


def xclbin(path, platform, size=1024):
    """xclbin2 header with the platform VBNV at offset 352 (what u50_program inspects)."""
    b = bytearray(size)
    b[0:8] = b"xclbin2\0"
    vb = platform.encode()
    b[352:352 + len(vb)] = vb
    pathlib.Path(path).write_bytes(bytes(b))
    return path


def bitfile(path, part):
    """Vivado .bit header with design ('a') and part ('b') fields."""
    def field(tag, s):
        v = s.encode() + b"\0"
        return tag + struct.pack(">H", len(v)) + v
    b = bytes([0x00, 0x09, 0x0F, 0xF0, 0x0F, 0xF0, 0x0F, 0xF0, 0x0F, 0xF0, 0x00, 0x00, 0x01])
    b += field(b"a", "cacheflex;UserID=0XFFFFFFFF") + field(b"b", part) + field(b"c", "2026/12/18")
    b += field(b"d", "12:00:00") + b"e" + struct.pack(">I", 16) + b"\xff" * 16
    pathlib.Path(path).write_bytes(b)
    return path


def write(path, data):
    pathlib.Path(path).write_bytes(data)
    return path


def xor_expected(data, key):
    k = struct.pack("<I", key)
    return bytes(b ^ k[i & 3] for i, b in enumerate(data))
