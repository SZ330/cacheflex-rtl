"""HOST-LNX-01..02 / CARD-LNX-01: versioned Linux boot manifests (OpenSBI + Image + DTB + initramfs)
staged at verified MEM-MAP-1 addresses, complete console capture from the HBM log ring through PID 1,
linux_bl / linux_cf_disabled / linux_cf_enabled distinguished, and clean panic / hang / timeout
handling with recovery.  On the mock the OpenSBI blob is a CFMG console script; there is no kernel."""

import json

import pytest

import u50_harness as h

CASES = [("linux_bl", "mock:vlen=512,mode=bl", "BL", False),
         ("linux_cf_disabled", "mock:vlen=512,mode=cf", "CF-OFF", False),
         ("linux_cf_enabled", "mock:vlen=512,mode=cf", "CF-ON", True)]


def run_linux(tmp_path, bundle, sel, *extra, expect):
    con = tmp_path / ("%s.console.log" % bundle.dir.name)
    res = h.run("run", "--device", sel, *bundle.args(), "--console-out", con, "--timeout-ms", "3000", *extra,
                tmp_path=tmp_path, expect=expect)
    return res.r, con


@pytest.mark.parametrize("mode,sel,variant,spm", CASES)
def test_lnx_boot_to_pid1(tmp_path, mode, sel, variant, spm):
    b = h.make_linux_bundle(tmp_path, boot_mode=mode, flags=h.MG_ENABLE_SPM if spm else 0)
    r, con = run_linux(tmp_path, b, sel, expect=2)
    run = r["host"]["run"]
    assert r["host"]["runtime_mode_requested"] == "linux_guest" and r["test_id"] == "HOST-LNX-01"
    assert r["variant"] == variant and r["status"] == "BLOCKED" and r["host"]["outcome"] == "OK"
    assert run["console"]["kernel_banner_seen"] and run["console"]["pid1_seen"]
    assert not run["console"]["panic_seen"] and run["console"]["dropped"] == 0
    assert run["console"]["spm_enabled_seen"] is spm
    assert run["mailbox"]["boot_mode"] == h.C["CF_BOOT_MODE_%s" % mode.upper()]
    # a guest on a CacheFlex card publishes CFGT before DONE; a BL card reports the derived zeros
    assert run["guest_telemetry"] is (variant != "BL") and run["counters"]["spm_bridge_ops"] == 0
    assert run["counters"]["finer_counter_source"] == ("no_cacheflex_spm_capability" if variant == "BL"
                                                       else "guest_mailbox_telemetry")
    text = con.read_bytes()
    assert text == h.boot_console()  # complete console, byte for byte
    assert run["console"]["bytes"] == len(text)
    assert any(a["kind"] == "boot_log" and a["sha256"] == h.sha256(text) for a in r["artifacts"])
    lin = r["config"]["linux"]
    g = r["host"]["guest"]
    assert g["manifest_validated"] and g["boot_mode"] == mode
    for name, region in (("opensbi", "LINUX_OPENSBI_BASE"), ("kernel", "LINUX_KERNEL_BASE"),
                         ("initramfs", "LINUX_INITRAMFS_BASE"), ("dtb", "LINUX_DTB_BASE")):
        seg = next(s for s in b.manifest["segments"] if s["name"] == name)
        assert int(lin["%s_gpa" % name], 16) == h.MM[region] == int(seg["gpa"], 16)
        assert int(lin["%s_size" % name], 16) == int(seg["size"], 16)
    assert lin["boot_mode"] == mode and lin["pid1_ready_marker"] == h.PID1_MARKER
    assert lin["image_sha256"] == b.manifest["kernel_image_sha256"] == r["workload"]["binary_sha256"]
    assert lin["dtb_sha256"] == b.manifest["dtb_sha256"] and lin["opensbi_sha256"] == b.manifest["opensbi_sha256"]


def test_lnx_halt_after_pid1(tmp_path):
    b = h.make_linux_bundle(tmp_path, flags=h.MG_ENABLE_SPM | h.MG_THEN_HANG)  # "init" keeps running after readiness
    r, _ = run_linux(tmp_path, b, "mock", "--halt-after-pid1", expect=2)
    run = r["host"]["run"]
    assert r["host"]["outcome"] == "OK" and run["console"]["pid1_seen"] and run["recovery"] == "halt_quiesced"


def test_lnx_custom_pid1_marker(tmp_path):
    con = h.boot_console(marker="init: system ready")
    b = h.make_linux_bundle(tmp_path, console=con, flags=h.MG_ENABLE_SPM,
                            manifest_kw={"pid1_ready_marker": "init: system ready"})
    r, _ = run_linux(tmp_path, b, "mock", expect=2)
    assert r["host"]["run"]["console"]["pid1_seen"] and r["config"]["linux"]["pid1_ready_marker"] == \
        "init: system ready"


