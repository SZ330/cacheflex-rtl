"""HOST-T03..T10 through the JSON CLI on the register-accurate mock: BO alignment / upload / download,
scalar boot / run / readback with an independent host oracle, ABI / vlenb rejection, warm DMA handoff,
repeated launch / reset, trap & timeout receipts, SIGINT without a false PASS, bad PCIe / AXI addresses."""

import json
import os
import signal
import subprocess
import time

import pytest

import u50_harness as h

N = 6000
KEY = 0x5A3C0F1E


def payload(n=N, seed=1):
    x = seed * 2654435761 & 0xFFFFFFFF
    out = bytearray()
    for _ in range(n):
        x = (x * 1103515245 + 12345) & 0x7FFFFFFF
        out.append(x >> 16 & 0xFF)
    return bytes(out)


def xor_guest(tmp_path, vlen=512, cf=True, n=N, key=KEY, name="xor", flags=None, **kw):
    flags = (h.MG_USE_SPM if cf else 0) if flags is None else flags
    text = h.cfmg("XOR_COPY", flags=flags, vlen=vlen, in_gpa=h.IN_GPA, in_size=n, arg=key,
                  profile_code=h.profile(vlen, cf)["code_int"])
    return h.make_guest(tmp_path, vlen=vlen, cf=cf, text=text, name=name, **kw)


def run_xor(tmp_path, sel="mock", data=None, expect_data=None, extra=(), expect=2, n=N, **kw):
    data = payload(n) if data is None else data
    g = kw.pop("guest", None) or xor_guest(tmp_path, n=n, **kw)
    h.write(tmp_path / "in.bin", data)
    h.write(tmp_path / "expect.bin", h.xor_expected(data, KEY) if expect_data is None else expect_data)
    args = ["--device", sel] + g.args() + ["--input", tmp_path / "in.bin", "--input-gpa", h.hx(h.IN_GPA),
                                           "--result-gpa", h.hx(h.RES_GPA), "--result-size", str(n),
                                           "--expect-file", tmp_path / "expect.bin", "--output",
                                           tmp_path / "out.bin"] + list(extra)
    return h.run("run", *args, tmp_path=tmp_path, expect=expect), g


# ---------------------------------------------------------------- HOST-T03
def test_t03_upload_download_roundtrip_and_dma_log(tmp_path):
    state = tmp_path / "card.state"
    sel = "mock:state=%s" % state
    data = payload()
    res, g = run_xor(tmp_path, sel=sel, data=data)
    r = res.r
    assert (tmp_path / "out.bin").read_bytes() == h.xor_expected(data, KEY)
    log = r["host"]["dma_log"]
    assert any(e["dir"] == "to_device" and e["reason"] == "sync_to_device" for e in log)
    assert any(e["dir"] == "from_device" and e["reason"] == "download" for e in log)
    for e in log:
        assert e["axi"] == "OKAY" and 0 <= e["hbm_pc"] < 8 and int(e["gpa"], 16) % 4 == 0
        assert {"gpa", "size", "hbm_pc", "bo", "bo_offset", "dir", "axi", "reason"} <= set(e)
    # a second process sees the same card memory (persisted mock) through u50-dump
    d = h.run("dump", "--device", sel, "--gpa", h.hx(h.RES_GPA), "--size", str(N), "--out", tmp_path / "dump.bin",
              tmp_path=tmp_path, expect=2).r
    assert (tmp_path / "dump.bin").read_bytes() == h.xor_expected(data, KEY)
    assert d["host"]["dump"]["sha256"] == h.sha256(h.xor_expected(data, KEY))
    assert any(a["kind"] == "hbm_dump" for a in d["artifacts"])


@pytest.mark.parametrize("args,outcome", [
    (["--gpa", "0x8f000002", "--size", "16"], "ALIGN"),
    (["--gpa", "0x8e000000", "--size", "64"], "RANGE"),          # CF_SPILL_BACKING is guest-private (IC-004)
    (["--gpa", "0x8dfffff0", "--size", "64"], "RANGE"),          # straddles into the spill pool
    (["--gpa", "0x90000000", "--size", "64"], "RANGE"),          # beyond the emulation DRAM window
    (["--gpa", "0x02000000", "--size", "64"], "RANGE"),          # CLINT MMIO, not DRAM
    (["--gpa", "0xfffffffffffffff0", "--size", "64"], "OVERFLOW"),
])
def test_t03_dump_rejects_bad_ranges(tmp_path, args, outcome):
    r = h.run("dump", "--device", "mock", *args, tmp_path=tmp_path, expect=1).r
    assert r["host"]["outcome"] == outcome and r["status"] == "FAIL"


def test_t03_misaligned_input_never_launches(tmp_path):
    g = xor_guest(tmp_path)
    h.write(tmp_path / "in.bin", payload())
    r = h.run("run", "--device", "mock", *g.args(), "--input", tmp_path / "in.bin", "--input-gpa", "0x80100002",
              tmp_path=tmp_path, expect=1).r
    assert r["host"]["outcome"] == "ALIGN" and r["host"].get("run") is None


