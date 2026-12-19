"""Phase-0 contract freeze tests: registry completeness, ratified encodings, ISA-DEC-01,
zero unresolved overlap with RV64GCV/BOOM, CSR W1C semantics, drift and C/Scala/JSON parity."""

import json
import random
import re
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
        "RESERVED0": (15, 10, "WPRI"), "OWNER_ID": (31, 16, "RW"), "FAULTS": (39, 32, "W1C"),
        "RESERVED1": (63, 40, "WPRI")}
    st = _fields(reg, "spm_status")
    assert {k: v[:2] for k, v in st.items()} == {
        "VLENB": (15, 0), "MAX_WAYS": (23, 16), "ACTIVE_WAYS": (31, 24), "PENDING_BRIDGES": (39, 32),
        "SPM_ISA_VERSION": (55, 40), "NUM_SETS_LOG2": (63, 56)}
    assert all(v[2] == "RO" for v in st.values())
    g = reg["spm"]["geometry"]
    consts = csr(reg, "spm_status")["constant_fields"]
    assert consts["MAX_WAYS"] == g["l2_ways"] == 8
    assert 1 << consts["NUM_SETS_LOG2"] == g["sets"] and consts["NUM_SETS_LOG2"] == 10
    assert max(p["vlenb"] for p in profiles(reg)) == 256 < 1 << 16  # VLENB never truncates
    assert to_int(consts["SPM_ISA_VERSION"]) == to_int(reg["versions"]["spm_isa_version"]["packed"]) == 0x0100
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
    for pid in ("PLAT-01", "PLAT-02", "PLAT-03", "PLAT-04", "PLAT-05", "PLAT-06"):
        assert lock["plat_checks"][pid]["verdict"] == "PASS", pid
    assert lock["tt01_snapshot"]["verdict"] in ("PASS", "BLOCKED")


@pytest.mark.skipif(not cfaudit.sources_available(), reason="3rdparty/chipyard not checked out")
def test_source_lock_nested_pins_live():
    for p in _json("source_lock.json")["pins"]:
        if p["container"] == ".":
            continue
        cont = REPO_ROOT / p["container"]
        sub = p["path"][len(p["container"]) + 1:]
        out = subprocess.run(["git", "ls-tree", "HEAD", "--", sub], cwd=str(cont), capture_output=True, text=True)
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
    """check_{sw,rtl,linux,host_sw,fpga}.sh pass only when the preflight passes AND the domain suite
    exists with >= 1 passing test and none failing; a missing suite is NOT_RUN (exit 3), never PASS."""
    ok, skip, bad = ("def test_ok():\n    assert True\n",
                     "import pytest\n\n@pytest.mark.skip(reason='unimplemented')\ndef test_todo():\n    pass\n",
                     "def test_bad():\n    assert False\n")
    cases = {"missing": (ok, None, 3), "all_skipped": (ok, skip, 1), "failing": (ok, bad, 1),
             "preflight_fails": (bad, None, 1), "passing": (ok, ok, 0)}
    for name, (pre, dom, want) in cases.items():
        root = tmp_path / name
        (root / "pre").mkdir(parents=True)
        (root / "pre" / "test_pre.py").write_text(pre)
        if dom is not None:
            (root / "tests" / "demo" / "sub").mkdir(parents=True)
            (root / "tests" / "demo" / "sub" / "test_demo.py").write_text(dom)
        rc, out = _domain_check(root)
        assert rc == want, (name, out)
        assert ("PASS: demo" in out) == (want == 0), (name, out)
    assert "NOT_RUN: demo gates G-01" in _domain_check(tmp_path / "missing")[1]
    # bootstrap gates (check_oracle.sh) still require >= 1 passing test once their suite exists
    rc, out = _domain_check(tmp_path / "all_skipped", "cf_domain_tests demo tests/demo demo")
    assert rc != 0 and "refusing to report PASS" in out, out
    for check in ("sw", "rtl", "linux", "host_sw", "fpga"):
        text = (REPO_ROOT / "scripts" / ("check_%s.sh" % check)).read_text(encoding="utf-8")
        assert "\ncf_domain_check %s " % check in text and "exit 3 NOT_RUN" in text, check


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


def test_adr_and_decision_log():
    adr = (CONTRACTS / "l2_topology_adr.md").read_text(encoding="utf-8")
    assert "**Extend `InclusiveCache` in place.**" in adr and "tile-private L2" in adr
    for needle in ("X_STATE", "16-bit `owner`", "subBankingFactor = 8", "bypass `sourceId`", "PutPartialData",
                   "ack-gated", "Directory.scala:114-120", "mask at `:119`", "Directory.scala:129-133", "BankedStore.scala:59-71",
                   "InclusiveCache.scala:78", "MSHR.scala:84", "ACTIVE_WAYS[8:1]", "NUM_SETS_LOG2[63:56]"):
        assert needle in adr, needle
    log = (CONTRACTS / "decision_log.md").read_text(encoding="utf-8")
    assert all("| R%d |" % n in log for n in range(1, 9))
    assert "## Open discrepancies" not in log and "min(vlenb, 64)` alignment," not in log