def test_lnx_kernel_panic_recovers(tmp_path):
    b = h.make_linux_bundle(tmp_path, console=h.boot_console(panic=True), flags=h.MG_THEN_HANG)
    r, con = run_linux(tmp_path, b, "mock", expect=1)
    run = r["host"]["run"]
    assert r["host"]["outcome"] == "PANIC" and r["status"] == "FAIL" and r["correctness"]["verdict"] == "FAIL"
    assert run["console"]["panic_seen"] and not run["console"]["pid1_seen"]
    assert run["recovery"] == "soft_reset_ok"
    assert b"Kernel panic" in con.read_bytes()


def test_lnx_hang_before_pid1_times_out(tmp_path):
    con = h.boot_console().split(h.PID1_MARKER.encode())[0]
    b = h.make_linux_bundle(tmp_path, console=con, flags=h.MG_THEN_HANG)
    r, _ = run_linux(tmp_path, b, "mock", "--timeout-ms", "150", expect=1)
    run = r["host"]["run"]
    assert r["host"]["outcome"] == "TIMEOUT" and run["timed_out"] == "device_watchdog"
    assert run["console"]["kernel_banner_seen"] and not run["console"]["pid1_seen"]
    assert run["recovery"] == "soft_reset_ok"


def test_lnx_exit_without_pid1_is_fail(tmp_path):
    con = h.boot_console().split(h.PID1_MARKER.encode())[0]
    b = h.make_linux_bundle(tmp_path, console=con)
    r, _ = run_linux(tmp_path, b, "mock", expect=1)
    assert r["host"]["outcome"] == "HANG" and "PID-1" in r["host"]["error"]


@pytest.mark.parametrize("mode,flags,outcome", [
    ("linux_cf_enabled", 0, "MODE_MISMATCH"),
    ("linux_cf_enabled", h.MG_ENABLE_SPM, "OK"),
    ("linux_cf_enabled", h.MG_TRANSIENT_SPM, "OK"),
    ("linux_cf_disabled", h.MG_ENABLE_SPM, "MODE_MISMATCH"),
    ("linux_cf_disabled", h.MG_TRANSIENT_SPM, "MODE_MISMATCH"),
])
def test_lnx_cf_mode_must_match_spm_state(tmp_path, mode, flags, outcome):
    b = h.make_linux_bundle(tmp_path, boot_mode=mode, flags=flags)
    r, _ = run_linux(tmp_path, b, "mock", expect=2 if outcome == "OK" else 1)
    run = r["host"]["run"]
    assert run["console"]["pid1_seen"]
    assert r["host"]["outcome"] == outcome
    if outcome == "MODE_MISMATCH":
        assert r["status"] == "FAIL" and run["recovery"] == "soft_reset_ok"
    assert run["console"]["spm_enabled_seen"] is (flags == h.MG_ENABLE_SPM)
    assert run["counters"]["spm_reads"] == run["counters"]["spm_writes"] == int(flags == h.MG_TRANSIENT_SPM)


def test_lnx_console_wraps_log_ring_without_loss(tmp_path):
    big = b"".join(b"[%12.6f] filler line %d\n" % (i / 1000, i) for i in range(40000)) + h.boot_console()
    assert len(big) > h.MM["MAILBOX_SIZE"]  # more text than the HBM log ring holds
    b = h.make_linux_bundle(tmp_path, console=big, flags=h.MG_ENABLE_SPM)
    r, con = run_linux(tmp_path, b, "mock", "--timeout-ms", "20000", expect=2)
    run = r["host"]["run"]
    assert run["console"]["pid1_seen"] and run["console"]["dropped"] == 0
    assert con.read_bytes() == big and run["console"]["bytes"] == len(big)


@pytest.mark.parametrize("mut,outcome", [
    ({"manifest_kw": {"boot_mode": "linux_bl"}}, "ABI_MISMATCH"),           # BL kernel on a CF profile manifest
    ({"tamper": "dtb"}, "HASH"),
    ({"tamper": "kernel"}, "HASH"),
    ({"manifest_kw": {"entry_pc": "0x80001000"}}, "MANIFEST"),
    ({"manifest_kw": {"opensbi_sha256": "0" * 64}}, "HASH"),
    ({"manifest_kw": {"dtb_sha256": "nothex"}}, "MANIFEST"),
    ({"manifest_kw": {"image_sha256": "a" * 64}}, "HASH"),
])
def test_lnx_bad_bundles_rejected(tmp_path, mut, outcome):
    b = h.make_linux_bundle(tmp_path, **mut)
    r, _ = run_linux(tmp_path, b, "mock", expect=1)
    assert r["host"]["outcome"] == outcome and r["host"].get("run") is None


