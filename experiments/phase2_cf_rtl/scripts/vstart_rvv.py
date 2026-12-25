#!/usr/bin/env python3
"""V-022 / HW-SAFE-01 item 3 (MICROARCH_HW_SPEC.md section 3, VERIFICATION_SPEC.md section 2): regular RVV stores
restarted at vstart != 0 on the BL and the CacheFlex simulator of one width (tests/cf_vstart.c).

  vstart_rvv.py --vlen N [--variant BL|CF|ALL] [--jobs J] [--shards S] [--out DIR] [--first A --last B]
  vstart_rvv.py --stamp-bl TREE --vlen N   the BL simulator was built from TREE: check that TREE is the pinned chipyard
  vstart_rvv.py --publish            receipts of the last full runs at every width -> results/phase2/vstart_rvv/

The image runs in S slices (+poke of vst_first / vst_last).  A slice that hangs is relaunched after the case that hung:
every case gets its own outcome.  The judge below recomputes source data, masks, indices and element addresses on the
host and compares every byte of the logged target window: active elements >= vstart hold their data, every other byte
(elements below vstart, inactive and tail elements, guards) is unchanged, the follow-on store is intact, vstart reads 0
afterwards, and a paged case took exactly one fault, at its first active element of the unmapped page.

Exit 0: every case OK on every requested variant; 1: some case is not; 2: a receipt could not be published.

Published per width and simulator: the receipt (variant CF-OFF on the CacheFlex simulator: no SPM way is in use), the
verdict, the logs and all result buffers (<cell>.dumps.gz; rejudge() repeats the verdict from them), plus the
cforacle-aggregate/1 document vstart_rvv.json.  The cells qualify the vstart fix of the pinned generators/boom; they do
not replace the per-width qualification under results/phase2/vlen_<N>."""
import argparse
import collections
import concurrent.futures
import gzip
import json
import os
import shutil
import struct
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import p2lib  # noqa: E402
from run_tests import git_state  # noqa: E402

RECEIPT_ID = "V-022-RVV"
CHIPYARD = os.path.join(p2lib.ROOT, "3rdparty", "chipyard")
BOOM = os.path.join(CHIPYARD, "generators", "boom")
RTL_REPOS = (".", "generators/boom", "generators/rocket-chip", "generators/sifive-cache")
STORE_BUFFER = "src/main/resources/vsrc/vpu/tt_store_buffer.sv"
SRC = os.path.join(p2lib.P2_DIR, "tests", "cf_vstart.c")
TEST_ID = 70
REC_VST, REC_DONE, REC_END = 0x5601, 0x5601 | 0x10000, 0x56FF
OPS = ["vse", "vsse", "vsuxei", "vsoxei", "vsseg", "vssseg", "vsr", "vsm"]
STRIDED = ("vsse", "vssseg")
LMUL = {0: 1.0, 1: 2.0, 2: 4.0, 3: 8.0, 7: 0.5}
MASK64 = (1 << 64) - 1
SEED_DATA, SEED_FOLLOW, SEED_MASK = 0x1111222233334444, 0x5555666677778888, 0x99990000AAAABBBB
BG = 0xA5
BUDGET, STALL = 200_000_000, 100_000
SKIPPING = 1 << 40                                    # progress word while the image skips to its slice
MARCH = "rv64imafdv"
OUTCOMES = ("OK", "PRE_VSTART", "WRONG_DATA", "OUTSIDE", "FOLLOW_ON", "CSR", "TRAP", "HANG")


# ---- reference -----------------------------------------------------------------------------------------------------
def word_at(seed, i):
    z = (seed + (i + 1) * 0x9E3779B97F4A7C15) & MASK64
    z = ((z ^ (z >> 30)) * 0xBF58476D1CE4E5B9) & MASK64
    z = ((z ^ (z >> 27)) * 0x94D049BB133111EB) & MASK64
    return z ^ (z >> 31)


