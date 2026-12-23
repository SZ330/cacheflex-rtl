"""The directed CacheFlex programs on the card (experiments/u50_rvv): image build rules and the replay of their logs.

The logs here are written by hand: a bridge out of memory and back, with the outcomes the ISA specification asks for.
Logs of the real programs come from the SoC co-simulation (fpga/u50/scripts/soc_cosim.py, cases directed_*).
"""
import json
import re
import struct
import subprocess
import sys

import pytest

import fpga_harness as h

DIR = h.REPO_ROOT / "experiments" / "u50_rvv"
P2 = h.REPO_ROOT / "experiments" / "phase2_cf_rtl"
sys.path.insert(0, str(h.U50 / "board"))
sys.path.insert(0, str(DIR))
import board_plan as plan  # noqa: E402
import replay  # noqa: E402

DATA, OLD = bytes(range(64)), bytes(64)
A, B = 0x80100000, 0x80100040      # two lines of memory
ISA = {n: int(v, 0) for n, v in re.findall(r"#define CF_(\w+) (0x[0-9A-Fa-f]+|\d+)(?:u|ull)?$",
                                            (h.CONTRACTS / "generated" / "cacheflex_isa.h").read_text(), re.M)}
CTL = ISA["SPM_CTL_ENABLE_MASK"] | 1 << ISA["SPM_CTL_OWNER_ID_SHIFT"]
OFF = ISA["SPM_WAY_BYTES"] + 0x80     # a slot of way 1
TVAL = (ISA["SPM_FAULT_BACKING_PMP_WRAP"] << ISA["SPM_FAULT_TVAL_SUBCODE_SHIFT"] | ISA["OP_ID_SPM_CP"] << ISA["SPM_FAULT_TVAL_OP_ID_SHIFT"]
        | 0x10000000)
CP, WB, SCALAR = 2, 3, 0


def rec(rid, meta=(), data=b""):
    m = list(meta) + [0] * (7 - len(meta))
    return struct.pack("<II7Q", rid, len(data), *m) + data + bytes(-len(data) % 64)


def op(name, a0, a1, rd=None, kind=SCALAR, line=None, trap=None):
    """One logged instruction with rs1 = a0, rs2 = a1, rd = a2 at machine privilege."""
    sent = 0x5A5AC0DEC0DE5A5A
    word = ISA["MATCH_" + name] | 10 << 15 | (0 if rd is not None else 11 << 20) | (12 << 7 if rd is not None else 0)
    cause, tval = trap or ((1 << 64) - 1, 0)
    head = struct.pack("<8Q", cause, tval, 0x80000000 if trap else 0, 0, 3 if trap else 0, int(bool(trap)), word if trap else 0, 0)
    body = head + ((line or bytes(64)) if kind in (CP, WB) else b"")
    return rec(1, [word | 3 << 32 | kind << 40 | int(line is not None) << 56 | int(bool(trap)) << 57, a0, a1, sent,
                   sent if rd is None else rd, 0, 0], body)


def case(name, checks, fails=0):
    return rec(6, [0, checks, fails], name.encode() + b"\0")


def program(back=DATA, cause=24, names=("V-009/wb_uncached", "V-011/faulting_pa_zero_effect")):
    """spm_cp A -> slot, spm_wb slot -> B, then spm_cp from an address that is no memory."""
    return [rec(4, [1], struct.pack("<3Q", 0, 0, 7)),
            op("SPM_CONFIG", 1, 0), op("SPM_CONFIG", 2, 8 * ISA["SPM_WAY_BYTES"]), op("SPM_CONFIG", 0, CTL), op("SPM_ALLOCATE", 2, 0, rd=2),
            case(names[0], 0), rec(2, [A], DATA), op("SPM_CP", A, OFF, kind=CP, line=DATA), op("SPM_WB", OFF, B, kind=WB, line=back),
            rec(3, [B], back), case(names[1], 3), op("SPM_CP", 0x10000000, OFF, kind=CP, trap=(cause, TVAL)),
            case("(end)", 4)]


def write(tmp, recs, test_id=4, vlenb=16, console=None):
    body = b"".join(recs)
    data = struct.pack("<8Q", 0x4655424F54553150, 64 + len(body), len(recs), vlenb, test_id, 0, 0, 0) + body
    (tmp / "ops.bin").write_bytes(data + bytes(4096))
    (tmp / "console.txt").write_text(console if console is not None else (
        "[cf] cf_bridge VLEN=128 vlenb=16\n[p1] cf_bridge: checks=4 failures=0 cycles=1 instret=1\n"
        "[u50] result buffer: bytes=%d records=%d fnv64=%x\n" % (len(data), len(recs), replay.fnv64(data))))
    return tmp


