#!/usr/bin/env python3
"""Archive runs of the Linux vector code on the CacheFlex RTL simulators, each with a RESULT_SCHEMA receipt.

    make_receipts.py --sims DIR --vlen N --name NAME vctx RUN_DIR
    make_receipts.py --sims DIR --vlen N --name NAME rvvops RUN_DIR
    make_receipts.py --sims DIR --vlen N --name NAME boot RUN_DIR --bundle GUEST_BUNDLE_DIR

vctx: a run of vctx/run.py, the kernel's cf_vsave/cf_vrestore in a bare-metal S-mode scheduler.
rvvops: a run of rvvops/build.sh's image by vctx/run.py --name rvvops, the vector operations of LNX-T10 without Linux.
boot: a boot by run_rvv_boot.py of an image of linux/rvv/build_rvv_guest.py.
All go to results/phase4/u50-linux-rvv/rtl_sim/KIND_NAME_vlenN/ (receipt.json, run.json, logs), or to the same directory below
--out DIR.  They are simulations: they say nothing about the card, whose tests U50-LNX-01..05 have receipts of their own.  Exit
status 0: the receipt is valid, whatever its status; the status is printed.
"""
import argparse
import datetime
import glob
import gzip
import hashlib
import json
import pathlib
import platform
import re
import shutil
import subprocess
import sys
import tempfile

ROOT = pathlib.Path(__file__).resolve().parents[3]
for p in ("contracts", "experiments/phase2_cf_rtl/scripts", "fpga/u50/board"):
    sys.path.insert(0, str(ROOT / p))
from cfcontracts import minischema  # noqa: E402
from cfcontracts.receipt import validate_receipt  # noqa: E402
import linux_console  # noqa: E402
import mailbox_console  # noqa: E402
import p2lib  # noqa: E402

OUT = ROOT / "results/phase4/u50-linux-rvv/rtl_sim"
REG = json.loads((ROOT / "contracts/interface_registry.json").read_text())
PROFILE = {p["vlen_bits"]: p for p in REG["hardware_profiles"]["profiles"] if p["id"].startswith("U50CacheFlex")}
VCTX = ROOT / "experiments/phase4_u50_linux/vctx"
OPS = ROOT / "experiments/phase4_u50_linux/rvvops"
CORE = "linux/patches/linux/0001-riscv-cacheflex-core.patch"
ENTRY = ROOT / "3rdparty/chipyard/software/firemarshal/boards/default/linux/arch/riscv/kernel/entry.S"
EXACT = "registers and CSRs, compared bit by bit"
PREEMPTION = ("rvv_ctx", "spm_ctx")
UAPI = ("module_load", "dev", "module_unload", "uapi")


def sha(p):
    return hashlib.sha256(pathlib.Path(p).read_bytes()).hexdigest()


def verilator(sims, vlen):
    """The version string of the Verilator run-time in the simulator itself"""
    m = re.search(rb"\b\d\.\d{3} 20\d\d-\d\d-\d\d\b", program(sims, vlen).read_bytes())
    if not m:
        sys.exit("the simulator names no Verilator version")
    return "Verilator " + m.group(0).decode()


def program(sims, vlen):
    return pathlib.Path(sims) / ("vlen_%d" % vlen) / ("simulator-U50CacheFlexVLEN%dConfig" % vlen)


