"""Phase-0 contract freeze tests: registry completeness, ratified encodings, ISA-DEC-01,
zero unresolved overlap with RV64GCV/BOOM, CSR W1C semantics, drift and C/Scala/JSON parity."""

import json
import random
import re
import shutil
import subprocess
import sys

import pytest

from conftest import CONTRACTS, GENERATED, REPO_ROOT, parse_c_defines
from cfcontracts import audit as cfaudit
from cfcontracts.csr import (IllegalInstruction, csr_write, decode_spm_fault_tval, fault_bit,
                             hw_raise_fault, spm_fault_tval)
from cfcontracts.isa import (assemble, compute_match_mask, decode, disassemble, encode,
                             field_layout_covers_word, match_mask_to_bitpat, patterns_overlap)
from cfcontracts.layout import ioctl_number, struct_by_name, struct_layout
from cfcontracts.registry import (csr, csr_field, fault_codes, field_mask, forbidden_isa_extensions,
                                  instruction, instructions, isa_string_allowed, profiles, to_int)
from cfcontracts.tolerance import evaluate, select_policy, thresholds

MNEMONICS = ["spm_config", "spm_allocate", "spm_deallocate", "spm_ld", "spm_st", "spm_cp", "spm_wb"]

# Ratified Phase-0 encodings (Manager decision 1, bit-for-bit).
RATIFIED = {
    "spm_config": (0x0000002B, 0xFE007FFF),
    "spm_allocate": (0x0000102B, 0xFFF0707F),
    "spm_deallocate": (0x0000202B, 0xFFF0707F),
    "spm_ld": (0x0000000B, 0xFDF0707F),
    "spm_st": (0x0000100B, 0xFDF0707F),
    "spm_cp": (0x0000200B, 0xFE007FFF),
    "spm_wb": (0x0000300B, 0xFE007FFF),
}


def _fields(reg, csr_name):
    return {f["name"]: (f["msb"], f["lsb"], f["access"]) for f in csr(reg, csr_name)["fields"]}


# ----------------------------------------------------------------- completeness

def test_registry_sections_complete(reg):
    for key in ("registry", "versions", "isa", "spm", "csrs", "exceptions", "guest_abi", "runtime_api",
                "linux_uapi", "hardware_profiles", "memory_map", "host_registers", "image_manifest",
                "numerical_tolerances", "result_schema"):
        assert key in reg, key
    assert re.fullmatch(r"\d+\.\d+\.\d+", reg["registry"]["registry_version"])
    assert reg["registry"]["registry_version"] == "1.0.0"
    v = reg["versions"]
    assert to_int(v["project_abi_version"]["packed"]) == 0x00010000
    assert to_int(v["spm_isa_version"]["packed"]) == 0x0100
    assert v["result_schema_version"] == reg["result_schema"]["version"] == "1.0.0"


def test_seven_instructions_exact(reg):
    assert [i["mnemonic"] for i in instructions(reg)] == MNEMONICS
    for ins in instructions(reg):
        assert field_layout_covers_word(ins), ins["mnemonic"]
        m, k = compute_match_mask(ins)
        assert (m, k) == RATIFIED[ins["mnemonic"]], ins["mnemonic"]
        assert (to_int(ins["match"]), to_int(ins["mask"])) == (m, k)
        assert m & k == m
        assert m & 0x7F in (0x0B, 0x2B)
    ops = {o["name"]: o["op_id"] for o in reg["exceptions"]["spm_fault"]["op_ids"]}
    assert ops == {m: i for i, m in enumerate(MNEMONICS)}


def test_privilege_and_opcode_spaces(reg):
    priv = {i["mnemonic"]: i["privilege"] for i in instructions(reg)}
    assert {m for m, p in priv.items() if p == "S"} == {"spm_config", "spm_allocate", "spm_deallocate"}
    for ins in instructions(reg):
        space = "custom-1" if ins["mnemonic"] in ("spm_config", "spm_allocate", "spm_deallocate") else "custom-0"
        assert ins["opcode_space"] == space


def test_spm_geometry_consistent(reg):
    g = reg["spm"]["geometry"]
    assert g["l2_bytes"] == 512 * 1024 == g["l2_ways"] * g["sets"] * g["line_bytes"]
    assert (g["l2_ways"], g["line_bytes"], g["sets"]) == (8, 64, 1024)
    assert g["way_bytes"] == g["sets"] * g["line_bytes"] == 1 << g["log2_way_bytes"] == 65536
    assert g["slots_total"] == g["l2_bytes"] // g["slot_bytes"] == 8192
    assert g["max_spm_ways"] == g["l2_ways"] - g["min_normal_ways"] == 7
    assert reg["isa"]["bridge_granularity"]["bytes"] == 64


def test_vl_zero_and_deallocation_rules_frozen(reg):
    """Phase-0 errata 2 and 3: the rules RTL and oracle must share are present verbatim."""
    vz = reg["spm"]["vector_semantics"]["vl_zero"]
    for phrase in ("vl == 0 or vstart >= vl", "read-only Directory owner checks",
                   "[spm_off, spm_off + vlenb)", "never trigger a lazy conversion", "vstart := 0"):
        assert phrase in vz, phrase
    od = reg["spm"]["ownership_and_deallocation"]
    assert "state != X_STATE" in od["normal_lines"] and "preserved intact" in od["normal_lines"]
    assert "only the X_STATE slots" in od["discard"]
    pp = od["preserve_protocol"]
    assert list(pp) == ["phase_0_prechecks", "phase_1_write_permission_probe", "phase_2_spill",
                        "transient_failure", "rule_ids"]
    assert "PutPartialData (mask = 0" in pp["phase_1_write_permission_probe"]
    assert "!denied && !corrupt" in pp["phase_2_spill"] and "ack-gated" in pp["phase_2_spill"]
    for phrase in ("Lines 0..i-1 form a committed", "normal-L2 hit", "X_STATE slot", "ACTIVE_WAYS", "rd are unmodified"):
        assert phrase in pp["transient_failure"], phrase
    assert "phase-1 zero-mask PutPartialData" in reg["isa"]["fault_priority"]["spm_deallocate"][-1]
    assert "spm_backing_ptr + k * way_bytes + set * 64" in od["preserve_backing_layout"]
    assert "spm_backing_ptr + k * way_bytes + set * 64" in reg["spm"]["namespace"]["backing_layout"]


def test_alignment_rules(reg):
    """Owner answer (SPE-63..72): spm_ld/spm_st spm_off % vlenb; bridges 64 B; window 64 B; backing 4 KiB."""
    text = json.dumps(reg)
    assert "min(vlenb" not in text and "min(span_bytes" not in text and "NOT_ALLOCATED" not in text
    fp = reg["isa"]["fault_priority"]
    assert any(s.startswith("spm_fault ALIGN (0x02): spm_off % vlenb != 0") for s in fp["spm_ld_spm_st"])
    assert any("spm_off % 64 != 0" in s and "reg_va % 64 != 0" in s for s in fp["spm_cp_spm_wb"])
    assert any("spm_backing_ptr % 4096 != 0" in s for s in fp["spm_deallocate"])
    acc = reg["spm"]["access"]
    assert "spm_off % vlenb == 0 (LMUL <= 1" in acc["spm_alignment"] and "spm_off % 64 == 0" in acc["spm_alignment"]
    assert "spm_base % 64 == 0 and spm_bound % 64 == 0" in acc["window_alignment"]
    assert "spm_backing_ptr % 4096 == 0" in acc["backing_alignment"]
    assert all(w["alignment"] == w["vlenb"] for w in reg["spm"]["sub_slot"]["widths"])
    assert "spm_off % vlenb != 0" in reg["spm"]["sub_slot"]["misaligned"]
    al = {c["name"]: c.get("alignment") for c in reg["csrs"]["registers"]}
    assert (al["spm_base"]["bytes"], al["spm_base"]["warl"]) == (al["spm_bound"]["bytes"], al["spm_bound"]["warl"]) \
        == (64, True)
    assert (al["spm_backing_ptr"]["bytes"], al["spm_backing_ptr"]["warl"]) == (4096, False)
    assert al["spm_ctl"] is None and al["spm_status"] is None
    for name in ("spm_base", "spm_bound"):
        assert csr_write(reg, name, 0, "rw", 0x12345) == 0x12340
        assert csr_write(reg, name, 0x40, "rs", 0x3F) == 0x40  # low bits stay 0 under rs/rc too
        assert csr_write(reg, name, 0, "rw", (1 << 64) - 1) == (1 << 64) - 64
    assert csr_write(reg, "spm_backing_ptr", 0, "rw", 0x12345) == 0x12345  # checked at spill, not WARL