def run(tmp, cases="V-009/,V-011/", vlen=128, prog="cf_bridge"):
    p = subprocess.run([sys.executable, "-I", str(DIR / "replay.py"), "--program", prog, "--vlen", str(vlen), "--ops", str(tmp / "ops.bin"),
                        "--console", str(tmp / "console.txt"), "--cases", cases, "--json", str(tmp / "r.json")],
                       capture_output=True, text=True)
    assert p.returncode in (0, 1), p.stderr
    rep = json.loads((tmp / "r.json").read_text())
    assert (p.returncode == 0) == (rep["verdict"] == "PASS") == p.stdout.startswith("PASS ") == (not rep["failures"])
    return rep


def test_a_correct_log_passes(tmp_path):
    rep = run(write(tmp_path, program()))
    assert rep["verdict"] == "PASS", rep["failures"]
    assert rep["instructions"] == 7 and list(rep["cases"]) == ["(prologue)", "V-009/wb_uncached", "V-011/faulting_pa_zero_effect"]
    assert rep["cases"]["V-011/faulting_pa_zero_effect"]["traps"] == 1


@pytest.mark.parametrize("change,why", [
    (dict(back=OLD), "spm_wb destination line"),                                 # the bridge did not write the line
    (dict(cause=5), "spm_cp cause"),                                       # another exception than the specified one
    (dict(names=("V-009/wb_uncached", "O-99/other")), "no case V-011/"),         # a required case never ran
])
def test_a_wrong_outcome_fails(tmp_path, change, why):
    rep = run(write(tmp_path, program(**change)))
    assert rep["verdict"] == "FAIL" and any(why in f for f in rep["failures"]), rep["failures"]


def test_stale_or_partial_buffers_fail(tmp_path):
    ops = write(tmp_path, program()) / "ops.bin"
    good = ops.read_bytes()
    for bad in (bytes(len(good)), good[:200], good[:600] + bytes([good[600] ^ 1]) + good[601:]):
        ops.write_bytes(bad)
        assert "are not the" in run(tmp_path)["failures"][0]


@pytest.mark.parametrize("console,why", [
    ("", "does not say"), ("[p1] cf_bridge: checks=4 failures=1 cycles=1\n", "does not say"),
    ("[p1] cf_vec: checks=4 failures=0 cycles=1\n", "does not say")])
def test_the_program_must_have_finished_cleanly(tmp_path, console, why):
    write(tmp_path, program())
    tail = [ln for ln in (tmp_path / "console.txt").read_text().splitlines(True) if ln.startswith("[u50]")][0]
    (tmp_path / "console.txt").write_text(console + tail)
    assert why in run(tmp_path)["failures"][0]


def test_the_log_must_be_of_this_program_and_width(tmp_path):
    assert "of program 3" in run(write(tmp_path, program(), test_id=3))["failures"][0]
    assert "vlenb 32" in run(write(tmp_path, program(), vlenb=32))["failures"][0]


def test_requested_cases_exist_in_the_programs():
    """Case names are only known to the C sources; a renamed case must not turn an on-card test into a certain failure."""
    seen = set()
    for tid, t in plan.T.items():
        for s in t["steps"]:
            if tuple(s["cmd"][:2]) != plan.REPLAY:
                continue
            opt = dict(zip(s["cmd"][2::2], s["cmd"][3::2]))
            src = (P2 / "tests" / (opt["--program"] + ".c")).read_text()
            for c in opt["--cases"].split(","):
                assert '"%s' % c in src, (tid, c)
            assert t["variant"] == "cf" and t["steps"][0]["cmd"][6].endswith("/%s.elf" % opt["--program"])
            seen.add(tid)
    assert seen == {"U50-S02", "U50-S03", "U50-S06", "U50-S08", "U50-S09", "U50-S10"}


def test_program_ids_and_sources_match_phase_2():
    sys.path.insert(0, str(P2 / "scripts"))
    import p2catalog
    ids = {t["name"]: t["id"] for t in p2catalog.TESTS}
    make = (DIR / "Makefile").read_text()
    progs = re.search(r"^PROGS := (.*)$", make, re.M).group(1).split()
    assert {p: int(re.search(r"^ID_%s\s*:= (\d+)$" % p, make, re.M).group(1)) for p in progs} == {p: ids[p] for p in progs}
    assert replay.TEST_ID == {p: ids[p] for p in progs}
    memmap = (h.CONTRACTS / "generated" / "cacheflex_memmap.h").read_text()
    assert "p1_outbuf = CF_MM_HOST_SHARED_BASE;" in (DIR / "board.ld").read_text()
    assert int(re.search(r"CF_MM_HOST_SHARED_BASE (0x\w+?)u", memmap).group(1), 16) == int(plan.OPS_GPA, 16)
    size = re.search(r"-DP1_OUT_BYTES='\((\d+)u << (\d+)\)'", make)
    assert int(size.group(1)) << int(size.group(2)) == int(plan.OPS_BYTES, 16)      # the guest cannot write past what is flushed
