"""The LINUX_RVV guest (linux/rvv) and the tools around it: what its init runs, its boot arguments, the kernel and firmware
patches and the mailbox console.  The guest itself is built by linux/rvv/build_rvv_guest.py; nothing here builds or boots one.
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
import board_plan  # noqa: E402
import build_rvv_guest as guest  # noqa: E402
import linux_boot_console as boots  # noqa: E402
import linux_console  # noqa: E402
import mailbox_console as mailbox  # noqa: E402

PATCHES = [ROOT / "linux/patches/linux/0001-riscv-cacheflex-core.patch", *sorted((RVV / "patches").glob("*.patch"))]
NO_INIT = ("panic", "hang")                               # LNX-T14: another program in the place of /init
BOOTS = [(m, t) for m, lists in guest.U50_BOOTS.items() for t in lists if t not in NO_INIT]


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
    head = ('stage() { echo "@@CF STAGE $1 uptime=0"; }\n'
            'show() { :; }\n'
            'rmmod() { echo "RAN rmmod $*"; [ "$*" = cacheflex ]; }\n')
    (root / "runner").write_text(text)                    # /init sources it
    out = subprocess.run(["bash", "-c", head + ". %s/runner" % root], env={"PATH": "/usr/bin:/bin", **env}, capture_output=True, text=True, timeout=20)
    assert not out.stderr and out.stdout.endswith("@@CF DONE\n")
    ran = re.findall(r"@@CF EXIT (\w+) rc=(\d+)", out.stdout)
    assert [n for n, _ in ran] == list(boots.programs(mode, tests))
    assert {n for n, rc in ran if rc != "0"} == ({"kern_bl_negative"} if tests == "kernels" else set())
    sizes = dict(re.findall(r"RAN (cf_kern_\w+)  sizes=(\w*)", out.stdout))      # the short sizes are for the negative run only
    assert set(sizes.values()) == ({env.get("CF_SIZES", "")} if rvv else set())
    if tests == "context":
        assert "cf_vctx_test --rounds 32 --signals 32" in out.stdout
        assert ("cf_spmctx_test --rounds 32 --kills 32" in out.stdout) == (mode == "linux_cf_enabled")
    if tests == "handoff":
        assert ("RAN cf_handoff_test --spm " in out.stdout) == (mode == "linux_cf_enabled")
        assert ("RAN rmmod cacheflex" in out.stdout) == (mode == "linux_cf_enabled")


def test_only_the_boot_argument_turns_user_rvv_on():
    assert {t for t in guest.U50_LISTS if arguments(t)[1]} == {"context", "kernels"} == set(board_plan.USER_RVV)
    assert set(guest.U50_BOOTS) == set(guest.BOOT_MODES) == set(linux_console.MODES)
    for f in (RVV / "dts").glob("*.dtsi"):
        assert "riscv,isa" not in f.read_text(), f          # no tree tells the kernel or a program about V


def test_the_handoff_module_is_for_the_test_alone():
    """contracts/decision_log.md R15, R16: LNX-T13 has a module of its own, only root opens it, it maps nothing for user space, and the
    boots on the card leave no step of the exchange out"""
    assert {m for m, lists in guest.U50_BOOTS.items() if "handoff" in lists} == set(linux_console.MODES)
    assert guest.U50_LISTS["handoff"].split() == guest.U50_LISTS["scalar"].split() + ["CF_RUN=handoff"]
    code = re.sub(r"/\*.*?\*/|//[^\n]*", "", (RVV / "hostshm/cf_hostshm.c").read_text(), flags=re.S)
    assert re.search(r"\.mode\s*=\s*0600\b", code) and ".mmap" not in code and "remap_pfn" not in code
    # R16: the module itself maps HOST_SHARED and, on a core without Zicbom, the page of the L2 controller, and nothing else; only
    # the ioctl flushes, after its checks of the range.  The guest's program tries mmap and ranges outside on every boot.
    assert re.findall(r"\b\w*(?:remap|_to_virt|__va|fixmap|kmap)\w*\([^;]*;", code) == [
        "memremap(CF_MM_HOST_SHARED_BASE, CF_MM_HOST_SHARED_SIZE, MEMREMAP_WB);", "ioremap(CF_MM_L2_CTRL_BASE, CF_MM_L2_CTRL_SIZE);"]
    assert re.findall(r"\bwrite[bwlq]\w*\([^;]*;", code) == ["writeq(CF_MM_HOST_SHARED_BASE + off + i, l2 + L2_FLUSH64);"]
    assert re.search(r"!in_region\(h\.range\.off.*U50_HO_LINE - 1.*guest_owns.*\bflush_lines\(h\.range\.off", code, re.S)
    assert code.count("flush_lines(") == 2                # its definition and the ioctl
    assert re.search(r"__init hs_init\(void\).*\bhas_zicbom\(\).*\bioremap\(", code, re.S)
    config = (ROOT / "linux/kernel/config").read_text()
    assert "# CONFIG_DEVMEM is not set" in config and "CONFIG_MODULES=y" in config
    driver = "".join(f.read_text() for f in (ROOT / "linux/driver").rglob("*.[ch]"))
    assert driver and "HOST_SHARED" not in driver and "hostshm" not in driver
    init = "".join(f.read_text() for f in (RVV / "rootfs").rglob("*") if f.is_file())
    assert "hostshm" not in init                          # the test program loads the module, no boot script does


def test_the_recovery_boots_replace_init_and_nothing_else():
    """LNX-T14: the kernel takes the last rdinit; words after -- go to that program"""
    for tests, words in (("panic", ["rdinit=/bin/false"]), ("hang", ["rdinit=/bin/sleep", "--", "1000000"])):
        assert guest.U50_LISTS[tests].split() == guest.U50_LISTS["scalar"].split() + words
        assert {m for m, lists in guest.U50_BOOTS.items() if tests in lists} == {"linux_bl", "linux_cf_disabled"}


def test_the_scalar_workloads_are_those_of_the_scalar_guest():
    """LNX-T04 compares their output with what the guest of results/phase3 printed: the same command lines"""
    def lines(path):
        text = (ROOT / path).read_text()
        return {p: re.search(r"run %s (/usr/bin/.*)" % p, text).group(1) for p in boots.SCALAR}
    assert lines("linux/rvv/rootfs/cf-run-tests") == lines("linux/rootfs/cf-run-tests")


def test_the_card_firmware_has_the_mailbox_in_place_of_the_simulator_host():
    names = [p.name for p in guest.u50_opensbi_patches()]
    assert "0001-u50-mailbox-console-reset.patch" in names and not [n for n in names if "htif-cacheflex-rtl-sim-host" in n]
    assert set(p.name for p in (RVV / "opensbi").glob("*.patch")) <= set(names)


def test_the_rvv_patches_follow_the_scalar_ones(tmp_path):
    r = guest.Rvv(tmp_path, tmp_path / "base", None, ())
    for name, scalar, rvv in (("linux", "linux/patches/linux", "patches"), ("opensbi", "linux/opensbi/patches", "opensbi")):
        assert guest.b.SOURCES[name][3] == scalar             # what the scalar guest of results/phase3 is built with
        both = sorted(p.name for p in guest.with_rvv_patches(r, name, scalar, RVV / rvv).iterdir())
        first = sorted(p.name for p in (ROOT / scalar).glob("*.patch"))
        assert both[:len(first)] == first and both[len(first):] == sorted(p.name for p in (RVV / rvv).glob("*.patch")) != []


# ------------------------------------------------------------------------------------------------ the kernel's vector code
def hunks(patch, path, old):
    """the lines of `path` that the hunks of a patch show, before (old) or after it"""
    text = next(t for t in patch.read_text().split("diff --git ")[1:] if t.splitlines()[0].endswith(" b/" + path))
    return "".join(l[1:] for l in text.split("\n@@ ", 1)[1].splitlines(True)[1:]
                   if l[0] in (" -" if old else " +"))


def extract(tmp_path, patches):
    """(the code, the sstatus bits that the trap entry clears) as the bare-metal test gets them"""
    base, out = tmp_path / "entry.S", tmp_path / "code.h"
    base.write_text("".join(hunks(p, "arch/riscv/kernel/entry.S", old=True) for p in (PATCHES[-1], PATCHES[0])))
    subprocess.run([sys.executable, str(VCTX / "extract_kernel_code.py"), str(out), str(base), *map(str, patches)], check=True)
    clear = re.search(r"#define KERNEL_ENTRY_CLEAR (0x\w+)", (tmp_path / "vctx_entry.h").read_text()).group(1)
    return out.read_text(), int(clear, 16)


def body(code, name):
    return re.search(r"static void %s\(.*?\n}\n" % name, code, re.S).group(0)


def test_a_vector_save_puts_vstart_back_while_the_unit_is_on(tmp_path):
    save = body(extract(tmp_path, PATCHES)[0], "cf_vsave")
    last_store, back, off = (save.index(x) for x in ("vs8r.v v24", "csr_write(CF_CSR_VSTART, vs->vstart);", "cf_v_restore_status(old);"))
    assert last_store < back < off
    before = body(extract(tmp_path, PATCHES[:1])[0], "cf_vsave")
    assert "csr_write(CF_CSR_VSTART, vs->vstart);" not in before      # the defect that the follow-up patch removes


def test_the_vector_restore_is_the_shipped_one(tmp_path):
    a, b = (body(extract(tmp_path, p)[0], "cf_vrestore") for p in (PATCHES, PATCHES[:1]))
    assert a == b and a.index("vl8re8.v v24") < a.index("csr_write(CF_CSR_VSTART, vs->vstart);")


@pytest.mark.parametrize("name", ["cf_vsave", "cf_vrestore"])
def test_no_branch_while_the_kernel_has_the_vector_unit_on(tmp_path, name):
    """a mispredicted branch there could still fetch a reserved vector word, see the next test"""
    on, code = body(extract(tmp_path, PATCHES)[0], name).split("cf_v_enable()")
    code = code[:code.index("cf_v_restore_status(old);")]
    assert not re.search(r"\b(if|for|while|do|switch|goto|return)\b|\?|&&|\|\|", code)
    assert set(re.findall(r"\b(\w+)\(", re.sub(r"\bunsigned long\)", "", code))) <= {"volatile", "csr_read", "csr_write"}


def test_kernel_and_firmware_run_with_the_vector_unit_off(tmp_path):
    """a reserved vector word that a mispredicted branch of kernel code fetches must not reach the vector unit"""
    sr_vs = 0x600
    assert extract(tmp_path, PATCHES[:1])[1] & sr_vs == 0             # the defect: the interrupted task's VS stays on
    assert extract(tmp_path, PATCHES)[1] & sr_vs == sr_vs
    assert hunks(PATCHES[-1], "arch/riscv/kernel/head.S", old=False).count("li t0, SR_FS | SR_VS\n") == 2
    fw, = (RVV / "opensbi").glob("*.patch")
    entry = hunks(fw, "firmware/fw_base.S", old=False)
    assert entry.index("SBI_TRAP_REGS_OFFSET(mstatus)(sp)") < entry.index("li\tt0, MSTATUS_VS\n\tcsrc\tCSR_MSTATUS, t0")
    reset = hunks(fw, "lib/sbi/sbi_hart.c", old=False)
    assert "MSTATUS_FS" in reset and "MSTATUS_VS" not in reset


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