def utc(epoch):
    return datetime.datetime.fromtimestamp(epoch, datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def harness(text):
    """(fields of the simulator's result line, roll-up of its CacheFlex counters)"""
    m = re.search(r"RESULT (verdict=[^\n]*rtl_errors=\d+)", text)
    if not m:
        sys.exit("the simulator printed no result: the run is not finished")
    counters = {k: int(v) for k, v in re.findall(r"^\[p2\] counter (\S+) = (\d+)", text, re.M)}
    if not counters:
        sys.exit("the simulator printed no CacheFlex counters")
    return dict(f.split("=", 1) for f in m.group(1).split()), p2lib.schema_counters(counters)


def add_rtl_logs(arc, text, res, counters, cases):
    """What the RTL's own assertions said, and what the run covered"""
    said = [x for x in text.splitlines() if "assert" in x.lower() or "%Error" in x or " RESULT " in x]
    arc.add("assertions.log", ("RTL assertions were on in this simulator.  rtl_errors=%s\n%s" % (
        res["rtl_errors"], "".join(x[:400] + "\n" for x in said[:200]))).encode(), "assertion_log", "RTL assertions of the run")
    arc.add("coverage.log", ("Functional coverage: what the program reports to have run, and the RTL's CacheFlex counters.\n"
                             "There is no RTL code coverage: the simulator is built without it.\n%s%s" % (
        "".join(x + "\n" for x in cases), "".join("%s=%s\n" % x for x in sorted(counters.items())))).encode(),
        "coverage_log", "functional coverage of the run; no RTL code coverage")


class Archive:
    def __init__(self, out, name):
        self.dir, self.artifacts = out / name, []
        if self.dir.exists():
            shutil.rmtree(self.dir)
        self.dir.mkdir(parents=True)

    def add(self, name, data, kind, description):
        p = self.dir / name
        if name.endswith(".gz"):
            data = gzip.compress(data, mtime=0)
        p.write_bytes(data)
        self.artifacts.append(dict(path=name, sha256=sha(p), kind=kind, description=description))


def simulator(sims, vlen, used):
    """Provenance of the simulator that ran, which has to be the one in `sims`"""
    p = program(sims, vlen)
    prov = json.loads((p.parent / "cacheflex_provenance.json").read_text())
    if sha(p) != used:
        sys.exit("the run did not use the simulator in %s" % p.parent)
    return prov


def common(a, prov, res, counters, simulator_sha):
    cf = counters["spm_reads"] + counters["spm_writes"] + counters["spm_bridge_ops"] > 0
    specs = hashlib.sha256(b"".join(pathlib.Path(p).read_bytes() for p in sorted(glob.glob(str(ROOT / "specs_cacheflex/*.md")))))
    head = subprocess.run(["git", "rev-parse", "HEAD"], cwd=str(ROOT), capture_output=True, text=True, check=True).stdout.strip()
    return dict(
        schema_version=REG["result_schema"]["version"], environment="rtl_sim", classification="DIAGNOSTIC_BRINGUP",
        architecture="riscv64", backend_id="riscv_rvv_cacheflex" if cf else "riscv_rvv_baseline",
        build_profile=PROFILE[a.vlen]["id"], variant="CF" if cf else "CF-OFF",
        source_revisions=dict(parent=head, chipyard=prov["chipyard"], ocelot=prov["boom"], patch_hash=prov["overlay_sha256"],
                              rtl_built_at_parent=prov["parent"],
                              patch_note="patch_hash is the RTL overlay hw/cacheflex/overlay; 3rdparty is unmodified"),
        spec_revisions=dict(interface_registry_version=REG["registry"]["registry_version"],
                            interface_registry_sha256=sha(ROOT / "contracts/interface_registry.json"),
                            specs_sha256=specs.hexdigest()),
        tools=dict(compiler=None, simulator=verilator(a.sims, a.vlen), simulator_sha256=simulator_sha,
                   vivado_xrt=None, host_os="%s %s %s" % (platform.system(), platform.release(), platform.machine())),
        vector=dict(VLEN_bits=a.vlen, vlenb=a.vlen // 8, SEW=[8, 16, 32, 64], LMUL=["mf2", "m1", "m2", "m4", "m8"], vl=None,
                    fp16=dict(zvfh_advertised=False, scalar_zfhmin=False), isa_flags=None, physical_lanes=None,
                    bus_width_bits=None),
        config=dict(l2_ways=8, spm_ways=1 if cf else 0, clock_hz=None, memory_map=REG["memory_map"]["id"], tiling=None,
                    chipyard_config="U50CacheFlexVLEN%dConfig" % a.vlen),
        measurements=dict(cycles=int(res["cycles"]), duration_s=float(res["wall_s"]), clock_hz=None, gflops=None,
                          bandwidth_gbps=None, counters=counters, counters_note="read from the RTL's own counters at the end",
                          repetition_index=0, roi="whole program", sim_khz=float(res["khz"])),
        blockers=[])


def correctness(ok, oracle, failures, checksums):
    return dict(oracle=oracle, tolerances="exact_bitwise", scope=EXACT, atol=0.0, rtol=0.0, norm_error=0.0,
                nan_inf_count=0, failing_elements=len(failures), checksums=checksums, verdict="PASS" if ok else "FAIL",
                failures=failures[:20])


def finish(a, arc, rec, problems):
    if a.note:
        rec["note"] = a.note
    rec["status"] = "FAIL" if problems else "PASS"
    rec["artifacts"] = arc.artifacts
    rec["blockers"] = [dict(reason=p, prerequisite="a run without it", evidence=arc.artifacts[0]["path"],
                            next_action="see the log") for p in problems[:5]]
    p = arc.dir / "receipt.json"
    p.write_text(json.dumps(rec, indent=1, sort_keys=True) + "\n")
    schema = json.loads((ROOT / "contracts/generated/result_receipt.schema.json").read_text())
    bad = minischema.errors(schema, rec) + validate_receipt(rec, REG, base_dir=str(arc.dir), expected_environment="rtl_sim")
    if bad:
        sys.exit("%s: %s" % (p, "\n".join(map(str, bad))))
    print("%s %s %s" % (rec["status"], p.relative_to(ROOT), "; ".join(problems[:3])))


def kernel_code(image, want, clears):
    """The kernel patches whose save and restore code an image was built from (the first line is the extractor's comment) and
    whose trap entry clears the sstatus bits that the program printed (None: a program that did not print them)"""
    used = (image / "vctx_kernel.h").read_bytes()
    if hashlib.sha256(used).hexdigest() != want:
        sys.exit("%s is not the kernel code of the run" % (image / "vctx_kernel.h"))
    follow = sorted(str(p.relative_to(ROOT)) for p in (ROOT / "linux/rvv/patches").glob("*.patch"))
    for patches in ([CORE] + follow, [CORE]):
        with tempfile.TemporaryDirectory(dir=str(image)) as d:
            out = pathlib.Path(d) / "code.h"
            subprocess.run([sys.executable, str(VCTX / "extract_kernel_code.py"), str(out), str(ENTRY)] + patches, cwd=str(ROOT), check=True)
            mask = int(re.search(r"KERNEL_ENTRY_CLEAR (0x\w+)", (out.parent / "vctx_entry.h").read_text()).group(1), 16)
            if out.read_bytes().split(b"\n", 1)[1] == used.split(b"\n", 1)[1] and clears in (None, mask):
                return {p: sha(ROOT / p) for p in patches}
    sys.exit("the image was not built from the kernel patches of this tree")


def bare_metal(a, kind, about, oracle, description, more):
    """Receipt of a run of vctx/run.py.  more(run, text): the entries of `workload` and of the version record of this kind"""
    run = json.loads((a.run / "run.json").read_text())
    log = (a.run / (kind + ".log")).read_bytes()
    if hashlib.sha256(log).hexdigest() != run["log_sha256"]:
        sys.exit("%s.log is not the log of run.json" % kind)
    text = log.decode("utf-8", "replace")
    res, counters = harness(text)
    prov = simulator(a.sims, a.vlen, run["simulator_sha256"])
    extra = more(run, text)
    arc = Archive(a.out, "%s_%s_vlen%d" % (kind, a.name, a.vlen))
    arc.add(kind + ".log", log, "sim_log", "output of the program and of the simulator")
    arc.add("run.json", (a.run / "run.json").read_bytes(), "run_record", "command line, hashes and verdict")
    add_rtl_logs(arc, text, res, counters, re.findall(r"^\[%s\][^\n]*|^\[p1\] %s:[^\n]*" % (kind, kind), text, re.M))
    checks = re.search(r"checks=(\d+) failures=(\d+)", text)
    failures = re.findall(r"^\[CHECK-FAIL\][^\n]*|^UNEXPECTED[^\n]*", text, re.M) or run["check_failures"]
    problems = [] if run["verdict"] == "PASS" else [failures[0] if failures else "verdict " + res["verdict"]]
    if res["rtl_errors"] != "0":
        problems.append("%s RTL assertions" % res["rtl_errors"])
    if about(a.vlen) not in text:
        problems.append("the program did not measure VLEN=%d" % a.vlen)
    end = (a.run / "run.json").stat().st_mtime
    rec = common(a, prov, res, counters, run["simulator_sha256"])
    rec.update(
        run_id="p4-%s-%s-%d-%s" % (kind, a.name, a.vlen, utc(end).replace("-", "").replace(":", "")), test_id="P4-LNX-" + kind.upper(),
        cell_id="%s/%s/%s" % (PROFILE[a.vlen]["id"], rec["variant"], a.name), timestamp_utc=utc(end), runtime_mode="bare_metal",
        workload=dict(dict(shape=dict(op="data_movement", dims=dict(checks=int(checks.group(1)) if checks else 0)), layout=None,
                           precision="raw register and CSR bits", seed=None, input_sha256=run["elf_sha256"],
                           output_sha256=run["log_sha256"], binary_sha256=run["elf_sha256"], description=description), **extra),
        execution=dict(argv=run["argv"], cwd=str(a.run), timeout_s=None, exit_code=run["rc"], start_utc=utc(end - run["wall_s"]),
                       end_utc=utc(end), harness_verdict=res["verdict"], rtl_errors=int(res["rtl_errors"])),
        correctness=correctness(not problems, oracle, failures, dict(log_sha256=run["log_sha256"])))
    finish(a, arc, rec, problems)


def vctx(a):
    def more(run, text):
        entry = re.search(r"\(trap entry clears (\w+)\)", text)
        entry = int(entry.group(1), 16) if entry else None
        image = a.run.parent / "img"
        word = re.search(r"\[vctx\] user_wrong from [^\n]*, word (\w+)", text)
        more = {} if word is None else dict(user_wrong_path_word="0x%08x" % int(word.group(1), 16), description=(
            "three user tasks with live vector state, each with 16 mispredicted branches whose wrong side holds the word, and "
            "a system call that switches the task (cf_vsave, cf_vrestore of the kernel) after every second one"))
        return dict(more, kernel_patches_sha256=kernel_code(image if image.is_dir() else a.run.parent, run["kernel_code_sha256"], entry),
                    kernel_code_sha256=run["kernel_code_sha256"], trap_entry_clears=None if entry is None else hex(entry),
                    phases=re.findall(r"^\[vctx\] (\w+)(?: \(tick [^)]*\))? from step", text, re.M))
    bare_metal(a, "vctx", lambda n: "VLEN=%d vlenb=%d\n" % (n, n // 8), "the program's own copy of all 32 registers and 7 CSRs",
               "cf_vsave, cf_vrestore and the lazy enabling of the kernel's cacheflex_vector.c in S-mode under Sv39, preempted by "
               "timer interrupts at 20000, 6000 and 2500 cycles", more)


def rvvops(a):
    def more(run, text):
        # The image is built again from the sources of this tree: the receipt names them only if they are those of the run
        with tempfile.TemporaryDirectory(dir=str(a.run.parent)) as d:
            subprocess.run(["bash", str(OPS / "build.sh"), str(a.vlen), d], cwd=str(ROOT), check=True)
            if sha(pathlib.Path(d) / "rvvops.hex") != sha(a.run.parent / "rvvops.hex") or sha(a.run.parent / "rvvops.elf") != run["elf_sha256"]:
                sys.exit("the image was not built from the sources of this tree")
        return dict(sources_sha256={str(p.relative_to(ROOT)): sha(p) for p in sorted(OPS.glob("*.[hs]*")) + [
            ROOT / "linux/rvv/src" / n for n in ("cf_rvvops_test.c", "rvvops_user.S", "vctx_user.S")]},
            checks=dict(re.findall(r"^\[rvvops\] (\w+) (PASS|FAIL)$", text, re.M)), precision="uint32 and FP32, element bits")
    bare_metal(a, "rvvops", lambda n: "[rvvops] vlenb PASS\n", "a scalar model of each operation in the program",
               "the vector operations of the guest program cf_rvvops_test (LNX-T10) on 259 elements, without Linux", more)


def programs(mode):
    """What cf-run-tests runs for the list `context`, which the RTL images of the bundle have"""
    return ["rvv_ctx", "kern_bl"] + (["module_load", "dev", "kern_cf", "spm_ctx", "module_unload"] if mode == "linux_cf_enabled" else ["uapi"])


def boot(a):
    run = json.loads((a.run / "run.json").read_text())
    text = (a.run / "harness.log").read_text(errors="replace")
    res, counters = harness(text)
    prov = simulator(a.sims, a.vlen, run["simulator_sha256"])
    man = json.loads((a.bundle / "manifest.json").read_text())
    how, mode = next(((h, m) for m in linux_console.MODES for h in ("rtl", "mailbox") if man["files"].get(
        "%s/%s/dram.hex" % (h, m), {}).get("sha256") == run["loadmem_sha256"]), (None, None))
    if mode is None:
        sys.exit("the run did not boot an image of %s" % a.bundle)
    # The firmware of the card reports in the mailbox and then waits for ever: the simulator stops when the log stands still
    if how == "mailbox":
        dump = (a.run / "mailbox.bin").read_bytes()
        mailbox, console = mailbox_console.decode(dump)
        if console is None:
            sys.exit("the dump of the mailbox does not hold the whole console")
        ended = (mailbox["state"], mailbox["exit_code"]) == ("DONE", 0)
    else:
        console, ended = (a.run / "console.log").read_bytes(), res["verdict"] == "PASS"
    f = linux_console.parse(console.decode("utf-8", "replace"))
    problems = linux_console.problems(f, mode, a.vlen, programs(mode), ())
    if how == "mailbox" and not ended:
        problems.append("mailbox: state %s, exit code %s" % (mailbox["state"], mailbox["exit_code"]))
    if (how == "rtl" and not ended) or res["rtl_errors"] != "0":
        problems.append("simulator: verdict %s, %s RTL assertions" % (res["verdict"], res["rtl_errors"]))
    arc = Archive(a.out, "linux_%s_vlen%d" % (a.name, a.vlen))
    arc.add("console.log.gz", console, "boot_log", "the whole console")
    if how == "mailbox":
        arc.add("mailbox.bin.gz", dump, "mailbox_dump", "the start of the mailbox at the end of the run")
    arc.add("harness.log.gz", text.encode(), "sim_log", "output of the simulator with its CacheFlex counters")
    arc.add("run.json", (a.run / "run.json").read_bytes(), "run_record", "command line, hashes and times")
    lines = console.decode("utf-8", "replace").splitlines()
    add_rtl_logs(arc, text, res, counters, [x for x in lines if re.search(r"^@@CF (STAGE|RESULT|CHECK) ", x)])
    arc.add("driver.log", "".join(x + "\n" for x in lines if re.search(r"^\[ *\d+\.\d+\].*cacheflex", x)).encode(), "driver_log",
            "kernel messages of the vector context code and the driver")
    s = linux_console.summary(f)
    for name, kind, members in (("uapi.json", "uapi_receipt", UAPI), ("preemption.json", "preemption_receipt", PREEMPTION)):
        part = dict(programs={n: s["programs"].get(n, "did not run") for n in members}, vlen_bits=a.vlen, boot_mode=mode,
                    lines=[x for x in lines if re.search(r"RESULT .*(U50-LNX-0[35]|T16|DIAG)|spm_sw|switch", x)][:80])
        arc.add(name, (json.dumps(part, indent=1) + "\n").encode(), kind, "verdicts of " + ", ".join(members))
    files, cat = man["files"], s["categories"]
    rec = common(a, prov, res, counters, run["simulator_sha256"])
    rec["config"]["linux"] = dict(
        opensbi_sha256=files["u50/fw_jump.elf" if how == "mailbox" else "rtl/%s/fw_payload.elf" % mode]["sha256"], image_sha256=files["Image"]["sha256"],
        dtb_sha256=files["dtb/%s.dtb" % mode]["sha256"], initramfs_sha256=files["initramfs.cpio"]["sha256"],
        elf_sha256=man["programs_sha256"]["usr/libexec/cacheflex/cf_vctx_test"], programs_sha256=man["programs_sha256"],
        boot_mode=mode, cmdline=man["dtb"]["dtb/%s.dtb" % mode]["bootargs"], driver_sha256=files["cacheflex.ko"]["sha256"],
        guest_manifest_sha256=sha(a.bundle / "manifest.json"), dram_image_sha256=run["loadmem_sha256"])
    rec["measurements"].update(categories=cat, programs=s["programs"])
    if how == "mailbox":
        rec["measurements"]["mailbox"] = mailbox
    rec.update(
        run_id="p4-linux-%s-%d-%s" % (a.name, a.vlen, run["start_utc"].replace("-", "").replace(":", "")),
        test_id="P4-LNX-RVV-BOOT", cell_id="%s/%s/%s" % (PROFILE[a.vlen]["id"], rec["variant"], a.name),
        timestamp_utc=run["end_utc"], runtime_mode="linux_guest",
        workload=dict(shape=dict(op="data_movement", dims=dict(programs=len(f["programs"]))), layout=None, precision=None, seed=None,
                      input_sha256=run["loadmem_sha256"], output_sha256=hashlib.sha256(console).hexdigest(),
                      binary_sha256=files["Image"]["sha256"],
                      description="Linux with vector context switching (cacheflex.rvv=on) and the test list of linux/rvv"),
        execution=dict(argv=run["argv"], cwd=run["cwd"], timeout_s=run["wall_timeout_s"], exit_code=run["exit_code"],
                       start_utc=run["start_utc"], end_utc=run["end_utc"], harness_verdict=res["verdict"],
                       rtl_errors=int(res["rtl_errors"])),
        correctness=correctness(not problems, "the guest programs' own references; a numeric oracle for the FP16 kernels", problems,
                                dict(console_sha256=hashlib.sha256(console).hexdigest())))
    rec["correctness"]["scope"] += "; the FP16 kernels are judged in the guest, under the policy and with the errors in kernel_oracle"
    rec["correctness"]["kernel_oracle"] = [x.split("CHECK ", 1)[1] for x in lines if re.search(r"^@@CF CHECK .*/oracle ", x)]
    rec["tools"]["compiler"] = man["toolchains"]["conda"]["compiler"]["package"]
    finish(a, arc, rec, problems)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--sims", required=True)
    ap.add_argument("--vlen", type=int, required=True, choices=sorted(PROFILE))
    ap.add_argument("--name", required=True)
    ap.add_argument("--out", type=lambda p: pathlib.Path(p).resolve(), default=OUT, help="directory of the receipts, in this tree")
    ap.add_argument("--note", help="what a reader has to know about this run")
    sub = ap.add_subparsers(dest="what", required=True)
    sub.add_parser("vctx").add_argument("run", type=pathlib.Path)
    sub.add_parser("rvvops").add_argument("run", type=pathlib.Path)
    b = sub.add_parser("boot")
    b.add_argument("run", type=pathlib.Path)
    b.add_argument("--bundle", type=pathlib.Path, required=True)
    a = ap.parse_args()
    dict(vctx=vctx, rvvops=rvvops, boot=boot)[a.what](a)


if __name__ == "__main__":
    main()
