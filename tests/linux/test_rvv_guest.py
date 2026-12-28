"""The LINUX_RVV guest (linux/rvv) and the tools around it: what its init runs, its boot arguments, the kernel patch and the
mailbox console.  The guest itself is built by linux/rvv/build_rvv_guest.py; nothing here builds or boots one.
"""
import re
import struct
import subprocess
import sys

import pytest
from conftest import ROOT

RVV = ROOT / "linux/rvv"
VCTX = ROOT / "experiments/phase4_u50_linux/vctx"
for p in (RVV, ROOT / "tests/fpga", ROOT / "fpga/u50/board", ROOT / "experiments/phase4_u50_linux/scripts"):
    sys.path.insert(0, str(p))
import build_rvv_guest as guest  # noqa: E402
import linux_boot_console as boots  # noqa: E402
import linux_console  # noqa: E402
import mailbox_console as mailbox  # noqa: E402

PATCHES = [ROOT / "linux/patches/linux/0001-riscv-cacheflex-core.patch", *sorted((RVV / "patches").glob("*.patch"))]
BOOTS = [(m, t) for m, lists in guest.U50_BOOTS.items() for t in lists]


# ------------------------------------------------------------------------------------------------ init and boot arguments
def arguments(tests):
    """(environment of init, RVV asked for) of a test list of the card"""
    words = guest.U50_LISTS[tests].split()
    return dict(w.split("=", 1) for w in words if w.startswith("CF_")), "cacheflex.rvv=on" in words


@pytest.mark.parametrize("mode,tests", BOOTS)
def test_init_runs_the_programs_that_the_board_session_judges(tmp_path, mode, tests):
    """linux/rvv/rootfs/cf-run-tests with stand-in programs: the same order and options as the consoles in tests/fpga"""
    env, rvv = arguments(tests)
    text = (RVV / "rootfs/cf-run-tests").read_text()
    root = tmp_path / "root"
    for path in ("/proc/device-tree/chosen", "/sys/kernel/cacheflex", "/usr/bin", "/usr/libexec/cacheflex"):
        (root / path[1:]).mkdir(parents=True)
        text = re.sub(r"(?<![\w/])" + re.escape(path), str(root) + path, text)
    (root / "proc/device-tree/chosen/sz330,boot-mode").write_text(mode + "\n")
    (root / "sys/kernel/cacheflex/features").write_text("linux_label=" + ("LINUX_RVV" if rvv else "LINUX_SCALAR_ONLY") + "\n")
    for c in re.search(r"for c in (.*?); do", text, re.S).group(1).replace("\\\n", " ").split():
        (root / "sys/kernel/cacheflex" / c).write_text("0\n")
    for prog in set(re.findall(r"(?:\$D|/usr/bin)/(cf_\w+)", text)):
        f = root / ("usr/bin" if "/usr/bin/" + prog in text else "usr/libexec/cacheflex") / prog
        f.write_text('#!/bin/bash\necho "RAN ${0##*/} $* sizes=$CF_SIZES"\n[ "$1" != --inject-error ]\n')
        f.chmod(0o755)
    head = 'stage() { echo "@@CF STAGE $1 uptime=0"; }\nshow() { :; }\n'
    out = subprocess.run(["bash", "-c", head + text], env={"PATH": "/usr/bin:/bin", **env}, capture_output=True, text=True, timeout=20)
    assert not out.stderr and out.stdout.endswith("@@CF DONE\n")
    ran = re.findall(r"@@CF EXIT (\w+) rc=(\d+)", out.stdout)
    assert [n for n, _ in ran] == list(boots.programs(mode, tests))
    assert {n for n, rc in ran if rc != "0"} == ({"kern_bl_negative"} if tests == "kernels" else set())
    sizes = dict(re.findall(r"RAN (cf_kern_\w+)  sizes=(\w*)", out.stdout))      # the short sizes are for the negative run only
    assert set(sizes.values()) == ({env.get("CF_SIZES", "")} if rvv else set())
    if tests == "context":
        assert "cf_vctx_test --rounds 32 --signals 32" in out.stdout
        assert ("cf_spmctx_test --rounds 32 --kills 32" in out.stdout) == (mode == "linux_cf_enabled")