def test_context_switch_restore_order(reg):
    """OSK-012 / SPE-66 as confirmed by the owner: retained contexts skip spm_allocate and the refill; spilled
    contexts run base/bound/ptr -> spm_allocate(ctx.way_mask) -> spm_ctl(OWNER_ID, ENABLE = 1) -> in-window spm_cp
    refill -> PENDING_BRIDGES == 0 -> saved ENABLE -> verify.  Multi-task rules (Manager, SPE-76 review): the
    per-thread ctx.way_mask, never the global ACTIVE_WAYS, is saved, checked and spilled."""
    cs = csr(reg, "spm_ctl")["context_switch"]
    assert any("csrrc spm_ctl, mask 0xFF << 32" in s for s in cs["save"])
    assert any("never from the global spm_ctl.ACTIVE_WAYS" in s and "(ctx.way_mask & ~ACTIVE_WAYS) == 0" in s
               for s in cs["save"])
    assert any("spill exactly ctx.way_mask" in s and "spm_deallocate(rs1 = ctx.way_mask | PRESERVE (rs1[8]) = 1)" in s
               for s in cs["save"])
    assert {"way_mask", "spilled", "latched_faults", "OWNER_ID"} <= set(cs["per_thread_state"])
    r = cs["restore"]
    assert r["rule_id"] == "OSK-012" and list(r) == ["rule_id", "order_rule", "retained", "spilled"]
    assert "only the spilled slots inside the saved [spm_base, spm_bound) window" in r["order_rule"]
    tags = [("regs", lambda s: s.startswith("write spm_base, spm_bound and spm_backing_ptr")),
            ("alloc", lambda s: s.startswith("spm_allocate the same absolute ways with rs1 = ctx.way_mask")),
            ("ctl_en1", lambda s: s.startswith("csrrw spm_ctl with the incoming OWNER_ID") and "ENABLE = 1" in s
             and "before any spm_cp" in s),
            ("ctl_saved", lambda s: s.startswith("csrrw spm_ctl with the incoming saved ENABLE")),
            ("refill", lambda s: s.startswith("refill with spm_cp only the spilled slots inside the saved window")
             and "spm_base <= spm_off and spm_off + 64 <= spm_bound" in s),
            ("drain", lambda s: s.startswith("wait until spm_status.PENDING_BRIDGES == 0")),
            ("enable", lambda s: s.startswith("restore the saved ENABLE")),
            ("skip", lambda s: s.startswith("no spm_allocate and no refill")),
            ("verify", lambda s: s.startswith("verify the isolation invariants"))]

    def kinds(steps):
        out = []
        for s in steps:
            hit = [t for t, pred in tags if pred(s)]
            assert len(hit) == 1, s
            out += hit
        return out

    assert kinds(r["spilled"]) == ["regs", "alloc", "ctl_en1", "refill", "drain", "enable", "verify"]
    assert kinds(r["retained"]) == ["regs", "ctl_saved", "skip", "verify"]
    assert "spm_backing_ptr + k * way_bytes + set * 64" in r["spilled"][3]  # compacted layout
    for steps in (r["retained"], r["spilled"]):
        assert "(ctx.way_mask & ~spm_ctl.ACTIVE_WAYS) == 0" in steps[-1]
    # Partially populated windows (ISA_ABI_SPEC section 4, V-017, LNX-T08): hardware spills only live X_STATE slots,
    # so the OS zero-fills the in-window backing range before spm_deallocate(PRESERVE = 1) and the refill can never
    # install stale backing bytes; a failed spill is retried, never refilled.
    img = reg["spm"]["ownership_and_deallocation"]["preserve_image"]
    assert img.startswith("Only live X_STATE slots are spilled") and "zero-fills the in-window backing range" in img
    assert "full way image" not in json.dumps(reg)
    spill = next(s for s in cs["save"] if "spill exactly ctx.way_mask" in s)
    for phrase in ("first zero-fill the in-window backing buffer", "spm_base <= spm_off and spm_off + 64 <= spm_bound",
                   "fence rw, rw, then spm_deallocate(", "overwrites only the backing lines of live X_STATE slots",
                   "never keeps stale bytes", "no spill-valid tracking",
                   "ctx.spilled = 1 is recorded only after spm_deallocate succeeds", "never refilled"):
        assert phrase in spill, phrase
    assert spill.index("zero-fill") < spill.index("spm_deallocate(")
    assert "refill the save-time zero-fill" in r["spilled"][3] and "never stale backing bytes" in r["spilled"][3]
    # Never write the raw spm_ctl word back (ISA_ABI_SPEC section 4): only its fields are saved.
    assert cs["save"][0].startswith("save the ENABLE, PRESERVE_DEFAULT and OWNER_ID fields of spm_ctl")
    assert "never write the raw saved spm_ctl word" in r["order_rule"]
    # Save order of ISA_ABI_SPEC section 4: fields, way_mask check, FAULTS latch, W1C clear, retain or spill.
    order = ["save the ENABLE", "take ctx.way_mask", "OR-accumulate spm_ctl.FAULTS", "W1C-clear", "either retain"]
    assert [next(i for i, s in enumerate(cs["save"]) if s.startswith(o)) for o in order] == list(range(len(order)))
    # Refill model: a 4 KiB window inside the second of two spilled ways refills only its 64 in-window slots, each
    # from the compacted backing line, and none of them can raise BOUNDS.
    way_bytes = reg["spm"]["geometry"]["way_bytes"]
    way_mask, base = 0b0011_0000, 5 * way_bytes + 0x2000
    bound = base + 0x1000
    ways = [w for w in range(8) if way_mask >> w & 1]
    refill = [(w * way_bytes + s * 64, k * way_bytes + s * 64) for k, w in enumerate(ways)
              for s in range(way_bytes // 64) if base <= w * way_bytes + s * 64 and w * way_bytes + s * 64 + 64 <= bound]
    assert len(refill) == 64 and refill[0] == (base, way_bytes + 0x2000)
    assert all(base <= off and off + 64 <= bound for off, _ in refill)
    # spm_allocate precedes the spm_ctl write, so it must not depend on the outgoing context's ENABLE.
    assert not any("ENABLE" in s for s in reg["isa"]["fault_priority"]["spm_allocate"])
    assert next(i for i in instructions(reg) if i["mnemonic"] == "spm_allocate")["semantics"].startswith(
        "Independent of spm_ctl.ENABLE")
    # CSR model of the restore writes: OWNER_ID lands, ACTIVE_WAYS (RO) and latched hardware FAULTS are untouched.
    hw = _ctl(reg, ENABLE=0, ACTIVE_WAYS=0x06, OWNER_ID=0x0007, FAULTS=0x10)  # outgoing context had ENABLE = 0
    hw = csr_write(reg, "spm_ctl", hw, "rw", _ctl(reg, ENABLE=1, PRESERVE_DEFAULT=1, OWNER_ID=0x0042))
    assert (_get(reg, hw, "OWNER_ID"), _get(reg, hw, "ENABLE"), _get(reg, hw, "ACTIVE_WAYS"),
            _get(reg, hw, "FAULTS")) == (0x0042, 1, 0x06, 0x10)
    hw = csr_write(reg, "spm_ctl", hw, "rc", _ctl(reg, ENABLE=1))  # saved ENABLE == 0, after the refill
    assert (_get(reg, hw, "ENABLE"), _get(reg, hw, "OWNER_ID")) == (0, 0x0042)


# ----------------------------------------------------------------- ISA-DEC-01

def test_pairwise_unique_decode(reg):
    pats = [(i["mnemonic"],) + compute_match_mask(i) for i in instructions(reg)]
    for a in range(len(pats)):
        for b in range(a + 1, len(pats)):
            assert not patterns_overlap(pats[a][1], pats[a][2], pats[b][1], pats[b][2]), (pats[a][0], pats[b][0])


@pytest.mark.parametrize("mnemonic", MNEMONICS)
def test_reserved_and_fixed_bits_illegal(reg, mnemonic):
    ins = instruction(reg, mnemonic)
    base = encode(reg, mnemonic, **({"vd": 8} if mnemonic == "spm_ld" else {}))
    assert decode(reg, base)["mnemonic"] == mnemonic
    checked = 0
    for f in ins["fields"]:
        if f["kind"] == "reserved_zero" or (f["kind"] == "fixed" and f["name"] not in ("opcode", "funct3")):
            for bit in range(f["lsb"], f["msb"] + 1):
                d = decode(reg, base ^ (1 << bit))
                assert "illegal" in d, "%s bit %d (%s) must be illegal" % (mnemonic, bit, f["name"])
                checked += 1
    if mnemonic in ("spm_allocate", "spm_deallocate"):
        assert checked == 12  # funct7 + rs2
    elif mnemonic in ("spm_ld", "spm_st"):
        assert checked == 11  # inst[31:26] + rs2
    else:
        assert checked == 12  # funct7 + rd


def test_reserved_funct3_illegal(reg):
    rng = random.Random(0xCF)
    for opcode, reserved in ((0x0B, range(4, 8)), (0x2B, range(3, 8))):
        for f3 in reserved:
            for _ in range(200):
                w = (rng.getrandbits(32) & ~0x707F) | (f3 << 12) | opcode
                assert "illegal" in decode(reg, w), hex(w)


def test_random_custom_space_decode_is_exact(reg):
    """Every custom-0/1 word decodes iff it matches exactly one (match, mask)."""
    rng = random.Random(1234)
    pats = [(i["mnemonic"],) + compute_match_mask(i) for i in instructions(reg)]
    legal = 0
    for _ in range(40000):
        op = rng.choice((0x0B, 0x2B))
        w = rng.getrandbits(32) & ~0x7F | op
        if rng.random() < 0.5:  # bias towards near-legal words
            m, k = rng.choice(pats)[1:]
            w = (w & ~k) | m
        hits = [p[0] for p in pats if w & p[2] == p[1]]
        d = decode(reg, w)
        if len(hits) != 1:
            assert "illegal" in d
            continue
        vm_vd0 = hits[0] == "spm_ld" and not (w >> 25) & 1 and ((w >> 7) & 0x1F) == 0
        assert ("illegal" in d) == vm_vd0
        legal += 0 if vm_vd0 else 1
    assert legal > 1000


def test_masked_spm_ld_v0_and_umode(reg):
    assert "illegal" in decode(reg, encode(reg, "spm_ld", vd=0, rs1=10, vm=0))
    assert decode(reg, encode(reg, "spm_ld", vd=0, rs1=10, vm=1))["mnemonic"] == "spm_ld"
    assert decode(reg, encode(reg, "spm_st", vs3=0, rs1=10, vm=0))["mnemonic"] == "spm_st"
    for m in ("spm_config", "spm_allocate", "spm_deallocate"):
        assert "illegal" in decode(reg, encode(reg, m), privilege="U")
        assert decode(reg, encode(reg, m), privilege="S")["mnemonic"] == m
    for m in ("spm_ld", "spm_st", "spm_cp", "spm_wb"):
        assert decode(reg, encode(reg, m, **({"vd": 1} if m == "spm_ld" else {})), privilege="U")["mnemonic"] == m


def test_known_words(reg):
    assert encode(reg, "spm_cp", rs1=10, rs2=11) == 0x00B5200B
    assert encode(reg, "spm_wb", rs1=10, rs2=11) == 0x00B5300B
    assert encode(reg, "spm_ld", vd=8, rs1=10) == 0x0205040B
    assert encode(reg, "spm_ld", vd=8, rs1=10, vm=0) == 0x0005040B
    assert encode(reg, "spm_st", vs3=8, rs1=10) == 0x0205140B
    assert encode(reg, "spm_allocate", rd=10, rs1=11) == 0x0005952B
    assert encode(reg, "spm_deallocate", rd=10, rs1=11) == 0x0005A52B
    assert encode(reg, "spm_config", rs1=10, rs2=11) == 0x00B5002B


def test_asm_table_golden_and_illegal_vectors(reg, asm_table):
    assert asm_table["registry_version"] == reg["registry"]["registry_version"]
    seen = set()
    for g in asm_table["golden_vectors"]:
        w = to_int(g["word"])
        d = decode(reg, w)
        assert d["mnemonic"] == g["mnemonic"] and d["operands"] == g["operands"], g
        assert assemble(reg, g["asm"]) == w
        assert disassemble(reg, w) == g["asm"]
        assert encode(reg, g["mnemonic"], **g["operands"]) == w
        m = re.fullmatch(r"\.insn r (0x[0-9A-F]+), (\d+), (0x[0-9A-F]+), x(\d+), x(\d+), x(\d+)", g["insn"])
        assert m, g["insn"]
        op, f3, f7, rd, rs1, rs2 = (int(x, 0) for x in m.groups())
        assert op | f3 << 12 | f7 << 25 | rd << 7 | rs1 << 15 | rs2 << 20 == w
        seen.add(g["mnemonic"])
    assert seen == set(MNEMONICS)
    assert len(asm_table["illegal_vectors"]) >= 80
    for v in asm_table["illegal_vectors"]:
        assert "illegal" in decode(reg, to_int(v["word"])), v


# --------------------------------------------------------- zero overlap (audit)

def _audit():
    return json.loads((CONTRACTS / "conflict_audit.json").read_text(encoding="utf-8"))


def test_no_unresolved_overlap_with_rv64gcv_boom(reg):
    a = _audit()
    assert a["isa"]["unresolved_conflicts"] == []
    assert a["isa"]["verdict"] == "PASS"
    assert a["isa"]["bitpats_scanned"] > 800
    assert cfaudit.recheck_against_frozen(reg, a) == []
    # Every upstream pattern touching custom-0/custom-1 is RoCC- or SCIE-gated.
    assert a["isa"]["custom_space_patterns"]
    assert all(p["gate"] in ("rocc", "scie") for p in a["isa"]["custom_space_patterns"])
    assert a["configs"]["build_rocc_nil"] is True
    assert {"SmallBobcatV128Config", "SmallBobcatConfig", "SmallBobcatV512Config", "SmallBobcatV1024Config",
            "SmallBobcatV2048Config"} <= set(a["configs"]["configs_scanned"])


def test_csr_and_cause_free(reg):
    a = _audit()
    assert a["csr"]["verdict"] == "PASS" and a["csr"]["conflicts"] == [] and a["csr"]["upstream_in_block"] == []
    assert a["cause"]["verdict"] == "PASS" and a["cause"]["conflict"] is False
    assert reg["exceptions"]["spm_fault"]["cause"] == 24
    assert 24 not in a["cause"]["upstream_standard"].values()
    rtl = {r["id"]: r for r in a["rtl_changes_required"]}
    assert rtl["AUDIT-RTL-01"]["delegable_today"] is False


def test_audit_check_cli():
    r = subprocess.run([sys.executable, str(CONTRACTS / "audit_isa_conflicts.py"), "--check"],
                       cwd=str(REPO_ROOT), capture_output=True, text=True)
    assert r.returncode == 0, r.stdout + r.stderr


def test_audit_detects_unresolved_conflict(reg):
    a = _audit()
    fake = dict(a["isa"]["custom_space_patterns"][0])
    fake.update({"name": "FAKE_VENDOR_OP", "gate": None})
    a["isa"]["custom_space_patterns"].append(fake)
    errs = cfaudit.recheck_against_frozen(reg, a)
    assert any("unresolved conflict" in e for e in errs)


@pytest.mark.skipif(not cfaudit.sources_available(), reason="3rdparty/chipyard sources not checked out "
                    "(contracts check runs without submodules); offline audit verification still runs")
def test_audit_live_rescan_identical(reg):
    assert cfaudit.inputs_match(_audit()) == []
    assert cfaudit.build_audit(reg) == _audit()


# --------------------------------------------------------------- CSRs / W1C

def test_csr_layouts_ratified(reg):
    assert [(c["name"], to_int(c["address"])) for c in reg["csrs"]["registers"]] == [
        ("spm_ctl", 0x5C0), ("spm_base", 0x5C1), ("spm_bound", 0x5C2), ("spm_backing_ptr", 0x5C3),
        ("spm_status", 0x5C4)]
    # AUD-02 frozen layout (Manager reconciliation, bit-for-bit)
    assert _fields(reg, "spm_ctl") == {
        "ENABLE": (0, 0, "RW"), "ACTIVE_WAYS": (8, 1, "RO"), "PRESERVE_DEFAULT": (9, 9, "RW"),
        "RESERVED0": (15, 10, "WARL"), "OWNER_ID": (31, 16, "RW"), "FAULTS": (39, 32, "W1C"),
        "RESERVED1": (63, 40, "WARL")}
    st = _fields(reg, "spm_status")
    assert {k: v[:2] for k, v in st.items()} == {
        "VLENB": (15, 0), "MAX_WAYS": (23, 16), "ACTIVE_WAYS": (31, 24), "PENDING_BRIDGES": (39, 32),
        "ISA_VER": (55, 40), "NUM_SETS_LOG2": (63, 56)}
    assert all(v[2] == "RO" for v in st.values())
    g = reg["spm"]["geometry"]
    consts = csr(reg, "spm_status")["constant_fields"]
    assert consts["MAX_WAYS"] == g["l2_ways"] == 8
    assert 1 << consts["NUM_SETS_LOG2"] == g["sets"] and consts["NUM_SETS_LOG2"] == 10
    assert max(p["vlenb"] for p in profiles(reg)) == 256 < 1 << 16  # VLENB never truncates
    assert to_int(consts["ISA_VER"]) == to_int(reg["versions"]["spm_isa_version"]["packed"]) == 0x0100
    for c in reg["csrs"]["registers"]:
        covered = 0
        for f in c["fields"]:
            m = field_mask(f["msb"], f["lsb"])
            assert covered & m == 0, (c["name"], f["name"])
            covered |= m
        assert covered == (1 << 64) - 1, c["name"]


def _ctl(reg, **vals):
    word = 0
    for name, v in vals.items():
        f = csr_field(reg, "spm_ctl", name)
        word |= (v << f["lsb"]) & field_mask(f["msb"], f["lsb"])
    return word


def _get(reg, word, name):
    f = csr_field(reg, "spm_ctl", name)
    return (word & field_mask(f["msb"], f["lsb"])) >> f["lsb"]


def test_w1c_semantics(reg):
    faults = field_mask(39, 32)
    old = _ctl(reg, ENABLE=1, ACTIVE_WAYS=0x03, PRESERVE_DEFAULT=1, OWNER_ID=0x0300, FAULTS=0xA5)
    assert old == (0xA5 << 32) | (0x0300 << 16) | (1 << 9) | (0x03 << 1) | 1
    # csrrs of PRESERVE_DEFAULT/ENABLE must not clear (or set) any fault bit
    assert csr_write(reg, "spm_ctl", old, "rs", _ctl(reg, ENABLE=1)) & faults == old & faults
    assert csr_write(reg, "spm_ctl", old, "rs", faults) & faults == old & faults
    # csrrw: write-1-clears exactly the written FAULTS bits; RW fields take the value
    new = csr_write(reg, "spm_ctl", old, "rw", _ctl(reg, FAULTS=0x05, OWNER_ID=0x1234, ENABLE=1, ACTIVE_WAYS=0xFF))
    assert _get(reg, new, "FAULTS") == 0xA0
    assert _get(reg, new, "OWNER_ID") == 0x1234 and _get(reg, new, "ENABLE") == 1
    assert _get(reg, new, "PRESERVE_DEFAULT") == 0
    assert _get(reg, new, "ACTIVE_WAYS") == 0x03  # RO mirror ignores writes
    # csrrc clears faults and RW bits by mask
    new = csr_write(reg, "spm_ctl", old, "rc", _ctl(reg, FAULTS=0x80, ENABLE=1))
    assert _get(reg, new, "FAULTS") == 0x25 and _get(reg, new, "ENABLE") == 0
    # context-switch clear: 0xFF << 32 clears all faults, preserves the rest
    new = csr_write(reg, "spm_ctl", old, "rc", 0xFF << 32)
    assert new & faults == 0 and new & ~faults == old & ~faults
    # zero-mask rs/rc is not a write
    assert csr_write(reg, "spm_ctl", old, "rs", 0) == old
    assert csr_write(reg, "spm_ctl", old, "rc", 0) == old
    # reserved [15:10] and [63:40] read zero
    assert csr_write(reg, "spm_ctl", old, "rw", (1 << 63) | (0x3F << 10)) & ((0xFFFFFF << 40) | (0x3F << 10)) == 0
    # hardware latch + software can never set FAULTS
    assert hw_raise_fault(reg, 0, "BRIDGE_XLATE") == 1 << 39
    assert csr_write(reg, "spm_ctl", 0, "rw", faults) & faults == 0


def test_spm_status_read_only(reg):
    with pytest.raises(IllegalInstruction):
        csr_write(reg, "spm_status", 0, "rw", 0)
    with pytest.raises(IllegalInstruction):
        csr_write(reg, "spm_status", 0, "rs", 1)
    assert csr_write(reg, "spm_status", 0x1234, "rs", 0) == 0x1234


def test_fault_codes_and_tval(reg):
    assert fault_codes(reg) == {"BOUNDS": 1, "ALIGN": 2, "OWNER_DISABLED": 3, "ILLEGAL_BITMAP_SELECTOR": 4,
                                "BACKING_PMP_WRAP": 5, "BUS_DENIED_CORRUPT": 6, "CAPACITY_BUSY": 7,
                                "BRIDGE_XLATE": 8}
    for name, code in fault_codes(reg).items():
        assert fault_bit(reg, name) == 1 << (31 + code)
    tv = spm_fault_tval(reg, "BRIDGE_XLATE", "spm_cp", 0xFFFF_1234_5678_9ABC)
    assert tv == (0x08 << 56) | (5 << 52) | 0x1234_5678_9ABC
    assert decode_spm_fault_tval(reg, tv) == {"subcode": 8, "op_id": 5, "reserved": 0, "operand": 0x1234_5678_9ABC}


ROCKET_CSR = REPO_ROOT / "3rdparty/chipyard/generators/rocket-chip/src/main/scala/rocket/CSR.scala"


def test_spm_fault_direct_s_mode_delivery(reg):
    """LNX-T07b: with medeleg[24] set by OpenSBI, cause 24 reaches S-mode directly (U->S), never via M-mode;
    LNX-T07 keeps its own checks."""
    f = reg["exceptions"]["spm_fault"]
    for phrase in ("directly U->S", "CSR.scala:907", "CSR.scala:1002", "scause = 24", "64-bit stval",
                   "never through an M-mode trap that OpenSBI redirects"):
        assert phrase in f["delegation"], phrase
    assert "LNX-OVL-01, scoped to G5C" in f["delegation"] and "boom core.scala (never a truncated vaddr)" in f["delegation"]
    lh = f["linux_handling"]
    assert "LNX-T07b (G5C) is a distinct directed cause-24 test" in lh and "no M-mode handler on the path" in lh
    assert "LNX-T07 keeps all of its own checks unchanged" in lh
    # OS_LINUX_SPEC section 3 LNX-OVL-01: what the guest kernel patch must do with a cause-24 trap.
    ovl = re.search(r"\(`LNX-OVL-01`.*?(?=\n- `LNX-005)", _spec_section("OS_LINUX_SPEC.md", 3), re.S).group(0)
    for spec_text, reg_text in (("`excp_vect_table[24]`", "excp_vect_table[24] -> do_trap_spm_fault"),
                                ("decode 64-bit `stval`", "decodes the 64-bit stval per tval_layout"),
                                ("`struct cacheflex_ctx`", "struct cacheflex_ctx"),
                                ("`SIGSEGV`/`SIGBUS`", "SIGSEGV or SIGBUS"),
                                ("never `do_trap_unknown`", "never do_trap_unknown"),
                                ("**direct U→S delivery**", "arrive directly in S-mode"),
                                ("without kernel oops", "without a kernel oops")):
        assert spec_text in ovl and reg_text in lh, (spec_text, reg_text)
    assert "64-bit XLEN `spm_fault` metadata" in ovl and "`boom/src/main/scala/exu/core.scala`" in ovl


@pytest.mark.skipif(not ROCKET_CSR.is_file(), reason="3rdparty/chipyard/generators/rocket-chip not checked out")
def test_spm_fault_delegation_cites_pinned_rocket_csr():
    lines = ROCKET_CSR.read_text(encoding="utf-8").splitlines()
    assert "val delegate = " in lines[906] and "reg_mstatus.prv <= PRV.S.U" in lines[906] and "read_medeleg" in lines[906]
    assert "elsewhen (delegate && nmie)" in lines[1001]
    assert any("reg_scause := cause" in l for l in lines[1002:1012])


# ------------------------------------------------------------ UAPI / runtime

def test_cf_caps_32_bytes_shared(reg):
    caps = reg["runtime_api"]["caps_struct"]
    names = ["abi_version", "spm_isa_version", "hardware_profile_id", "vlen_bits", "max_l2_ways",
             "active_spm_ways", "spm_slot_bytes", "flags"]
    assert [f["name"] for f in caps["fields"]] == names
    assert caps["size_bytes"] == 32 and struct_layout(caps["fields"])[1] == 32
    uapi = struct_by_name(reg, caps["c_struct"])
    assert [f["name"] for f in uapi["fields"]] == names
    q = next(c for c in reg["linux_uapi"]["commands"] if c["name"] == "CF_IOC_QUERY_CAPS")
    assert q["struct"] == caps["c_struct"] and q["dir"] == "RW"


def test_ioctls(reg):
    u = reg["linux_uapi"]
    assert to_int(u["ioctl_type"]) == 0xCE
    cmds = u["commands"]
    assert [c["nr"] for c in cmds] == list(range(1, 8))
    nums = [ioctl_number(reg, c) for c in cmds]
    assert len(set(nums)) == len(nums)
    hdr = parse_c_defines(GENERATED / "cacheflex_uapi.h")
    for c, n in zip(cmds, nums):
        assert hdr[c["name"]] == n
    assert hdr["CF_IOC_QUERY_CAPS"] == 0xC020CE01
    for s in u["structs"]:
        _, size = struct_layout(s["fields"])
        assert size % 8 == 0 or size == 32, s["name"]


# ------------------------------------------------------------ profiles / memmap / host

def test_profiles(reg):
    ps = profiles(reg)
    assert len(ps) == 10
    for p in ps:
        mode = {"BL": 1, "CF": 2}[p["mode"]]
        assert to_int(p["code"]) == (mode << 8) | (p["vlen_bits"].bit_length() - 1)
        assert p["vlenb"] == p["vlen_bits"] // 8
    assert sorted({p["vlen_bits"] for p in ps}) == [128, 256, 512, 1024, 2048]


def _rng(r):
    b = to_int(r["base"])
    return b, b + to_int(r["size"])


def test_memory_map(reg):
    mm = reg["memory_map"]
    regs = {r["name"]: _rng(r) for r in mm["regions"]}
    assert {k: v[0] for k, v in regs.items()} == {
        "DEBUG": 0x0, "ERROR_DEVICE": 0x3000, "BOOT_ADDR_REG": 0x4000, "BOOTROM": 0x10000,
        "SERIAL_TL_ROM": 0x20000, "CLINT": 0x2000000, "L2_CTRL": 0x2010000, "PLIC": 0xC000000,
        "UART0": 0x54000000, "DRAM": 0x80000000}
    spans = sorted(regs.values())
    for (a0, a1), (b0, _) in zip(spans, spans[1:]):
        assert a1 <= b0
    mmio = mm["windows"]["mmio"]
    lo, hi = to_int(mmio["base"]), to_int(mmio["limit"])
    assert (lo, hi) == (0x02000000, 0x5FFFFFFF)
    for n in ("CLINT", "L2_CTRL", "PLIC", "UART0"):
        assert lo <= regs[n][0] and regs[n][1] - 1 <= hi
    lay = {r["name"]: _rng(r) for r in mm["dram_layout"]}
    load = lay.pop("LOAD_REGION")
    linux = sorted(v for k, v in lay.items() if k.startswith("LINUX_"))
    for a, b in zip(linux, linux[1:]):
        assert a[1] <= b[0]
    for v in linux:
        assert load[0] <= v[0] and v[1] <= load[1]
    top = sorted([load] + [v for k, v in lay.items() if not k.startswith("LINUX_")])
    for a, b in zip(top, top[1:]):
        assert a[1] <= b[0]
    rtl = to_int(mm["dram_size_by_environment"]["rtl_sim"])
    assert rtl == 0x10000000
    assert all(v[1] <= 0x80000000 + rtl for k, v in lay.items() if k != "EXTENDED_RAM")


def test_run_param_block(reg):
    """CFPB: address, magic and layout are frozen, the page is reserved, and header and registry agree"""
    mm = reg["memory_map"]
    pb, lay = mm["run_param_layout"], {r["name"]: _rng(r) for r in mm["dram_layout"]}
    assert (pb["id"], pb["region"], pb["boot_modes"]) == ("CFPB", "RUN_PARAMS", ["bare_metal"])
    assert "bare_metal only" in pb["rules"][0] and "linux_* modes the host writes no block" in pb["rules"][0]
    assert lay["RUN_PARAMS"] == (0x8FEFF000, 0x8FF00000)
    assert lay["HOST_SHARED"] == (0x8F000000, 0x8FEFF000) and lay["MAILBOX"][0] == 0x8FF00000
    use = {r["name"]: r["use"] for r in mm["dram_layout"]}["RUN_PARAMS"]
    assert "separate reserved 4 KiB region" in use and "bare-metal" in use and "not used by linux_* modes" in use
    head = {f["name"]: f for f in pb["header"]}
    assert {k: to_int(f["offset"]) for k, f in head.items()} == {"magic": 0, "version": 4, "count": 8, "reserved": 12}
    assert to_int(head["magic"]["value"]).to_bytes(4, "little") == b"CFPB" and to_int(head["version"]["value"]) == 1
    name, value = pb["param"]
    assert (name["name"], to_int(name["offset"]), name["bytes"]) == ("name", 0, 24)
    assert (value["name"], to_int(value["offset"]), value["type"]) == ("value", 24, "u64")
    first, stride = to_int(pb["params_offset"]), to_int(pb["param_stride"])
    assert (first, stride, pb["max_params"]) == (16, 32, 32) and first + stride * pb["max_params"] <= 4096
    assert pb["reserved_names"] == ["RESULT_ADDR", "RESULT_SIZE"]
    hdr = parse_c_defines(GENERATED / "cacheflex_memmap.h")
    assert hdr["CF_MM_RUN_PARAMS_BASE"] == 0x8FEFF000 and hdr["CF_MM_HOST_SHARED_SIZE"] == 0x00EFF000
    assert hdr["CF_PB_MAGIC_VALUE"] == 0x42504643 and hdr["CF_PB_PARAM_STRIDE"] == stride
    assert hdr["CF_PB_PARAM_NAME_BYTES"] == 24 and hdr["CF_PB_MAX_PARAMS"] == 32
    start = [t for t in reg["host_registers"]["control_rules"] if t.startswith("START is accepted only")]
    assert len(start) == 1 and "[0x8FEFF000, 0x8FF00000)" in start[0] and "state is validated first" in start[0]


def test_reserved_run_param_page_enforcement(reg):
    sec4 = _spec_section("U50_FPGA_HOST_SPEC.md", 4)
    log = (CONTRACTS / "decision_log.md").read_text(encoding="utf-8")
    r12 = re.search(r"^## R12 [^\n]*\n(.*?)(?=^## |\Z)", log, re.S | re.M).group(0)
    rtl = (CONTRACTS.parent / "fpga/u50/rtl/cf_u50_hreg_ctrl.sv").read_text(encoding="utf-8")

    for tok in (
        "0x8FEFF000",
        "0x8FF00000",
        "ERROR_CODE = 0x01",
        "ERROR_CODE = 0x02",
        "cf_u50_hreg_ctrl.sv",
        "TASK-24",
        "R12",
        "IMAGE",
        "INPUT",
        "RESULT",
    ):
        assert tok in sec4, f"U50_FPGA_HOST_SPEC.md §4 missing {tok!r}"
    assert "historical" in sec4.lower()

    for tok in (
        "cf_u50_hreg_ctrl.sv",
        "TASK-24",
        "[0x8FEFF000, 0x8FF00000)",
        "Historical bitstream note",
    ):
        assert tok in r12, f"decision_log.md R12 missing {tok!r}"
    assert "the card does not" not in r12
    assert "pending `START` check" not in r12

    for tok in ("PB_LO", "PB_END", "MM_RUN_PARAMS_BASE", "MM_RUN_PARAMS_SIZE"):
        assert tok in rtl, f"cf_u50_hreg_ctrl.sv missing {tok!r}"


def test_completion_rules(reg):
    """one rule per phase: quiescence, guest cache flush (0x05), AXI drain (BUSY kept, 0x03), SOFT_RESET response"""
    quiet, flush, drain, reset = reg["host_registers"]["completion_rules"]
    assert "STATUS.BUSY == 0 and nothing else" in quiet
    assert "ERROR_CODE = 0x05" in flush and "keeps its own ERROR_CODE" in flush and "neither DONE nor FAULT" in flush
    assert "ERROR_CODE = 0x03" in drain and "FAULT together with BUSY == 1" in drain
    assert "not quiescence" in reset


def test_host_registers(reg):
    hr = reg["host_registers"]
    offs = [to_int(r["offset"]) for r in hr["registers"]]
    assert offs == sorted(offs) and len(set(offs)) == len(offs)
    assert all(o % 4 == 0 and 0 <= o <= 0x7C for o in offs)
    assert to_int(hr["device_id"]) == 0x43465535
    bases = {(b["flow"], b["control_protocol"]): to_int(b["host_reg_base"]) for b in hr["base_offsets"]}
    assert bases == {("flow_b", "custom AXI4-Lite"): 0, ("flow_a", "ap_ctrl_none"): 0,
                     ("flow_a", "ap_ctrl_hs"): 0x100, ("flow_a", "ap_ctrl_chain"): 0x100}
    hdr = parse_c_defines(GENERATED / "cacheflex_host_regs.h")
    for r in hr["registers"]:
        assert hdr["CF_HREG_" + r["name"]] == to_int(r["offset"])


# ------------------------------------------------------------ guest ABI / FP16 gating

def test_fp16_isa_gating(reg):
    g = reg["guest_abi"]
    assert g["march"] == "rv64imafdv" and g["mabi"] == "lp64d"
    assert set(forbidden_isa_extensions(reg)) == {"zvfh", "zfhmin", "zfh"}
    assert all(not re.search(r"z(v)?fh", m) for m in [g["march"]] + g["march_alternatives"])
    assert isa_string_allowed(reg, "rv64imafdv")
    assert isa_string_allowed(reg, "rv64imafdcv_zicsr_zifencei")
    for bad in ("rv64imafdv_zvfh", "rv64gc_zfhmin_zve64d", "rv64imafdcv_zfh", "rv64gcv_zvfh_zicsr"):
        assert not isa_string_allowed(reg, bad), bad
    rt = parse_c_defines(GENERATED / "cacheflex_runtime.h")
    assert rt["CF_GUEST_MARCH"] == "rv64imafdv"


# ------------------------------------------------------------ tolerances

def test_tolerance_policies(reg):
    assert thresholds(reg, "exact_bitwise") == (0.0, 0.0)
    assert thresholds(reg, "fp32_widening_or_small_k") == (1e-3, 2e-3)
    atol, rtol = thresholds(reg, "fp16_accum_large_k", k=256)
    assert atol == pytest.approx(0.02) and rtol == 1e-2
    assert select_policy(reg, 64, False) == "fp32_widening_or_small_k"
    assert select_policy(reg, 4096, True) == "fp32_widening_or_small_k"
    assert select_policy(reg, 65, False) == "fp16_accum_large_k"
    ref = [0.1 * i for i in range(1, 65)]
    assert evaluate(reg, ref, ref, "exact_bitwise")["verdict"] == "PASS"
    assert evaluate(reg, [r + 1e-9 for r in ref], ref, "exact_bitwise")["verdict"] == "FAIL"
    near = [r * (1 + 1e-3) for r in ref]
    assert evaluate(reg, near, ref, "fp32_widening_or_small_k")["verdict"] == "PASS"
    assert evaluate(reg, [r * 1.01 for r in ref], ref, "fp32_widening_or_small_k")["verdict"] == "FAIL"
    assert evaluate(reg, ref[:-1] + [float("nan")], ref, "fp16_accum_large_k", k=128)["verdict"] == "FAIL"
    pols = {p["name"]: p["frobenius_rel_max"] for p in reg["numerical_tolerances"]["policies"]}
    assert pols == {"exact_bitwise": 0.0, "fp32_widening_or_small_k": 2e-3, "fp16_accum_large_k": 1e-2}


# ------------------------------------------------------------ spec text conformance
# The registry is checked against the tables, lists and C prototypes of specs_cacheflex/ itself, so a spec edit
# that is not mirrored in the registry (or the reverse) fails check-contracts.

SPECS = REPO_ROOT / "specs_cacheflex"


def _spec_section(spec, number):
    """Body of '## <number>. ...' in specs_cacheflex/<spec>, up to the next '## ' heading."""
    m = re.search(r"^## %d\. [^\n]*\n(.*?)(?=^## |\Z)" % number, (SPECS / spec).read_text(encoding="utf-8"),
                  re.M | re.S)
    assert m, (spec, number)
    return m.group(1)


def _rows(text, first):
    """Cells of the markdown table rows of text whose first cell matches the regex first."""
    rows = [[c.strip() for c in l.strip().strip("|").split("|")] for l in text.splitlines() if l.lstrip().startswith("|")]
    return [r for r in rows if re.match(first, r[0])]


def _ticks(text):
    return re.findall(r"`([^`]+)`", text)


def _norm(text):
    return re.sub(r"[^A-Za-z0-9]+", "_", text).strip("_").upper()


def _protos(text):
    """Whitespace-normalized 'int cf_*(...)' prototypes of the ```c blocks of text."""
    out = []
    for block in re.findall(r"```c\n(.*?)```", text, re.S):
        out += [" ".join(p.split()) for p in re.findall(r"\bint\s+cf_\w+\s*\([^)]*\)", re.sub(r"//[^\n]*", "", block))]
    return out


def test_spec_isa_table(reg):
    """ISA_ABI_SPEC section 1: opcode space, funct3/funct7, privilege and operands of the seven ops."""
    rows = {_ticks(r[0])[0]: r for r in _rows(_spec_section("ISA_ABI_SPEC.md", 1), r"`spm_")}
    assert list(rows) == MNEMONICS
    for ins in instructions(reg):
        operands, priv, enc = rows[ins["mnemonic"]][1], rows[ins["mnemonic"]][2], rows[ins["mnemonic"]][-1]
        m, k = compute_match_mask(ins)
        space = re.search(r"`(custom-[01])` \(`(0x[0-9A-Fa-f]{2})`\)", enc)
        assert space and space.group(1) == ins["opcode_space"] and int(space.group(2), 16) == m & 0x7F, enc
        f3 = re.search(r"funct3=([01]{3})", enc)
        assert f3 and int(f3.group(1), 2) == (m >> 12) & 7, enc
        # Every fixed field the cell names (funct7, [31:26], rd, rs2 = 0; vm = [25] free) is exactly the decode mask.
        fixed = {"funct7": (25, 0x7F), "[31:26]": (26, 0x3F), "rd": (7, 0x1F), "rs2": (20, 0x1F)}
        want = 0x707F
        for name, val in re.findall(r"`(funct7|\[31:26\]|rd|rs2)=([01]+)`", enc):
            lsb, width = fixed[name]
            want |= width << lsb
            assert (m >> lsb) & width == int(val, 2), (name, enc)
        assert k == want, (ins["mnemonic"], hex(k), hex(want))
        assert ("`vm=[25]`" in enc) == (ins["mnemonic"] in ("spm_ld", "spm_st")), enc  # bit 25 left out of want
        assert ins["privilege"] == ("U" if "User" in priv else "S"), priv
        assert set(ins["asm_operands"]) <= set(_ticks(operands)), operands


def test_spec_csr_map(reg):
    """ISA_ABI_SPEC section 4: CSR names, addresses and the read-only spm_status."""
    rows = {_ticks(r[0])[0]: r for r in _rows(_spec_section("ISA_ABI_SPEC.md", 4), r"`spm_")}
    spec = {n: (int(_ticks(r[1])[0], 16), "RO" if re.search(r"\bRO\b", r[0]) else "RW") for n, r in rows.items()}
    assert spec == {c["name"]: (to_int(c["address"]), c["access"]) for c in reg["csrs"]["registers"]}
    # Bitfields: `[msb:lsb]` NAME (note) or a reserved `[msb:lsb]=0` (WARL, legal value 0).
    for name in ("spm_ctl", "spm_status"):
        c = csr(reg, name)
        got = {}
        for msb, lsb, zero, fname, note in re.findall(r"`\[(\d+)(?::(\d+))?\](=0)?`\s*([A-Z0-9_]*)(?:\s*\(([^)]*)\))?",
                                                     rows[name][2]):
            msb, lsb = int(msb), int(lsb or msb)
            if zero:
                assert not fname and note in ("", "WARL"), rows[name][2]
                fname = next(f["name"] for f in c["fields"] if (f["msb"], f["lsb"]) == (msb, lsb))
                assert fname.startswith("RESERVED") and _fields(reg, name)[fname][2] == "WARL"
                continue
            got[fname] = (msb, lsb)
            acc = _fields(reg, name)[fname][2]
            if note in ("RO", "W1C"):
                assert acc == note, (name, fname)
            elif name == "spm_ctl":
                assert acc == "RW" and not note, (name, fname)
            if note.startswith("`0x") or note.strip("`").isdigit():
                assert to_int(c["constant_fields"][fname]) == int(note.strip("`"), 0), (fname, note)
        assert got == {f: v[:2] for f, v in _fields(reg, name).items() if not f.startswith("RESERVED")}
        assert sum(v[0] - v[1] + 1 for v in _fields(reg, name).values()) == 64
    vlenb = re.search(r"VLENB \(`(\d+)\.\.(\d+)`\)", rows["spm_status"][2]).groups()
    vlenbs = [pr["vlenb"] for pr in profiles(reg)]
    assert tuple(map(int, vlenb)) == (min(vlenbs), max(vlenbs))


def test_spec_runtime_api_and_uapi(reg):
    """ISA_ABI_SPEC section 5 and COMPILER_SW_SPEC section 3 prototypes; /dev/cacheflex ioctls and error names."""
    isa5 = _spec_section("ISA_ABI_SPEC.md", 5)
    spec = _protos(isa5) + _protos(_spec_section("COMPILER_SW_SPEC.md", 3))
    assert len(spec) == len(set(spec)) and set(spec) == {" ".join(f.split()) for f in reg["runtime_api"]["functions"]}
    u = reg["linux_uapi"]
    cmds = re.search(r"versioned `ioctl` commands \(([^)]*)\)", isa5)
    assert cmds and _ticks(cmds.group(1)) == [c["name"][len("CF_IOC_"):] for c in u["commands"]]
    assert "`%s`" % u["device"] in isa5
    assert "`ABI-LNX-01..03`" in isa5 and u["requirements"] == ["ABI-LNX-01", "ABI-LNX-02", "ABI-LNX-03"]
    # Linux userspace defines ENOTSUP as EOPNOTSUPP (95); the registry uses the kernel's name.
    errnos = {{"ENOTSUP": "EOPNOTSUPP"}.get(e, e) for e in re.findall(r"\bE[A-Z]{3,}\b", isa5)}
    osk = re.search(r"`OSK-009\.\.011`[^\n]*", _spec_section("OS_LINUX_SPEC.md", 2)).group(0)
    errnos |= {{"ENOTSUP": "EOPNOTSUPP"}.get(e, e) for e in re.findall(r"\bE[A-Z]{3,}\b", osk)}
    assert {"EOPNOTSUPP", "EINVAL", "EPERM", "ENOSPC", "EFAULT", "EBUSY"} <= errnos <= set(u["errno"])
    notsup = next(e for e in reg["runtime_api"]["error_codes"] if e["errno"] == "EOPNOTSUPP")
    assert notsup["value"] == -95 and "ENOTSUP" in notsup["description"]


def test_spec_cf_caps_fields(reg):
    """COMPILER_SW_SPEC section 3 cf_caps_t: the registry struct is exactly the spec's 32-byte, 8 x uint32_t struct,
    field for field and in order (SPE-69, decision R6)."""
    body = re.search(r"typedef struct\s*\w*\s*\{(.*?)\}\s*cf_caps_t;", _spec_section("COMPILER_SW_SPEC.md", 3), re.S)
    decls = [d.strip() for d in body.group(1).split(";") if d.strip()]
    assert all(re.fullmatch(r"uint32_t\s+\w+", d) for d in decls), decls
    caps = reg["runtime_api"]["caps_struct"]
    assert [d.split()[1] for d in decls] == [f["name"] for f in caps["fields"]]
    assert {f["type"] for f in caps["fields"]} == {"u32"} and caps["size_bytes"] == 4 * len(decls) == 32
    assert "single 32-byte `cf_caps_t`" in _spec_section("COMPILER_SW_SPEC.md", 3)


def test_spec_sw009_tolerances(reg):
    """COMPILER_SW_SPEC section 3 SW-009: combined allclose with its guard, ratified thresholds, input ranges."""
    sw = re.search(r"`SW-009`.*?(?=\n- `SW-010)", _spec_section("COMPILER_SW_SPEC.md", 3), re.S).group(0)
    nt = reg["numerical_tolerances"]
    pol = {q["name"]: q for q in nt["policies"]}
    guard = re.search(r"\|actual - ref\| <= atol \+ rtol \* max\(\|ref\|, ([0-9e.-]+)\)", sw)
    assert guard and float(guard.group(1)) == nt["metrics"]["rel_guard"]
    assert "max(||ref||_F, %s)" % guard.group(1) in sw and "rel_guard" in nt["metrics"]["frobenius_rel_err"]
    small = re.search(r"`K <= 64` requires `atol <= ([0-9e.-]+)`, `rtol <= ([0-9e.-]+)`, Frobenius rel err `<= ([0-9e.-]+)`",
                      sw)
    q = pol["fp32_widening_or_small_k"]
    assert small and tuple(map(float, small.groups())) == (q["atol"], q["rtol"], q["frobenius_rel_max"])
    large = re.search(r"`atol <= ([0-9e.-]+) \* sqrt\(K / ([0-9.]+)\)`, `rtol <= ([0-9e.-]+)`, "
                      r"Frobenius rel err `<= ([0-9e.-]+)`", sw)
    q = pol["fp16_accum_large_k"]
    assert large and tuple(map(float, large.groups())) == \
        (q["atol_coefficient"], q["atol_k_ref"], q["rtol"], q["frobenius_rel_max"])
    ranges = {op.lower(): [float(lo), float(hi)]
              for lo, hi, op in re.findall(r"`\[(-?[0-9.]+), (-?[0-9.]+)\]` for (\w+)", sw)}
    assert ranges == {k: v for k, v in nt["input_ranges"].items() if k != "rule"}
    assert "1.5% checksum" in sw and "1.5% checksum" in nt["forbidden"]


def test_spec_gemm_workloads(reg):
    """BENCHMARK_PERF_SPEC section 2: the W1-W7 table (BLIS M, K, N) behind the registry's gemm shape and SW-009 K,
    and the co-design rule range CD-001..CD-012 with the CD-012 fidelity guardrails."""
    text = (SPECS / "BENCHMARK_PERF_SPEC.md").read_text(encoding="utf-8")
    assert re.search(r"^## 2\. [^\n]*\(`CD-001` – `CD-012`\)$", text, re.M)
    sec2 = _spec_section("BENCHMARK_PERF_SPEC.md", 2)
    assert "`CD-012` **Workload Fidelity & Fairness Guardrails:**" in sec2 and "`C08`" in sec2
    assert re.search(r"^\| ID \| Model / Operator \| M \| K \| N \| Character \|$", sec2, re.M)
    shapes = {_ticks(r[0])[0]: tuple(int(x) for x in r[2:5]) for r in _rows(sec2, r"`W\d`")}
    assert list(shapes) == ["W%d" % i for i in range(1, 8)]
    assert len(set(shapes.values())) == 7  # CD-012: distinct, non-degenerate shapes
    gemm = reg["result_schema"]["pass_rules"]["numeric"]["shape_ops"]["gemm"]
    assert gemm["dims"] == ["M", "N", "K"] and gemm["reduction_dims"] == ["K"] and "W1-W7 list M, K, N" in gemm["note"]
    # SW-009 policy by reduction length: only W6 (K = 64) stays on the fixed-atol policy.
    pol = {w: select_policy(reg, k, fp32_widening=False) for w, (_, k, _) in shapes.items()}
    assert pol == {w: "fp32_widening_or_small_k" if w == "W6" else "fp16_accum_large_k" for w in shapes}


def _hreg_bits(text):
    out = []
    for part in re.split(r",\s*", text):
        m = re.match(r"\s*bit(\d+)\s+(.*)$", part)
        if m:
            out.append((int(m.group(1)), _norm(re.sub(r"\([^)]*\)", "", m.group(2))), "(sticky)" in part))
    return out


def test_spec_host_register_map(reg):
    """U50_FPGA_HOST_SPEC section 3: offsets (relative to HOST_REG_BASE), access, magic, bits and error codes."""
    hr = reg["host_registers"]
    sec3 = _spec_section("U50_FPGA_HOST_SPEC.md", 3)
    # HOST_REG_BASE per flow / control protocol (intro paragraph); the table holds relative offsets.
    intro = re.search(r"relative to parameterized \*\*`HOST_REG_BASE`\*\*[^\n]*", sec3).group(0)
    bases = {}
    for b, clause in re.findall(r"\*\*`(0x[0-9A-F]{4})`\*\* under ([^,(]*?)(?:,|\s*\()", intro):
        keys = [("flow_a", pr) for pr in _ticks(clause)] + ([("flow_b", "custom AXI4-Lite")] if "Flow B" in clause else [])
        bases.update({k: int(b, 16) for k in keys})
    assert bases == {(b["flow"], b["control_protocol"]): to_int(b["host_reg_base"]) for b in hr["base_offsets"]}
    assert "| Relative Offset (`HOST_REG_BASE +`) |" in sec3
    spec, sem = {}, {}
    for r in _rows(sec3, r"`0x[0-9A-F]{4}"):
        m = re.fullmatch(r"`0x([0-9A-F]{4})(?:\.\.([0-9A-F]{2}))?`", r[0])
        names = _ticks(r[1])
        if names[-1] == "_LO/_HI":
            names = [n + s for n in names[:-1] for s in ("_LO", "_HI")]
        elif names[0].endswith("_LO/HI"):
            names = [names[0][:-3], names[0][:-6] + "_HI"]
        base = int(m.group(1), 16)
        end = (base & ~0xFF) | int(m.group(2), 16) if m.group(2) else base
        assert end == base + 4 * (len(names) - 1), r
        for i, n in enumerate(names):
            spec[n] = (base + 4 * i, r[2].split("/"))
        sem[names[0]] = r[3]
    assert {n: o for n, (o, _) in spec.items()} == {r["name"]: to_int(r["offset"]) for r in hr["registers"]}
    for r in hr["registers"]:
        assert r["access"] in spec[r["name"]][1], r["name"]
    assert int(re.search(r"Magic `(0x[0-9A-F]+)`", sem["DEVICE_ID"]).group(1), 16) == to_int(hr["device_id"])
    assert int(re.search(r"initial `(0x[0-9A-F]+)`", sem["ABI_VERSION"]).group(1), 16) == to_int(hr["abi_version"])
    for name, key in (("CAPABILITIES", "capability_bits"), ("CONTROL", "control_bits"), ("STATUS", "status_bits")):
        assert _hreg_bits(sem[name]) == [(b["bit"], b["name"], b.get("sticky", False)) for b in hr[key]], name
    codes = [(int(v, 16), _norm(t)) for v, t in re.findall(r"`(0x[0-9A-F]{2})` ([^;]+)", sem["ERROR_CODE"])]
    assert [v for v, _ in codes] == [to_int(e["value"]) for e in hr["error_codes"]]
    assert all(e["name"].startswith(n) for (_, n), e in zip(codes, hr["error_codes"]))


def test_spec_profiles_and_vlen_table(reg):
    """MICROARCH_HW_SPEC section 2 profile matrix and CFG-LNX-01 keys; SPEC.md section 4 VLEN sequence."""
    ps = profiles(reg)
    sec2 = _spec_section("MICROARCH_HW_SPEC.md", 2)
    rows = _rows(sec2, r"`\w+`")
    assert len(rows) == len(ps)
    for r, p in zip(rows, ps):
        slots = re.match(r"[\d/]+", r[5])
        assert (_ticks(r[0])[0], r[1], int(r[2]), int(r[3]), int(r[4]), slots and slots.group()) == \
            (p["id"], p["mode"], p["vlen_bits"], p["vlenb"], p["fp16_elems_lmul1"], p["spm_slots_per_vector"]), r
        assert re.sub(r"[^a-z]", "", r[6].lower()) == re.sub(r"[^a-z]", "", p["category"]), r
    keys = re.search(r"`CFG-LNX-01`[^(]*\(([^)]*)\)", sec2)
    assert _ticks(keys.group(1)) == reg["hardware_profiles"]["linux_readiness_keys"]
    seq = _rows(_spec_section("SPEC.md", 4), r"\d+$")
    assert [int(r[1]) for r in seq] == sorted({p["vlen_bits"] for p in ps})
    for r in seq:
        cf = next(p for p in ps if p["mode"] == "CF" and p["vlen_bits"] == int(r[1]))
        assert (int(r[2]), int(r[3]), re.match(r"[\d/]+", r[4]).group()) == \
            (cf["vlenb"], cf["fp16_elems_lmul1"], cf["spm_slots_per_vector"]), r


def test_spec_sys22_parallel_exception(reg):
    """SPEC.md section 4 owner decision on the SYS-22 order: same id, 16-cell scope and prerequisites in the registry's
    qualification_order and in decision log entry R11."""
    dec = "DEC-SYS22-G5L-PARALLEL-2026-12-22"
    sec4 = _spec_section("SPEC.md", 4)
    order = reg["hardware_profiles"]["qualification_order"]
    log = (CONTRACTS / "decision_log.md").read_text(encoding="utf-8")
    r11 = re.search(r"^## R11 [^\n]*\n(.*?)(?=^## )", log, re.S | re.M).group(0)
    row = re.search(r"^\| R11 \|[^\n]*", log, re.M).group(0)
    assert all(dec in t for t in (sec4, order, r11, row))
    # the default order still leads; the exception is G5L-RTL only and needs 128, then 256
    widths = sorted({p["vlen_bits"] for p in profiles(reg)})
    assert order.startswith("Ascending VLEN %s independently per stage" % " -> ".join(map(str, widths)))
    for needle in ("G5L-RTL only", "PASS at VLEN=128 before VLEN=256", "PASS at VLEN=256 before any of 512, 1024 or 2048",
                   "G3", "G5C-RTL", "U50"):
        assert needle in order, needle
    scope = re.search(r"\*Required 16-cell[^\n]*?:\*(.*?)The remaining 10 matrix cells", sec4).group(1)
    cells = [c for c in _ticks(scope) if not c.endswith("/*")]
    assert len(cells) == len(set(cells)) == 16
    assert not [c for c in cells if "`%s`" % c not in r11]
    # the Linux test matrix is those 16 cells, the 10 BLOCKED ones, and LNX-T07b, which linux_bl never reports
    matrix = {_ticks(r[0])[0]: r[1] for r in _rows(_spec_section("OS_LINUX_SPEC.md", 3), r"`LNX-T")}
    assert "`G5C` only; not a `G5L` cell" in matrix.pop("LNX-T07b")
    assert set(matrix) - {c.split("/")[0] for c in cells} == {"LNX-T%02d" % n for n in range(5, 15)}
    assert "26 cells" in r11 and "`linux_bl` emits no receipt for it" in r11
    # the evidence R11 quotes is the evidence section 4 quotes, and full-RVV G1 stays open
    for needle in ("aeb5e8080d3d9aae1d51a9824a2de63f13864caa05142a561acc437131b1a776", "139,659,099", "rtl_errors=0"):
        assert needle in sec4 and needle in r11, needle
    assert "`LNX-T07b`" in r11 and "OPEN" in r11


def test_spec_sys22_fpga_build_overlap_exception(reg):
    dec = "DEC-SYS22-FPGA-BUILD-OVERLAP-2026-12-30"
    sec4 = _spec_section("SPEC.md", 4)
    sec6 = _spec_section("SPEC.md", 6)
    u50_sec2 = _spec_section("U50_FPGA_HOST_SPEC.md", 2)
    verif_sec1 = _spec_section("VERIFICATION_SPEC.md", 1)
    order = reg["hardware_profiles"]["qualification_order"]
    log = (CONTRACTS / "decision_log.md").read_text(encoding="utf-8")
    r18 = re.search(r"^## R18 [^\n]*\n(.*?)(?=^## |\Z)", log, re.S | re.M).group(0)
    row = re.search(r"^\| R18 \|[^\n]*", log, re.M).group(0)

    assert all(dec in t for t in (sec4, sec6, u50_sec2, verif_sec1, order, r18, row))
    assert reg["registry"]["registry_version"] == "1.0.0"

    for tok in (
        "BUILD-06",
        "BUILD-07a",
        "BUILD-07b",
        "build_order.json",
        "audit_link_cattrip.py",
        "link_cattrip.json",
        "execution.start_utc",
        "link_signoff.py",
        "committed launch scripts/args",
        "rerun in order",
        "premature readiness marks",
        "u50_board",
        "HW-015",
        "FPGA-LNX-01..02",
    ):
        assert tok in order, f"qualification_order missing {tok!r}"
        assert tok in r18, f"decision_log.md R18 missing {tok!r}"

    for tok in (
        "20261230T060000Z-u50-soc-r7",
        "18",
        "test_u50_flow_receipts.py",
        "prose-only",
        "1.0.0",
    ):
        assert tok in r18, f"decision_log.md R18 missing {tok!r}"


def test_spec_l2_geometry_and_memory_map(reg):
    """MICROARCH_HW_SPEC section 3 (HW-006..008 reference geometry) and section 4 (guest physical map)."""
    g = reg["spm"]["geometry"]
    hw = re.search(r"`HW-006\.\.008`[^\n]*", _spec_section("MICROARCH_HW_SPEC.md", 3)).group(0)
    nums = {re.sub(r"^[\d,]+\s*", "", t): int(re.match(r"[\d,]+", t).group().replace(",", ""))
            for t in _ticks(hw) if re.match(r"\d", t)}
    assert nums == {"KiB": g["l2_bytes"] // 1024, "ways": g["l2_ways"], "B lines": g["line_bytes"], "sets": g["sets"],
                    "slots": g["slots_total"], "KiB/way": g["way_bytes"] // 1024}
    mm = reg["memory_map"]
    body = re.search(r"\*Ratified guest physical map[^\n]*?:\*([^\n]*)", _spec_section("MICROARCH_HW_SPEC.md", 4)).group(1)
    spec = {re.sub(r"^(and )?(guest )?", "", lab): int(a.replace("_", ""), 16)
            for lab, a in re.findall(r"([A-Za-z][\w /]*?)\s+`(0x[0-9A-F_]+)`", body)}
    names = {"Debug": "DEBUG", "Error": "ERROR_DEVICE", "BootROM": "BOOTROM", "SerialTL": "SERIAL_TL_ROM",
             "MMIO": None, "CLINT": "CLINT", "L2 Control": "L2_CTRL", "PLIC": "PLIC", "UART": "UART0",
             "RAM / HBM2 starting": "DRAM"}
    assert set(spec) == set(names), sorted(spec)
    base = {r["name"]: to_int(r["base"]) for r in mm["regions"]}
    # Every region section 4 names is frozen at the same base; the registry adds only the testchipip BootAddrReg
    # inside the boot window, which section 4 does not name (memory_map.spec_ratification).
    assert {n: spec[lab] for lab, n in names.items() if n} == {n: base[n] for n in names.values() if n}
    assert set(base) - set(names.values()) == {"BOOT_ADDR_REG"} and "0x0000_4000" in mm["spec_ratification"]
    assert base["BOOT_ADDR_REG"] <= to_int(mm["windows"]["boot_low"]["limit"])
    mmio = re.search(r"MMIO `(0x[0-9A-F_]+)`\W{1,3}`(0x[0-9A-F_]+)`", body)
    lo, hi = (int(x.replace("_", ""), 16) for x in mmio.groups())
    assert (lo, hi) == (to_int(mm["windows"]["mmio"]["base"]), to_int(mm["windows"]["mmio"]["limit"]))
    assert all(lo <= spec[lab] <= hi for lab in ("CLINT", "L2 Control", "PLIC", "UART"))
    assert spec["RAM / HBM2 starting"] == to_int(mm["windows"]["dram"]["base"])
    assert "spec_proposal_delta" not in mm and "is superseded" in mm["spec_ratification"]


def test_spec_boot_modes_receipts_and_stamp(reg):
    """OS_LINUX_SPEC section 1 boot modes; VERIFICATION_SPEC section 6 enumerations and mandatory keys; ISA_ABI_SPEC
    section 6 IC-001 fields in the image manifest."""
    modes = re.search(r"boot modes \(([^)]*)\)", _spec_section("OS_LINUX_SPEC.md", 1))
    assert _ticks(modes.group(1)) == [m["name"] for m in reg["memory_map"]["boot_modes"]]
    sec6 = _spec_section("VERIFICATION_SPEC.md", 6)
    rs = reg["result_schema"]
    for key in ("environment", "runtime_mode", "status", "classification"):
        m = re.search(r"`%s`[^:\n]*: `([^`]+)`" % key, sec6)
        assert m and [v.strip() for v in m.group(1).split("|")] == rs["enumerations"][key], key
    keys = re.search(r"\*\*Mandatory Top-Level Keys:\*\*([^\n]*)", sec6).group(1)
    while re.search(r"\([^()]*\)", keys):
        keys = re.sub(r"\([^()]*\)", "", keys)
    assert _ticks(keys) == rs["required_top_level"]
    ic001 = re.search(r"`IC-001`([^\n]*)", _spec_section("ISA_ABI_SPEC.md", 6)).group(1)
    fields = [t for t in _ticks(ic001) if re.fullmatch(r"[a-z_]+", t)]
    assert len(fields) == 7 and set(fields) <= {f["name"] for f in reg["image_manifest"]["required_fields"]}


# ------------------------------------------------------------ drift + parity

def test_generator_check_zero_drift():
    r = subprocess.run([sys.executable, str(CONTRACTS / "gen_contracts.py"), "--check"],
                       cwd=str(REPO_ROOT), capture_output=True, text=True)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "zero drift" in r.stdout


def test_generator_check_detects_drift(tmp_path):
    out = tmp_path / "gen"
    subprocess.run([sys.executable, str(CONTRACTS / "gen_contracts.py"), "--generate", "--out-dir", str(out)],
                   cwd=str(REPO_ROOT), check=True, capture_output=True)
    hdr = out / "cacheflex_isa.h"
    hdr.write_text(hdr.read_text().replace("0xFE007FFFu", "0xFE007FFEu", 1))
    r = subprocess.run([sys.executable, str(CONTRACTS / "gen_contracts.py"), "--check", "--out-dir", str(out)],
                       cwd=str(REPO_ROOT), capture_output=True, text=True)
    assert r.returncode != 0
    (out / "cacheflex_memmap.h").unlink()
    r = subprocess.run([sys.executable, str(CONTRACTS / "gen_contracts.py"), "--check", "--out-dir", str(out)],
                       cwd=str(REPO_ROOT), capture_output=True, text=True)
    assert r.returncode != 0


def test_generated_banner_pins_registry(reg):
    import hashlib
    sha = hashlib.sha256((CONTRACTS / "interface_registry.json").read_bytes()).hexdigest()
    for p in sorted(GENERATED.iterdir()):
        assert sha in p.read_text(encoding="utf-8"), p.name


def test_c_scala_json_parity(reg, c_isa, scala, asm_table):
    sc_insn, sc_csr, sc_fault = scala["Insn"], scala["Csr"], scala["SpmFault"]
    table = {i["mnemonic"]: i for i in asm_table["instructions"]}
    for ins in instructions(reg):
        m, k = compute_match_mask(ins)
        up = ins["mnemonic"].upper()
        assert c_isa["CF_MATCH_" + up] == sc_insn[up + "_MATCH"] == to_int(table[ins["mnemonic"]]["match"]) == m
        assert c_isa["CF_MASK_" + up] == sc_insn[up + "_MASK"] == to_int(table[ins["mnemonic"]]["mask"]) == k
        assert sc_insn[up + "_BITPAT"] == table[ins["mnemonic"]]["bitpat"] == match_mask_to_bitpat(m, k)
        assert sc_insn[up + "_PRIVILEGED"] == (ins["privilege"] == "S")
    for c in reg["csrs"]["registers"]:
        up = c["name"].upper()
        assert c_isa["CF_CSR_" + up] == sc_csr[up] == to_int(c["address"])
        for f in c["fields"]:
            key = "%s_%s" % (up, f["name"])
            assert c_isa["CF_%s_SHIFT" % key] == sc_csr[key + "_LSB"] == f["lsb"]
            assert c_isa["CF_%s_WIDTH" % key] == sc_csr[key + "_WIDTH"] == f["msb"] - f["lsb"] + 1
            assert c_isa["CF_%s_MASK" % key] == field_mask(f["msb"], f["lsb"])
    for fname, val in csr(reg, "spm_status")["constant_fields"].items():
        assert c_isa["CF_SPM_STATUS_%s_VALUE" % fname] == sc_csr["SPM_STATUS_%s_VALUE" % fname] == to_int(val)
    for c in reg["csrs"]["registers"]:
        up = c["name"].upper()
        if "alignment" in c:
            assert c_isa["CF_%s_ALIGN_BYTES" % up] == sc_csr["%s_ALIGN_BYTES" % up] == c["alignment"]["bytes"]
        else:
            assert "CF_%s_ALIGN_BYTES" % up not in c_isa
    assert c_isa["CF_CAUSE_SPM_FAULT"] == sc_fault["Cause"] == 24
    for name, code in fault_codes(reg).items():
        assert c_isa["CF_SPM_FAULT_" + name] == sc_fault[name] == code
    for o in reg["exceptions"]["spm_fault"]["op_ids"]:
        assert c_isa["CF_OP_ID_" + o["name"].upper()] == sc_fault["OP_" + o["name"].upper()] == o["op_id"]
    assert scala["CacheFlexContracts"]["RegistryVersion"] == c_isa["CF_REGISTRY_VERSION"] == "1.0.0"
    g = reg["spm"]["geometry"]
    assert (scala["Spm"]["WayBytes"], scala["Spm"]["MaxSpmWays"], scala["Spm"]["BridgeBytes"]) == \
        (g["way_bytes"], g["max_spm_ways"], 64)
    mm = parse_c_defines(GENERATED / "cacheflex_memmap.h")
    for r in reg["memory_map"]["regions"]:
        assert mm["CF_MM_%s_BASE" % r["name"]] == scala["MemMap"]["%s_BASE" % r["name"]] == to_int(r["base"])
    hr = scala["HostRegs"]
    for r in reg["host_registers"]["registers"]:
        assert hr[r["name"]] == to_int(r["offset"])
    prof = parse_c_defines(GENERATED / "cacheflex_profiles.h")
    for p in profiles(reg):
        assert prof["CF_PROFILE_%s_CODE" % re.sub(r"\W", "", p["id"]).upper()] == to_int(p["code"])


# ------------------------------------------------------------ source lock / host / readiness / ADR

def _json(name):
    return json.loads((CONTRACTS / name).read_text(encoding="utf-8"))


def _source_lock_module():
    import importlib.util
    spec = importlib.util.spec_from_file_location("cf_source_lock", REPO_ROOT / "scripts/lib/source_lock.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_source_lock_untracked_files_are_dirty(tmp_path):
    """TT-01 / check-sources: a pinned checkout with a new untracked source file is not clean; .gitignore'd
    outputs (out/) do not count."""
    sl = _source_lock_module()
    repo = tmp_path / "pin"
    repo.mkdir()
    git = ["git", "-c", "user.name=t", "-c", "user.email=t@t", "-c", "commit.gpgsign=false"]
    (repo / "a.scala").write_text("object A\n")
    (repo / ".gitignore").write_text("out/\n")
    for cmd in (["init", "-q"], ["add", "-A"], ["commit", "-q", "-m", "pin"]):
        subprocess.run(git + cmd, cwd=str(repo), check=True, capture_output=True)
    head = subprocess.run(["git", "rev-parse", "HEAD"], cwd=str(repo), capture_output=True, text=True).stdout.strip()
    pin = {"path": str(repo), "sha": head}
    assert sl.worktree_changes(repo) == [] and sl.pin_state(pin)["clean"] is True
    (repo / "out").mkdir()
    (repo / "out" / "build.log").write_text("ignored\n")
    assert sl.worktree_changes(repo) == [] and sl.pin_state(pin)["clean"] is True
    (repo / "b.scala").write_text("object B\n")
    assert sl.worktree_changes(repo) == ["?? b.scala"]
    state = sl.pin_state(pin)
    assert state["matches_pin"] is True and state["clean"] is False
    assert sl.tt01([dict(pin, required_for_tt01=True)])["verdict"] == "FAIL"
    (repo / "b.scala").unlink()
    (repo / "a.scala").write_text("object A2\n")
    assert sl.worktree_changes(repo) == [" M a.scala"]
    assert '"--untracked-files=no"' not in (REPO_ROOT / "scripts/lib/source_lock.py").read_text()


def test_source_lock_matches_parent_gitlinks():
    lock = _json("source_lock.json")
    pins = {p["path"]: p for p in lock["pins"]}
    out = subprocess.run(["git", "ls-tree", "HEAD", "3rdparty/"], cwd=str(REPO_ROOT), capture_output=True,
                         text=True, check=True).stdout
    links = {l.split("\t")[1]: l.split()[2] for l in out.splitlines() if l.split()[0] == "160000"}
    assert set(links) == {p for p, v in pins.items() if v["container"] == "."}
    for path, sha in links.items():
        assert pins[path]["sha"] == sha, path
    for p in lock["pins"]:
        assert p["sha"] and re.fullmatch(r"[0-9a-f]{40}", p["sha"]), p["path"]
    required = {"3rdparty/chipyard/generators/" + s for s in ("boom", "rocket-chip", "sifive-cache", "sifive-blocks",
                                                               "testchipip", "rocket-chip/hardfloat",
                                                               "rocket-chip/cde")}
    required |= {"3rdparty/chipyard/fpga/fpga-shells", "3rdparty/chipyard/software/firemarshal"}
    assert required <= set(pins)
    for pid in ("PLAT-01", "PLAT-03", "PLAT-04", "PLAT-05", "PLAT-06"):
        assert lock["plat_checks"][pid]["verdict"] == "PASS", pid
    # PLAT-02: Ocelot changes land in generators/boom; the riscv-ocelot mirror follows only at release milestones.
    synced = pins["3rdparty/chipyard/generators/boom"]["sha"] == pins["3rdparty/riscv-ocelot"]["sha"]
    assert lock["plat_checks"]["PLAT-02"]["verdict"] == ("PASS" if synced else "DIVERGED")
    assert lock["tt01_snapshot"]["verdict"] in ("PASS", "BLOCKED")


def _need_commit(path, sha):
    """This check may run where submodules are not materialized (check_contracts.sh) or are left at another commit."""
    if subprocess.run(["git", "cat-file", "-e", sha + "^{commit}"], cwd=str(REPO_ROOT / path),
                      capture_output=True).returncode:
        pytest.skip("the checkout of %s does not have the pinned commit %s" % (path, sha))


@pytest.mark.skipif(not cfaudit.sources_available(), reason="3rdparty/chipyard not checked out")
def test_ocelot_mirror_can_fast_forward_to_boom():
    """BUILD_REPRO_SPEC section 1: between releases the mirror may lag behind generators/boom, never fork from it."""
    pins = {p["path"]: p["sha"] for p in _json("source_lock.json")["pins"]}
    _need_commit("3rdparty/chipyard/generators/boom", pins["3rdparty/chipyard/generators/boom"])
    r = subprocess.run(["git", "merge-base", "--is-ancestor", pins["3rdparty/riscv-ocelot"],
                        pins["3rdparty/chipyard/generators/boom"]],
                       cwd=str(REPO_ROOT / "3rdparty/chipyard/generators/boom"), capture_output=True, text=True)
    assert r.returncode == 0, r.stderr or "the riscv-ocelot pin is not an ancestor of the generators/boom pin"


@pytest.mark.skipif(not cfaudit.sources_available(), reason="3rdparty/chipyard not checked out")
def test_source_lock_nested_pins_live():
    pins = _json("source_lock.json")["pins"]
    sha = {p["path"]: p["sha"] for p in pins}
    for p in pins:
        if p["container"] == ".":
            continue
        cont = REPO_ROOT / p["container"]
        sub = p["path"][len(p["container"]) + 1:]
        _need_commit(p["container"], sha[p["container"]])
        out = subprocess.run(["git", "ls-tree", sha[p["container"]], "--", sub], cwd=str(cont), capture_output=True,
                             text=True)
        assert out.returncode == 0 and out.stdout.split()[2] == p["sha"], p["path"]


def test_host_tools_snapshot():
    h = _json("host_tools.json")
    tools = {t["name"]: t for t in h["tools"]}
    exp = {"riscv64-unknown-elf-gcc": ("/opt/eda_tools/vortex_tools/riscv64-gnu-toolchain/bin/riscv64-unknown-elf-gcc",
                                       "13.2.0"),
           "verilator": ("/opt/eda_tools/vortex_tools/verilator/bin/verilator", "5.026"),
           "chisel-env": ("/workspace/local_tools/bin/chisel-env.sh", "1.99.1"),
           "vivado": ("/opt/eda_tools/AMD/2025.1/Vivado/bin/vivado", "2025.1"),
           "vitis": ("/opt/eda_tools/AMD/2025.1/Vitis/bin/v++", "2025.1")}
    for name, (path, ver) in exp.items():
        assert tools[name]["path"] == path and tools[name]["expected_version"] == ver, name
    for name in ("gcc14", "python3", "pytest"):
        assert name in tools
    assert h["disk"]["path"] == "/data2" and "free_gib" in h["disk"]
    assert h["server_safety"]["SBT_OPTS"] == "-Xmx8g -Xss8m" and h["server_safety"]["make_jobs"] == 8
    for name in ("u50_card", "xrt", "gem5_arm"):
        assert tools[name]["ok"] or name in h["blocked_capabilities"]


def _find_pytest(tmp_path, ok, env_py=None):
    """Run cf_find_pytest with stub python3/python3.1x/pytest executables; ok = names whose stub succeeds."""
    bindir = tmp_path / "bin"
    bindir.mkdir(parents=True)
    for name in ("python3", "python3.13", "python3.12", "python3.11", "pytest", "envpy"):
        (bindir / name).write_text("#!/bin/sh\nexit %d\n" % (0 if name in ok else 1))
        (bindir / name).chmod(0o755)
    env = {"PATH": "%s:/usr/bin:/bin" % bindir, "HOME": str(tmp_path), "TMPDIR": str(tmp_path)}
    if env_py:
        env["CF_PYTEST_PYTHON"] = str(bindir / env_py)
    r = subprocess.run(["bash", "-c", 'source scripts/lib/common.sh; cf_find_pytest; rc=$?; '
                        'echo "$rc"; for w in "${CF_PYTEST_CMD[@]}"; do echo "${w##*/}"; done'],
                       cwd=str(REPO_ROOT), env=env, capture_output=True, text=True)
    lines = r.stdout.split()
    return int(lines[0]), lines[1:]


def test_pytest_discovery_order(tmp_path):
    """CF_PYTEST_PYTHON (authoritative) > python3 -m pytest > pytest on PATH; nothing is installed."""
    assert _find_pytest(tmp_path / "a", {"python3", "pytest", "envpy"}, "envpy") == (0, ["envpy", "-m", "pytest"])
    assert _find_pytest(tmp_path / "b", {"python3", "pytest"}, "envpy") == (1, [])
    assert _find_pytest(tmp_path / "c", {"python3", "pytest"}) == (0, ["python3", "-m", "pytest"])
    assert _find_pytest(tmp_path / "d", {"python3.12", "pytest"}) == (0, ["python3.12", "-m", "pytest"])
    assert _find_pytest(tmp_path / "e", {"pytest"}) == (0, ["pytest"])


def _domain_check(root, call="cf_domain_check demo pre/test_pre.py tests/demo G-01 demo"):
    """Run scripts/lib/domain_check.sh against a scratch CF_ROOT; returns (exit code, output)."""
    script = ('source "$REPO/scripts/lib/common.sh"; source "$REPO/scripts/lib/domain_check.sh"; '
              'CF_ROOT="$SCRATCH"; CF_CHECK_NAME=demo; %s' % call)
    env = {"PATH": "/usr/bin:/bin", "REPO": str(REPO_ROOT), "SCRATCH": str(root), "TMPDIR": str(root),
           "CF_PYTEST_PYTHON": sys.executable, "HOME": str(root)}
    r = subprocess.run(["bash", "-c", script], env=env, capture_output=True, text=True, timeout=300)
    return r.returncode, r.stdout + r.stderr


def test_domain_checks_fail_closed(tmp_path):
    """check_{sw,rtl,linux,host_sw,fpga}.sh: once a domain suite exists the check passes only when the preflight
    passes and >= 1 domain test passes with none failing.  Without a suite a started domain is NOT_RUN (exit 3,
    never PASS); a domain that provably has not started passes on its preflight with its gates NOT_RUN."""
    ok, skip, bad = ("def test_ok():\n    assert True\n",
                     "import pytest\n\n@pytest.mark.skip(reason='unimplemented')\ndef test_todo():\n    pass\n",
                     "def test_bad():\n    assert False\n")
    # (preflight, domain suite, source dir exists) -> (cf_domain_check rc, cf_domain_check_pinned rc); the scratch
    # root has no contracts/domain_baseline.json, so the pinned variant can never prove "not started".
    cases = {"missing": (ok, None, False, 0, 3), "missing_with_sources": (ok, None, True, 3, 3),
             "preflight_fails": (bad, None, False, 1, 1), "all_skipped": (ok, skip, True, 1, 1),
             "failing": (ok, bad, False, 1, 1), "passing": (ok, ok, True, 0, 0)}
    for name, (pre, dom, src, want_dirs, want_pinned) in cases.items():
        for fn, want in (("cf_domain_check", want_dirs), ("cf_domain_check_pinned", want_pinned)):
            root = tmp_path / fn / name
            (root / "pre").mkdir(parents=True)
            (root / "pre" / "test_pre.py").write_text(pre)
            if dom is not None:
                (root / "tests" / "demo" / "sub").mkdir(parents=True)
                (root / "tests" / "demo" / "sub" / "test_demo.py").write_text(dom)
            if src:
                (root / "demo").mkdir()
            rc, out = _domain_check(root, "%s demo pre/test_pre.py tests/demo G-01 demo" % fn)
            assert rc == want, (fn, name, out)
            assert ("PASS: demo" in out) == (want == 0), (fn, name, out)
            if want == 3:
                assert "NOT_RUN: demo gates G-01" in out and "refusing to report PASS" in out, (fn, name, out)
            if rc == 0 and dom is None:
                assert "domain demo: not started" in out and "G-01 NOT_RUN (domain not started" in out, out
                assert "no PASS claimed for these gates" in out, out
            if fn == "cf_domain_check_pinned" and dom is None and pre == ok:
                assert "cannot prove it has not started (no frozen baseline" in out or "demo/ exists" in out, out
    # bootstrap gates (check_oracle.sh) still require >= 1 passing test once their suite exists
    rc, out = _domain_check(tmp_path / "cf_domain_check" / "all_skipped", "cf_domain_tests demo tests/demo demo")
    assert rc != 0 and "refusing to report PASS" in out, out


def _git(cwd, *args):
    env = {"PATH": "/usr/bin:/bin", "HOME": str(cwd), "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t",
           "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t", "GIT_CONFIG_NOSYSTEM": "1"}
    return subprocess.run(["git"] + list(args), cwd=str(cwd), env=env, capture_output=True, text=True,
                          check=True).stdout.strip()


def _repo(path, files):
    path.mkdir(parents=True, exist_ok=True)
    _git(path, "init", "-q")
    for rel, text in files.items():
        (path / rel).parent.mkdir(parents=True, exist_ok=True)
        (path / rel).write_text(text)
    _git(path, "add", "-A")
    _git(path, "commit", "-q", "-m", "init")


def _link(container, rel, child):
    """Record child (a checkout at container/rel) as a gitlink plus .gitmodules entry and commit."""
    gm = container / ".gitmodules"
    gm.write_text((gm.read_text() if gm.exists() else "") + '[submodule "%s"]\n\tpath = %s\n\turl = ./%s\n'
                  % (rel, rel, rel))
    _git(container, "update-index", "--add", "--cacheinfo", "160000,%s,%s" % (_git(child, "rev-parse", "HEAD"), rel))
    _git(container, "add", ".gitmodules")
    _git(container, "commit", "-q", "-m", "link %s" % rel)


def _pinned_fixture(root):
    """root/cy (container) with gen/ (tree), Makefile (blob) and sub (gitlink) whose checkout has its own
    checked-out gitlink inner; contracts/domain_baseline.json freezes demo's objects."""
    _repo(root / "cy", {"Makefile": "all:\n", "gen/a.scala": "object A\n"})
    _repo(root / "cy" / "sub", {"s.scala": "object S\n"})
    _repo(root / "cy" / "sub" / "inner", {"x.v": "module x; endmodule\n"})
    _link(root / "cy" / "sub", "inner", root / "cy" / "sub" / "inner")
    _link(root / "cy", "sub", root / "cy" / "sub")
    objs = [{"repo": "cy", "path": p, "type": t, "sha": _git(root / "cy", "rev-parse", "HEAD:" + p)}
            for p, t in (("sub", "commit"), ("gen", "tree"), ("Makefile", "blob"))]
    (root / "contracts").mkdir()
    (root / "contracts" / "domain_baseline.json").write_text(json.dumps(
        {"domains": {"demo": {"check": "demo", "parent_dirs": ["hwx"], "objects": objs}}}))


def _domain_state(root, *extra):
    r = subprocess.run([sys.executable, str(REPO_ROOT / "scripts" / "lib" / "domain_state.py"), "--root", str(root),
                        "--domain", "demo", "--dirs", "hwx", "--baseline-required"] + list(extra),
                       capture_output=True, text=True, timeout=300)
    return r.returncode, r.stdout


def test_domain_state_pinned_baseline(tmp_path):
    """scripts/lib/domain_state.py: a pinned domain is "not started" only while every frozen object is unchanged
    and every checkout below it (recursively) is clean and at its recorded commit; anything unverifiable is
    "cannot tell" (2), which the checks treat like started (exit 3)."""
    def edit_inner(r):
        (r / "cy" / "sub" / "inner" / "new.v").write_text("// untracked\n")

    def dirty_tree(r):
        (r / "cy" / "gen" / "a.scala").write_text("object B\n")

    def commit_tree(r):
        dirty_tree(r)
        _git(r / "cy", "commit", "-q", "-am", "change gen")

    def move_sub(r):
        (r / "cy" / "sub" / "s.scala").write_text("object T\n")
        _git(r / "cy" / "sub", "commit", "-q", "-am", "sub moves")

    def move_link(r):
        move_sub(r)
        _git(r / "cy", "add", "sub")
        _git(r / "cy", "commit", "-q", "-m", "bump sub")

    def touch_makefile(r):
        (r / "cy" / "Makefile").write_text("all: x\n")

    cases = {"clean": (None, 0, "domain demo: not started"),
             "parent_dir": (lambda r: (r / "hwx").mkdir(), 3, "hwx/ exists"),
             "nested_untracked": (edit_inner, 3, "cy/sub/inner has 1 local change"),
             "tree_dirty": (dirty_tree, 3, "cy/gen has 1 local change"),
             "tree_committed": (commit_tree, 3, "cy/gen tree"),
             "checkout_moved": (move_sub, 3, "cy/sub HEAD"),
             "gitlink_moved": (move_link, 3, "cy/sub commit"),
             "blob_dirty": (touch_makefile, 3, "cy/Makefile has 1 local change"),
             "unchecked": (lambda r: shutil.rmtree(r / "cy" / "sub"), 2, "cannot prove")}
    for name, (mutate, want, needle) in cases.items():
        root = tmp_path / name
        _pinned_fixture(root)
        if mutate:
            mutate(root)
        rc, out = _domain_state(root)
        assert rc == want and needle in out, (name, rc, out)
    # A domain with no frozen entry is unverifiable when the baseline is required, dirs-only otherwise.
    root = tmp_path / "clean"
    r = subprocess.run([sys.executable, str(REPO_ROOT / "scripts" / "lib" / "domain_state.py"), "--root", str(root),
                        "--domain", "other", "--dirs", "hwx"], capture_output=True, text=True)
    assert r.returncode == 0, r.stdout
    r = subprocess.run([sys.executable, str(REPO_ROOT / "scripts" / "lib" / "domain_state.py"), "--root", str(root),
                        "--domain", "other", "--baseline-required"], capture_output=True, text=True)
    assert r.returncode == 2 and "no frozen baseline" in r.stdout, r.stdout


def test_domain_checks_match_components():
    """Each domain check's sources are exactly its .solace/coordination.json component paths: parent-owned
    directories as source dirs, pinned-submodule paths as frozen objects of contracts/domain_baseline.json."""
    base = _json("domain_baseline.json")["domains"]
    assert sorted(base) == ["linux", "rtl"]
    parent = {"sw": ["sw"], "host_sw": ["host"], "fpga": ["fpga"], "rtl": ["hw"], "linux": ["linux"]}
    ids = {"sw": "sw-compiler", "host_sw": "host-sw", "fpga": "fpga-u50", "rtl": "rtl-sim", "linux": "linux-os"}
    coord = REPO_ROOT / ".solace" / "coordination.json"
    comps = json.loads(coord.read_text(encoding="utf-8"))["components"] if coord.is_file() else None
    for check, dirs in parent.items():
        text = (REPO_ROOT / "scripts" / ("check_%s.sh" % check)).read_text(encoding="utf-8")
        fn = "cf_domain_check_pinned" if check in base else "cf_domain_check"
        call = re.search(r"\n(cf_domain_check\w*) %s (\S+) (\S+) \"[^\"]+\" (.+)\n" % check, text)
        assert call and call.group(1) == fn and call.group(4).split() == dirs, check
        assert call.group(3) == "tests/%s" % ("host" if check == "host_sw" else check), check
        assert "exits 3 (NOT_RUN)" in text and "exits 0" in text, check
        want = {d + "/**" for d in dirs}
        if check in base:
            assert base[check]["check"] == ids[check] and base[check]["parent_dirs"] == dirs
            assert all(o["type"] in ("commit", "tree", "blob") and re.fullmatch(r"[0-9a-f]{40}", o["sha"])
                       for o in base[check]["objects"])
            want |= {"%s/%s%s" % (o["repo"], o["path"], "" if o["type"] == "blob" else "/**")
                     for o in base[check]["objects"]}
        if comps is not None:
            assert {q for c in comps if ids[check] in c.get("checks", []) for q in c["paths"]} == want, check


@pytest.mark.skipif(not (REPO_ROOT / "3rdparty/chipyard/generators/boom/.git").exists(),
                    reason="3rdparty/chipyard submodules not checked out")
def test_domain_baseline_matches_pinned_tree():
    """While tests/rtl and tests/linux are absent, the pinned tree must still be the frozen Phase-0 baseline,
    so check_rtl.sh and check_linux.sh report NOT_RUN instead of PASS or a spurious start."""
    for domain, dirs in (("rtl", ["hw"]), ("linux", ["linux"])):
        if (REPO_ROOT / "tests" / domain).is_dir():
            continue
        r = subprocess.run([sys.executable, str(REPO_ROOT / "scripts" / "lib" / "domain_state.py"), "--root",
                            str(REPO_ROOT), "--domain", domain, "--dirs"] + dirs + ["--baseline-required"],
                           capture_output=True, text=True, timeout=300)
        assert r.returncode == 0 and "not started" in r.stdout, r.stdout


def test_readiness_matrix():
    m = _json("readiness_matrix.json")
    ids = [i["id"] for i in m["items"]]
    assert ids == ["CPU-%02d" % n for n in range(1, 19)] + ["U50-CPU-%02d" % n for n in range(1, 8)]
    for i in m["items"]:
        assert i["answer"] in m["answers"] and i["level"] in m["levels"], i["id"]
        if i["answer"] == "YES":
            assert i["evidence"], i["id"]
        assert i["next_action"]
    by = {i["id"]: i for i in m["items"]}
    assert by["CPU-13"]["answer"] == "YES"
    assert all(by[c]["answer"] == "NO" for c in ("CPU-06", "CPU-07", "CPU-09"))
    lock = {p["path"]: p["sha"] for p in _json("source_lock.json")["pins"]}
    assert m["evaluated_at"]["boom"] == lock["3rdparty/chipyard/generators/boom"]
    assert m["evaluated_at"]["chipyard"] == lock["3rdparty/chipyard"]
    # BUILD_REPRO_SPEC section 1: between releases CPU-13 rests on the recorded ancestor check of the two pinned commits
    assert any("merge-base --is-ancestor %s %s" % (lock["3rdparty/riscv-ocelot"], lock["3rdparty/chipyard/generators/boom"]) in e
               for e in by["CPU-13"]["evidence"])


def test_readiness_matrix_discloses_the_upstream_vector_memory_errata():
    """MICROARCH_HW_SPEC section 3, HW-SAFE-01: the CPU readiness matrix and the full-RVV qualification records retain and
    disclose both upstream Ocelot errata, and what they forbid covers every opcode family the paragraph names."""
    spec = _spec_section("MICROARCH_HW_SPEC.md", 3).replace("`", "").split("HW-SAFE-01 Known Upstream Ocelot Vector-Memory Errata", 1)[1]
    named = set(re.findall(r"\b(v[ls]\w*)\*", spec))
    assert "MUST NOT emit vlseg segment loads at VLEN >= 512" in spec and named >= {
        "vlsseg", "vluxei", "vloxei", "vsuxei", "vsoxei", "vluxseg", "vloxseg", "vsuxseg", "vsoxseg"}, named
    m = _json("readiness_matrix.json")
    by = {i["id"]: i for i in m["items"]}
    errata = {e["id"]: e for e in m["known_upstream_errata"]}
    assert set(errata) == {"OCELOT-ERR-VLSEG-LOAD", "OCELOT-ERR-NARROW-INDEX"}
    assert errata["OCELOT-ERR-VLSEG-LOAD"]["forbidden"] == "every vlseg and vlsseg load at VLEN >= 512"
    assert errata["OCELOT-ERR-NARROW-INDEX"]["forbidden"] == (
        "every vluxei / vloxei / vsuxei / vsoxei, and every segment form vluxseg / vloxseg / vsuxseg / vsoxseg, "
        "with index EEW < SEW and index EMUL > 1, at any VLEN")
    assert named <= set(re.findall(r"\w+", " ".join(e["forbidden"] for e in errata.values()))), named
    for eid, e in errata.items():
        assert "not fixed" in e["status"] and "MUST NOT emit" in e["software_restriction"] and e["evidence"], eid
        for row in e["affects"]:
            assert by[row]["answer"] != "YES" and any(eid in g for g in by[row]["gaps"]), (eid, row)
    for doc in ("bl_qualification_summary.details.json", "readiness_matrix.details.json"):
        rec = json.loads((REPO_ROOT / "results" / "phase1" / doc).read_text(encoding="utf-8"))
        assert [e["id"] for e in rec["known_upstream_errata"]] == list(errata), doc
    report = (REPO_ROOT / "results" / "phase1" / "bl_qualification_report.md").read_text(encoding="utf-8")
    assert all("**%s**" % eid in report for eid in errata)


def test_adr_and_decision_log():
    adr = (CONTRACTS / "l2_topology_adr.md").read_text(encoding="utf-8")
    assert "**Extend `InclusiveCache` in place.**" in adr and "tile-private L2" in adr
    for needle in ("X_STATE", "16-bit `owner`", "subBankingFactor = 8", "bypass `sourceId`", "PutPartialData",
                   "ack-gated", "Directory.scala:114-120", "mask at `:119`", "Directory.scala:129-133", "BankedStore.scala:59-71",
                   "InclusiveCache.scala:78", "MSHR.scala:84", "ACTIVE_WAYS[8:1]", "NUM_SETS_LOG2[63:56]",
                   "`HW-SAFE-01`", "Directory.scala:108-109,125-138", "ISA_VER[55:40]", "only live `X_STATE` slots"):
        assert needle in adr, needle
    # MICROARCH_HW_SPEC section 1 ratifies this ADR's topology (InclusiveCache, subBankingFactor = 8, HW-SAFE-01).
    l2 = re.search(r"\*\*L2 Cache Strategy \(Phase-0 Ratified Decision\):\*\*[^\n]*", _spec_section("MICROARCH_HW_SPEC.md", 1))
    for needle in ("`InclusiveCache`", "`subBankingFactor = 8`", "`X_STATE`", "16-bit `owner_id`", "`sourceId`",
                   "`HW-SAFE-01`"):
        assert needle in l2.group(0), needle
    log = (CONTRACTS / "decision_log.md").read_text(encoding="utf-8")
    assert all("| R%d |" % n in log for n in range(1, 12))
    assert "not yet in this tree" not in log and "spec_proposal_delta" not in log
    assert "## Open discrepancies" not in log and "min(vlenb, 64)` alignment," not in log