def test_t03_u50_board_dram_spans_hbm_pseudo_channels(tmp_path):
    sel = "mock:dram=u50"
    r = h.run("info", "--device", sel, tmp_path=tmp_path, expect=2).r
    assert int(r["host"]["device"]["dram_size"], 16) == h.MM["DRAM_SIZE_U50_BOARD"]
    gpa = h.MM["DRAM_BASE"] + h.MM["DRAM_SIZE_U50_BOARD"] // 8 - 4096  # guest buffers are 4 KiB pages
    r = h.run("dump", "--device", sel, "--gpa", h.hx(gpa), "--size", "8192", tmp_path=tmp_path, expect=2).r
    pcs = {e["hbm_pc"] for e in r["host"]["dma_log"]}
    assert pcs == {0, 1}  # one transfer split at the PC0 / PC1 boundary


def test_t03_unbacked_extended_ram_is_refused(tmp_path):
    """the map's DRAM window is 2 GiB; a card image backs 256 MiB unless it says otherwise (BOARD-MEM-01)"""
    ext = {"base": h.hx(h.MM["EXTENDED_RAM_BASE"]), "size": "0x10000"}
    for part in ("stack", "bss"):
        g = h.make_guest(tmp_path, name="ext_" + part, manifest_kw={part: ext})
        r = h.run("load", "--device", "mock", *g.args(), tmp_path=tmp_path, expect=1).r
        assert r["host"]["outcome"] == "RANGE" and part + " [" in json.dumps(r)
        h.run("load", "--device", "mock:dram=u50", *g.args(), tmp_path=tmp_path, expect=2)


# ---------------------------------------------------------------- HOST-T04
@pytest.mark.parametrize("vlen,cf", [(128, False), (512, True), (2048, True)])
def test_t04_boot_run_readback(tmp_path, vlen, cf):
    data = payload(seed=vlen)
    sel = "mock:vlen=%d,mode=%s" % (vlen, "cf" if cf else "bl")
    out = tmp_path / "out"
    res, g = run_xor(tmp_path, sel=sel, data=data, vlen=vlen, cf=cf, extra=["--out-root", out])
    r = res.r
    assert r["test_id"] == "HOST-T04" and r["host"]["runtime_mode_requested"] == "bare_metal"
    assert r["environment"] == "build_only" and r["runtime_mode"] == "none"  # mock: bring-up diagnostic only
    assert r["correctness"]["verdict"] == "PASS"  # independent host oracle agreed ...
    assert r["status"] == "BLOCKED"  # ... but the mock is no hardware: never a PASS
    assert r["build_profile"] == h.profile(vlen, cf)["id"]
    assert r["workload"]["binary_sha256"] == h.sha256(g.elf)
    assert r["workload"]["output_sha256"] == h.sha256(h.xor_expected(data, KEY))
    assert r["workload"]["input_sha256"] == h.sha256(data)
    run = r["host"]["run"]
    assert run["launched"] and run["rc"] == "OK" and run["run_token_echo"] == run["run_token"] != 0
    # completion: STATUS polled to DONE with BUSY clear, IRQ_STATUS read after it (U50_FPGA_HOST_SPEC section 2)
    assert int(run["status_reg"], 16) & (h.C["CF_HREG_STATUS_DONE"] | h.C["CF_HREG_STATUS_BUSY"]) == h.C["CF_HREG_STATUS_DONE"]
    assert int(run["irq_status"], 16) == h.C["CF_HREG_IRQ_DONE_IRQ"]
    assert run["mailbox"]["vlen_bits"] == vlen and run["mailbox"]["vlenb"] == vlen // 8
    assert run["device_error_name"] == "OK" and run["timed_out"] == "no"
    assert r["host"]["guest"]["manifest_validated"] is True
    assert (run["counters"]["spm_reads"] > 0) == cf and run["counters"]["hbm_bytes"] >= 2 * N
    # finer SPM bridge / LSQ counters: from the guest mailbox telemetry block (CF), 0 on a BL card
    assert run["guest_telemetry"] is cf and (run["counters"]["spm_bridge_ops"] > 0) == cf
    assert run["counters"]["spm_lsq_ops"] == 2 * run["counters"]["spm_bridge_ops"]
    assert run["counters"]["finer_counter_source"] == ("guest_mailbox_telemetry" if cf else
                                                       "no_cacheflex_spm_capability")
    assert r["measurements"].get("cycles") is None  # modelled counters are not measurements
    assert int(run["result_crc32_device"], 16) != 0
    kinds = {a["kind"] for a in r["artifacts"]}
    assert {"result", "boot_log"} <= kinds
    for a in r["artifacts"]:
        assert os.path.exists(a["path"]) and h.sha256(open(a["path"], "rb").read()) == a["sha256"]
    disk = json.loads(open(r["host"]["receipt_path"]).read())
    assert disk["run_id"] == r["run_id"] and disk["status"] == "BLOCKED"