def test_only_the_boot_argument_turns_user_rvv_on():
    assert {t: arguments(t)[1] for t in guest.U50_LISTS} == {"scalar": False, "context": True, "kernels": True}
    assert set(guest.U50_BOOTS) == set(guest.BOOT_MODES) == set(linux_console.MODES)
    for f in (RVV / "dts").glob("*.dtsi"):
        assert "riscv,isa" not in f.read_text(), f          # no tree tells the kernel or a program about V


def test_the_card_firmware_has_the_mailbox_in_place_of_the_simulator_host():
    names = [p.name for p in guest.u50_opensbi_patches()]
    assert "0001-u50-mailbox-console-reset.patch" in names and not [n for n in names if "htif-cacheflex-rtl-sim-host" in n]


# ------------------------------------------------------------------------------------------------ the kernel's save and restore code
def extract(tmp_path, patches):
    out = tmp_path / "code.h"
    subprocess.run([sys.executable, str(VCTX / "extract_kernel_code.py"), str(out), *map(str, patches)], check=True)
    return out.read_text()


def body(code, name):
    return re.search(r"static void %s\(.*?\n}\n" % name, code, re.S).group(0)


def test_a_vector_save_puts_vstart_back_while_the_unit_is_on(tmp_path):
    save = body(extract(tmp_path, PATCHES), "cf_vsave")
    last_store, back, off = (save.index(x) for x in ("vs8r.v v24", "csr_write(CF_CSR_VSTART, vs->vstart);", "cf_v_restore_status(old);"))
    assert last_store < back < off
    before = body(extract(tmp_path, PATCHES[:1]), "cf_vsave")
    assert "csr_write(CF_CSR_VSTART, vs->vstart);" not in before      # the defect that the follow-up patch removes


def test_the_vector_restore_is_the_shipped_one(tmp_path):
    a, b = (body(extract(tmp_path, p), "cf_vrestore") for p in (PATCHES, PATCHES[:1]))
    assert a == b and a.index("vl8re8.v v24") < a.index("csr_write(CF_CSR_VSTART, vs->vstart);")


# ------------------------------------------------------------------------------------------------ the console in the mailbox
def dump(text, head=0, state="STATE_DONE", code=0, size=0x1000 + mailbox.RING_BYTES):
    """a mailbox whose guest wrote `text` after `head` earlier bytes that the host has read"""
    d = bytearray(size)
    struct.pack_into("<I", d, mailbox.MB["STATE_OFFSET"], mailbox.MB[state])
    struct.pack_into("<I", d, mailbox.MB["EXIT_CODE_OFFSET"], code)
    struct.pack_into("<Q", d, mailbox.MB["LOG_HEAD_OFFSET"], head)
    struct.pack_into("<Q", d, mailbox.MB["LOG_TAIL_OFFSET"], head + len(text))
    for i, c in enumerate(text):
        if mailbox.RING + (head + i) % mailbox.RING_BYTES < size:
            d[mailbox.RING + (head + i) % mailbox.RING_BYTES] = c
    return bytes(d)


def test_mailbox_console():
    rec, text = mailbox.decode(dump(b"Linux version\n"))
    assert (rec["state"], rec["exit_code"], text) == ("DONE", 0, b"Linux version\n")
    rec, text = mailbox.decode(dump(b"abcdef", head=3 * mailbox.RING_BYTES - 2))       # around the end of the ring
    assert text == b"abcdef" and rec["log_bytes"] == 6
    assert mailbox.decode(dump(b""))[1] == b""


@pytest.mark.parametrize("d", [dump(b"x" * 100, size=0x1000 + 99), dump(b"abcdef", head=mailbox.RING_BYTES - 2, size=0x2000)])
def test_a_dump_without_the_whole_log_is_not_a_console(d):
    assert mailbox.decode(d)[1] is None


def test_mailbox_exit_status(tmp_path):
    def run(d):
        (tmp_path / "m").write_bytes(d)
        return subprocess.run([sys.executable, mailbox.__file__, str(tmp_path / "m"), "--console", str(tmp_path / "c")],
                              capture_output=True).returncode
    assert run(dump(b"ok")) == 0 and (tmp_path / "c").read_bytes() == b"ok"
    assert run(dump(b"panic", code=2)) == 1 and run(dump(b"up", state="STATE_RUNNING")) == 1
    assert run(dump(b"x" * 100, size=0x1000 + 99)) == 2
