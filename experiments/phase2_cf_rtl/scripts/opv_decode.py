#!/usr/bin/env python3
"""V-023 / HW-011 (MICROARCH_HW_SPEC.md section 3, ISA_ABI_SPEC.md section 3): reserved OP-V words raise a precise
illegal_instruction and leave nothing behind, and killed vector instructions, reserved or legal, release what they
hold, on the BL and the CacheFlex simulator of one width (tests/cf_opv.c).

  opv_decode.py --vlen N [--variant BL|CF|ALL] [--jobs J] [--shards S] [--out DIR] [--first A --last B]
  opv_decode.py --unit               the VPU's issue check alone (tt_vec_illegal.sv) against rvv_opv.py, a few seconds
  opv_decode.py --publish            receipts of the last full runs at every width -> results/phase2/opv_decode/

Cases (cases()): every reserved funct3 / funct6 / vm / vs1 class executed at M, S and U and on wrong paths; every legal
class executed and killed under several vtypes; words that only vtype, vstart or the register numbers make illegal; the
operations that Ocelot runs element by element, with their results compared, up to LMUL = 8.
Directly after the word (or the point where the wrong path ends) come a vsetvl, vector CSR accesses, a register group
restore or loads and stores.  Which words are legal is scripts/rvv_opv.py's answer, not the RTL's.

A slice that hangs is relaunched after the case that hung: every case gets its own outcome.
Exit 0: every case OK on every requested variant; 1: some case is not; 2: a receipt could not be published.
A BL simulator counts only with the source stamp of scripts/vstart_rvv.py --stamp-bl.

Published per width and simulator: the receipt (variant CF-OFF on the CacheFlex simulator: no SPM way is in use), the
verdict, the logs and all result buffers (<cell>.dumps.gz; rejudge() repeats the verdict from them), plus the
cforacle-aggregate/1 document opv_decode.json."""
import argparse
import collections
import concurrent.futures
import gzip
import hashlib
import json
import os
import random
import re
import shutil
import struct
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import p2lib  # noqa: E402
import rvv_opv as R  # noqa: E402
import vstart_rvv as V  # noqa: E402  (source pins, packed result buffers)
from run_tests import git_state  # noqa: E402

RECEIPT_ID = "V-023-OPV"
SRC = os.path.join(p2lib.P2_DIR, "tests", "cf_opv.c")
VPU = os.path.join(V.BOOM, "src", "main", "resources", "vsrc", "vpu")
VPU_FILES = ("tt_vec_illegal.sv", "tt_vpu_ovi.sv", "tt_vec.sv", "tt_vec_div_unit.sv",
             "tt_briscv_pkg.svh")                                              # what the fix touches
TEST_ID = 71
REC_CASE, REC_DATA, REC_END = 0x5701, 0x5702, 0x57FF
SEED = 0x2222333344445555
# executed / behind a mispredicted return, a load that traps, a branch / executed, and vd compared with a scalar model
HOWS = ("exec", "return", "trap", "branch", "data")
FOLLOWS = ("vsetvl", "vcsr", "restore", "memory")
EXEC, RET, XCPT, BR, DATA = range(5)
PRIVS = (3, 1, 0, 0 | 16)                              # M; S and U with medeleg[2]; U without
SLOTS = 12
CASE = struct.Struct("<I8BI")                          # opv_case_t
VILL = 0xFF
VS_CLEAN = 2
BUDGET = 200_000_000


def stall_limit(vlen):
    """Cycles without a finished case.  BOOM's own check (8192 cycles without a commit) finds a core that waits; this one
    has to leave time for the scalar model of the largest data case, about 100 cycles for each of VLEN elements."""
    return max(60_000, 240 * vlen)


MARCH = "rv64imafdv_zifencei"
OUTCOMES = ("OK", "NO_TRAP", "WRONG_TRAP", "FALSE_TRAP", "STATE", "FOLLOW_ON", "WRONG_DATA", "HANG")
REPORTED = (0x069300D7, 0xC70330D7)                    # the words that stopped guest Linux (decision log, R14)
# vtypes in the order they are tried: SEW 8..64, LMUL mf8..m8
VTYPES = [sew << 3 | lm for sew, lm in (
    (2, 0), (0, 3), (3, 0), (1, 1), (0, 0), (2, 2), (1, 7), (3, 3), (0, 5), (1, 0), (2, 1), (0, 1), (3, 1), (1, 6),
    (2, 7), (0, 2), (1, 3), (0, 6), (3, 2), (2, 3), (0, 7), (1, 2))]
Case = collections.namedtuple("Case", "word vtype how priv follow lead count vstart vlsel")


# ---- the case table --------------------------------------------------------------------------------------------------
def shape(how, n):
    """(lead, count) of the word in the slots: executed words sit directly before the follow-on code"""
    return (SLOTS - 1, 1) if how == EXEC else ((0, 1, 2, 3, 5, 8)[n % 6], 4 if n % 3 else 1)


