"""Guest kernel / OpenSBI / driver constants against the frozen contracts (LNX-005..011, ISA-ABI §2/§5).

The kernel patch (linux/patches/linux), the OpenSBI overlay (linux/opensbi/patches) and the
/dev/cacheflex driver (linux/driver) hand-write the CSR numbers, field positions, fault
subcodes and instruction encodings they use; every one must equal contracts/generated.
"""
import json
import pathlib
import re
import subprocess

import pytest
from conftest import ROOT

GEN = ROOT / "contracts/generated"
KPATCH = ROOT / "linux/patches/linux/0001-riscv-cacheflex-core.patch"
SBI_PATCHES = ROOT / "linux/opensbi/patches"
DRIVER = ROOT / "linux/driver/cf_main.c"


def c_defines(text):
    out = {}
    for m in re.finditer(r"^#define\s+(CF_\w+)\s+(0x[0-9A-Fa-f]+|\d+)u?\b", text, re.M):
        out[m.group(1)] = int(m.group(2), 0)
    return out


def patch_file_added_lines(patch: pathlib.Path, path: str) -> str:
    """Added lines ("+" stripped) of one file's hunks inside a unified diff."""
    out, cur = [], None
    for ln in patch.read_text().splitlines():
        if ln.startswith("+++ "):
            cur = ln[4:].split("\t")[0]
            cur = cur[2:] if cur.startswith("b/") else cur
            continue
        if ln.startswith("diff --git"):
            cur = None
        if cur == path and ln.startswith("+"):
            out.append(ln[1:])
    return "\n".join(out)


@pytest.fixture(scope="module")
def isa():
    return c_defines((GEN / "cacheflex_isa.h").read_text())


@pytest.fixture(scope="module")
def kasm():
    text = patch_file_added_lines(KPATCH, "arch/riscv/include/asm/cacheflex.h")
    assert "_ASM_RISCV_CACHEFLEX_H" in text, "kernel patch lost arch/riscv/include/asm/cacheflex.h"
    return text


def test_kernel_csr_numbers_and_cause(isa, kasm):
    k = c_defines(kasm)
    for name in ("SPM_CTL", "SPM_BASE", "SPM_BOUND", "SPM_BACKING_PTR", "SPM_STATUS"):
        assert k["CF_CSR_" + name] == isa["CF_CSR_" + name], name
    assert k["CF_EXC_SPM_FAULT"] == isa["CF_CAUSE_SPM_FAULT"] == isa["CF_MEDELEG_SPM_FAULT_BIT"] == 24


def test_kernel_spm_ctl_and_status_fields(isa, kasm):
    k = c_defines(kasm)
    assert k["CF_SPM_CTL_ACTIVE_WAYS_SHIFT"] == isa["CF_SPM_CTL_ACTIVE_WAYS_SHIFT"]
    assert k["CF_SPM_CTL_OWNER_SHIFT"] == isa["CF_SPM_CTL_OWNER_ID_SHIFT"]
    assert k["CF_SPM_CTL_FAULTS_SHIFT"] == isa["CF_SPM_CTL_FAULTS_SHIFT"]
    assert re.search(r"CF_SPM_CTL_ENABLE\s+BIT_ULL\(%d\)" % isa["CF_SPM_CTL_ENABLE_SHIFT"], kasm)
    assert re.search(r"CF_SPM_CTL_PRESERVE_DEFAULT\s+BIT_ULL\(%d\)" % isa["CF_SPM_CTL_PRESERVE_DEFAULT_SHIFT"], kasm)
    assert re.search(r"CF_SPM_CTL_OWNER_MASK\s+\(0xffffULL", kasm) and isa["CF_SPM_CTL_OWNER_ID_WIDTH"] == 16
    assert re.search(r"CF_SPM_CTL_FAULTS_MASK\s+\(0xffULL", kasm) and isa["CF_SPM_CTL_FAULTS_WIDTH"] == 8
    fields = {"VLENB": ("VLENB", 0xffff), "MAX_WAYS": ("MAX_WAYS", 0xff), "ACTIVE_WAYS": ("ACTIVE_WAYS", 0xff),
              "PENDING": ("PENDING_BRIDGES", 0xff), "ISA_VER": ("ISA_VER", 0xffff)}
    for kname, (gname, mask) in fields.items():
        m = re.search(r"#define CF_SPM_STATUS_%s\(s\)\s+\(\(u32\)\((?:\(\(s\) >> (\d+)\)|\(s\)) & (0x[0-9a-f]+)\)\)"
                      % kname, kasm)
        assert m, "kernel CF_SPM_STATUS_%s accessor not found" % kname
        shift = int(m.group(1) or 0)
        assert shift == isa["CF_SPM_STATUS_%s_SHIFT" % gname], kname
        assert int(m.group(2), 16) == mask == (1 << isa["CF_SPM_STATUS_%s_WIDTH" % gname]) - 1, kname