def test_t04_wrong_output_is_fail(tmp_path):
    data = payload()
    bad = bytearray(h.xor_expected(data, KEY))
    bad[100] ^= 1
    r = run_xor(tmp_path, data=data, expect_data=bytes(bad), expect=1)[0].r
    assert r["status"] == "FAIL" and r["correctness"]["verdict"] == "FAIL"
    assert r["correctness"]["checksums"]["expected_sha256"] != r["correctness"]["checksums"]["output_sha256"]


def test_t04_no_oracle_no_pass(tmp_path):
    g = h.make_guest(tmp_path)
    r = h.run("run", "--device", "mock", *g.args(), tmp_path=tmp_path, expect=2).r
    assert r["correctness"]["verdict"] == "NOT_RUN" and r["status"] == "BLOCKED"


def test_t04_raw_image_is_unvalidated(tmp_path):
    img = h.write(tmp_path / "raw.bin", h.cfmg("NOP", work=500))
    r = h.run("run", "--device", "mock", "--image", img, "--image-gpa", h.hx(h.IMG_GPA), tmp_path=tmp_path,
              expect=2).r
    assert r["host"]["guest"]["manifest_validated"] is False and r["host"]["run"]["launched"]
    risc = h.write(tmp_path / "riscv.bin", b"\x13\x00\x00\x00" * 1024)  # real RV code: the mock cannot run it
    r = h.run("run", "--device", "mock", "--image", risc, "--image-gpa", h.hx(h.IMG_GPA), tmp_path=tmp_path,
              expect=2).r
    assert r["status"] == "UNSUPPORTED" and r["host"]["run"]["launched"] is False


def test_t04_external_oracle_merge(tmp_path):
    oracle = tmp_path / "oracle.json"
    oracle.write_text(json.dumps({"correctness": {"verdict": "FAIL", "oracle": "numpy fp32", "max_abs_error": 3.0},
                                  "workload": {"shape": {"op": "xor"}}}))
    r = run_xor(tmp_path, extra=["--oracle-json", oracle], expect=1)[0].r
    assert r["correctness"]["verdict"] == "FAIL" and r["status"] == "FAIL"
    assert r["host"]["external_oracle"] == str(oracle)


# ---------------------------------------------------------------- HOST-T05
@pytest.mark.parametrize("mut,outcome", [
    ({"vlen": 256}, "ABI_MISMATCH"),                                       # guest built for another width
    ({"cf": False}, "ABI_MISMATCH"),                                       # BL guest on a CF card
    ({"stamp_kw": {"vlen": 1024}}, "ABI_MISMATCH"),                        # stamp disagrees with the manifest
    ({"stamp_kw": {"abi": 0x00020000}}, "ABI_MISMATCH"),                   # project ABI major
    ({"stamp_kw": {"magic": 0x11111111}}, "ABI_MISMATCH"),
    ({"stamp_kw": {"schema": "0.9.0"}}, "ABI_MISMATCH"),
    ({"no_stamp": True}, "ABI_MISMATCH"),                                  # IC-001 stamp required
    ({"manifest_kw": {"isa_string": "rv64imafdv_zvfh"}}, "ABI_MISMATCH"),  # fp16 ISA gating
    ({"manifest_kw": {"isa_string": "rv32imafdv"}}, "ABI_MISMATCH"),
    ({"manifest_kw": {"vlen_bits": 1024}}, "ABI_MISMATCH"),
    ({"manifest_kw": {"project_abi_version": "2.0.0"}}, "ABI_MISMATCH"),
    ({"manifest_kw": {"spm_isa_version": "0x0000"}}, "ABI_MISMATCH"),
    ({"manifest_kw": {"boot_mode": "linux_bl"}}, "ABI_MISMATCH"),
])
def test_t05_abi_mismatch_rejected_before_launch(tmp_path, mut, outcome):
    kw = dict(mut)
    g = h.make_guest(tmp_path, **kw)
    r = h.run("run", "--device", "mock:vlen=512", *g.args(), tmp_path=tmp_path, expect=1).r
    assert r["host"]["outcome"] == outcome and r["status"] == "FAIL"
    assert r["host"].get("run") is None  # never launched


def test_t05_runtime_vlenb_mismatch_detected_by_guest(tmp_path):
    # manifest/stamp say VLEN 512 but the program itself was built for VLEN 256
    g = h.make_guest(tmp_path, text=h.cfmg("NOP", vlen=256, work=100))
    r = h.run("run", "--device", "mock:vlen=512", *g.args(), tmp_path=tmp_path, expect=1).r
    assert r["host"]["outcome"] == "ABI_MISMATCH" and r["host"]["run"]["launched"]
    assert r["host"]["run"]["device_error_name"] == "ABI_VLEN_MISMATCH"
    assert r["host"]["run"]["mailbox"]["state"] == h.C["CF_MB_STATE_MISMATCH"]