def scattered(w, n):
    """The same reserved encoding class with other register numbers."""
    f = R.fields(w)
    if f["f6"] in (0x10, 0x12, 0x13, 0x14, 0x17, 0x27) or f["f3"] == R.OPCFG:
        return w
    r = (n * 0x9E3779B1 & 0xFFFFFFFF) >> 8
    x = R.encode(f["f6"], f["f3"], f["vm"], r & 31, r >> 5 & 31, r >> 10 & 31)
    return x if R.static_name(x) is None else w


def dynamic_words(w, n):
    """(word, vtype, vstart) triples that make a legal word illegal"""
    f, name = R.fields(w), R.static_name(w)
    out = [(w, vt, 0) for vt in VTYPES[n % 5:] + VTYPES[:n % 5]] + [
        (w ^ 1 << 7, 1, 0), (w ^ 1 << 20, 2 << 3 | 2, 0), (w & ~(31 << 7), 2 << 3, 0),               # alignment, v0
        (w & ~(31 << 20) | f["vd"] << 20, 2 << 3, 0), (w, 2 << 3, 1)]                               # overlap, vstart
    seen, res = set(), []
    for word, vt, vs in out:
        if R.static_name(word) == name:
            why = R.illegal_reason(word, vt, vs)
            if why and why not in seen:
                seen.add(why)
                res.append((word, vt, vs))
    return res


def too_long(w, vtype, vlen):
    """Ocelot divides integers one element after the other, a whole register at a time: with more elements than this an
    executed divide outlasts BOOM's 8192-cycle watchdog (BL-GAP-VDIV of the Phase-1 report, not what is tested here)."""
    sew, lm = R.vtype_fields(vtype)
    return R.static_name(w).startswith(("vdiv", "vrem")) and (vlen >> 3 + sew) << max(lm, 0) > 64


def data_cases():
    """Element-serial operations (vd = v8, vs2 = v16, vs1 = v24 / x24 / 24) on groups of up to VLEN elements."""
    ops = [(f6, f3, vm) for vm in (1, 0) for f6, f3 in (
        (0x00, R.OPMVV), (0x04, R.OPMVV), (0x07, R.OPMVV), (0x30, R.OPIVV), (0x17, R.OPMVV), (0x0C, R.OPIVV),
        (0x0E, R.OPIVV), (0x0C, R.OPIVX), (0x0C, R.OPIVI), (0x0E, R.OPIVI), (0x0F, R.OPIVI), (0x0E, R.OPIVX),
        (0x0F, R.OPIVX), (0x0E, R.OPMVX), (0x0F, R.OPMVX))]
    out = []
    for n, (f6, f3, vm) in enumerate(ops):
        w = R.encode(f6, f3, vm)
        for j, (sew, lm) in enumerate(((0, 3), (0, 2), (1, 3), (0, 0), (2, 3))):
            vt = sew << 3 | lm
            if R.illegal_reason(w, vt) is None:
                # (follow-on 2 would restore vd)
                out.append(Case(w, vt, DATA, 3, (0, 1, 3)[(n + j) % 3], SLOTS - 1, 1, 0, 201 if j and (n + j) % 4 == 0 else 0))
    return out