def test_kernel_stval_layout_and_subcodes(isa, kasm):
    k = c_defines(kasm)
    assert re.search(r"CF_STVAL_SUBCODE\(t\)\s+\(\(u32\)\(\(t\) >> %d\)\)" % isa["CF_SPM_FAULT_TVAL_SUBCODE_SHIFT"], kasm)
    assert re.search(r"CF_STVAL_OP_ID\(t\)\s+\(\(u32\)\(\(\(t\) >> %d\) & 0xf\)\)" % isa["CF_SPM_FAULT_TVAL_OP_ID_SHIFT"],
                     kasm)
    assert re.search(r"CF_STVAL_OPERAND\(t\)\s+\(\(t\) & \(\(1ULL << %d\) - 1\)\)" % isa["CF_SPM_FAULT_TVAL_OPERAND_WIDTH"],
                     kasm)
    names = {"BOUNDS": "BOUNDS", "ALIGN": "ALIGN", "OWNER_DISABLED": "OWNER_DISABLED",
             "ILLEGAL_BITMAP": "ILLEGAL_BITMAP_SELECTOR", "BACKING_PMP_WRAP": "BACKING_PMP_WRAP",
             "BUS_DENIED_CORRUPT": "BUS_DENIED_CORRUPT", "CAPACITY_BUSY": "CAPACITY_BUSY",
             "BRIDGE_XLATE": "BRIDGE_XLATE"}
    for kname, gname in names.items():
        assert k["CF_FAULT_" + kname] == isa["CF_SPM_FAULT_" + gname], kname


def test_kernel_dealloc_preserve_bit(isa, kasm):
    # spm_deallocate rs1: way bitmap in [7:0], preserve flag in rs1[8] (way_operand)
    assert re.search(r"CF_SPM_DEALLOC_PRESERVE\s+BIT_ULL\(%d\)" % isa["CF_WAY_OPERAND_PRESERVE_SHIFT"], kasm)
    assert isa["CF_WAY_OPERAND_PRESERVE_WIDTH"] == 1


def test_opensbi_delegates_cause_24(isa):
    p = SBI_PATCHES / "0002-medeleg-cause24-spm-fault.patch"
    text = p.read_text()
    m = re.search(r"^\+#define CACHEFLEX_CAUSE_SPM_FAULT (\d+)$", text, re.M)
    assert m and int(m.group(1)) == isa["CF_MEDELEG_SPM_FAULT_BIT"]
    assert re.search(r"medeleg|MEDELEG", text)


def test_driver_spm_instruction_encodings(reg):
    src = DRIVER.read_text()
    ins = reg["isa"]["instructions"]
    ins = ins if isinstance(ins, list) else list(ins.values())
    by = {i["mnemonic"]: {f["name"]: f for f in i["fields"]} for i in ins if isinstance(i, dict) and "mnemonic" in i}
    found = {}
    for m in re.finditer(r'\.insn r (0x[0-9a-f]+), (\d), (\d), ([%\w\[\]]+), ([%\w\[\]]+), ([%\w\[\]]+)\\n"\s*/\* (spm_\w+) \*/',
                         src):
        found[m.group(7)] = m.groups()
    assert set(found) == {"spm_allocate", "spm_deallocate", "spm_cp", "spm_wb"}, found
    role = {"%[va]": "reg_va", "%[off]": "spm_off", "%[op]": "way_operand", "%[out]": "status_out", "x0": None}
    for mn, (opc, f3, f7, rd, rs1, rs2, _) in found.items():
        f = by[mn]
        assert int(opc, 16) == int(f["opcode"]["value"], 16), mn
        assert int(f3) == int(f["funct3"]["value"], 16), mn
        assert int(f7) == int(f["funct7"]["value"], 16), mn
        for reg_name, operand in (("rd", rd), ("rs1", rs1), ("rs2", rs2)):
            want = f[reg_name]
            r = role[operand]
            if want["kind"] in ("reserved_zero",):
                assert operand == "x0", (mn, reg_name)
            else:
                assert r is not None and want["role"].startswith(r), (mn, reg_name, operand, want["role"])