# ---------------------------------------------------------------- HOST-T06
def test_t06_warm_dma_handoff(tmp_path):
    sel = "mock:state=%s" % (tmp_path / "card.state")
    g = xor_guest(tmp_path)
    shas = set()
    for seed in (11, 12, 13):  # same guest PAs, new data each time: no stale results across handoffs
        data = payload(seed=seed)
        r = run_xor(tmp_path, sel=sel, data=data, guest=g)[0].r
        assert r["correctness"]["verdict"] == "PASS"
        assert (tmp_path / "out.bin").read_bytes() == h.xor_expected(data, KEY)
        shas.add(r["workload"]["output_sha256"])
        assert r["host"]["run"]["counters"]["spm_reads"] > 0
    assert len(shas) == 3


def test_t06_guest_telemetry_block_in_mailbox(tmp_path):
    # finer SPM counters come from the guest's reserved-tail telemetry block, never from new HREG registers
    sel = "mock:state=%s" % (tmp_path / "card.state")
    run = run_xor(tmp_path, sel=sel)[0].r["host"]["run"]
    d = h.run("dump", "--device", sel, "--mailbox", tmp_path=tmp_path, expect=2).r["host"]["dump"]
    assert d["mailbox_magic_ok"] and d["size"] == 4096 and d["linux_handoff"] is None
    assert d["guest_telemetry"]["spm_bridge_ops"] == run["counters"]["spm_bridge_ops"] > 0
    assert d["guest_telemetry"]["spm_lsq_ops"] == run["counters"]["spm_lsq_ops"]
    # every guest on a CacheFlex card publishes the block before DONE, zeros when it moved no SPM data
    run = run_xor(tmp_path, sel=sel, flags=0)[0].r["host"]["run"]
    assert run["guest_telemetry"] is True and run["counters"]["spm_bridge_ops"] == 0
    assert run["counters"]["spm_lsq_ops"] == 0
    # the host clears the block before every START: a non-compliant guest leaves it missing -> null
    run = run_xor(tmp_path, sel=sel, flags=h.MG_NO_TELEMETRY)[0].r["host"]["run"]
    assert run["guest_telemetry"] is False and run["counters"]["spm_bridge_ops"] is None
    assert run["counters"]["finer_counter_source"] is None  # CF card, no block: unknown, never invented
    d = h.run("dump", "--device", sel, "--mailbox", tmp_path=tmp_path, expect=2).r["host"]["dump"]
    assert d["guest_telemetry"] is None


def test_t06_a_run_without_spm_use_is_declared_cf_off(tmp_path):
    # registry cf_counter_rule: CF-ON needs SPM activity, CF-OFF and BL none; only the caller knows which was meant
    def variant(cf, flags, *extra):
        r = run_xor(tmp_path, sel="mock:vlen=128,mode=%s" % ("cf" if cf else "bl"), vlen=128, cf=cf, flags=flags, extra=extra)[0].r
        assert r["cell_id"].split("/") == [h.profile(128, cf)["id"], r["variant"]]
        return r["variant"]
    assert variant(True, h.MG_USE_SPM) == variant(True, 0) == "CF-ON"
    assert variant(True, 0, "--no-spm") == "CF-OFF"
    assert variant(False, 0, "--no-spm") == variant(False, 0) != "CF-OFF"


# ---------------------------------------------------------------- HOST-T07
def test_t07_repeated_launch_with_reset(tmp_path):
    res, _ = run_xor(tmp_path, extra=["--repeat", "4"])
    rs = res.rs
    assert len(rs) == 4
    assert [r["measurements"]["repetition_index"] for r in rs] == [0, 1, 2, 3]
    assert len({r["host"]["run"]["run_token"] for r in rs}) == 4
    assert len({r["run_id"] for r in rs}) == 4
    assert all(r["correctness"]["verdict"] == "PASS" and r["status"] == "BLOCKED" for r in rs)


@pytest.mark.parametrize("mode", ["halt", "soft", "clear", "full"])
def test_t07_reset_modes(tmp_path, mode):
    sel = "mock:state=%s" % (tmp_path / "card.state")
    g = h.make_guest(tmp_path, text=h.cfmg("TRAP", work=100, arg=2))
    h.run("run", "--device", sel, *g.args(), tmp_path=tmp_path, expect=1)
    r = h.run("reset", "--device", sel, "--mode", mode, tmp_path=tmp_path, expect=2).r
    rs = r["host"]["reset"]
    assert rs["mode"] == mode and rs["quiesced"] is True and r["test_id"] == "HOST-T07"
    after = int(rs["status_after"], 16)
    assert not after & h.C["CF_HREG_STATUS_BUSY"] and after & h.C["CF_HREG_STATUS_HALTED"]
    if mode != "halt":  # HALT preserves the sticky fault evidence; the others clear it
        assert not after & h.C["CF_HREG_STATUS_FAULT"] and not after & h.C["CF_HREG_STATUS_DONE"]
    # the card launches again after every reset mode
    h.run("run", "--device", sel, *h.make_guest(tmp_path, name="again").args(), tmp_path=tmp_path, expect=2)


