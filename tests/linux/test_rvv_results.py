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
CORE = "linux/patches/linux/0001-riscv-cacheflex-core.patch"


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
    assert set(patches) == ({CORE, *follow} if path.parent.name.startswith("vctx_patched") else {CORE})


def test_the_patched_code_passes_wherever_it_ran():
    for path in RECEIPTS:
        if path.parent.name.startswith("vctx_patched"):
            rec = load(path)
            assert rec["status"] == "PASS" and rec["execution"]["rtl_errors"] == 0, path