def test_lnx_layout_violations(tmp_path):
    b = h.make_linux_bundle(tmp_path)
    m = json.loads(b.manifest_path.read_text())
    cases = []
    k = json.loads(json.dumps(m))
    k["segments"][1]["gpa"] = h.hx(h.MM["LINUX_KERNEL_BASE"] + 0x1000)  # Image must be 2 MiB aligned
    cases.append(k)
    k = json.loads(json.dumps(m))
    k["segments"] = [s for s in k["segments"] if s["name"] != "dtb"]  # missing DTB
    cases.append(k)
    k = json.loads(json.dumps(m))
    k["segments"][3]["gpa"] = h.hx(h.MM["LINUX_INITRAMFS_BASE"] + 0x100000)  # DTB outside LINUX_DTB
    cases.append(k)
    k = json.loads(json.dumps(m))
    del k["segments"][2]["file"]
    cases.append(k)
    for i, k in enumerate(cases):
        b.manifest_path.write_text(json.dumps(k))
        r, _ = run_linux(tmp_path, b, "mock", expect=1)
        assert r["host"]["outcome"] == "MANIFEST", (i, r["host"]["error"])


def test_lnx_load_only_publishes_addresses(tmp_path):
    b = h.make_linux_bundle(tmp_path)
    r = h.run("load", "--device", "mock", *b.args(), tmp_path=tmp_path, expect=2).r
    assert r["host"]["runtime_mode_requested"] == "linux_guest" and r["host"]["guest"]["manifest_validated"]
    assert int(r["config"]["linux"]["dtb_gpa"], 16) == h.MM["LINUX_DTB_BASE"]


def test_lnx_artifacts_record_every_boot_file(tmp_path):
    # image_sha256 covers the kernel Image; artifacts[] hashes OpenSBI, Image, DTB, initramfs and the manifest
    b = h.make_linux_bundle(tmp_path, flags=h.MG_ENABLE_SPM)
    r, _ = run_linux(tmp_path, b, "mock", expect=2)
    arts = {a["kind"]: a for a in r["artifacts"]}
    for kind, seg in (("opensbi", "opensbi"), ("linux_image", "kernel"), ("dtb", "dtb"), ("initramfs", "initramfs")):
        fn, data = b.files[seg]
        assert arts[kind]["sha256"] == h.sha256(data) and arts[kind]["path"].endswith("/" + fn)
    assert arts["boot_manifest"]["sha256"] == h.sha256(b.manifest_path.read_bytes())
    assert r["config"]["linux"]["image_sha256"] == arts["linux_image"]["sha256"]


def test_lnx_handoff_block_published_in_mailbox(tmp_path):
    # Linux addresses travel in the reserved-tail handoff block; frozen mailbox offsets are unchanged
    state = tmp_path / "card.state"
    sel = "mock:vlen=512,mode=cf,state=%s" % state
    b = h.make_linux_bundle(tmp_path, flags=h.MG_ENABLE_SPM)
    r, _ = run_linux(tmp_path, b, sel, expect=2)
    assert r["host"]["run"]["linux_handoff_published"] is True
    d = h.run("dump", "--device", sel, "--mailbox", tmp_path=tmp_path, expect=2).r["host"]["dump"]
    assert d["mailbox_magic_ok"] and d["size"] == 4096 and d["log_head"] > 0
    lh = d["linux_handoff"]
    assert int(lh["kernel_gpa"], 16) == h.MM["LINUX_KERNEL_BASE"] and int(lh["dtb_gpa"], 16) == h.MM["LINUX_DTB_BASE"]
    assert int(lh["initramfs_gpa"], 16) == h.MM["LINUX_INITRAMFS_BASE"]
    assert lh["initramfs_size"] == len(b.files["initramfs"][1])
    con = h.run("dump", "--device", sel, "--console", "--out", tmp_path / "con.log", tmp_path=tmp_path, expect=2).r
    assert con["host"]["dump"]["size"] == d["log_head"]


