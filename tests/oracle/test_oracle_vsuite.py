"""Directed V-001..V-025 suite (VERIFICATION_SPEC.md section 2) at every width, ascending VLEN order.

The second half is a mutation table: each entry subclasses the oracle with one realistic CacheFlex bug and
requires the named V-test to FAIL, so a passing suite is evidence that its expectations are independent of
the model rather than read back from it."""

import pytest

from cforacle import vsuite
from cforacle.archmodel import S, ArchModel, SpmFault
from cforacle.registry import VLENS

CASES = [(vlen, vid) for vlen in VLENS for vid in vsuite.SUITE]      # 128 -> 2048, then V-001 -> V-025


@pytest.mark.parametrize("vlen,vid", CASES, ids=["%s@%d" % (v, n) for n, v in CASES])
def test_vsuite(vlen, vid):
    r = vsuite.run(vid, vlen)
    assert (r["id"], r["vlen"]) == (vid, vlen)
    assert r["passed"], "\n".join(r["failures"])
    assert r["checks"] >= 3


def test_suite_is_complete():
    assert list(vsuite.SUITE) == ["V-%03d" % i for i in range(1, 26)]


def test_crashing_check_is_a_fail_not_a_missing_row(monkeypatch):
    def boom(vlen):
        raise RuntimeError("synthetic")
    monkeypatch.setitem(vsuite.SUITE, "V-001", boom)
    r = vsuite.run("V-001", 512)
    assert r["passed"] is False and "synthetic" in r["failures"][0]


# ---- mutation table ----------------------------------------------------------------------------------------
class DirtyVictimDropped(ArchModel):
    def _convert(self, w, s):
        e = self.l2.get((s, w))
        if e is not None and e.state == "D":
            e.state = "C"
        return super()._convert(w, s)


class NoDeterministicZeroing(ArchModel):
    def _convert(self, w, s):
        e = self.l2.get((s, w))
        stale = bytes(e.data) if e is not None and e.state != "X" else None
        x = super()._convert(w, s)
        if stale is not None:
            x.data[:] = stale
        return x


class BoundsChecksFirstSlotOnly(ArchModel):
    def _check_bounds(self, off, span):
        return super()._check_bounds(off, min(span, 64))


class SpillsEveryOwner(ArchModel):
    def _spill(self, dealloc):
        for (s, w), e in self.l2.items():
            if w in dealloc and e.state == "X":
                e.owner = self.owner_id
        super()._spill(dealloc)


class CopyAllocatesSource(ArchModel):
    def _exec_spm_cp(self, d):
        super()._exec_spm_cp(d)
        self.phys_load(self.x[d.rs1] & ~63, 8)


class TvalWithoutOpId(ArchModel):
    def tval(self, subcode, op, operand):
        return super().tval(subcode, op, operand) & ~(0xF << 52)


class VstartIgnored(ArchModel):
    def _vector_common(self, d):
        off, slots, _ = super()._vector_common(d)
        return off, slots, [i for i in range(self.vl) if d.vm or self.mask_bit(i)]


class WritebackLeavesL2Copy(ArchModel):
    def _exec_spm_wb(self, d):
        hit = self._l2_find(self.x[d.rs2] & ~63)
        saved = (hit, self.l2[hit]) if hit is not None else None
        super()._exec_spm_wb(d)
        if saved is not None and saved[0] not in self.l2:
            self.l2[saved[0]] = saved[1]


class SfenceIgnored(ArchModel):
    def sfence(self, va, asid):
        pass


class SpillChecksAllActiveWays(ArchModel):
    def _spill(self, dealloc):
        n = bin(self.active_ways).count("1")
        for page in range(self.spm_backing_ptr, self.spm_backing_ptr + n * self.c.way_bytes, 4096):
            if not self.pmp_ok(page, 4096, "w", S):
                raise SpmFault("BACKING_PMP_WRAP", page)
        super()._spill(dealloc)


class WrapAtExclusiveEnd(ArchModel):
    """Treats ptr + m*64 KiB == 2^64 as a wrap (SPE-156: only > 2^64 wraps)."""
    def _spill(self, dealloc):
        if self.spm_backing_ptr + len(dealloc) * self.c.way_bytes >= 1 << 64:
            raise SpmFault("BACKING_PMP_WRAP", self.spm_backing_ptr)
        super()._spill(dealloc)


class SpillIgnoresPma(ArchModel):
    def _spill(self, dealloc):
        real = self.pma_ok
        self.pma_ok = lambda pa, size: True
        try:
            super()._spill(dealloc)
        finally:
            self.pma_ok = real


class CsrrwDoesNotClearFaults(ArchModel):
    def csr_write(self, name, cmd, operand):
        f = self.faults
        super().csr_write(name, cmd, operand)
        if name == "spm_ctl" and cmd == "w":
            self.faults = f


class CsrrsCanForgeFaults(ArchModel):
    def csr_write(self, name, cmd, operand):
        super().csr_write(name, cmd, operand)
        if name == "spm_ctl" and cmd == "s":
            self.faults |= (operand >> 32) & 0xFF


class CapacityIgnoresMinNormalWay(ArchModel):
    def _exec_spm_allocate(self, d):
        if self.x[d.rs1] == 0xF9:
            self.active_ways |= 0xF9
            self._set_x(d.rd, self.active_ways)
            return
        super()._exec_spm_allocate(d)


MUTANTS = [
    (DirtyVictimDropped, "V-006", 512),
    (NoDeterministicZeroing, "V-013", 512),
    (BoundsChecksFirstSlotOnly, "V-003", 1024),
    (SpillsEveryOwner, "V-017", 512),
    (CopyAllocatesSource, "V-008", 512),
    (CopyAllocatesSource, "V-021", 256),
    (TvalWithoutOpId, "V-001", 128),
    (TvalWithoutOpId, "V-023", 2048),
    (VstartIgnored, "V-022", 1024),
    (WritebackLeavesL2Copy, "V-009", 512),
    (SfenceIgnored, "V-019", 512),
    (SpillChecksAllActiveWays, "V-020", 512),
    (WrapAtExclusiveEnd, "V-020", 128),
    (SpillIgnoresPma, "V-020", 2048),
    (CsrrwDoesNotClearFaults, "V-023", 512),
    (CsrrsCanForgeFaults, "V-023", 256),
    (CapacityIgnoresMinNormalWay, "V-001", 512),
]


@pytest.mark.parametrize("mutant,vid,vlen", MUTANTS, ids=["%s-%s" % (m.__name__, v) for m, v, _ in MUTANTS])
def test_mutant_is_killed(monkeypatch, mutant, vid, vlen):
    monkeypatch.setattr(vsuite, "ArchModel", mutant)
    r = vsuite.run(vid, vlen)
    assert not r["passed"], "%s survived %s@%d" % (mutant.__name__, vid, vlen)
    assert r["failures"] and not r["failures"][0].startswith("exception"), r["failures"][:2]