def cases(vlen):
    """The case table of one width: the same classes everywhere, more vtypes and kinds of kill at 128 and 256."""
    full = vlen <= 256
    out, words = [], R.static_words()
    reserved = [w for w in words if R.static_name(w) is None]
    legal = [w for w in words if R.static_name(w) and R.fields(w)["f3"] != R.OPCFG]

    def add(w, vt, how, n, vstart=0):
        lead, count = shape(how, n)
        out.append(Case(w, vt, how, PRIVS[n % 4], (n // 4 + how) % 4, lead, count, vstart, 0 if n % 7 else 5))
    for i, w in enumerate(list(REPORTED) * 4):
        for how in range(4):
            add(w, 2 << 3, how, i // 2 + 4 * how + i)
    for i, w in enumerate(reserved):
        vt = VILL if i % 41 == 40 else VTYPES[i % len(VTYPES)]
        add(w, vt, EXEC, i, 1 if i % 9 == 8 else 0)
        kills = (RET, XCPT, BR)
        for k in kills[:2] + ((BR,) if i % 3 == 0 else ()) if full else (kills[i % 3],):
            add(scattered(w, i + k), VTYPES[(i + 7 * k) % len(VTYPES)], k, i + k)
    for i, w in enumerate(legal):
        good = [v for v in VTYPES if R.illegal_reason(w, v) is None]
        for j in range(6 if full else 2):
            how = (EXEC, RET, XCPT, EXEC, BR, RET)[j] if full else (EXEC, (RET, XCPT, BR)[i % 3])[j]
            use = [v for v in good if how != EXEC or not too_long(w, v, vlen)]
            add(w, use[(i + j * (len(use) // 2 + 1)) % len(use)], how, i + j)
        bad = dynamic_words(w, i)
        at = i % max(1, len(bad))
        for j, (word, vt, vs) in enumerate((bad[at:] + bad[:at])[:3 if full else 1]):
            add(word, vt, EXEC, i + j, vs)
            if vs == 0 and (full or i % 2):
                add(word, vt, (RET, XCPT)[(i + j) % 2], i + j)
    # one privilege after the other: the image changes privilege between runs of equal cases
    return data_cases() + [c for lo in range(0, len(out), 512) for c in sorted(out[lo:lo + 512], key=lambda c: -c.priv)]


def table_bytes(cs):
    return b"".join(CASE.pack(c.word, c.vtype, c.how, c.priv, c.follow, c.lead, c.count, c.vstart, c.vlsel, 0) for c in cs)


# ---- the judge ---------------------------------------------------------------------------------------------------------
def decode(meta):
    """One record of tests/cf_opv.c run_case()."""
    m1, m3, m4 = meta[1], meta[3], meta[4]
    return dict(idx=meta[0] & 0xFFFFFFFF, word=meta[0] >> 32, traps=m1 & 0xFF, cause=m1 >> 8 & 0xFF, to=m1 >> 16 & 0xFF,
                where=m1 >> 24 & 0xFF, mem_ok=m1 >> 32 & 1, x8=m1 >> 33 & 1, f8=m1 >> 34 & 1, csr_bad=m1 >> 35 & 1,
                priv=m1 >> 40 & 3, tval=meta[2], regs=m3 & 0xFFFFFFFF, vs=m3 >> 32 & 3, fcsr=m3 >> 40 & 0xFF,
                vcsr=m3 >> 48 & 7, vl0=m4 & 0xFFFF, vl_trap=m4 >> 16 & 0xFFFF, vl_after=m4 >> 32 & 0xFFFF,
                vstart_trap=m4 >> 48, vtype0=meta[5], vtype_diff=meta[6])


def judge_data(c, meta):
    """(outcome, detail) of one record of run_data_case()"""
    if meta[0] >> 32 != c.word:
        return "STATE", "the record is of word %08x" % (meta[0] >> 32)
    if meta[3]:
        return "FALSE_TRAP", "%d traps" % meta[3]
    if meta[1] or meta[4] & 0xFFFF != meta[4] >> 16 or not meta[4]:
        return "WRONG_DATA", "vl %d (%d set): %d wrong elements, first %d" % (meta[4] & 0xFFFF, meta[4] >> 16, meta[1],
                                                                              meta[2])
    return "OK", ""


def expected_reason(c):
    return R.illegal_reason(c.word, 4 if c.vtype == VILL else c.vtype, c.vstart)


def judge_case(c, r):
    """(outcome, detail) of one record"""
    why = expected_reason(c)
    if (r["word"], r["priv"]) != (c.word, c.priv & 3):
        return "STATE", "the record is of word %08x at privilege %d" % (r["word"], r["priv"])
    want = 1 if c.how == XCPT or c.how == EXEC and why else 0
    if r["traps"] != want:
        if r["traps"] < want:
            return "NO_TRAP", "%d traps" % r["traps"]
        return "FALSE_TRAP", "%d traps, cause %d" % (r["traps"], r["cause"])
    if want:
        to = 1 if c.priv in (0, 1) else 3
        # BOOM writes xtval = 0 for illegal_instruction, which the privileged specification allows
        got, exp = [r[k] for k in ("cause", "where", "to", "tval")], [2, 1, to, 0] if c.how == EXEC else [4, 2, to, 1]
        if got != exp:
            return "WRONG_TRAP", "cause, epc, privilege, tval = %s, not %s" % (got, exp)
        state = dict(vl=(r["vl_trap"], r["vl0"]), vtype=(r["vtype_diff"], 0), vstart=(r["vstart_trap"], c.vstart),
                     fcsr=(r["fcsr"], 0), vcsr=(r["vcsr"], 0))
        if c.priv & 3:                                                   # U-mode cannot set VS = Clean before the word
            state["VS"] = (r["vs"], VS_CLEAN)
        bad = ["%s %d, not %d" % (k, g, e) for k, (g, e) in state.items() if g != e]
        if bad:
            return "STATE", "at the trap: " + ", ".join(bad)
    done = c.how == EXEC and not why
    name = R.static_name(c.word)
    may = R.dest_registers(c.word, c.vtype) if done else 0
    if r["regs"] & ~may:
        return "STATE", "vector registers %08x changed" % (r["regs"] & ~may)
    if r["x8"] and not (done and name in ("vmv.x.s", "vcpop.m", "vfirst.m")) or r["f8"] and not (
            done and name == "vfmv.f.s"):
        return "STATE", "%s changed" % ("x8" if r["x8"] else "f8")
    if not r["mem_ok"] or r["csr_bad"] or r["vl_after"] != r["vl0"]:
        return "FOLLOW_ON", "memory ok %d, vtype/vstart ok %d, vl %d of %d" % (
            r["mem_ok"], 1 - r["csr_bad"], r["vl_after"], r["vl0"])
    return "OK", ""


def group(c):
    why = expected_reason(c)
    kind = "legal" if why is None else "reserved" if why == "reserved encoding" else "illegal operands"
    return "%s/%s/%s" % (kind, HOWS[c.how], {3: "M", 1: "S", 0: "U", 16: "U undelegated"}[c.priv])


def describe(c):
    f = R.fields(c.word)
    return "%08x %s (funct6 %02x funct3 %d vm %d) %s, %s then %s, vtype %02x vstart %d priv %d" % (
        c.word, R.static_name(c.word) or "reserved", f["f6"], f["f3"], f["vm"], expected_reason(c) or "legal",
        HOWS[c.how], FOLLOWS[c.follow], c.vtype, c.vstart, c.priv)


def judge(paths, hung, vlen, cs):
    """Verdict over the result buffers of all launches and the case numbers that hung."""
    outcome, problems, ended = {i: ("HANG", "") for i in hung}, [], False
    for p in paths:
        header, recs = p2lib.parse_outbuf(p)
        if header["vlenb"] != vlen // 8:
            problems.append("%s: vlenb %d" % (os.path.basename(p), header["vlenb"]))
        for rid, meta, _ in recs:
            if rid == REC_END:
                ended |= meta[0] == len(cs)
            elif rid in (REC_CASE, REC_DATA):
                i = meta[0] & 0xFFFFFFFF
                if i >= len(cs) or i in hung:
                    continue
                if i in outcome:
                    problems.append("case %d has two results" % i)
                if (cs[i].how == DATA) != (rid == REC_DATA):
                    outcome[i] = "STATE", "a record of the other kind"
                else:
                    outcome[i] = judge_data(cs[i], meta) if rid == REC_DATA else judge_case(cs[i], decode(meta))
    if not ended:
        problems.append("no slice ended with this case table")
    missing = sorted(set(range(len(cs))) - set(outcome))
    if missing:
        problems.append("%d case(s) without a result, first %d" % (len(missing), missing[0]))
    counts, groups = collections.Counter(), {}
    for i, (o, _) in sorted(outcome.items()):
        counts[o] += 1
        groups.setdefault(group(cs[i]), collections.Counter())[o] += 1
    ok = not problems and set(counts) == {"OK"}
    return dict(verdict="PASS" if ok else "FAIL", total=len(cs), judged=len(outcome), counts=dict(counts),
                problems=problems, groups={k: dict(v) for k, v in sorted(groups.items())},
                failures=[dict(case=describe(cs[i]), outcome=o, detail=d, idx=i)
                          for i, (o, d) in sorted(outcome.items()) if o != "OK"])


def rejudge(packed, hung, vlen):
    """judge() on the published result buffers."""
    with gzip.open(packed) as z:
        raw = z.read()
    with tempfile.TemporaryDirectory() as tmp:
        paths, at = [], 0
        while at < len(raw):
            used = struct.unpack_from("<2Q", raw, at)[1]                                 # header word 1: bytes in use
            paths.append(os.path.join(tmp, "%d.out.bin" % len(paths)))
            with open(paths[-1], "wb") as f:
                f.write(raw[at:at + used])
            at += used
        return judge(paths, set(hung), vlen, cases(vlen))


# ---- the issue check on its own ----------------------------------------------------------------------------------------
UNIT_MAIN = """#include "Vtt_vec_illegal.h"
#include <cstdio>
int main() {
  VerilatedContext c; c.threads(1);
  Vtt_vec_illegal t{&c};
  for (unsigned x[2]; fread(x, 4, 2, stdin) == 2;) {
    t.i_inst = x[0]; t.i_vlmul = x[1] & 7; t.i_vsew = x[1] >> 3 & 7; t.i_vill = x[1] >> 7 & 1; t.i_vstart = x[1] >> 16;
    t.eval();
    putchar(t.o_illegal);
  }
}
"""


def unit_inputs(seed=28, sets=14):
    """(word, vtype or VILL, vstart): every OP-V class with several register choices under every legal vtype."""
    rng, out = random.Random(seed), []
    for w in R.static_words():
        f = R.fields(w)
        if f["f3"] == R.OPCFG:
            continue
        coded = (f["f3"], f["f6"]) in R.UNARY or f["f3"] == R.OPIVI and f["f6"] == 0x27               # vs1 is opcode
        for k in range(sets):
            step = rng.choice((1, 1, 2, 4, 8))
            vd, vs2, vs1 = (rng.randrange(0, 32, step) for _ in range(3))
            vd = 0 if k == 0 else vd
            vs2 = f["vs2"] if f["vs2"] == 0 or k == 1 else vd if k == 2 else (vd + step) % 32 if k == 3 else vs2
            x = R.encode(f["f6"], f["f3"], f["vm"], vd, vs2, f["vs1"] if coded else vd if k == 4 else vs1)
            out += [(x, vt, rng.choice((0, 0, 0, 1, 5))) for vt in VTYPES]
            if not re.match(r"vmv\dr", R.static_name(x) or ""):          # Ocelot runs vmv<nr>r with vill set
                out.append((x, 0x80, 0))
    return out


def unit_check(outdir, vpu=VPU):
    """tt_vec_illegal.sv under Verilator against rvv_opv.  -> (inputs, [(word, vtype, vstart, RTL answer)] that differ)"""
    os.makedirs(outdir, exist_ok=True)
    with open(os.path.join(outdir, "main.cc"), "w") as f:
        f.write(UNIT_MAIN)
    subprocess.run(["verilator", "--cc", "--exe", "--build", "-j", "4", "-Wno-fatal", "-Wno-WIDTH", "--top-module",
                    "tt_vec_illegal", "--Mdir", os.path.join(outdir, "obj"), "-o", "unit", "-LDFLAGS",
                    "-static-libstdc++ -static-libgcc", os.path.join(vpu, "tt_vec_illegal.sv"),
                    os.path.join(outdir, "main.cc")], check=True, stdout=subprocess.DEVNULL)
    inputs = unit_inputs()
    got = subprocess.run([os.path.join(outdir, "obj", "unit")], check=True, stdout=subprocess.PIPE,
                         input=b"".join(struct.pack("<II", w, vt | vs << 16) for w, vt, vs in inputs)).stdout
    if len(got) != len(inputs):
        raise ValueError("%d answers to %d inputs" % (len(got), len(inputs)))
    return inputs, [(w, vt, vs, g) for (w, vt, vs), g in zip(inputs, got)
                    if g != (R.illegal_reason(w, 4 if vt == 0x80 else vt, vs) is not None)]


# ---- build and run -----------------------------------------------------------------------------------------------------
def build(vlen, outdir, cs):
    """scripts/build_tests.sh CFLAGS / LDFLAGS and image conversion, with the case table of this width."""
    p1c, p2c = (os.path.join(os.environ[k], "tests", "common") for k in ("P1_DIR", "P2_DIR"))
    os.makedirs(outdir, exist_ok=True)
    base = os.path.join(outdir, "cf_opv")
    with open(base + ".table", "wb") as f:
        f.write(table_bytes(cs))
    subprocess.run([os.environ["RV_GCC"], "-march=" + MARCH, "-mabi=lp64d", "-mcmodel=medany", "-O2", "-g0",
                    "-ffreestanding", "-fno-builtin", "-fno-tree-vectorize", "-fno-tree-loop-distribute-patterns",
                    "-fno-common", "-nostdlib", "-nostartfiles", "-static", "-mno-relax", "-Wall",
                    "-Wno-unused-function", "-DVLEN_BITS=%d" % vlen, "-DP1_OUT_BYTES=(4u << 20)",
                    "-DP1_TEST_ID=%d" % TEST_ID, '-DOPV_TABLE="cf_opv.table"', "-Wa,-I" + outdir, "-I" + p2c,
                    "-I" + p1c, "-I" + os.path.join(p2lib.ROOT, "contracts", "generated"),
                    "-ffile-prefix-map=%s=." % p2lib.ROOT, "-Wl,--no-warn-rwx-segments", "-T",
                    os.path.join(p1c, "link.ld"), "-o", base + ".elf", os.path.join(p1c, "crt.S"),
                    os.path.join(p1c, "p1_rt.c"), os.path.join(p2c, "cf_rt.c"), os.path.join(p2c, "cf_mode.S"), SRC],
                   check=True)
    with open(base + ".dis", "w") as f:
        subprocess.run([os.environ["RV_OBJDUMP"], "-d", base + ".elf"], check=True, stdout=f)
    subprocess.run([os.environ["RV_OBJCOPY"], "-O", "binary", base + ".elf", base + ".bin"], check=True)
    subprocess.run([sys.executable, os.path.join(os.environ["P1_DIR"], "scripts", "elf2hex.py"), base + ".bin",
                    base + ".hex"], check=True)
    nm = subprocess.run([os.environ["RV_NM"], base + ".elf"], check=True, capture_output=True, text=True).stdout
    syms = {p[2]: int(p[0], 16) for p in (x.split() for x in nm.splitlines()) if len(p) == 3}
    return dict(name="cf_opv", elf=base + ".elf", hex=base + ".hex", syms=syms)


def run_slice(sim, img, rundir, first, last, max_hangs, stall):
    """Run cases [first, last); relaunch after every hang.  -> (records of the launches, hung case numbers)."""
    recs, hung, at = [], [], first
    while at < last:
        t = dict(name="s%05d_%05d" % (at, last), hex=img["hex"], elf=img["elf"])
        r = p2lib.run_sim(sim, t, img["syms"], rundir, BUDGET, stall,
                          ["+poke=%x:%x" % (img["syms"][k], x) for k, x in (("opv_first", at), ("opv_last", last))],
                          wall_timeout_s=4 * 3600)
        recs.append(r)
        # (PASS with RTL assertions: every case ended, so none of them hung; run_variant() reports the assertions)
        if r["verdict"] == "PASS" or not r["progress"] or r["progress"] <= at:
            break
        hung.append(r["progress"] - 1)
        at = r["progress"]
        if len(hung) >= max_hangs:
            break
    return recs, hung


def run_variant(vlen, variant, img, cs, out, a, git):
    rundir = os.path.join(out, "runs", variant)
    sim = p2lib.simulator(vlen, variant)
    lo, hi = a.first or 0, min(len(cs), a.last if a.last is not None else len(cs))
    n = max(1, min(a.shards, hi - lo))
    cuts = [lo + (hi - lo) * i // n for i in range(n + 1)]
    recs, hung = [], []
    with concurrent.futures.ThreadPoolExecutor(max_workers=a.jobs) as ex:
        futs = [ex.submit(run_slice, sim, img, rundir, x, y, a.max_hangs, stall_limit(vlen)) for x, y in zip(cuts, cuts[1:])]
        for f in futs:
            r, h = f.result()
            recs += r
            hung += h
    v = judge([r["dump"] for r in recs if r.get("dump")], set(hung), vlen, cs)
    sims = [r for r in recs if r["verdict"] != "PASS" or r["rtl_errors"]]
    if sims:
        v["verdict"] = "FAIL"
        v["problems"].append("%d launch(es) without simulator verdict PASS: %s; RTL assertions %s" % (
            len(sims), dict(collections.Counter(r["verdict"] for r in sims)),
            sorted({x for r in sims for x in r["rtl_asserts"]})))
    counters = collections.Counter()
    for r in recs:
        counters.update(r["counters"] or {})
    v.update(vlen=vlen, variant=variant, git=git, counters=dict(counters), timeout_s=recs[0]["timeout_s"],
             timeout_cycles=BUDGET, stall_cycles=stall_limit(vlen), image_sha256=recs[0]["image_sha256"], cwd=rundir,
             rtl_asserts=sorted({x for r in recs for x in r["rtl_asserts"]}),
             simulator_sha256=recs[0]["simulator_sha256"], hung_cases=sorted(hung), elf_sha256=recs[0]["elf_sha256"],
             cycles=sum(r["cycles"] or 0 for r in recs), range=[lo, hi], only=a.only,
             table_sha256=hashlib.sha256(table_bytes(cs)).hexdigest(),
             launches=[dict(name=r["test"], verdict=r["verdict"], cycles=r["cycles"], wall_s=r["wall_s"],
                            exit_code=r["exit_code"], start_utc=r["start_utc"], end_utc=r["end_utc"],
                            rtl_errors=r["rtl_errors"], log_sha256=r["log_sha256"], dump_sha256=r.get("dump_sha256"),
                            argv=r["argv"]) for r in recs])
    p2lib.write_json(os.path.join(out, "%s.verdict.json" % variant), v)
    return v


# ---- receipts ----------------------------------------------------------------------------------------------------------
def rtl_problems(gen):
    """The simulator's generated RTL must hold the VPU files of the pinned boom that the fix touches."""
    out = []
    for name in VPU_FILES:
        pinned = subprocess.run(["git", "show", "HEAD:" + os.path.relpath(os.path.join(VPU, name), V.BOOM)], cwd=V.BOOM,
                                check=True, capture_output=True, text=True).stdout.strip()
        path = os.path.join(gen, "gen-collateral", name)
        if not os.path.isfile(path):
            out.append("no %s in the generated RTL" % name)
        else:
            with open(path) as f:
                if pinned not in f.read():
                    out.append("%s differs from the pinned generators/boom" % name)
    return out


def cell_receipt(MR, W, variant, errors):
    """One RESULT_SCHEMA receipt over all cases of one simulator.  -> (path, aggregate scope item, status)"""
    vlen, rv = W.vlen, "CF-OFF" if variant == "CF" else "BL"
    src = os.path.join(p2lib.p2_out(), "opv_decode", "vlen_%d" % vlen)
    res = os.path.join(MR.RES_ROOT, "opv_decode", "vlen_%d" % vlen)
    stem = os.path.join(res, rv.lower().replace("-", "_"))
    v = MR.load(os.path.join(src, "%s.verdict.json" % variant))
    who = "VLEN=%d %s" % (vlen, rv)
    if v["only"] or v["range"] != [0, v["total"]] or v["total"] != len(cases(vlen)):
        errors.append("%s: the last run was not of the whole case table" % who)
    if v["table_sha256"] != hashlib.sha256(table_bytes(cases(vlen))).hexdigest():
        errors.append("%s: the last run was of another case table" % who)
    if v["git"]["inputs_dirty"]:
        errors.append("%s: run with uncommitted inputs" % who)
    if v["simulator_sha256"] != (W.sim_sha if variant == "CF" else W.bl_sim_sha):
        errors.append("%s: the run used another simulator" % who)
    errors += ["%s: %s" % (who, p) for p in
               V.source_problems(W, variant) + rtl_problems(W.gen if variant == "CF" else W.bl_gen)]
    os.makedirs(res, exist_ok=True)
    runs = [os.path.join(src, "runs", variant, x["name"]) for x in v["launches"]]
    for x, r in zip(v["launches"], runs):
        if p2lib.sha256(r + ".log") != x["log_sha256"] or (
                x["dump_sha256"] and p2lib.sha256(r + ".out.bin") != x["dump_sha256"]):
            errors.append("%s: %s changed since the run" % (who, x["name"]))
    log, alog, cov, ver, dumps = (stem + e for e in (".log", ".assertions.log", ".coverage.txt", ".verdict.json",
                                                     ".dumps.gz"))
    with open(log, "w") as f:
        for r in runs:
            with open(r + ".log", errors="replace") as g:
                f.write(g.read())
    with open(alog, "w") as f:
        f.write("# RTL assertion summary: %s simulator, VLEN=%d, %d launches, assertions ON\n%s\n"
                "total assertion failures: %d\n" % (variant, vlen, len(runs), "\n".join(v["rtl_asserts"]),
                                                    sum(x["rtl_errors"] for x in v["launches"])))
    with open(cov, "w") as f:
        f.write("# kind of word / executed or behind a return, a load that traps, a branch / privilege: outcomes\n")
        f.writelines("%-44s %s\n" % (g, json.dumps(n, sort_keys=True)) for g, n in v["groups"].items())
    MR.write_json(ver, v)
    V.pack_dumps([r + ".out.bin" for x, r in zip(v["launches"], runs) if x["dump_sha256"]], dumps)
    again = rejudge(dumps, v["hung_cases"], vlen)
    if (again["counts"], again["groups"], again["failures"]) != (v["counts"], v["groups"], v["failures"]):
        errors.append("%s: the published result buffers do not reproduce the verdict" % who)
    bad, status = v["total"] - v["counts"].get("OK", 0), v["verdict"]
    base = MR.common(W, variant, "DIAGNOSTIC_BRINGUP" if vlen < 512 else "PROJECT_EXTENSION", v["git"])
    if variant == "BL":
        base["source_revisions"]["patch_note"] = ("BL RTL of the pinned 3rdparty/chipyard, with the OP-V decode and "
                                                  "vector kill fix of generators/boom")
    base["vector"].update(vl="VLMAX of each case's vtype", LMUL=["mf8", "mf4", "mf2", "m1", "m2", "m4", "m8"],
                          isa_flags="-march=%s -mabi=lp64d" % MARCH)
    first, last = min(x["start_utc"] for x in v["launches"]), max(x["end_utc"] for x in v["launches"])
    sc = p2lib.schema_counters(v["counters"])
    codes = {x["exit_code"] for x in v["launches"]}
    doc = dict(
        base, run_id="p2-opv-decode-%s-vlen%d-%s" % (rv.lower(), vlen, MR.compact(first)), variant=rv,
        test_id=RECEIPT_ID, cell_id="%s/%s/opv-decode/all" % (base["build_profile"], rv), timestamp_utc=last,
        environment="rtl_sim", runtime_mode="bare_metal", status=status, gates=[], rtl_assertions_enabled=True,
        workload=dict(shape=dict(op="data_movement", dims={"cases": v["total"]}),
                      layout="one OP-V word per case, executed at M / S / U or killed on a wrong path, then vsetvl, vector "
                             "CSR accesses, a register group restore or vector loads and stores",
                      precision="traps, CSRs and registers (bit-exact)", seed=SEED, input_sha256=v["image_sha256"],
                      output_sha256=p2lib.sha256(dumps), binary_sha256=v["elf_sha256"],
                      simulator_sha256=v["simulator_sha256"], sources=[os.path.relpath(SRC, p2lib.ROOT)]),
        execution=dict(argv=v["launches"][0]["argv"], cwd=v["cwd"], timeout_s=v["timeout_s"],
                       exit_code=0 if codes == {0} else next(iter(codes - {0})), start_utc=first, end_utc=last,
                       timeout_cycles=v["timeout_cycles"], stall_cycles=v["stall_cycles"],
                       launches=[{k: x[k] for k in ("name", "start_utc", "end_utc", "exit_code")}
                                 for x in v["launches"]],
                       sim_verdict="PASS" if {x["verdict"] for x in v["launches"]} == {"PASS"} else "FAIL",
                       git=v["git"]),
        correctness=dict(oracle="scripts/opv_decode.py judge() with the legality model scripts/rvv_opv.py (checked against "
                                "the pinned binutils)",
                         tolerances=MR.numerics.exact_policy(), atol=0.0, rtol=0.0, norm_error=0.0, nan_inf_count=0,
                         failing_elements=bad, verdict=status, outcomes=v["counts"],
                         checksums=dict(dump_sha256=p2lib.sha256(dumps), log_sha256=p2lib.sha256(log)),
                         vlenb_check=dict(expected=vlen // 8, observed=vlen // 8 if not any(
                             "vlenb" in p for p in v["problems"]) else None),
                         rtl_assertions=v["rtl_asserts"]),
        measurements=dict(cycles=v["cycles"], duration_s=round(sum(x["wall_s"] for x in v["launches"]), 1),
                          clock_hz=None, gflops=None, bandwidth_gbps=None, counters={k: sc[k] for k in MR.COUNTER_KEYS},
                          repetition_index=0, roi="whole program, summed over the launches"),
        artifacts=[W.art(res, alog, "assertion_log", "RTL assertion summary"),
                   W.art(res, cov, "coverage_log", "outcomes per kind of word, kill and privilege"),
                   W.art(res, log, "sim_log", "simulator stdout/stderr of every launch"),
                   W.art(res, ver, "oracle_verdict", "host verdict and every case that is not OK"),
                   W.art(res, dumps, "result_dump", "result buffers of every launch, back to back, gzip")],
        blockers=[] if status == "PASS" else [dict(
            reason="%d of %d cases are not OK: %s" % (bad, v["total"], json.dumps(v["counts"], sort_keys=True)),
            prerequisite="precise traps for reserved OP-V words and clean release of killed vector instructions",
            evidence=os.path.basename(ver), next_action="see the failures list of the verdict")])
    MR.write(stem + ".json", doc, errors)
    print("[opv_decode] %s: %s %s" % (who, status, json.dumps(v["counts"], sort_keys=True)), flush=True)
    return stem + ".json", dict(test_id=RECEIPT_ID, cell_id=doc["cell_id"], environment="rtl_sim", vlen_bits=vlen,
                                variant=rv), status


def publish():
    import make_receipts as MR
    res, errors, rows = os.path.join(MR.RES_ROOT, "opv_decode"), [], []
    widths = [MR.Width(n) for n in p2lib.VLENS]                      # opened before the old receipts go
    if os.path.isdir(res):
        shutil.rmtree(res)
    for W in widths:
        rows += [cell_receipt(MR, W, variant, errors) for variant in ("BL", "CF")]
    if not errors:
        agg, scope = os.path.join(res, "opv_decode.json"), [r[1] for r in rows]
        MR.write_json(agg, MR.CR.build_aggregate(
            [r[0] for r in rows], scope, res, kind="multi_test_report",
            description="HW-011 / ISA_ABI section 3: reserved OP-V words trap precisely at decode, and killed vector "
                        "instructions release their load-queue entries, on the BL and the CacheFlex simulator of every "
                        "width (scripts/opv_decode.py)."))
        errors += MR.CR.validate_aggregate_file(agg, required_scope=scope)
    for e in errors:
        print("[opv_decode] ERROR " + e, file=sys.stderr)
    return 2 if errors else 0 if all(r[2] == "PASS" for r in rows) else 1


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--vlen", type=int, choices=p2lib.VLENS)
    ap.add_argument("--unit", action="store_true")
    ap.add_argument("--publish", action="store_true")
    ap.add_argument("--variant", default="ALL", choices=["BL", "CF", "ALL"])
    ap.add_argument("--jobs", type=int, default=8)
    ap.add_argument("--shards", type=int, default=16)
    ap.add_argument("--first", type=int)
    ap.add_argument("--last", type=int)
    ap.add_argument("--max-hangs", type=int, default=1000, help="stop a slice after this many hangs")
    ap.add_argument("--only", metavar="REGEX", help="diagnosis: only the cases whose group matches (not publishable)")
    ap.add_argument("--out", help="default $P2_OUT/opv_decode/vlen_<N>")
    a = ap.parse_args(argv)
    if a.publish:
        return publish()
    if a.unit:
        inputs, bad = unit_check(a.out or os.path.join(p2lib.p2_out(), "opv_decode", "unit"))
        print("[opv_decode] tt_vec_illegal.sv: %d of %d inputs differ from rvv_opv" % (len(bad), len(inputs)))
        for w, vt, vs, g in bad[:12]:
            print("  - %08x %s vtype %02x vstart %d: RTL illegal = %d" % (w, R.static_name(w), vt, vs, g))
        return 1 if bad else 0
    if a.vlen is None:
        ap.error("--vlen, --unit or --publish is required")
    git, cs = git_state(), [c for c in cases(a.vlen) if re.search(a.only or "", group(c))]
    out = a.out or os.path.join(p2lib.p2_out(), "opv_decode", "vlen_%d" % a.vlen)
    img = build(a.vlen, os.path.join(out, "image"), cs)
    rc = 0
    for variant in (["BL", "CF"] if a.variant == "ALL" else [a.variant]):
        v = run_variant(a.vlen, variant, img, cs, out, a, git)
        print("[opv_decode] VLEN=%d %s: %s  %d/%s cases %s" % (a.vlen, variant, v["verdict"], v["judged"], v["total"],
                                                              json.dumps(v["counts"], sort_keys=True)))
        for g, n in v["groups"].items():
            print("    %-40s %s" % (g, json.dumps(n, sort_keys=True)))
        for p in v["problems"]:
            print("  ! " + p)
        for f in v["failures"][:12]:
            print("  - %s: %s %s" % (f["outcome"], f["case"], f["detail"]))
        rc = max(rc, 0 if v["verdict"] == "PASS" else 1)
    return rc


if __name__ == "__main__":
    sys.exit(main())