@pytest.mark.parametrize("how", ["dotdot", "absolute", "symlink"])
def test_lnx_segment_file_must_stay_in_manifest_dir(tmp_path, how):
    b = h.make_linux_bundle(tmp_path)
    m = json.loads(b.manifest_path.read_text())
    seg = next(s for s in m["segments"] if s["name"] == "dtb")
    outside = tmp_path / "outside.dtb"
    outside.write_bytes(b.files["dtb"][1])  # same bytes, so only the path rule can reject it
    if how == "dotdot":
        seg["file"] = "../outside.dtb"
    elif how == "absolute":
        seg["file"] = str(outside)
    else:
        (b.dir / "link.dtb").symlink_to(outside)
        seg["file"] = "link.dtb"
    b.manifest_path.write_text(json.dumps(m))
    r, _ = run_linux(tmp_path, b, "mock", expect=1)
    assert r["host"]["outcome"] == "MANIFEST" and r["host"].get("run") is None


@pytest.mark.parametrize("mode,sel,variant,spm", CASES)
def test_lnx_run_gets_no_run_parameter_block(tmp_path, mode, sel, variant, spm):
    """CFPB is for bare-metal runs only (run_param_layout.boot_modes): a Linux run neither writes nor accepts one.  The page is
    reserved in every boot mode, so a result buffer over it is refused here too"""
    b = h.make_linux_bundle(tmp_path, boot_mode=mode, flags=h.MG_ENABLE_SPM if spm else 0)
    card = "%s,state=%s" % (sel, tmp_path / "card.state")
    r, con = run_linux(tmp_path, b, card, expect=2)
    assert r["host"]["outcome"] == "OK"
    h.run("dump", "--device", card, "--gpa", h.hx(h.MM["RUN_PARAMS_BASE"]), "--size", "4096", "--out", tmp_path / "page.bin",
          tmp_path=tmp_path)
    assert (tmp_path / "page.bin").read_bytes() == bytes(4096)
    res = h.run("run", "--device", card, *b.args(), "--param", "SEED=1", tmp_path=tmp_path, expect=1)
    assert "need a bare-metal guest" in json.dumps(res.r) + res.stderr
    r = h.run("run", "--device", card, *b.args(), "--result-gpa", h.hx(h.MM["RUN_PARAMS_BASE"]), "--result-size", "4096",
              tmp_path=tmp_path, expect=1).r
    assert r["host"]["outcome"] == "OVERLAP" and "run-parameter page" in r["host"]["error"] and not r["host"]["run"]["launched"]


def test_lnx_heartbeat_stall_recovers(tmp_path):
    """Frozen heartbeat during a Linux run aborts promptly and leaves the card ready via SOFT_RESET."""
    state = tmp_path / "lnx_stall.state"
    card = f"mock:vlen=512,mode=cf,ignore_watchdog=1,state={state}"
    con = h.boot_console().split(h.PID1_MARKER.encode())[0]
    stall_b = h.make_linux_bundle(tmp_path / "stall", console=con, flags=h.MG_THEN_HANG)
    r1_dir = tmp_path / "r1"
    r1_dir.mkdir()
    r = h.run("run", "--device", card, *stall_b.args(), "--timeout-ms", "10000", "--heartbeat-stall-ms", "40",
              tmp_path=r1_dir, expect=1).r
    assert r["status"] == "FAIL"
    assert r["host"]["outcome"] == "HANG"
    run = r["host"]["run"]
    assert run["launched"]
    assert run["timed_out"] == "heartbeat_stall"
    assert run["recovery"] == "soft_reset_ok"
    assert run["heartbeat_stall_window_ms"] == 40
    hs = run["heartbeat_stall"]
    assert hs["stall_window_ms"] == 40 and hs["stall_ms"] >= 40
    assert int(hs["status_at_stall"], 16) & h.C["CF_HREG_STATUS_BUSY"]
    assert run["counters"]["duration_s"] < 5
    assert run["console"]["kernel_banner_seen"]
    assert not run["console"]["pid1_seen"]

    ok_b = h.make_linux_bundle(tmp_path / "ok", flags=h.MG_ENABLE_SPM)
    r2_dir = tmp_path / "r2"
    r2_dir.mkdir()
    r2 = h.run("run", "--device", card, *ok_b.args(), "--timeout-ms", "5000", "--heartbeat-stall-ms", "1000",
               tmp_path=r2_dir, expect=2).r
    assert r2["host"]["outcome"] == "OK" and r2["host"]["run"]["console"]["pid1_seen"]