def test_driver_uses_frozen_uapi_header():
    kbuild = (ROOT / "linux/driver/Kbuild").read_text()
    src = DRIVER.read_text()
    assert '#include "cacheflex_uapi.h"' in src
    assert not (ROOT / "linux/driver/cacheflex_uapi.h").exists(), "the UAPI header must come from contracts/generated"
    bundle = (ROOT / "linux/scripts/bundle.py").read_text()
    assert 'ROOT / "contracts/generated/cacheflex_uapi.h"' in bundle
    for cmd in ("QUERY_CAPS", "ALLOC", "COPY_IN", "COPY_OUT", "FENCE", "RELEASE", "STATUS"):
        assert "case CF_IOC_%s" % cmd in src, cmd
    assert "-Werror" in kbuild


def test_patch_headers_and_scope():
    """Each project patch carries a description and only touches the files it claims."""
    allowed = {"linux/patches/linux": ("arch/riscv/",),
               "linux/opensbi/patches": ("lib/sbi/", "lib/utils/", "include/sbi/", "platform/generic/")}
    n = 0
    for d, prefixes in allowed.items():
        for p in sorted((ROOT / d).glob("*.patch")):
            n += 1
            text = p.read_text()
            head = text.split("\ndiff --git", 1)[0]
            assert len(head.strip().splitlines()) >= 3, "%s: no description header" % p.name
            files = re.findall(r"^\+\+\+ b/(\S+)", text, re.M)
            assert files, p.name
            for f in files:
                assert f.startswith(prefixes), "%s touches %s" % (p.name, f)
    assert n >= 4


def test_sources_lock_matches_firemarshal_gitlinks():
    lock = json.loads((ROOT / "linux/sources.lock.json").read_text())
    for k in ("chipyard", "firemarshal", "buildroot"):
        assert re.fullmatch(r"[0-9a-f]{40}", lock[k]), k
    for name, ent in lock["sources"].items():
        assert re.fullmatch(r"[0-9a-f]{40}", ent["sha"]), name
    cy = ROOT / "3rdparty/chipyard"
    fm = cy / "software/firemarshal"
    if not (fm / ".git").exists():
        pytest.skip("3rdparty/chipyard/software/firemarshal not checked out")

    def gitlink(sup, path, rev="HEAD"):
        out = subprocess.run(["git", "ls-tree", rev, path], cwd=sup, capture_output=True, text=True).stdout
        m = re.match(r"160000 commit ([0-9a-f]{40})\t", out)
        return m.group(1) if m else None

    # RTL changes may move Chipyard past the locked commit; both must carry the locked FireMarshal
    assert gitlink(cy, "software/firemarshal", lock["chipyard"]) == lock["firemarshal"]
    assert gitlink(cy, "software/firemarshal") == lock["firemarshal"]
    assert gitlink(fm, "boards/default/distros/br/buildroot") == lock["buildroot"]
    for name, ent in lock["sources"].items():
        sup, path = ent["gitlink_path"].split(":")
        assert gitlink(ROOT / sup, path) == ent["sha"], name


