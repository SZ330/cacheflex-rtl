"""The archived RTL runs of the LINUX_RVV guest (results/phase4/u50-linux-rvv): every receipt is valid, its files are the
ones it names, and it is about the kernel patches of this tree."""
import hashlib
import json
import pathlib
import sys

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "contracts"))
from cfcontracts import minischema  # noqa: E402
from cfcontracts.receipt import validate_receipt  # noqa: E402

RESULTS = ROOT / "results/phase4/u50-linux-rvv/rtl_sim"
RECEIPTS = sorted(RESULTS.glob("*/receipt.json"))
REG = json.loads((ROOT / "contracts/interface_registry.json").read_text())
SCHEMA = json.loads((ROOT / "contracts/generated/result_receipt.schema.json").read_text())
FIXED_RTL = ROOT / "results/phase2"
CORE = "linux/patches/linux/0001-riscv-cacheflex-core.patch"
# assert(!idle_cycles(13), "Pipeline has hung.") of BOOM's core.scala: 8192 cycles without a commit; the log has only the place
WATCHDOG = "%Error: BoomCore.sv:1642: Assertion failed"


def load(p):
    return json.loads(p.read_text())


def sha(p):
    return hashlib.sha256(p.read_bytes()).hexdigest()


def test_there_are_results():
    assert RECEIPTS


@pytest.mark.parametrize("path", RECEIPTS, ids=lambda p: p.parent.name)
def test_receipt(path):
    rec = load(path)
    assert not minischema.errors(SCHEMA, rec)
    assert not validate_receipt(rec, REG, base_dir=str(path.parent), expected_environment="rtl_sim")
    assert not rec["test_id"].startswith("U50-"), "an RTL run is no result of a test on the card"
    names = {a["path"] for a in rec["artifacts"]}
    assert names == {p.name for p in path.parent.iterdir()} - {"receipt.json"}


@pytest.mark.parametrize("path", [p for p in RECEIPTS if p.parent.name.startswith("vctx_")], ids=lambda p: p.parent.name)
def test_context_switch_run_is_of_this_kernel(path):
    rec = load(path)
    patches = rec["workload"]["kernel_patches_sha256"]
    assert patches == {p: sha(ROOT / p) for p in patches}
    follow = [str(p.relative_to(ROOT)) for p in sorted((ROOT / "linux/rvv/patches").glob("*.patch"))]
    fixed = path.parent.name.startswith(("vctx_patched", "vctx_program_vs_on", "vctx_user_"))
    assert set(patches) == ({CORE, *follow} if fixed else {CORE})


@pytest.mark.parametrize("vlen", [128, 256, 512])
def test_a_user_program_can_still_stall_the_core(vlen):
    """The erratum that is left with the fixed kernel on the RTL of every U50 bitstream so far: the same program with a legal
    vector word at the same place passes.  On RTL that decodes reserved OP-V words as illegal the red run passes too: see
    test_the_fixed_rtl_restores_the_vector_state_after_a_wrong_path"""
    def run(name):
        path = RESULTS / ("vctx_%s_vlen%d" % (name, vlen)) / "receipt.json"
        return load(path), (path.parent / "vctx.log").read_text(errors="replace")
    (red, red_log), (control, control_log) = run("user_reserved_word"), run("user_legal_word")
    same = ("kernel_code_sha256", "trap_entry_clears", "phases")
    assert {k: red["workload"][k] for k in same} == {k: control["workload"][k] for k in same}
    assert red["workload"]["trap_entry_clears"] == "0x46600" and red["workload"]["phases"] == ["user_wrong"]
    assert (red["workload"]["user_wrong_path_word"], control["workload"]["user_wrong_path_word"]) == ("0x069300d7", "0x02840457")
    assert red["status"] == "FAIL" and WATCHDOG in red_log
    assert control["status"] == "PASS" and "Assertion failed" not in control_log


