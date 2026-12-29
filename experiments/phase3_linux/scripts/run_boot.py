#!/usr/bin/env python3
"""Boot the guest Linux bundle on one Phase-1 BL Verilator simulator (rtl_sim, linux_guest).

    run_boot.py --vlen N --bundle DIR --run-dir DIR [--max-cycles N] [--wall-timeout S]
                [--poll N] [--plusarg +k=v ...] [--tag T]
    run_boot.py --watch RUN_DIR      (stamp the console of a run already in progress)

The simulator is the unmodified Phase-1 BL build (experiments/phase1_bl_qual, harness
harness/p1_*.cc): +loadmem preloads the flat DRAM image (OpenSBI @0x80000000, Image
@0x80200000, initramfs @0x84000000), the harness wakes hart 0 through CLINT msip, the
boot ROM jumps to OpenSBI, and the HTIF mailbox (+tohost/+fromhost = OpenSBI's .htif
symbols) carries the console and the final exit code.  stdout (console) and stderr
(harness) are captured separately; run.json records argv, timing and the exit status.
A wall-clock timeout after launch is a FAIL (RESULT_SCHEMA), never a missing row.
console.tsv stamps every console line with the wall time (s since launch, 30 s resolution)
it appeared at: with the harness's simulated kHz this places each boot stage in cycles.
"""
import argparse
import datetime
import hashlib
import json
import os
import pathlib
import signal
import subprocess
import sys
import time

ROOT = pathlib.Path(__file__).resolve().parents[3]
CONFIGS = {128: "SmallBobcatV128Config", 256: "SmallBobcatConfig", 512: "SmallBobcatV512Config",
           1024: "SmallBobcatV1024Config", 2048: "SmallBobcatV2048Config"}


def sha256_file(p) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def p1_out() -> pathlib.Path:
    if os.environ.get("P1_OUT"):
        return pathlib.Path(os.environ["P1_OUT"])
    if os.environ.get("SOLACE_BUILD_CACHE"):
        return pathlib.Path(os.environ["SOLACE_BUILD_CACHE"]) / "phase1_bl_qual"
    return ROOT / "out/phase1_bl_qual"


def simulator(vlen: int) -> pathlib.Path:
    return p1_out() / ("vlen_%d" % vlen) / ("simulator-%s" % CONFIGS[vlen])


def utc() -> str:
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class ConsoleClock:
    """Append "<elapsed_s>\t<line_no>\t<line>" to console.tsv for every new console line."""

    def __init__(self, run: pathlib.Path, t0: float):
        self.con, self.out, self.t0 = run / "console.log", run / "console.tsv", t0
        self.off, self.n, self.part = 0, 0, b""

    def poll(self):
        if not self.con.exists():
            return
        with open(self.con, "rb") as f:
            f.seek(self.off)
            data = f.read()
        if not data:
            return
        self.off += len(data)
        lines = (self.part + data).split(b"\n")
        self.part = lines.pop()
        el = round(time.time() - self.t0)
        with open(self.out, "a") as o:
            for ln in lines:
                self.n += 1
                o.write("%d\t%d\t%s\n" % (el, self.n, ln.decode("utf-8", "replace")[:160]))


def watch(run: pathlib.Path):
    rec = json.loads((run / "run.json").read_text())
    t0 = datetime.datetime.strptime(rec["start_utc"], "%Y-%m-%dT%H:%M:%SZ").replace(
        tzinfo=datetime.timezone.utc).timestamp()
    clock = ConsoleClock(run, t0)
    if (run / "console.tsv").exists():
        (run / "console.tsv").unlink()
    while True:
        clock.poll()
        try:
            os.kill(int(rec["sim_pid"]), 0)
        except (OSError, KeyError, ValueError):
            clock.poll()
            return
        time.sleep(30)