def gen_bytes(n, seed):
    raw = b"".join(word_at(seed, i).to_bytes(8, "little") for i in range((n + 7) // 8))[:n]
    return raw.replace(bytes([BG]), b"\x3c")


def decode(meta):
    """Case parameters of one record (tests/cf_vstart.c run_case)."""
    m0, m1, m2 = meta[0], meta[1], meta[2]
    c = dict(op=OPS[m0 & 15], sewl=(m0 >> 4) & 15, lmul=(m0 >> 8) & 15, vm=(m0 >> 12) & 1, nf=(m0 >> 16) & 15,
             ieewl=(m0 >> 20) & 15, idxkind=(m0 >> 24) & 15, paged=(m0 >> 28) & 1, rd=(m0 >> 29) & 1,
             mask_kind=(m0 >> 32) & 7, idx=m0 >> 40, vstart=m1 & 0xFFFF, vl=(m1 >> 16) & 0xFFFF,
             vlmax=(m1 >> 32) & 0xFFFF, base=m2 & 0xFFFFFFFF, win=m2 >> 32,
             stride=meta[3] - (1 << 64) if meta[3] >> 63 else meta[3])
    return c


def mask_bit(c, epr, i):
    """v0 bit i as the image builds it: all ones below vstart, then the case's mask kind."""
    if c["vm"] or i < c["vstart"]:
        return 1
    k = c["mask_kind"]
    if k == 0:
        return (word_at((SEED_MASK + c["idx"]) & MASK64, i // 64) >> (i % 64)) & 1
    return int(i >= c["vstart"] + epr + 1) if k == 1 else int(i == c["vl"] - 1) if k == 2 else 0


def elements(c, vlenb):
    """[(element, active, [(window offset, source offset in v8.., length)])] for every element of the group."""
    eb = 1 << c["sewl"]
    epr = vlenb >> c["sewl"]
    emul_regs = max(1, int(LMUL[c["lmul"]]))
    out = []
    for i in range(c["vlmax"]):
        if c["op"] in STRIDED:
            off = i * c["stride"]
        elif c["op"] in ("vsuxei", "vsoxei"):
            off = ((i * 5 + 3) % c["vlmax"] if c["idxkind"] == 0 else i ^ 1) * eb
        elif c["op"] in ("vsr", "vsm"):
            off = i
        else:
            off = i * eb * c["nf"]
        if c["op"] in ("vsr", "vsm"):
            parts = [(c["base"] + off, i, 1)]
        else:
            parts = [(c["base"] + off + f * eb, f * emul_regs * vlenb + i * eb, eb) for f in range(c["nf"])]
        out.append((i, i < c["vl"] and bool(mask_bit(c, epr, i)), parts))
    return out


def resume_point(c, vlenb):
    """Element the store restarts at: vstart, or for a paged case its first active element that touches the unmapped
    page (None: it never faults)."""
    if not c["paged"]:
        return c["vstart"]
    return next((i for i, active, parts in elements(c, vlenb)
                 if active and any(o + n > c["win"] // 2 for o, _, n in parts)), None)


def judge_case(c, meta, data, vlenb, src, follow):
    """-> (outcome, detail) of one completed case."""
    win = c["win"]
    want = bytearray([BG]) * win
    owner_pre = set()
    for i, active, parts in elements(c, vlenb):
        for off, s, n in parts:
            if i < c["vstart"]:
                owner_pre.update(range(off, off + n))
            elif active:
                want[off:off + n] = src[s:s + n]
    got = data[:win]
    bad = [j for j in range(win) if got[j] != want[j]]
    if bad:
        pre = [j for j in bad if j in owner_pre and want[j] == BG]
        if pre:
            return "PRE_VSTART", "%d byte(s) below vstart changed, first at %+d" % (len(pre), pre[0] - c["base"])
        out = [j for j in bad if want[j] == BG]
        kind = "OUTSIDE" if len(out) == len(bad) else "WRONG_DATA"
        return kind, "%d byte(s) wrong, first at %+d: %02x, expected %02x" % (
            len(bad), bad[0] - c["base"], got[bad[0]], want[bad[0]])
    fo = follow + bytes([BG]) * 64
    if data[win:win + len(fo)] != fo:
        j = next(j for j in range(len(fo)) if data[win + j] != fo[j])
        return "FOLLOW_ON", "follow-on store wrong from byte %d: %02x, expected %02x" % (j, data[win + j], fo[j])
    vs_after, vl_set = meta[4] & 0xFFFFFFFF, meta[4] >> 32
    avl = 1 if c["op"] == "vsr" else c["vl"] * 8 if c["op"] == "vsm" else c["vl"]
    if vs_after or vl_set != avl:
        return "CSR", "vstart after = %d, vl = %d (expected 0, %d)" % (vs_after, vl_set, avl)
    if c["paged"]:
        cnt, vs, first_fault = meta[5] & 0xFF, meta[5] >> 8, c["resume"]
        if first_fault is None:
            return ("OK", "") if cnt == 0 else ("TRAP", "%d fault(s), no active element on the page" % cnt)
        if cnt != 1 or vs != first_fault:
            return "TRAP", "%d fault(s), vstart at the trap %d, expected one at element %d" % (cnt, vs, first_fault)
    return "OK", ""


def restart_register(c, vlenb):
    """(register of the group the store restarts in, True if that register does not start a 64 B / VLEN-wide beat)."""
    r = (c["resume"] or 0) // (vlenb >> c["sewl"])
    return r, r % max(1, 64 // vlenb) != 0


def describe(c, vlenb):
    name = {"vse": "vse%d.v" % (8 << c["sewl"]), "vsse": "vsse%d.v" % (8 << c["sewl"]),
            "vsuxei": "vsuxei%d.v" % (8 << c["ieewl"]), "vsoxei": "vsoxei%d.v" % (8 << c["ieewl"]),
            "vsseg": "vsseg%de%d.v" % (c["nf"], 8 << c["sewl"]), "vssseg": "vssseg%de%d.v" % (c["nf"], 8 << c["sewl"]),
            "vsr": "vs%dr.v" % c["nf"], "vsm": "vsm.v"}[c["op"]]
    lm = {0: "m1", 1: "m2", 2: "m4", 3: "m8", 7: "mf2"}[c["lmul"]]
    return "#%d %s e%d,%s%s vl=%d %s=%d (register %d)" % (
        c["idx"], name, 8 << c["sewl"], lm, "" if c["vm"] else ",v0.t[mask %d]" % c["mask_kind"], c["vl"],
        "page fault, resume at" if c["paged"] else "vstart", c["resume"] or 0, restart_register(c, vlenb)[0])


def judge(dumps, hung, vlen, total=None):
    """Verdict over the slices of one simulator.  dumps: result buffers; hung: case numbers that never completed."""
    vlenb = vlen // 8
    src, follow = gen_bytes(8 * vlenb, SEED_DATA), gen_bytes(2 * vlenb, SEED_FOLLOW)
    cases, problems = {}, []
    for path in dumps:
        try:
            hdr, recs = p2lib.parse_outbuf(path)
        except ValueError as e:
            problems.append(str(e))
            continue
        if hdr["vlenb"] != vlenb:
            problems.append("%s: vlenb %d, expected %d" % (os.path.basename(path), hdr["vlenb"], vlenb))
        for rid, meta, data in recs:
            if rid == REC_END:
                if total not in (None, meta[0]):
                    problems.append("slices disagree on the number of cases (%s, %s)" % (total, meta[0]))
                total = meta[0]
                continue
            if rid not in (REC_VST, REC_DONE):
                continue                                  # runtime records (PMP layout)
            c = decode(meta)
            c["resume"] = resume_point(c, vlenb)
            if rid != REC_DONE:
                if c["idx"] not in hung:
                    problems.append("case %d: incomplete record without a recorded hang" % c["idx"])
                cases.setdefault(c["idx"], dict(c, outcome="HANG", detail="the store never completed"))
                continue
            o, why = judge_case(c, meta, data, vlenb, src, follow)
            cases[c["idx"]] = dict(c, outcome=o, detail=why)
    if total is None:
        problems.append("no slice reached the end of the image")
    else:
        missing = sorted(set(range(total)) - set(cases) - set(hung))
        if missing:
            problems.append("%d case(s) without a result, first %d" % (len(missing), missing[0]))
    counts = collections.Counter(c["outcome"] for c in cases.values())
    groups = {}
    for i, c in sorted(cases.items()):
        c["register"], c["mid_beat"] = restart_register(c, vlenb)
        empty = c["vstart"] >= c["vl"]
        kind = "paged" if c["paged"] else "empty" if empty else "restart"
        g = "%s/%s/%s/%s" % (c["op"], "unmasked" if c["vm"] else "masked", kind,
                             "mid-beat" if c["mid_beat"] else "beat-start")
        groups.setdefault(g, collections.Counter())[c["outcome"]] += 1
    # The regression is only worth something if stores did restart in a register after the first one of its 64 B beat,
    # masked and unmasked, by a written vstart and by a page fault; the spec's own example is required by name.
    full_run = total is not None and len(cases) == total
    if vlen < 512 and full_run:
        for vm in (1, 0):
            who = "unmasked" if vm else "masked"
            sel = [c for c in cases.values() if c["op"] == "vse" and c["vm"] == vm and c["mid_beat"] and
                   c["resume"] is not None and c["resume"] < c["vl"]]
            for paged in (0, 1):
                if not any(c["paged"] == paged for c in sel):
                    problems.append("no %s %s store restarts after the first register of a beat" % (
                        who, "page-fault" if paged else "vstart"))
            if not any((c["sewl"], c["lmul"], c["vstart"]) == (0, 3, 32) and c["vl"] > 32 for c in sel):
                problems.append("no %s vse8.v e8,m8 vstart=32 vl>32 case" % who)
    # Above 256 fields the store packer once lost its place in segments (an 8-bit mask on its counter), which only
    # registers of 512 bits and more can reach; the walker, which takes descending elements, is held to the same length.
    # Descending adjacent elements narrower than 64 bits once trapped as misaligned, at every width.
    if full_run:
        for vm in (1, 0):
            if not any(c["op"] == "vsse" and c["stride"] == -(1 << c["sewl"]) and c["sewl"] < 3 and c["vm"] == vm and
                       0 < c["vstart"] < c["vl"] - 1 for c in cases.values()):
                problems.append("no %s vsse with stride -EEW is restarted" % ("unmasked" if vm else "masked"))
    if vlen >= 512 and full_run:
        for vm in (1, 0):
            sel = [c for c in cases.values() if c["vm"] == vm and 0 < c["vstart"] < c["vl"] and c["nf"] * c["vl"] > 256]
            for what, hit in (("segment store", lambda c: c["op"] == "vsseg"),
                              ("descending segment store", lambda c: c["op"] == "vssseg" and
                               c["stride"] == -(c["nf"] << c["sewl"])),
                              ("descending store", lambda c: c["op"] == "vsse" and c["stride"] == -(1 << c["sewl"]))):
                if not any(map(hit, sel)):
                    problems.append("no %s %s of more than 256 fields is restarted" % (
                        "unmasked" if vm else "masked", what))
    ok = not problems and total and len(cases) == total and set(counts) == {"OK"}
    return dict(verdict="PASS" if ok else "FAIL", total=total, judged=len(cases), counts=dict(counts),
                problems=problems, groups={k: dict(v) for k, v in sorted(groups.items())},
                failures=[dict(case=describe(c, vlenb), outcome=c["outcome"], detail=c["detail"], idx=i)
                          for i, c in sorted(cases.items()) if c["outcome"] != "OK"],
                case_outcomes={str(i): c["outcome"] for i, c in sorted(cases.items())})


# ---- build and run -------------------------------------------------------------------------------------------------
def build(vlen, outdir):
    """scripts/build_tests.sh CFLAGS / LDFLAGS and image conversion."""
    p1c, p2c = (os.path.join(os.environ[k], "tests", "common") for k in ("P1_DIR", "P2_DIR"))
    os.makedirs(outdir, exist_ok=True)
    base = os.path.join(outdir, "cf_vstart")
    subprocess.run([os.environ["RV_GCC"], "-march=" + MARCH, "-mabi=lp64d", "-mcmodel=medany", "-O2", "-g",
                    "-ffreestanding", "-fno-builtin", "-fno-tree-vectorize", "-fno-common", "-nostdlib",
                    "-nostartfiles", "-static", "-mno-relax", "-Wall", "-Wno-unused-function",
                    "-DVLEN_BITS=%d" % vlen, "-DP1_OUT_BYTES=(7u << 20)", "-DP1_TEST_ID=%d" % TEST_ID, "-I" + p2c,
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
    return dict(name="cf_vstart", elf=base + ".elf", hex=base + ".hex", syms=syms)


def run_slice(vlen, variant, img, rundir, first, last, max_hangs):
    """Run cases [first, last); relaunch after every hang.  -> (records of the launches, hung case numbers)."""
    recs, hung, at = [], [], first
    while at < last:
        t = dict(name="s%05d_%05d" % (at, last), hex=img["hex"], elf=img["elf"])
        r = p2lib.run_sim(p2lib.simulator(vlen, variant), t, img["syms"], rundir, BUDGET, STALL,
                          ["+poke=%x:%x" % (img["syms"][k], x) for k, x in (("vst_first", at), ("vst_last", last))],
                          wall_timeout_s=4 * 3600)
        recs.append(r)
        if r["verdict"] == "PASS" and not r["rtl_errors"]:
            break
        if not r["progress"] or r["progress"] & SKIPPING:
            break
        hung.append(r["progress"] - 1)
        at = r["progress"]
        if len(hung) >= max_hangs:
            break
    return recs, hung


def count_cases(vlen, variant, img, rundir):
    """The image numbers its cases itself: an empty slice returns the total."""
    t = dict(name="count", hex=img["hex"], elf=img["elf"])
    r = p2lib.run_sim(p2lib.simulator(vlen, variant), t, img["syms"], rundir, BUDGET, 2_000_000,
                      ["+poke=%x:0" % img["syms"]["vst_last"]], wall_timeout_s=3600)
    end = [m for rid, m, _ in p2lib.parse_outbuf(r["dump"])[1] if rid == REC_END] if r.get("dump") else []
    if r["verdict"] != "PASS" or len(end) != 1:
        sys.exit("[vstart_rvv] %s: the empty slice did not finish (%s)" % (variant, r["verdict"]))
    return end[0][0]


def run_variant(vlen, variant, img, out, a, git):
    rundir = os.path.join(out, "runs", variant)
    total = count_cases(vlen, variant, img, rundir)
    lo, hi = a.first or 0, min(total, a.last if a.last is not None else total)
    n = max(1, min(a.shards, hi - lo))
    cuts = [lo + (hi - lo) * i // n for i in range(n + 1)]
    recs, hung = [], []
    with concurrent.futures.ThreadPoolExecutor(max_workers=a.jobs) as ex:
        futs = [ex.submit(run_slice, vlen, variant, img, rundir, x, y, a.max_hangs) for x, y in zip(cuts, cuts[1:])]
        for f in futs:
            r, h = f.result()
            recs += r
            hung += h
    v = judge([r["dump"] for r in recs if r.get("dump")], set(hung), vlen, total)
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
             timeout_cycles=BUDGET, stall_cycles=STALL, image_sha256=recs[0]["image_sha256"], cwd=rundir,
             rtl_asserts=sorted({x for r in recs for x in r["rtl_asserts"]}),
             simulator_sha256=recs[0]["simulator_sha256"], hung_cases=sorted(hung),
             elf_sha256=recs[0]["elf_sha256"], cycles=sum(r["cycles"] or 0 for r in recs),
             range=[lo, hi],
             launches=[dict(name=r["test"], verdict=r["verdict"], cycles=r["cycles"], wall_s=r["wall_s"],
                            exit_code=r["exit_code"], start_utc=r["start_utc"], end_utc=r["end_utc"],
                            rtl_errors=r["rtl_errors"], log_sha256=r["log_sha256"], dump_sha256=r.get("dump_sha256"),
                            argv=r["argv"]) for r in recs])
    p2lib.write_json(os.path.join(out, "%s.verdict.json" % variant), v)
    return v


# ---- receipts ------------------------------------------------------------------------------------------------------
def pack_dumps(paths, dst):
    """All result buffers of one run, back to back, compressed (byte-reproducible)."""
    with open(dst, "wb") as f, gzip.GzipFile(filename="", mode="wb", fileobj=f, mtime=0) as z:
        for p in paths:
            with open(p, "rb") as d:
                raw = d.read()
            z.write(raw[:struct.unpack_from("<2Q", raw)[1]])         # header word 1: bytes in use


def rejudge(packed, hung, vlen, total):
    """judge() on the published result buffers."""
    with gzip.open(packed) as z:
        raw = z.read()
    with tempfile.TemporaryDirectory() as tmp:
        paths, at = [], 0
        while at < len(raw):
            used = struct.unpack_from("<2Q", raw, at)[1]
            paths.append(os.path.join(tmp, "%d.out.bin" % len(paths)))
            with open(paths[-1], "wb") as f:
                f.write(raw[at:at + used])
            at += used
        return judge(paths, set(hung), vlen, total)


def pins():
    """Commit of every RTL repository as the parent HEAD pins it."""
    def link(cwd, path):
        return subprocess.run(["git", "ls-tree", "HEAD", path], cwd=cwd, check=True, capture_output=True,
                              text=True).stdout.split()[2]
    return {r: link(p2lib.ROOT, "3rdparty/chipyard") if r == "." else link(CHIPYARD, r) for r in RTL_REPOS}


def stamp_bl(vlen, tree):
    """The Phase-1 build records no source revision: compare the tree it compiled with the pinned commits and store the
    pins next to the simulator.  publish() takes no BL run without it."""
    want = pins()
    for r, sha in want.items():
        gitdir = subprocess.run(["git", "rev-parse", "--absolute-git-dir"], cwd=os.path.join(CHIPYARD, r), check=True,
                                capture_output=True, text=True).stdout.strip()
        git = ["git", "--git-dir=" + gitdir, "--work-tree=" + os.path.abspath(os.path.join(tree, r))]
        diff = subprocess.run(git + ["diff", "--name-only", "--ignore-submodules=all", sha], cwd=os.path.join(tree, r),
                              check=True, capture_output=True, text=True).stdout.split()
        if diff:
            sys.exit("[vstart_rvv] %s differs from the pinned %s: %s" % (os.path.join(tree, r), sha, diff[:5]))
    sim = p2lib.simulator(vlen, "BL")
    path = os.path.join(os.path.dirname(sim), "bl_source.json")
    p2lib.write_json(path, dict(simulator_sha256=p2lib.sha256(sim), pins=want))
    print("[vstart_rvv] %s: %s" % (path, want))
    return 0


def source_problems(W, variant):
    """The simulator must come from the pinned sources."""
    want, out = pins(), []
    if variant == "CF":
        got = {".": W.prov["chipyard"], "generators/boom": W.prov["boom"],
               "generators/rocket-chip": W.prov["rocket_chip"], "generators/sifive-cache": W.prov["sifive_cache"]}
    else:
        path = os.path.join(os.path.dirname(W.bl_sim), "bl_source.json")
        if not os.path.isfile(path):
            return ["no bl_source.json next to the simulator (--stamp-bl)"]
        with open(path) as f:
            stamp = json.load(f)
        got = stamp["pins"]
        if stamp["simulator_sha256"] != W.bl_sim_sha:
            out.append("bl_source.json belongs to another simulator")
    return out + ["built from %s %s, pinned %s" % (r, got.get(r), sha) for r, sha in want.items() if got.get(r) != sha]


def rtl_problems(gen, vlen):
    """The simulator's generated RTL must hold the pinned boom's store buffer and its three store generator fixes."""
    pinned = subprocess.run(["git", "show", "HEAD:" + STORE_BUFFER], cwd=BOOM, check=True, capture_output=True,
                            text=True).stdout.strip()
    marks = [(os.path.basename(STORE_BUFFER), pinned, "tt_store_buffer.sv differs from the pinned generators/boom"),
             ("StorePacker.sv", "seg_base_ctr", "StorePacker keeps only 8 bits of its place in a segment store"),
             ("StoreGen.sv", "~config_info_stride_dir", "StoreGen packs descending elements")]
    if vlen < 512:                                     # above, a beat is one register: there is nothing to align
        marks.append(("StoreGen.sv", "lead_bytes", "StoreGen has no restart alignment"))
    out = []
    for name, mark, problem in marks:
        with open(os.path.join(gen, "gen-collateral", name)) as f:
            if mark not in f.read():
                out.append(problem)
    return out


def cell_receipt(MR, W, variant, errors):
    """One RESULT_SCHEMA receipt over all cases of one simulator.  -> (path, aggregate scope item, status)"""
    vlen, rv = W.vlen, "CF-OFF" if variant == "CF" else "BL"
    src = os.path.join(p2lib.p2_out(), "vstart_rvv", "vlen_%d" % vlen)
    res = os.path.join(MR.RES_ROOT, "vstart_rvv", "vlen_%d" % vlen)
    stem = os.path.join(res, rv.lower().replace("-", "_"))
    v = MR.load(os.path.join(src, "%s.verdict.json" % variant))
    who = "VLEN=%d %s" % (vlen, rv)
    if v["range"] != [0, v["total"]]:
        errors.append("%s: the last run was a partial one" % who)
    if v["git"]["inputs_dirty"]:
        errors.append("%s: run with uncommitted inputs" % who)
    if v["simulator_sha256"] != (W.sim_sha if variant == "CF" else W.bl_sim_sha):
        errors.append("%s: the run used another simulator" % who)
    errors += ["%s: %s" % (who, p) for p in
               source_problems(W, variant) + rtl_problems(W.gen if variant == "CF" else W.bl_gen, vlen)]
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
        f.write("# op / masking / kind of restart / position of the restart register in its 64 B beat: outcomes\n")
        f.writelines("%-44s %s\n" % (g, json.dumps(n, sort_keys=True)) for g, n in v["groups"].items())
    MR.write_json(ver, v)
    pack_dumps([r + ".out.bin" for x, r in zip(v["launches"], runs) if x["dump_sha256"]], dumps)
    again = rejudge(dumps, v["hung_cases"], vlen, v["total"])
    if (again["counts"], again["case_outcomes"]) != (v["counts"], v["case_outcomes"]):
        errors.append("%s: the published result buffers do not reproduce the verdict" % who)
    bad = v["total"] - v["counts"].get("OK", 0)
    status = v["verdict"]
    base = MR.common(W, variant, "DIAGNOSTIC_BRINGUP" if vlen < 512 else "PROJECT_EXTENSION", v["git"])
    if variant == "BL":
        base["source_revisions"]["patch_note"] = ("BL RTL of the pinned 3rdparty/chipyard, with the vstart fix of "
                                                  "generators/boom")
    base["vector"]["vl"] = "per case (%s)" % os.path.basename(ver)
    first, last = min(x["start_utc"] for x in v["launches"]), max(x["end_utc"] for x in v["launches"])
    sc = p2lib.schema_counters(v["counters"])
    codes = {x["exit_code"] for x in v["launches"]}
    doc = dict(
        base, run_id="p2-vstart-rvv-%s-vlen%d-%s" % (rv.lower(), vlen, MR.compact(first)), variant=rv,
        test_id=RECEIPT_ID, cell_id="%s/%s/vstart-rvv/all" % (base["build_profile"], rv), timestamp_utc=last,
        environment="rtl_sim", runtime_mode="bare_metal", status=status, gates=[], rtl_assertions_enabled=True,
        workload=dict(shape=dict(op="data_movement", dims={"cases": v["total"]}),
                      layout="regular RVV stores restarted at vstart != 0, each followed by another store",
                      precision="8/16/32/64-bit integers (bit-exact)", seed=SEED_DATA, input_sha256=v["image_sha256"],
                      output_sha256=p2lib.sha256(dumps), binary_sha256=v["elf_sha256"],
                      simulator_sha256=v["simulator_sha256"], sources=[os.path.relpath(SRC, p2lib.ROOT)]),
        execution=dict(argv=v["launches"][0]["argv"], cwd=v["cwd"], timeout_s=v["timeout_s"],
                       exit_code=0 if codes == {0} else next(iter(codes - {0})), start_utc=first, end_utc=last,
                       timeout_cycles=v["timeout_cycles"], stall_cycles=v["stall_cycles"],
                       launches=[{k: x[k] for k in ("name", "start_utc", "end_utc", "exit_code")}
                                 for x in v["launches"]],
                       sim_verdict="PASS" if {x["verdict"] for x in v["launches"]} == {"PASS"} else "FAIL",
                       git=v["git"]),
        correctness=dict(oracle="scripts/vstart_rvv.py judge(): every byte of every target window recomputed on the "
                                "host",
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
                   W.art(res, cov, "coverage_log", "outcomes per kind of store and restart"),
                   W.art(res, log, "sim_log", "simulator stdout/stderr of every launch"),
                   W.art(res, ver, "oracle_verdict", "host verdict of every case"),
                   W.art(res, dumps, "result_dump", "result buffers of every launch, back to back, gzip")],
        blockers=[] if status == "PASS" else [dict(
            reason="%d of %d cases are not OK: %s" % (bad, v["total"], json.dumps(v["counts"], sort_keys=True)),
            prerequisite="a store path that restarts every case exactly", evidence=os.path.basename(ver),
            next_action="see the failures list of the verdict")])
    MR.write(stem + ".json", doc, errors)
    print("[vstart_rvv] %s: %s %s" % (who, status, json.dumps(v["counts"], sort_keys=True)), flush=True)
    return stem + ".json", dict(test_id=RECEIPT_ID, cell_id=doc["cell_id"], environment="rtl_sim", vlen_bits=vlen,
                                variant=rv), status


def publish():
    import make_receipts as MR
    res, errors, rows = os.path.join(MR.RES_ROOT, "vstart_rvv"), [], []
    widths = [MR.Width(n) for n in p2lib.VLENS]                      # opened before the old receipts go
    if os.path.isdir(res):
        shutil.rmtree(res)
    for W in widths:
        rows += [cell_receipt(MR, W, variant, errors) for variant in ("BL", "CF")]
    if not errors:
        agg, scope = os.path.join(res, "vstart_rvv.json"), [r[1] for r in rows]
        MR.write_json(agg, MR.CR.build_aggregate(
            [r[0] for r in rows], scope, res, kind="multi_test_report",
            description="V-022 / HW-SAFE-01 item 3: regular RVV vector stores restarted at vstart != 0, unmasked and "
                        "masked, on the BL and the CacheFlex simulator of every width (scripts/vstart_rvv.py)."))
        errors += MR.CR.validate_aggregate_file(agg, required_scope=scope)
    for e in errors:
        print("[vstart_rvv] ERROR " + e, file=sys.stderr)
    return 2 if errors else 0 if all(r[2] == "PASS" for r in rows) else 1


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--vlen", type=int, choices=p2lib.VLENS)
    ap.add_argument("--publish", action="store_true")
    ap.add_argument("--stamp-bl", metavar="TREE")
    ap.add_argument("--variant", default="ALL", choices=["BL", "CF", "ALL"])
    ap.add_argument("--jobs", type=int, default=8)
    ap.add_argument("--shards", type=int, default=16)
    ap.add_argument("--first", type=int)
    ap.add_argument("--last", type=int)
    ap.add_argument("--max-hangs", type=int, default=1000, help="stop a slice after this many hangs")
    ap.add_argument("--out", help="default $P2_OUT/vstart_rvv/vlen_<N>")
    a = ap.parse_args(argv)
    if a.publish:
        return publish()
    if a.vlen is None:
        ap.error("--vlen is required")
    if a.stamp_bl:
        return stamp_bl(a.vlen, a.stamp_bl)
    git = git_state()
    out = a.out or os.path.join(p2lib.p2_out(), "vstart_rvv", "vlen_%d" % a.vlen)
    img = build(a.vlen, os.path.join(out, "image"))
    rc = 0
    for variant in (["BL", "CF"] if a.variant == "ALL" else [a.variant]):
        v = run_variant(a.vlen, variant, img, out, a, git)
        print("[vstart_rvv] VLEN=%d %s: %s  %d/%s cases %s" % (a.vlen, variant, v["verdict"], v["judged"], v["total"],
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