def test_ocelot_sfence_erratum_is_pinned_and_complete():
    """0002: the pinned kernel issues no address sfence.vma (Ocelot NBDTLB tlb.scala:339 asserts on them)."""
    cfg = (ROOT / "linux/kernel/config").read_text()
    assert "CONFIG_RISCV_ERRATA_OCELOT_SFENCE_ADDR=y" in cfg.splitlines()
    assert "# CONFIG_SMP is not set" in cfg.splitlines()     # SMP would add SBI remote address fences
    p = ROOT / "linux/patches/linux/0002-riscv-ocelot-sfence-addr-errata.patch"
    tlb = patch_file_added_lines(p, "arch/riscv/include/asm/tlbflush.h")
    assert tlb.count("IS_ENABLED(CONFIG_RISCV_ERRATA_OCELOT_SFENCE_ADDR)") == 2
    assert "local_flush_tlb_all();" in tlb and "local_flush_tlb_all_asid(asid);" in tlb
    # the boot line names the erratum the way bundle.py's manifest and make_receipts' LNX-T01 check expect
    line = patch_file_added_lines(p, "arch/riscv/kernel/cacheflex.c")
    assert "cacheflex: errata ocelot_sfence_addr: " in line


def test_ocelot_sc_fail_count_erratum_is_pinned_and_complete():
    """0004: every trap return ends with a failed SC to a second address, so the Ocelot BOOM L1D
    failed-SC debug count (dcache.scala:704) never accumulates on restore_all's clearing SC."""
    cfg = (ROOT / "linux/kernel/config").read_text()
    assert "CONFIG_RISCV_ERRATA_OCELOT_SC_FAIL_COUNT=y" in cfg.splitlines()
    p = ROOT / "linux/patches/linux/0004-riscv-ocelot-sc-fail-count-errata.patch"
    entry = patch_file_added_lines(p, "arch/riscv/kernel/entry.S")
    assert "#ifdef CONFIG_RISCV_ERRATA_OCELOT_SC_FAIL_COUNT" in entry
    # AMOs take no offset: the second SC's address is formed in t0, which restore_all reloads
    assert "addi t0, sp, PT_STATUS" in entry and "REG_SC x0, a0, (t0)" in entry
    body = p.read_text().split("\ndiff --git a/arch/riscv/kernel/entry.S", 1)[1]
    assert body.index(" \tREG_SC x0, a2, PT_EPC(sp)") < body.index("+\tREG_SC x0, a0, (t0)")
    line = patch_file_added_lines(p, "arch/riscv/kernel/cacheflex.c")
    assert "cacheflex: errata ocelot_sc_fail_count: " in line


def test_reserved_memory_scan_precedes_top_down_allocations():
    """0003: memblock is bottom-up from paging_init() until /reserved-memory is registered, so the
    dram_layout no-map regions at the top of RAM (MAILBOX) cannot be taken first."""
    p = ROOT / "linux/patches/linux/0003-riscv-reserved-memory-before-top-down-allocations.patch"
    text = p.read_text()
    assert re.findall(r"^\+\+\+ b/(\S+)", text, re.M) == ["arch/riscv/kernel/setup.c"]
    body = text.split("\ndiff --git", 1)[1]
    on = body.index("+\tmemblock_set_bottom_up(true);")
    assert on < body.index(" \tpaging_init();") < body.index(" \tearly_init_fdt_scan_reserved_mem();") \
        < body.index("+\tmemblock_set_bottom_up(false);") < body.index(" \tmisc_mem_init();")
    # the regions the patch must protect are the ones the DTB reserves and LNX-T01 checks in /proc/iomem
    reg = json.loads((ROOT / "contracts/interface_registry.json").read_text())
    names = {r["name"] for r in reg["memory_map"]["dram_layout"]}
    assert {"CF_SPILL_BACKING", "HOST_SHARED", "RUN_PARAMS", "MAILBOX"} <= names
    mr = (ROOT / "experiments/phase3_linux/scripts/make_receipts.py").read_text()
    assert 'RESERVED_REGIONS = ("CF_SPILL_BACKING", "HOST_SHARED", "RUN_PARAMS", "MAILBOX")' in mr
    dtsi = (ROOT / "linux/dts/cacheflex-linux-bl.dtsi").read_text() + (ROOT / "linux/scripts/mkdtb.py").read_text()
    assert "no-map" in dtsi
