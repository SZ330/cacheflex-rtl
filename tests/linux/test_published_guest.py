"""The published G5L-RTL results (results/phase3/vlen_*) come from the guest that is checked out here.

Every receipt names its bundle manifest, and the manifest has the SHA-256 of the binaries and of each project file they
are built from.  A change to the driver, the guest programs, the rootfs, the kernel configuration or the patches makes
the published results those of another guest: rebuild the bundle and rerun the widths in order (qualify.py).
"""
import hashlib
import json
import re

import bundle
import guest_toolchain as G
import pytest
from conftest import ROOT

RES = ROOT / "results/phase3"
WIDTHS = (128, 256, 512, 1024, 2048)


def sha(p) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def test_guest_sources_lists_what_the_guest_is_built_from(tmp_path):
    src = bundle.guest_sources()
    for p in ("linux/driver/cf_main.c", "linux/kernel/config", "linux/rootfs/init", "linux/dts/cacheflex-linux-bl.dtsi",
              "linux/patches/linux/0001-riscv-cacheflex-core.patch", "sw/linux/Makefile", "sw/linux/tests/cf_uapi_test.c",
              "sw/linux/include/cf_umode_probes.h"):
        assert src[p] == sha(ROOT / p), p
    assert not [p for p in src if "__pycache__" in p]
    (tmp_path / "sw/linux/tests").mkdir(parents=True)
    (tmp_path / "sw/linux/tests/new.c").write_text("int main(void) { return 0; }\n")    # untracked, but built
    assert list(bundle.guest_sources(tmp_path)) == ["sw/linux/tests/new.c"]


@pytest.mark.parametrize("vlen", WIDTHS)
def test_published_results_are_of_this_guest(vlen):
    d = RES / ("vlen_%d" % vlen)
    man_p = d / "run/bundle_manifest.json"
    man, run = json.loads(man_p.read_text()), json.loads((d / "run/run.json").read_text())
    assert sha(man_p) == sha(RES / "vlen_128/run/bundle_manifest.json")     # one bundle for every width
    assert run["bundle_manifest_sha256"] == sha(man_p)
    assert run["dram_bin_sha256"] == man["artifacts"]["dram_image"]["sha256"]
    assert run["loadmem_sha256"] == man["artifacts"]["loadmem_hex"]["sha256"]
    recs = [json.loads(p.read_text()) for p in sorted((d / "receipts").glob("*.json"))]
    ran = [r for r in recs if r["status"] == "PASS"]
    assert len(recs) == 26 and len(ran) == 16
    assert all(sha(man_p) in json.dumps(r) for r in ran)
    now, then = bundle.guest_sources(), man["guest_sources_sha256"]
    changed = sorted(p for p in now.keys() | then.keys() if now.get(p) != then.get(p))
    assert not changed, "the guest changed after the published G5L-RTL runs, rerun them: %s" % changed


def test_published_manifest_has_the_pinned_toolchain():
    tc = json.loads((RES / "vlen_128/run/bundle_manifest.json").read_text())["toolchains"]
    lock = G.load_lock()
    assert tc["conda"]["compiler"]["sha256"] == lock["compiler"]["sha256"]
    assert [p["archive_sha256"] for p in tc["conda"]["packages"]] == [p["archive_sha256"] for p in lock["packages"]]


def test_probe_words_are_the_registry_encodings():
    """cf_umode_probes.h, as run on the bare RTL (diagnostics/umode_cf_trap): 3 instructions, 5 CSRs read and written"""
    con = [(RES / "diagnostics/umode_cf_trap" / ("vlen_%d.console.log" % v)).read_text() for v in WIDTHS]
    assert len(set(con)) == 1
    lines = dict(re.findall(r"^PROBE mode=(\w) (.*)$", con[0], re.M))
    assert set(lines) == {"U", "M"} and lines["U"] == lines["M"]
    words = [(int(w, 16), int(c)) for w, c in (x.split(":") for x in lines["U"].split())]
    assert len(words) == 13 and all(c == 2 for _, c in words)
    reg = {i["mnemonic"]: i for i in json.loads((ROOT / "contracts/interface_registry.json").read_text())["isa"]["instructions"]}
    for (w, _), name in zip(words, ("spm_config", "spm_allocate", "spm_deallocate")):
        assert w & int(reg[name]["mask"], 16) == int(reg[name]["match"], 16), name
    assert [(w >> 20, w >> 12 & 7, w & 0x7F) for w, _ in words[3:]] == \
        [(csr, f3, 0x73) for csr in range(0x5C0, 0x5C5) for f3 in (2, 1)]
