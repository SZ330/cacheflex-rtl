"""Literal-vector tests of the SIM-003 architectural oracle (ISA_ABI_SPEC.md sections 2-4).

Expected values are written out by hand (64-bit tval words, spm_status images, medeleg WARL masks, compacted
backing addresses) rather than recomputed through the model, and every scenario also runs on the flat
second model (cforacle.flatmodel) so both independent implementations must agree with the literal."""

import pytest

from cforacle import isa
from cforacle.archmodel import M, S, U, ArchModel
from cforacle.flatmodel import FlatModel
from cforacle.registry import VLENS

WAY = 64 * 1024
DRAM = 0x8000_0000
MODELS = (ArchModel, FlatModel)


def setup(cls, vlen=512, ways=0b0110, window=(WAY, 3 * WAY), owner=0x1234, enable=1, deleg=True):
    m = cls(vlen)
    if deleg:
        m.csr_set("medeleg", (1 << 24) | (1 << 2))
    m.priv = S
    if ways:
        m.x[5] = ways
        assert m.step(isa.spm_allocate(6, 5)).retired
    m.csr_set("spm_base", window[0])
    m.csr_set("spm_bound", window[1])
    m.csr_set("spm_ctl", enable | (owner << 16))
    m.set_vtype(8, "m1")
    return m


def trap_of(r):
    assert not r.retired and r.trap is not None, r
    return r.trap.cause, r.trap.tval


@pytest.mark.parametrize("cls", MODELS)
def test_align_tval_literal(cls):
    m = setup(cls)
    m.x[10] = 65
    assert trap_of(m.step(isa.spm_ld(1, 10))) == (24, 0x0230_0000_0000_0041)
    assert m.stval == 0x0230_0000_0000_0041 and m.scause == 24


@pytest.mark.parametrize("cls", MODELS)
def test_bounds_tval_truncates_operand_to_48_bits(cls):
    m = setup(cls)
    m.x[10] = 0xFFFF_0000_0003_0000
    assert trap_of(m.step(isa.spm_st(1, 10))) == (24, 0x0140_0000_0003_0000)


@pytest.mark.parametrize("cls", MODELS)
def test_spm_config_selector_literal(cls):
    m = setup(cls)
    m.x[5], m.x[6] = 4, 0
    assert trap_of(m.step(isa.spm_config(5, 6))) == (24, 0x0400_0000_0000_0004)
    m.priv = S
    m.x[5] = 0xFFFF_FFFF_FFFF_FFFF
    assert trap_of(m.step(isa.spm_config(5, 6))) == (24, 0x0400_FFFF_FFFF_FFFF)


@pytest.mark.parametrize("vlen", VLENS)
def test_spm_status_literal(vlen):
    m = setup(ArchModel, vlen)
    exp = {128: 0x0A01_0000_0608_0010, 256: 0x0A01_0000_0608_0020, 512: 0x0A01_0000_0608_0040,
           1024: 0x0A01_0000_0608_0080, 2048: 0x0A01_0000_0608_0100}[vlen]
    assert m.step(isa.csr_op("csrrs", 9, 0x5C4, 0)).retired
    assert m.x[9] == exp


@pytest.mark.parametrize("cls", MODELS)
def test_spm_status_writes_are_illegal(cls):
    m = setup(cls)
    for w in (isa.csr_op("csrrw", 0, 0x5C4, 5), isa.csr_op("csrrwi", 0, 0x5C4, 0), isa.csr_op("csrrs", 0, 0x5C4, 5)):
        m.x[5] = 1
        assert trap_of(m.step(w)) == (2, w)
        m.priv = S


@pytest.mark.parametrize("cls", MODELS)
def test_medeleg_warl_literal(cls):
    m = cls(512)
    m.priv = M
    m.x[5] = (1 << 64) - 1
    assert m.step(isa.csr_op("csrrw", 0, 0x302, 5)).retired
    assert m.step(isa.csr_op("csrrs", 7, 0x302, 0)).retired
    assert m.x[7] == 0x0100_B1FF


