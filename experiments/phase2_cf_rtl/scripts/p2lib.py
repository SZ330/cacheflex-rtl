"""Phase-2 CacheFlex RTL qualification helpers: paths, simulator launch, result-buffer records."""
import datetime
import hashlib
import json
import os
import re
import struct
import subprocess
import time

HERE = os.path.dirname(os.path.abspath(__file__))
P2_DIR = os.path.dirname(HERE)
ROOT = os.path.dirname(os.path.dirname(P2_DIR))
VLENS = (128, 256, 512, 1024, 2048)


def p2_out():
    if os.environ.get("P2_OUT"):
        return os.environ["P2_OUT"]
    if os.environ.get("SOLACE_BUILD_CACHE"):
        return os.path.join(os.environ["SOLACE_BUILD_CACHE"], "phase2_cf_rtl")
    return os.path.join(ROOT, "out", "phase2_cf_rtl")


def p1_out():
    if os.environ.get("P1_OUT"):
        return os.environ["P1_OUT"]
    if os.environ.get("SOLACE_BUILD_CACHE"):
        return os.path.join(os.environ["SOLACE_BUILD_CACHE"], "phase1_bl_qual")
    return os.path.join(ROOT, "out", "phase1_bl_qual")


BL_CONFIG = {128: "SmallBobcatV128Config", 256: "SmallBobcatConfig", 512: "SmallBobcatV512Config",
             1024: "SmallBobcatV1024Config", 2048: "SmallBobcatV2048Config"}
BL_PROFILE = {128: "OcelotReference128", 256: "OcelotReference256", 512: "U50CacheBaselineVLEN512",
              1024: "U50CacheBaselineVLEN1024", 2048: "U50CacheBaselineVLEN2048"}


def cf_profile(vlen):
    return "U50CacheFlexVLEN%d" % vlen


def simulator(vlen, variant):
    if variant == "CF":
        return os.path.join(p2_out(), "vlen_%d" % vlen, "simulator-%sConfig" % cf_profile(vlen))
    return os.path.join(p1_out(), "vlen_%d" % vlen, "simulator-%s" % BL_CONFIG[vlen])


def utc_now():
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


def write_json(path, doc):
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        json.dump(doc, f, indent=1, sort_keys=True)
        f.write("\n")
    os.replace(tmp, path)


RESULT_RE = re.compile(r"\[p1\] RESULT verdict=(\S+) exit_code=(-?\d+) cycles=(\d+) wall_s=([\d.]+) "
                       r"khz=([\d.]+)(?: rtl_errors=(\d+))?")
PROG_RE = re.compile(r"\[p1\] host polls=.*progress=(?:\(unread\))?0x([0-9a-f]+)")
ASSERT_RE = re.compile(r"%Error: (\S+?):(\d+): Assertion failed in (\S+?)(?::|$)", re.M)
CHECKS_RE = re.compile(r"\[p1\] (\S+): checks=(\d+) failures=(\d+) cycles=(\d+) instret=(\d+)")
CHECKFAIL_RE = re.compile(r"\[CHECK-FAIL\] (.*)")