def main():
    if len(sys.argv) == 3 and sys.argv[1] == "--watch":
        return watch(pathlib.Path(sys.argv[2]).resolve())
    ap = argparse.ArgumentParser()
    ap.add_argument("--vlen", type=int, required=True, choices=sorted(CONFIGS))
    ap.add_argument("--bundle", required=True)
    ap.add_argument("--run-dir", required=True)
    ap.add_argument("--max-cycles", type=int, default=600_000_000)
    ap.add_argument("--wall-timeout", type=int, default=36 * 3600)
    ap.add_argument("--poll", type=int, default=0, help="harness tohost poll interval (0 = harness default)")
    ap.add_argument("--plusarg", action="append", default=[],
                    help="extra harness plusarg, e.g. +progress=<hex> +stall=<n> +dump=<hex>:<bytes>:<file>")
    ap.add_argument("--tag", default="")
    a = ap.parse_args()

    bundle = pathlib.Path(a.bundle).resolve()
    run = pathlib.Path(a.run_dir).resolve()
    run.mkdir(parents=True, exist_ok=True)
    sim = simulator(a.vlen)
    if not sim.exists():
        raise SystemExit("run_boot: Phase-1 simulator %s missing" % sim)
    htif = json.loads((bundle / "htif.json").read_text())
    man = json.loads((bundle / "bundle_manifest.json").read_text()) if (bundle / "bundle_manifest.json").exists() else {}
    argv = [str(sim), "+loadmem=%s" % (bundle / "dram.hex"), "+loadmem_addr=80000000",
            "+tohost=%s" % htif["tohost"][2:], "+fromhost=%s" % htif["fromhost"][2:],
            "+max-cycles=%d" % a.max_cycles]
    if a.poll:
        argv.append("+poll=%d" % a.poll)
    for pa in a.plusarg:
        if not pa.startswith("+"):
            raise SystemExit("run_boot: --plusarg %r must start with '+'" % pa)
        argv.append(pa)
    rec = {
        "vlen": a.vlen, "config": CONFIGS[a.vlen], "tag": a.tag, "argv": argv, "cwd": str(run),
        "simulator": str(sim), "simulator_sha256": sha256_file(sim),
        "bundle": str(bundle), "loadmem_sha256": sha256_file(bundle / "dram.hex"),
        "dram_bin_sha256": sha256_file(bundle / "dram.bin"),
        "bundle_manifest_sha256": sha256_file(bundle / "bundle_manifest.json") if man else None,
        "max_cycles": a.max_cycles, "wall_timeout_s": a.wall_timeout,
        "start_utc": utc(), "host": os.uname().nodename, "pid": os.getpid(),
    }
    (run / "run.json").write_text(json.dumps(rec, indent=1, sort_keys=True))
    t0 = time.time()
    with open(run / "console.log", "wb") as out, open(run / "harness.log", "wb") as err:
        p = subprocess.Popen(argv, cwd=run, stdout=out, stderr=err, start_new_session=True)
        rec["sim_pid"] = p.pid
        (run / "run.json").write_text(json.dumps(rec, indent=1, sort_keys=True))
        timed_out = False
        clock = ConsoleClock(run, t0)
        while True:
            try:
                rc = p.wait(timeout=30)
                clock.poll()
                break
            except subprocess.TimeoutExpired:
                clock.poll()
                if time.time() - t0 > a.wall_timeout:
                    timed_out = True
                    os.killpg(p.pid, signal.SIGTERM)
                    try:
                        rc = p.wait(timeout=60)
                    except subprocess.TimeoutExpired:
                        os.killpg(p.pid, signal.SIGKILL)
                        rc = p.wait()
                    break
    rec.update({"end_utc": utc(), "wall_s": round(time.time() - t0, 1), "exit_code": rc,
                "wall_timeout_hit": timed_out})
    for line in (run / "harness.log").read_text(errors="replace").splitlines():
        if line.startswith("[p1] RESULT "):
            rec["harness_result"] = line
            kv = dict(x.split("=", 1) for x in line[len("[p1] RESULT "):].split() if "=" in x)
            rec["harness"] = kv
    (run / "run.json").write_text(json.dumps(rec, indent=1, sort_keys=True))
    print(json.dumps({k: rec.get(k) for k in ("vlen", "exit_code", "wall_s", "harness_result")}))
    sys.exit(0)


if __name__ == "__main__":
    main()