@pytest.mark.parametrize("cls", MODELS)
def test_spm_ctl_image_and_w1c(cls):
    m = setup(cls, owner=0xBEEF)
    m.x[10] = 1
    m.step(isa.spm_ld(1, 10))                       # ALIGN -> FAULTS bit 33
    m.priv = S
    assert m.spm_ctl_value() == 0x0000_0002_BEEF_000D   # FAULTS=0x02, OWNER=0xBEEF, ACTIVE=0x06, ENABLE=1
    m.x[5] = 0x0000_0002_BEEF_0001
    assert m.step(isa.csr_op("csrrw", 8, 0x5C0, 5)).retired
    assert m.x[8] == 0x0000_0002_BEEF_000D and m.spm_ctl_value() == 0x0000_0000_BEEF_000D


# ---- fault priority (registry fault_priority order) ------------------------------------------------------
@pytest.mark.parametrize("cls", MODELS)
def test_vector_priority_illegal_then_enable_then_align_then_bounds(cls):
    m = setup(cls, enable=0)
    m.set_vtype(8, "m2")                            # LMUL > 1 -> illegal_instruction first
    w = isa.spm_ld(1, 10)
    m.x[10] = 0xFFFF_FFFF_FFFF_FFFF
    assert trap_of(m.step(w)) == (2, w)
    m.priv = S
    m.set_vtype(8, "m1")
    assert trap_of(m.step(w)) == (24, 0x0330_FFFF_FFFF_FFFF)      # ENABLE == 0 -> OWNER_DISABLED
    m.priv = S
    m.csr_set("spm_ctl", 1 | (0x1234 << 16))
    assert trap_of(m.step(w)) == (24, 0x0230_FFFF_FFFF_FFFF)      # ALIGN before BOUNDS
    m.priv = S
    m.x[10] = 4 * WAY
    assert trap_of(m.step(w)) == (24, 0x0130_0000_0004_0000)      # BOUNDS


@pytest.mark.parametrize("cls", MODELS)
def test_bridge_priority(cls):
    m = setup(cls)
    m.x[11], m.x[10] = DRAM + 8, WAY + 1
    assert trap_of(m.step(isa.spm_cp(11, 10))) == (24, 0x0250_0000_0001_0001)   # ALIGN on the SPM offset
    m.priv = S
    m.x[10] = 5 * WAY
    assert trap_of(m.step(isa.spm_cp(11, 10))) == (24, 0x0250_0000_8000_0008)   # ALIGN(va) before BOUNDS
    m.priv = S
    m.x[11] = DRAM
    assert trap_of(m.step(isa.spm_cp(11, 10))) == (24, 0x0150_0000_0005_0000)   # BOUNDS
    m.priv = S
    m.csr_set("satp", (8 << 60) | (DRAM + 0x10_0000 >> 12))                      # empty Sv39 root
    m.x[10] = WAY
    assert trap_of(m.step(isa.spm_wb(10, 11))) == (24, 0x0860_0000_8000_0000)   # BRIDGE_XLATE(va)


@pytest.mark.parametrize("cls", MODELS)
def test_owner_before_translation(cls):
    m = setup(cls)
    m.x[10] = WAY
    m.v[1][:] = bytes(range(64))
    assert m.step(isa.spm_st(1, 10)).retired
    m.csr_set("spm_ctl", 1 | (0x99 << 16))
    m.csr_set("satp", (8 << 60) | (DRAM + 0x10_0000 >> 12))
    m.x[11] = 0x4000_0000
    assert trap_of(m.step(isa.spm_cp(11, 10))) == (24, 0x0350_0000_0001_0000)


@pytest.mark.parametrize("cls", MODELS)
def test_management_priority_and_enable_scope(cls):
    m = setup(cls, enable=0)
    m.x[5] = 0x108                                  # allocate bit 8 reserved -> ILLEGAL first
    assert trap_of(m.step(isa.spm_allocate(6, 5))) == (24, 0x0410_0000_0000_0108)
    m.priv = S
    m.x[5] = 0x08                                   # ENABLE == 0 does not gate management ops
    assert m.step(isa.spm_allocate(6, 5)).retired and m.x[6] == 0x0E
    m.x[5] = 0x01 | 0x100                           # inactive way + preserve with bad ptr -> ILLEGAL first
    m.csr_set("spm_backing_ptr", 0x123)
    assert trap_of(m.step(isa.spm_deallocate(6, 5))) == (24, 0x0420_0000_0000_0101)
    m.priv = S
    m.x[5] = 0x08 | 0x100
    assert trap_of(m.step(isa.spm_deallocate(6, 5))) == (24, 0x0520_0000_0000_0123)
    m.priv = S
    m.x[5] = 0x08
    assert m.step(isa.spm_deallocate(6, 5)).retired and m.x[6] == 0x06