def run_sim(sim, test, syms, rundir, budget, stall, plusargs=(), wall_timeout_s=4 * 3600):
    """Launch one image; returns the run record (log, dump, counters, verdict)."""
    os.makedirs(rundir, exist_ok=True)
    name = test["name"]
    log = os.path.join(rundir, name + ".log")
    dump = os.path.join(rundir, name + ".out.bin")
    cnt = os.path.join(rundir, name + ".counters.json")
    for p in (dump, cnt):
        if os.path.exists(p):
            os.remove(p)
    args = [sim, "+loadmem=%s" % test["hex"], "+loadmem_addr=80000000",
            "+tohost=%x" % syms["tohost"], "+fromhost=%x" % syms["fromhost"],
            "+progress=%x" % syms["p1_progress"], "+stall=%d" % stall, "+max-cycles=%d" % budget,
            "+dump=%x:0:%s" % (syms["p1_outbuf"], dump), "+cf_counters=%s" % cnt] + list(plusargs)
    t0, start = time.time(), utc_now()
    wall_to = False
    with open(log, "w") as lf:
        lf.write("# " + " ".join(args) + "\n")
        lf.flush()
        try:
            rc = subprocess.run(args, stdout=lf, stderr=subprocess.STDOUT, timeout=wall_timeout_s,
                                cwd=rundir).returncode
        except subprocess.TimeoutExpired:
            rc, wall_to = None, True
    end = utc_now()
    txt = open(log, errors="replace").read()
    m = RESULT_RE.search(txt)
    cm = CHECKS_RE.search(txt)
    pm = PROG_RE.findall(txt)
    counters = json.load(open(cnt)) if os.path.exists(cnt) else None
    res = dict(test=name, rc=rc, argv=args, cwd=rundir, start_utc=start, end_utc=end,
               wall_s=round(time.time() - t0, 1), timeout_cycles=budget, stall_cycles=stall,
               timeout_s=wall_timeout_s, log=log, log_sha256=None,
               verdict="WALL_TIMEOUT" if wall_to else (m.group(1) if m else "HARNESS_ERROR"),
               exit_code=int(m.group(2)) if m else None, cycles=int(m.group(3)) if m else None,
               khz=float(m.group(5)) if m else None,
               rtl_errors=int(m.group(6)) if m and m.group(6) else len(ASSERT_RE.findall(txt)),
               rtl_asserts=sorted({"%s:%s %s" % a for a in ASSERT_RE.findall(txt)}),
               self_checks=int(cm.group(2)) if cm else None, self_failures=int(cm.group(3)) if cm else None,
               kernel_cycles=int(cm.group(4)) if cm else None, instret=int(cm.group(5)) if cm else None,
               check_fail_lines=CHECKFAIL_RE.findall(txt)[:50],
               progress=int(pm[-1], 16) if pm else None,
               dump=dump if os.path.exists(dump) and os.path.getsize(dump) >= 64 else None,
               counters_file=cnt if counters is not None else None, counters=counters,
               image_sha256=sha256(test["hex"]), elf_sha256=sha256(test["elf"]), simulator=sim,
               simulator_sha256=sha256(sim))
    res["log_sha256"] = sha256(log)
    if res["dump"]:
        res["dump_sha256"] = sha256(dump)
    if counters is not None:
        res["counters_sha256"] = sha256(cnt)
    return res


# ---- result buffer ----------------------------------------------------------------------------------------
OUT_MAGIC = 0x4655424F54553150


def parse_outbuf(path):
    """[(id, meta[7], data bytes)], header dict."""
    data = open(path, "rb").read()
    magic, used, nrec, vlenb, test_id = struct.unpack_from("<5Q", data, 0)
    if magic != OUT_MAGIC:
        raise ValueError("%s: bad result-buffer magic %x" % (path, magic))
    recs, off = [], 64
    for _ in range(nrec):
        rid, n = struct.unpack_from("<II", data, off)
        meta = struct.unpack_from("<7Q", data, off + 8)
        recs.append((rid, meta, data[off + 64:off + 64 + n]))
        off += 64 + ((n + 63) & ~63)
    if off != used:
        raise ValueError("%s: record walk ends at %d, header says %d" % (path, off, used))
    return dict(vlenb=vlenb, test_id=test_id, nrec=nrec, used=used), recs


# Counter roll-up: RTL cnt_* registers -> RESULT_SCHEMA measurement counters
def schema_counters(counters):
    c = counters or {}

    def tot(suffix):
        return sum(v for k, v in c.items() if k.endswith("." + suffix))
    return dict(spm_reads=tot("cnt_spm_ld"), spm_writes=tot("cnt_spm_st"),
                spm_bridge_ops=tot("cnt_spm_cp") + tot("cnt_spm_wb"), spm_lsq_ops=tot("cnt_spm_lsq_ops"),
                spm_config=tot("cnt_spm_config"), spm_alloc=tot("cnt_spm_alloc"),
                spm_dealloc=tot("cnt_spm_dealloc"), spm_faults=tot("cnt_spm_faults"),
                l2_conversions=tot("cnt_conversions"), l2_conv_dirty_wb=tot("cnt_conv_dirty_wb"),
                l2_spm_line_reads=tot("cnt_line_reads"), l2_spm_line_writes=tot("cnt_line_writes"),
                l2_bypass_gets=tot("cnt_bypass_gets"), l2_bypass_puts=tot("cnt_bypass_puts"),
                l2_spill_lines=tot("cnt_spill_lines"), l2_bus_faults=tot("cnt_bus_faults"),
                l2_hit_reads=tot("cnt_l2_hit_reads"), l2_hit_invals=tot("cnt_l2_hit_invals"),
                l2_sideband_ops=tot("cnt_sideband_ops"), l2_bank_stalls=tot("cnt_bank_stalls"),
                bridge_tlb_misses=tot("cnt_tlb_misses"), bridge_tlb_flushes=tot("cnt_tlb_flushes"),
                rtl_counter_registers=len(c))