# ---------------------------------------------------------------- HOST-T08
@pytest.mark.parametrize("op,kw,outcome,err", [
    ("TRAP", {"work": 1000, "arg": 13, "aux": 0x80}, "GUEST_TRAP", "GUEST_TRAP"),
    ("SPM_FAULT", {"work": 100}, "DEVICE_FAULT", "SPM_OWNER_FAULT"),
    ("SELFCHECK_FAIL", {"work": 100}, "DEVICE_FAULT", "OUTPUT_CHECK_FAIL"),
    ("NOP", {"work": 100, "arg": 3}, "DEVICE_FAULT", "OK"),  # non-zero guest exit code
])
def test_t08_trap_receipts(tmp_path, op, kw, outcome, err):
    g = h.make_guest(tmp_path, text=h.cfmg(op, **kw))
    r = h.run("run", "--device", "mock", *g.args(), "--out-root", tmp_path / "o", tmp_path=tmp_path, expect=1).r
    run = r["host"]["run"]
    assert r["status"] == "FAIL" and r["correctness"]["verdict"] == "FAIL" and r["host"]["outcome"] == outcome
    assert run["launched"] and run["device_error_name"] == err and run["detail"]
    if op == "TRAP":
        assert int(run["fault_pc"], 16) == h.IMG_GPA + 0x80
        assert int(run["mailbox"]["mcause"], 16) == 13 and int(run["mailbox"]["mepc"], 16) == h.IMG_GPA + 0x80
        assert int(run["irq_status"], 16) & h.C["CF_HREG_IRQ_FAULT_IRQ"]
        assert int(run["status_reg"], 16) & h.C["CF_HREG_STATUS_FAULT"]
    # the error receipt is preserved on disk (HREG-06)
    assert json.loads(open(r["host"]["receipt_path"]).read())["host"]["run"] == run


def test_t08_device_watchdog_timeout(tmp_path):
    g = h.make_guest(tmp_path, text=h.cfmg("HANG"))
    r = h.run("run", "--device", "mock", *g.args(), "--timeout-ms", "60", tmp_path=tmp_path, expect=1).r
    run = r["host"]["run"]
    assert r["host"]["outcome"] == "TIMEOUT" and run["timed_out"] == "device_watchdog"
    assert run["device_error_name"] == "TIMEOUT" and run["timeout_cycles"] > 0
    assert r["status"] == "FAIL" and r["execution"]["timeout_s"] == pytest.approx(0.06)


def test_t08_host_wall_clock_backstop(tmp_path):
    g = h.make_guest(tmp_path, text=h.cfmg("HANG"))
    t0 = time.monotonic()
    r = h.run("run", "--device", "mock:ignore_watchdog=1", *g.args(), "--timeout-ms", "100", tmp_path=tmp_path,
              expect=1).r
    assert time.monotonic() - t0 < 10
    run = r["host"]["run"]
    assert r["host"]["outcome"] == "TIMEOUT" and run["timed_out"] == "host_wall_clock"
    assert run["recovery"] == "halt_quiesced"


@pytest.mark.parametrize("op,sel,outcome,err,recovery", [
    ("TRAP", "mock:drain=1000000000000", "GUEST_TRAP", "GUEST_TRAP", "not_quiesced"),   # the AXI side never drains
    ("NOP", "mock:drain=1000000000000", "AXI", "HBM_AXI_ERROR", "not_quiesced"),
    ("NOP", "mock:drain=200000", "AXI", "HBM_AXI_ERROR", None),                         # drains, but after the deadline
    ("NOP", "mock:flush_overrun=1", "TIMEOUT", "TIMEOUT", None),                        # cache flush before DONE
    ("TRAP", "mock:flush_overrun=1", "GUEST_TRAP", "GUEST_TRAP", None),                 # ... never hides a trap
])
def test_t08_completion_deadlines(tmp_path, op, sel, outcome, err, recovery):
    g = h.make_guest(tmp_path, text=h.cfmg(op, work=100))
    r = h.run("run", "--device", sel, *g.args(), "--timeout-ms", "60000", tmp_path=tmp_path, expect=1).r
    run = r["host"]["run"]
    assert (r["host"]["outcome"], run["device_error_name"], run["recovery"]) == (outcome, err, recovery)
    status = int(run["status_reg"], 16)
    assert status & h.C["CF_HREG_STATUS_FAULT"] and not status & h.C["CF_HREG_STATUS_DONE"] and r["status"] == "FAIL"
    assert bool(status & h.C["CF_HREG_STATUS_BUSY"]) == (recovery == "not_quiesced")