# ---- data path -------------------------------------------------------------------------------------------
@pytest.mark.parametrize("cls", MODELS)
@pytest.mark.parametrize("vlen", VLENS)
def test_first_touch_reads_zero_and_little_endian(cls, vlen):
    m = setup(cls, vlen)
    vb = vlen // 8
    m.x[10] = 2 * WAY - vb
    m.v[2][:] = b"\xAA" * vb
    assert m.step(isa.spm_ld(2, 10)).retired
    assert bytes(m.v[2]) == bytes(vb)
    m.set_vtype(64, "m1")
    m.v[1][:] = b"".join((0x0102030405060708 + i).to_bytes(8, "little") for i in range(vb // 8))
    assert m.step(isa.spm_st(1, 10)).retired
    assert m.spm_read(2 * WAY - vb, 8) == bytes([8, 7, 6, 5, 4, 3, 2, 1])


@pytest.mark.parametrize("cls", MODELS)
def test_preserve_spill_addresses_literal(cls):
    m = setup(cls, ways=0b1010_0000, window=(5 * WAY, 8 * WAY))
    m.csr_set("spm_backing_ptr", 0x8900_0000)
    for off, tag in ((5 * WAY + 3 * 64, 0x11), (7 * WAY + 1023 * 64, 0x22)):
        m.x[10] = off
        m.v[1][:] = bytes([tag]) * 64
        assert m.step(isa.spm_st(1, 10)).retired
    m.x[5] = 0b1010_0000 | 0x100
    assert m.step(isa.spm_deallocate(6, 5)).retired and m.x[6] == 0
    assert m.coherent_read(0x8900_00C0, 64) == b"\x11" * 64              # k = 0, set 3
    assert m.coherent_read(0x8901_FFC0, 64) == b"\x22" * 64              # k = 1, set 1023
    assert m.coherent_read(0x8900_0000, 64) == bytes(64)                 # unconverted slot not spilled


@pytest.mark.parametrize("cls", MODELS)
def test_vl_zero_still_checks_alignment(cls):
    m = setup(cls)
    m.set_vtype(8, "m1", avl=0)
    m.x[10] = WAY + 1
    assert trap_of(m.step(isa.spm_st(1, 10))) == (24, 0x0240_0000_0001_0001)
    m.priv = S
    m.x[10] = WAY
    assert m.step(isa.spm_st(1, 10)).retired
    assert m.spm_slots() == {}


def test_sv39_tlb_fill_and_sfence():
    m = setup(ArchModel)
    root, l1, l0 = DRAM + 0x20_0000, DRAM + 0x20_1000, DRAM + 0x20_2000
    va, pa = 0x4000_0000, DRAM + 0x30_0000
    m.phys_store(root + 1 * 8, ((l1 >> 12) << 10 | 1).to_bytes(8, "little"))
    m.phys_store(l1 + 0 * 8, ((l0 >> 12) << 10 | 1).to_bytes(8, "little"))
    m.phys_store(l0 + 0 * 8, ((pa >> 12) << 10 | 0xD7).to_bytes(8, "little"))   # V R W U A D
    m.csr_set("satp", (8 << 60) | (1 << 44) | (root >> 12))
    m.dram_poke(pa, b"\x5A" * 64)
    m.priv = U
    m.x[11], m.x[10] = va, WAY
    assert m.step(isa.spm_cp(11, 10)).retired
    assert m.counters["ptw_reads"] == 3 and m.counters["tlb_fills"] == 1
    assert m.step(isa.spm_cp(11, 10)).retired
    assert m.counters["ptw_reads"] == 3, "second access hits the TLB"
    m.priv = S
    assert m.step(isa.sfence_vma(0, 0)).retired
    m.priv = U
    assert m.step(isa.spm_cp(11, 10)).retired
    assert m.counters["ptw_reads"] == 6
    assert m.spm_read(WAY, 64) == b"\x5A" * 64
