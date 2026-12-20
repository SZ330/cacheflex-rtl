"""V-025 cf_fuzz: seeded, oracle-guided differential fuzzing with cache hammering and timer-IRQ preemption.

The SIM-003 oracle generates the stream and records every observation; the flat second model (a different
implementation: flat SPM array, no caches / TLB, match/mask decode) replays it.  Campaigns run in ascending
VLEN order.  Mutant flat models prove the campaign detects real CacheFlex bugs, and the JSONL stream format
round-trips for replay against an external DUT."""

import collections

import pytest

from cforacle import fuzz
from cforacle.flatmodel import FlatModel
from cforacle.registry import VLENS, constants

C = constants()
SPM_SUBCODES = set(C.fault_codes)


def _trap_kinds(actions):
    kinds = collections.Counter()
    inv = {v: k for k, v in C.fault_codes.items()}
    for a in actions:
        e = a.get("expect") or {}
        if e.get("cause") == C.spm_fault_cause:
            kinds[inv[e["tval"] >> 56]] += 1
        elif e.get("cause") == C.illegal_instruction_cause:
            kinds["illegal_instruction"] += 1
    return kinds


@pytest.mark.parametrize("vlen", VLENS)
def test_campaign_clean_against_flat_model(vlen):
    stats = collections.Counter()
    for seed in range(8):
        r = fuzz.run(seed, vlen, FlatModel, n_ops=250)
        assert r["divergences"] == [], r["divergences"][:2]
        assert r["violations"] == [], r["violations"][:2]
        stats.update(r["stats"])
    for key in ("irqs", "spills", "hammer", "remaps", "bus_faults", "traps"):
        assert stats[key] > 0, "campaign never exercised %s" % key


def test_campaign_covers_every_fault_subcode():
    kinds = collections.Counter()
    conv = collections.Counter()
    for vlen in VLENS:
        for seed in range(6):
            f = fuzz.Fuzzer(seed, vlen, 250)
            kinds.update(_trap_kinds(f.generate()))
            conv.update(f.m.counters)
    missing = (SPM_SUBCODES | {"illegal_instruction"}) - set(kinds)
    assert not missing, "never raised: %s" % sorted(missing)
    for c in ("conversion_writebacks", "conversion_clean_invalidations", "spill_lines", "tlb_flushes", "interrupts"):
        assert conv[c] > 0, c


def test_campaign_order_is_ascending_vlen():
    out = fuzz.campaign([0], FlatModel, vlens=(2048, 128, 512), n_ops=40)
    assert [r["vlen"] for r in out] == [128, 512, 2048]


def test_generation_is_deterministic_per_seed():
    a = fuzz.Fuzzer(3, 512, 120).generate()
    b = fuzz.Fuzzer(3, 512, 120).generate()
    c = fuzz.Fuzzer(4, 512, 120).generate()
    assert a == b and a != c


def test_stream_round_trip_and_replay(tmp_path):
    actions = fuzz.Fuzzer(5, 256, 150).generate()
    p = tmp_path / "cf_fuzz_seed5_vlen256.jsonl"
    fuzz.write_stream(str(p), 5, 256, actions)
    head, back = fuzz.read_stream(str(p))
    assert head == {"cf_fuzz": 1, "seed": 5, "vlen_bits": 256, "registry_version": C.version}
    assert back == actions
    assert fuzz.replay(back, FlatModel(256)) == []
    tampered = [dict(a) for a in back]
    idx = next(i for i, a in enumerate(tampered) if a["op"] == "check")
    tampered[idx] = dict(tampered[idx], expect={"digest": "0" * 64})
    assert fuzz.replay(tampered, FlatModel(256))


# ---- mutant DUTs -----------------------------------------------------------------------------------------
class NoOwnerCheck(FlatModel):
    def _bounds_owner(self, op, off, span):
        saved, self.owner = self.owner, {}
        try:
            return super()._bounds_owner(op, off, span)
        finally:
            self.owner = saved


class VstartIgnored(FlatModel):
    def _vec(self, word, op):
        off, esz, _ = super()._vec(word, op)
        vm = self._w(word, "vm")
        return off, esz, [i for i in range(self.vl) if vm or (self.v[0][i >> 3] >> (i & 7)) & 1]


class TvalWithoutOpId(FlatModel):
    def _tval(self, sub, op, operand):
        return super()._tval(sub, op, operand) & ~(0xF << 52)


class SpillsEveryOwner(FlatModel):
    def _spm_deallocate(self, word, op):
        saved = dict(self.owner)
        if self.x[self._w(word, "rs1")] >> 8 == 1:
            self.owner = {k: self.ctl["OWNER_ID"] for k in self.owner}
        try:
            super()._spm_deallocate(word, op)
        except Exception:
            self.owner = saved
            raise


class StaleDataReuse(FlatModel):
    def _touch(self, idx):
        self.owner.setdefault(idx, self.ctl["OWNER_ID"])

    def _spm_deallocate(self, word, op):
        spm = bytes(self.spm)
        super()._spm_deallocate(word, op)
        self.spm[:] = spm


class CopyKeepsOldOwner(FlatModel):
    def _spm_cp(self, word, op):
        idx, pa = self._bridge(word, op, self.x[self._w(word, "rs2")], self.x[self._w(word, "rs1")], "r")
        self.spm[idx * 64:idx * 64 + 64] = self.coherent_read(pa, 64)


@pytest.mark.parametrize("mutant", [NoOwnerCheck, VstartIgnored, TvalWithoutOpId, SpillsEveryOwner,
                                    StaleDataReuse, CopyKeepsOldOwner], ids=lambda m: m.__name__)
def test_mutant_dut_detected(mutant):
    hits = 0
    for vlen in (128, 512, 2048):
        for seed in range(4):
            r = fuzz.run(seed, vlen, mutant, n_ops=250)
            hits += bool(r["divergences"])
    assert hits >= 3, "%s detected in only %d of 12 runs" % (mutant.__name__, hits)