@pytest.mark.parametrize("flag", ["--heartbeat-stall-ms", "--stall-ms"])
def test_t08_heartbeat_stall(tmp_path, flag):
    state = tmp_path / "stall.state"
    dev = f"mock:ignore_watchdog=1,state={state}"
    g = h.make_guest(tmp_path, text=h.cfmg("HANG"))
    r = h.run("run", "--device", dev, *g.args(), "--timeout-ms", "10000", flag, "40",
              tmp_path=tmp_path, expect=1).r
    assert r["status"] == "FAIL"
    assert r["host"]["outcome"] == "HANG" and r["host"]["run"]["launched"]
    run = r["host"]["run"]
    assert run["timed_out"] == "heartbeat_stall"
    assert run["recovery"] == "soft_reset_ok"
    assert run["heartbeat_stall_window_ms"] == 40
    assert "heartbeat stalled" in run["detail"].lower()
    stall = run["heartbeat_stall"]
    assert stall["stall_ms"] >= 40
    assert stall["stall_window_ms"] == 40
    assert stall["heartbeat_delta"] == 0
    assert int(stall["status_at_stall"], 16) & h.C["CF_HREG_STATUS_BUSY"]
    assert "frozen_heartbeat" in stall and "fault_pc" in stall
    assert run["counters"]["duration_s"] < 5

    # Soft-reset recovery leaves the device usable for a follow-up run.
    ok_g = h.make_guest(tmp_path, text=h.cfmg("NOP", work=100))
    ok = h.run("run", "--device", dev, *ok_g.args(), "--timeout-ms", "1000",
               tmp_path=tmp_path, expect=2).r
    assert ok["host"]["outcome"] == "OK" and ok["host"]["run"]["timed_out"] == "no"


def test_t08_heartbeat_progressing_does_not_abort(tmp_path):
    g = h.make_guest(tmp_path, text=h.cfmg("NOP", work=120000))
    r = h.run("run", "--device", "mock:clock_mhz=1", *g.args(),
              "--timeout-ms", "5000", "--heartbeat-stall-ms", "40",
              tmp_path=tmp_path, expect=2).r
    assert r["host"]["outcome"] == "OK"
    run = r["host"]["run"]
    assert run["timed_out"] == "no"
    assert run["counters"]["heartbeat"] > 0
    assert run["heartbeat_stall_window_ms"] == 40
    assert "heartbeat_stall" not in run


def test_t08_heartbeat_stall_disable_and_env(tmp_path):
    g = h.make_guest(tmp_path, text=h.cfmg("HANG"))
    dev = "mock:ignore_watchdog=1"

    # Explicit CLI disable (0) bypasses stall detector and hits wall timeout.
    r_dis = h.run("run", "--device", dev, *g.args(), "--timeout-ms", "60",
                  "--heartbeat-stall-ms", "0", tmp_path=tmp_path, expect=1).r
    assert r_dis["host"]["outcome"] == "TIMEOUT"
    assert r_dis["host"]["run"]["timed_out"] == "host_wall_clock"
    assert r_dis["host"]["run"]["heartbeat_stall_window_ms"] == 0
    assert "heartbeat_stall" not in r_dis["host"]["run"]

    # Env var configures stall window when CLI flag is omitted.
    r_env = h.run("run", "--device", dev, *g.args(), "--timeout-ms", "10000",
                  tmp_path=tmp_path, expect=1,
                  env={"CF_U50_HEARTBEAT_STALL_MS": "40"}).r
    assert r_env["host"]["outcome"] == "HANG"
    assert r_env["host"]["run"]["timed_out"] == "heartbeat_stall"
    assert r_env["host"]["run"]["heartbeat_stall_window_ms"] == 40

    # CLI flag overrides env var (CLI 0 disables even when env is 40).
    r_ovr = h.run("run", "--device", dev, *g.args(), "--timeout-ms", "60",
                  "--heartbeat-stall-ms", "0", tmp_path=tmp_path, expect=1,
                  env={"CF_U50_HEARTBEAT_STALL_MS": "40"}).r
    assert r_ovr["host"]["outcome"] == "TIMEOUT"
    assert r_ovr["host"]["run"]["timed_out"] == "host_wall_clock"
    assert r_ovr["host"]["run"]["heartbeat_stall_window_ms"] == 0

    # Env var = 0 disables stall detector.
    r_env0 = h.run("run", "--device", dev, *g.args(), "--timeout-ms", "60",
                   tmp_path=tmp_path, expect=1,
                   env={"CF_U50_HEARTBEAT_STALL_MS": "0"}).r
    assert r_env0["host"]["outcome"] == "TIMEOUT"
    assert r_env0["host"]["run"]["timed_out"] == "host_wall_clock"
    assert r_env0["host"]["run"]["heartbeat_stall_window_ms"] == 0

    # Invalid env var value fails cleanly with usage error (64).
    h.run("run", "--device", dev, *g.args(), "--timeout-ms", "60",
          tmp_path=tmp_path, expect=64, validate=False,
          env={"CF_U50_HEARTBEAT_STALL_MS": "abc"})