def test_lnx_console_embedded_nul_markers_and_raw_fidelity(tmp_path):
    """HOST-LNX-01..02 / HREG-12: embedded NULs never truncate marker scan and preserve raw bytes."""
    sel = "mock:vlen=512,mode=cf,clock_mhz=1"

    cases = [
        (
            "nul_ready",
            b"\0Linux version mock\ninit:\0" + h.PID1_MARKER.encode() + b"\r\n",
            h.MG_ENABLE_SPM | h.MG_THEN_HANG,
            ("--halt-after-pid1",),
            2,
            "OK",
            True,
            True,
            False,
            "halt_quiesced",
        ),
        (
            "nul_inside_marker",
            b"\0Linux version mock\nCACHEFLEX_PID1_\0READY\n",
            h.MG_ENABLE_SPM,
            (),
            1,
            "HANG",
            True,
            False,
            False,
            None,
        ),
        (
            "nul_long_unterminated",
            b"x" * 1019 + b"\0" + h.PID1_MARKER.encode(),
            h.MG_ENABLE_SPM | h.MG_THEN_HANG,
            ("--halt-after-pid1",),
            2,
            "OK",
            False,
            True,
            False,
            "halt_quiesced",
        ),
        (
            "nul_panic_unterminated",
            b"\0Linux version mock\n\0Kernel panic",
            h.MG_THEN_HANG,
            (),
            1,
            "PANIC",
            True,
            False,
            True,
            "soft_reset_ok",
        ),
    ]

    for (name, raw, flags, extra, expect, outcome,
         banner_seen, pid1_seen, panic_seen, recovery) in cases:
        sub = tmp_path / name
        sub.mkdir()
        b = h.make_linux_bundle(sub / name, console=raw, flags=flags)
        r, con = run_linux(sub, b, sel, *extra, expect=expect)
        run = r["host"]["run"]
        con_info = run["console"]
        assert r["host"]["outcome"] == outcome, (name, r["host"])
        assert con_info["kernel_banner_seen"] is banner_seen, (name, con_info)
        assert con_info["pid1_seen"] is pid1_seen, (name, con_info)
        assert con_info["panic_seen"] is panic_seen, (name, con_info)
        assert con_info["dropped"] == 0, (name, con_info)
        assert con.read_bytes() == raw, (name, con.read_bytes())
        assert con_info["bytes"] == len(raw), (name, con_info)
        assert any(a["kind"] == "boot_log" and a["sha256"] == h.sha256(raw)
                   for a in r["artifacts"]), (name, r["artifacts"])
        if recovery is not None:
            assert run["recovery"] == recovery, (name, run)
        if name == "nul_inside_marker":
            assert "PID-1" in r["host"]["error"], r["host"]
        if name == "nul_panic_unterminated":
            assert r["status"] == "FAIL" and r["correctness"]["verdict"] == "FAIL"


def test_host_sink_io_errors(tmp_path):
    """HOST-005 / HOST-009 / HOST-LNX-01..02: log, console-out, and receipt I/O errors must not silently PASS."""
    import os
    import subprocess

    b = h.make_linux_bundle(tmp_path, boot_mode="linux_bl", flags=0)
    sel = "mock:clock_mhz=1"

    bad_con = tmp_path / "no_such_dir" / "console.out"
    res = h.run(
        "run", "--device", sel, *b.args(),
        "--console-out", str(bad_con), "--timeout-ms", "3000",
        tmp_path=tmp_path, expect=1,
    )
    assert res.r["status"] == "FAIL", res.r
    assert res.r["host"]["outcome"] != "OK", res.r

    if os.path.exists("/dev/full") and os.access("/dev/full", os.W_OK):
        res = h.run(
            "run", "--device", sel, *b.args(),
            "--console-out", "/dev/full", "--timeout-ms", "3000",
            tmp_path=tmp_path, expect=1,
        )
        assert res.r["status"] == "FAIL", res.r
        assert res.r["host"]["outcome"] != "OK", res.r

        good_con = tmp_path / "good_console.out"
        res = h.run(
            "run", "--device", sel, *b.args(),
            "--console-out", str(good_con), "--log", "/dev/full", "--timeout-ms", "3000",
            tmp_path=tmp_path, expect=1,
        )
        assert res.r["status"] != "PASS", res.r

        bad_log = tmp_path / "no_such_dir" / "host.log"
        p_log = subprocess.run(
            [str(h.tool_path("info")), "--device", sel, "--log", str(bad_log)],
            env=h.tool_env(tmp_path), capture_output=True, text=True, timeout=60,
        )
        assert p_log.returncode != 0, (p_log.returncode, p_log.stdout, p_log.stderr)

        p = subprocess.run(
            [str(h.tool_path("info")), "--device", sel, "--receipt", "/dev/full"],
            env=h.tool_env(tmp_path), capture_output=True, text=True, timeout=60,
        )
        assert p.returncode != 0, (p.returncode, p.stdout, p.stderr)