@pytest.mark.parametrize("vlen", [128, 256, 512, 1024, 2048])
@pytest.mark.parametrize("name", ["user_reserved_word", "user_legal_word", "wrongpath_shipped"])
def test_the_fixed_rtl_restores_the_vector_state_after_a_wrong_path(name, vlen):
    """The same programs on the RTL of decision log R17, the unpatched kernel included: no stall, no wrong register or CSR"""
    path = FIXED_RTL / ("opv_kernel_restore/vctx_%s_vlen%d" % (name, vlen)) / "receipt.json"
    rec, log = load(path), (path.parent / "vctx.log").read_text(errors="replace")
    assert not minischema.errors(SCHEMA, rec)
    assert not validate_receipt(rec, REG, base_dir=str(path.parent), expected_environment="rtl_sim")
    assert rec["status"] == "PASS" and rec["execution"]["rtl_errors"] == 0 and "Assertion failed" not in log
    assert rec["vector"]["VLEN_bits"] == vlen
    simulator = load(FIXED_RTL / ("opv_decode/vlen_%d" % vlen) / "cf_off.json")["workload"]["simulator_sha256"]
    assert rec["tools"]["simulator_sha256"] == simulator, "not the simulator of the OP-V decode regression"
    if vlen <= 512:
        old = load(RESULTS / ("vctx_%s_vlen%d" % (name, vlen)) / "receipt.json")
        assert old["source_revisions"]["ocelot"] != rec["source_revisions"]["ocelot"]
        same = ("kernel_code_sha256", "trap_entry_clears", "phases", "user_wrong_path_word")
        assert {k: old["workload"].get(k) for k in same} == {k: rec["workload"].get(k) for k in same}


@pytest.mark.parametrize("vlen", [128, 256, 512])
def test_the_vector_operations_of_the_guest_program_pass_on_the_rtl(vlen):
    """LNX-T10 without Linux: the sources are those of the guest, so a change of them asks for new runs"""
    rec = load(RESULTS / ("rvvops_guest_program_vlen%d" % vlen) / "receipt.json")
    assert rec["status"] == "PASS" and rec["execution"]["rtl_errors"] == 0 and rec["vector"]["VLEN_bits"] == vlen
    assert rec["workload"]["checks"] == dict.fromkeys(("vlenb", "numeric", "mask", "tail"), "PASS")
    used = rec["workload"]["sources_sha256"]
    assert {"linux/rvv/src/cf_rvvops_test.c", "linux/rvv/src/rvvops_user.S"} <= set(used)
    assert used == {p: sha(ROOT / p) for p in used}


def test_the_patched_code_passes_wherever_it_ran():
    for path in RECEIPTS:
        if path.parent.name.startswith("vctx_patched"):
            rec = load(path)
            assert rec["status"] == "PASS" and rec["execution"]["rtl_errors"] == 0, path


@pytest.mark.parametrize("vlen", [128, 256, 512])
def test_the_stall_is_there_without_the_fix_and_gone_with_it(vlen):
    """Words that decode as vector instructions of no unit, fetched on the wrong path in the kernel: the vector unit of the
    shipped kernel is on there and stops for good, the one of the patched kernel is off"""
    def run(name):
        path = RESULTS / ("vctx_%s_vlen%d" % (name, vlen)) / "receipt.json"
        return load(path), (path.parent / "vctx.log").read_text(errors="replace")
    (red, red_log), (green, green_log) = run("wrongpath_shipped"), run("patched")
    assert red["workload"]["binary_sha256"] != green["workload"]["binary_sha256"]
    assert (red["workload"]["trap_entry_clears"], green["workload"]["trap_entry_clears"]) == ("0x46000", "0x46600")
    assert red["status"] == "FAIL" and WATCHDOG in red_log
    assert green["status"] == "PASS" and "Assertion failed" not in green_log
    assert "[vctx] wrong from step" in green_log and "[vctx] tasks" in green_log