def test_t08_debug_no_watchdog(tmp_path):
    g = h.make_guest(tmp_path, text=h.cfmg("NOP", work=1000))
    r = h.run("run", "--device", "mock", *g.args(), "--debug-no-watchdog", tmp_path=tmp_path, expect=2).r
    assert r["host"]["run"]["timeout_cycles"] == 0 and r["host"]["outcome"] == "OK"


# ---------------------------------------------------------------- HOST-T09
def _wait_for(path, needle, proc, timeout=20.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if path.exists() and needle in path.read_text():
            return True
        if proc.poll() is not None:
            return False
        time.sleep(0.01)
    return False


@pytest.mark.parametrize("sig", [signal.SIGINT, signal.SIGTERM])
def test_t09_signal_after_launch_is_never_pass(tmp_path, sig):
    state = tmp_path / "card.state"
    sel = "mock:state=%s" % state
    g = h.make_guest(tmp_path, text=h.cfmg("HANG"))
    log = tmp_path / "events.jsonl"
    cmd = [str(h.tool_path("run")), "--device", sel] + [str(a) for a in g.args()] + [
        "--timeout-ms", "30000", "--log", str(log), "--out-root", str(tmp_path / "o")]
    p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=h.tool_env(tmp_path),
                         cwd=str(tmp_path))
    try:
        assert _wait_for(log, '"ev":"launched"', p), "guest never launched"
        t0 = time.monotonic()
        p.send_signal(sig)
        out, err = p.communicate(timeout=20)
    finally:
        if p.poll() is None:
            p.kill()
    assert time.monotonic() - t0 < 10
    assert p.returncode == 130, err
    r = h.check_receipt(json.loads(out))
    assert r["status"] == "FAIL" and r["correctness"]["verdict"] == "FAIL"
    assert r["host"]["outcome"] == "INTERRUPTED" and r["host"]["run"]["interrupted"] is True
    assert r["execution"]["exit_code"] == 130
    assert "run_end" in log.read_text()
    # the card was quiesced, not left running
    st = int(h.run("info", "--device", sel, tmp_path=tmp_path, expect=2).r["host"]["device"]["status"], 16)
    assert not st & h.C["CF_HREG_STATUS_BUSY"]


def test_t09_signal_during_bench_stops_cleanly(tmp_path):
    log = tmp_path / "events.jsonl"
    cmd = [str(h.tool_path("bench")), "--device", "mock", "--size", "1048576", "--reps", "50", "--log", str(log)]
    p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=h.tool_env(tmp_path),
                         cwd=str(tmp_path))
    try:
        assert _wait_for(log, '"ev":"launched"', p)
        p.send_signal(signal.SIGINT)
        out, err = p.communicate(timeout=60)
    finally:
        if p.poll() is None:
            p.kill()
    assert p.returncode == 130, err
    rs = json.loads(out)
    assert 1 <= len(rs) < 10
    for r in rs:
        h.check_receipt(r)
        assert r["status"] != "PASS"


# ---------------------------------------------------------------- HOST-T10
@pytest.mark.parametrize("text,outcome,err", [
    (h.cfmg("AXI_ERROR", work=100), "AXI", "HBM_AXI_ERROR"),
    (h.cfmg("XOR_COPY", in_gpa=0x40000000, in_size=64), "AXI", "HBM_AXI_ERROR"),       # below DRAM
    (h.cfmg("XOR_COPY", in_gpa=0x0C000000, in_size=64), "AXI", "HBM_AXI_ERROR"),       # PLIC MMIO
    (h.cfmg("XOR_COPY", in_gpa=0x8FFFFF00, in_size=0x1000), "AXI", "HBM_AXI_ERROR"),   # runs off the window
])
def test_t10_guest_axi_requests_range_guarded(tmp_path, text, outcome, err):
    g = h.make_guest(tmp_path, text=text)
    r = h.run("run", "--device", "mock", *g.args(), tmp_path=tmp_path, expect=1).r
    assert r["host"]["outcome"] == outcome and r["host"]["run"]["device_error_name"] == err


@pytest.mark.parametrize("extra,outcome", [
    (["--result-gpa", "0x8e000000", "--result-size", "4096"], "RANGE"),     # spill pool
    (["--result-gpa", "0x02000000", "--result-size", "4096"], "RANGE"),     # CLINT
    (["--result-gpa", "0x8f000001", "--result-size", "4096"], "ALIGN"),
    (["--result-gpa", "0xfffffffffffff000", "--result-size", "0x2000"], "OVERFLOW"),
    (["--result-gpa", "0x80000000", "--result-size", "4096"], "OVERLAP"),   # over the guest image
    (["--result-gpa", "0x8ff00000", "--result-size", "4096"], "OVERLAP"),   # over the mailbox
    (["--result-gpa", "0x8feff000", "--result-size", "4096"], "OVERLAP"),   # over the run-parameter page
    (["--result-gpa", "0x8f000000", "--result-size", "0x100000000"], "RANGE"),
    (["--entry", "0x80000002"], "ALIGN"),
    (["--entry", "0x8f000000"], "RANGE"),
])
def test_t10_bad_descriptors_rejected_before_start(tmp_path, extra, outcome):
    g = h.make_guest(tmp_path)
    r = h.run("run", "--device", "mock", *g.args(), *extra, tmp_path=tmp_path, expect=1).r
    assert r["host"]["outcome"] == outcome, r["host"]["error"]
    assert r["host"].get("run") is None or r["host"]["run"]["launched"] is False


@pytest.mark.parametrize("gpa,size", [(0x8FEFF000, 4096), (0x8FEFE000, 4097)])
def test_t10_image_over_the_run_parameter_page_rejected(tmp_path, gpa, size):
    """a raw image has no manifest that keeps it inside LOAD_REGION; the library looks at its range before START"""
    img = h.write(tmp_path / "raw.bin", b"\x13\x00\x00\x00" * (size // 4) + b"\x00" * (size % 4))
    r = h.run("run", "--device", "mock", "--image", img, "--image-gpa", h.hx(gpa), tmp_path=tmp_path, expect=1).r
    assert r["host"]["outcome"] == "OVERLAP" and "image buffer overlaps the reserved run-parameter page" in r["host"]["error"]
    assert r["host"]["run"]["launched"] is False


@pytest.mark.parametrize("res_off", [0, 0x1000])  # same page / one page into a 6000-byte input
def test_t10_result_overlap_rejected(tmp_path, res_off):
    # HREG v1 (ABI 0x00010000) has no in-place declaration: any input / image overlap with the result fails
    g = xor_guest(tmp_path)
    h.write(tmp_path / "in.bin", payload())
    base = ["--device", "mock"] + g.args() + ["--input", tmp_path / "in.bin", "--input-gpa", h.hx(h.IN_GPA),
                                             "--result-gpa", h.hx(h.IN_GPA + res_off), "--result-size", str(N)]
    r = h.run("run", *base, tmp_path=tmp_path, expect=1).r
    assert r["host"]["outcome"] == "OVERLAP" and "in-place" in r["host"]["error"]
    assert r["host"]["run"]["launched"] is False
    assert h.run("run", *base, "--in-place", tmp_path=tmp_path).code == 64  # no such option


def test_t10_result_buffer_must_be_page_aligned(tmp_path):
    g = xor_guest(tmp_path)
    h.write(tmp_path / "in.bin", payload())
    r = h.run("run", "--device", "mock", *g.args(), "--input", tmp_path / "in.bin", "--input-gpa", h.hx(h.IN_GPA),
              "--result-gpa", h.hx(h.RES_GPA + 0x40), "--result-size", str(N), tmp_path=tmp_path, expect=1).r
    assert r["host"]["outcome"] == "ALIGN" and r["host"].get("run") is None


def test_t10_pcie_removal(tmp_path):
    g = h.make_guest(tmp_path, text=h.cfmg("HANG"))
    r = h.run("run", "--device", "mock:remove_after=60", *g.args(), "--timeout-ms", "5000", tmp_path=tmp_path,
              expect=1).r
    assert r["host"]["outcome"] == "DEVICE_LOST" and r["status"] == "FAIL"
    assert r["correctness"]["verdict"] == "FAIL"


def test_t10_hbm_calibration_failure(tmp_path):
    g = h.make_guest(tmp_path)
    r = h.run("run", "--device", "mock:hbm_fail=1", *g.args(), tmp_path=tmp_path, expect=1).r
    assert r["host"]["outcome"] == "HBM_NOT_READY" and r["host"].get("run") is None
    r = h.run("info", "--device", "mock:hbm_fail=1", tmp_path=tmp_path, expect=1).r
    assert r["host"]["outcome"] == "HBM_NOT_READY" and r["host"]["device"]["hbm_ready"] is False


def test_load_emits_runtime_mode_none_and_polls_telemetry(tmp_path):
    g = h.make_guest(tmp_path)
    r = h.run("load", "--device", "mock", *g.args(), tmp_path=tmp_path).r
    assert r["runtime_mode"] == "none"
    assert r["host"]["runtime_mode_requested"] == "bare_metal"
    t = r["host"]["telemetry"]
    assert t["rc"] == "OK" and t["valid"] is True
    assert t["source"] == "mock" and t["board_power_w"] is not None
    assert "power_w" not in r["measurements"]

